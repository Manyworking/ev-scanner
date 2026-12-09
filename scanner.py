import os, time, json, requests
from datetime import datetime, timezone, timedelta

# ========== 配置 ==========
API_FOOTBALL_KEY = os.getenv("API_FOOTBALL_KEY")
THE_ODDS_API_KEY = os.getenv("THE_ODDS_API_KEY")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID")

TOTAL_STAKE = 332
KELLY_FRACTION = 0.25
EV_THRESHOLD = 5.0
EV_CAP = 40.0  # EV 超過 40% 當模型異常，唔發
CACHE_FILE = "sent_cache.json"
HK_TZ = timezone(timedelta(hours=8))

# ========== 工具 ==========
def log(m):
    print(f"[{datetime.now(HK_TZ).strftime('%H:%M:%S')}] {m}", flush=True)

def send_tg(text):
    if not TG_TOKEN or not TG_CHAT:
        log("⚠️ TG 未配置"); return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"},
            timeout=10
        )
        log(f"📤 TG HTTP {r.status_code}")
    except Exception as e:
        log(f"❌ TG 例外: {e}")

def load_cache():
    try:
        with open(CACHE_FILE) as f: return json.load(f)
    except: return []

def save_cache(c):
    with open(CACHE_FILE, "w") as f: json.dump(c[-300:], f)

def push_cache():
    try:
        import subprocess
        subprocess.run(["git", "config", "user.email", "bot@actions"], check=True)
        subprocess.run(["git", "config", "user.name", "EV Bot"], check=True)
        subprocess.run(["git", "add", CACHE_FILE], check=True)
        subprocess.run(["git", "commit", "-m", "chore: update cache"], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["git", "push"], check=True)
        log("✅ 緩存回寫")
    except Exception as e:
        log(f"⚠️ 緩存回寫失敗: {e}")

# ========== 市場錨定 EV 模型 ==========
def calc_ev_market_anchored(o_h, o_d, o_a, inj_h=0, inj_a=0):
    """
    核心改動：用市場隱含概率做基底，只做小幅度調整
    唔再用固定 38/26/36 硬覆寫
    """
    # 1. 去水後嘅市場隱含概率
    raw_h = 1 / o_h
    raw_d = 1 / o_d
    raw_a = 1 / o_a
    total = raw_h + raw_d + raw_a
    m_h = raw_h / total
    m_d = raw_d / total
    m_a = raw_a / total

    # 2. 小幅度調整（主場 +2%，傷停影響）
    # 每 5 人傷停 ≈ 勝率 ±1.5%
    adj_h = m_h * 1.02 + (inj_a - inj_h) * 0.003
    adj_a = m_a * 0.98 + (inj_h - inj_a) * 0.003
    adj_d = 1.0 - adj_h - adj_a
    adj_d = max(0.15, min(0.45, adj_d))

    # 重新標準化
    s = adj_h + adj_d + adj_a
    p_h, p_d, p_a = adj_h/s, adj_d/s, adj_a/s

    # 3. 計 EV
    best_ev, best_side, best_odd, best_p = -999, None, 0, 0
    for side, odd, p in [("主", o_h, p_h), ("和", o_d, p_d), ("客", o_a, p_a)]:
        if odd <= 1.0: continue
        ev = (odd * p - 1) * 100
        if ev > best_ev:
            best_ev, best_side, best_odd, best_p = ev, side, odd, p

    return best_ev, best_side, best_odd, best_p

def kelly(odd, p):
    b = odd - 1
    if b <= 0 or p <= 0: return 0
    f = (b * p - (1 - p)) / b
    return max(1, int(TOTAL_STAKE * max(0, min(f, 0.25)) * KELLY_FRACTION))

# ========== The Odds API 掃描 ==========
def scan_the_odds(cache):
    if not THE_ODDS_API_KEY:
        log("⚠️ The Odds API Key 未設"); return [], []

    msgs, new_ids = [], []
    today_hk = datetime.now(HK_TZ).strftime("%Y-%m-%d")
    log(f"📅 香港今日: {today_hk}")

    # 只掃目標聯賽（唔掃 soccer 全聯賽，唔掃友誼賽）
    targets = [
        ("soccer_uefa_champs_league", "UEFA Champions League"),
        ("soccer_eng_champ", "EFL Championship"),
        # 如需加其他：soccer_eng_premier_league, soccer_spain_la_liga 等
    ]

    for sport_key, league_name in targets:
        log(f"🔍 {league_name} ({sport_key})")
        try:
            r = requests.get(
                f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds",
                params={"apiKey": THE_ODDS_API_KEY, "regions": "eu,uk", "markets": "h2h"},
                timeout=15
            )
            if r.status_code != 200:
                log(f"  ❌ HTTP {r.status_code}: {r.text[:150]}"); continue

            events = r.json()
            for ev in events:
                eid = f"to_{sport_key}_{ev['id']}"
                if eid in cache: continue

                # 時區轉換：commence_time 係 UTC，轉香港時間
                commence_utc = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
                commence_hk = commence_utc.astimezone(HK_TZ)
                ko_hk = commence_hk.strftime("%H:%M")
                date_hk = commence_hk.strftime("%Y-%m-%d")

                # 只取香港今日嘅波
                if date_hk != today_hk: continue

                home = ev["home_team"]
                away = ev["away_team"]

                # 解析賠率（取第一間莊口）
                o_h = o_d = o_a = None
                for bm in ev.get("bookmakers", []):
                    for mkt in bm.get("markets", []):
                        if mkt["key"] == "h2h":
                            for out in mkt["outcomes"]:
                                if out["name"] == home: o_h = float(out["price"])
                                elif out["name"] == away: o_a = float(out["price"])
                                elif out["name"] == "Draw": o_d = float(out["price"])
                    if o_h and o_d and o_a: break
                if not (o_h and o_d and o_a): continue

                # EV（無傷停數據，傳 0）
                res = calc_ev_market_anchored(o_h, o_d, o_a, 0, 0)
                if not res: continue
                ev, side, odd_sel, p = res

                # EV 門檻 + 上限
                if ev < EV_THRESHOLD: continue
                if ev > EV_CAP:
                    log(f"  ⚠️ {home} vs {away}: EV {ev:.1f}% 超上限 {EV_CAP}%，跳過")
                    continue

                stake = kelly(odd_sel, p)
                msgs.append(
                    f"🎯 <b>正 EV 信號</b>\n"
                    f"🏆 {league_name}\n"
                    f"⚽ {home} vs {away}\n"
                    f"🕐 {ko_hk} (HK)\n"
                    f"💰 賠率: {o_h} / {o_d} / {o_a}\n"
                    f"📌 建議: <b>{side}</b> @ {odd_sel}\n"
                    f"📈 EV: {ev:.1f}%\n"
                    f"💵 注碼: ${stake} (資金${TOTAL_STAKE})\n"
                    f"⚠️ 落注前核對馬會實賠"
                )
                new_ids.append(eid)
                log(f"  ✅ {home} vs {away} → {side} EV {ev:.1f}% 注${stake}")

            time.sleep(2)  # 避開 Odds API 限流
        except Exception as e:
            log(f"  ❌ {sport_key} 錯誤: {e}")

    return msgs, new_ids

# ========== 主程式 ==========
def main():
    log("=" * 46)
    log(f"🚀 Scanner 啟動 | {datetime.now(HK_TZ).strftime('%Y-%m-%d %H:%M')} HK")
    log(f"🤖 TG: Token={'OK' if len(TG_TOKEN or '') > 10 else 'MISSING'} Chat={'OK' if TG_CHAT else 'MISSING'}")

    cache = load_cache()
    log(f"📦 緩存已發: {len(cache)} 場")

    msgs, new_ids = scan_the_odds(cache)

    if msgs:
        head = f"⭐ <b>今日 EV 信號 ({len(msgs)} 場)</b>\n📅 {datetime.now(HK_TZ).strftime('%Y-%m-%d')} HK\n\n"
        full = head + "\n\n---\n\n".join(msgs)
        if len(full) > 3500:
            for m in msgs:
                send_tg(m)
                time.sleep(1)
        else:
            send_tg(full)
        cache.extend(new_ids)
        save_cache(cache)
        push_cache()
        log(f"✅ 已發 {len(msgs)} 場")
    else:
        log("ℹ️ 今日無正 EV 信號（正常，唔係故障）")

if __name__ == "__main__":
    main()

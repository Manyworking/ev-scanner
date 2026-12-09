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
EV_CAP = 40.0
CACHE_FILE = "sent_cache.json"
HK_TZ = timezone(timedelta(hours=8))

# 目標聯賽：英冠多個 key 都試，邊個 200 用邊個
TARGET_LEAGUES = [
    ("UEFA Champions League", ["soccer_uefa_champs_league"]),
    ("EFL Championship",      ["soccer_england_championship",
                               "soccer_efl_championship",
                               "soccer_eng_championship"]),
    # 想加聯賽就喺度加，格式：("顯示名", ["key1", "key2"])
    # ("Premier League", ["soccer_epl"]),
    # ("La Liga", ["soccer_spain_la_liga"]),
    # ("Serie A", ["soccer_italy_serie_a"]),
    # ("Bundesliga", ["soccer_germany_bundesliga"]),
    # ("Ligue 1", ["soccer_france_ligue_one"]),
]

ODDS_BASE = "https://api.the-odds-api.com/v4"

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
        subprocess.run(["git", "commit", "-m", "chore: update cache"],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["git", "push"], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log("✅ 緩存回寫")
    except Exception as e:
        log(f"⚠️ 緩存回寫失敗(確認 Actions Read+write 權限): {e}")

# ========== EV 模型（市場錨定） ==========
def calc_ev(o_h, o_d, o_a, inj_h=0, inj_a=0):
    raw_h, raw_d, raw_a = 1/o_h, 1/o_d, 1/o_a
    tot = raw_h + raw_d + raw_a
    m_h, m_d, m_a = raw_h/tot, raw_d/tot, raw_a/tot

    adj_h = m_h * 1.02 + (inj_a - inj_h) * 0.003
    adj_a = m_a * 0.98 + (inj_h - inj_a) * 0.003
    adj_d = max(0.15, min(0.45, 1 - adj_h - adj_a))
    s = adj_h + adj_d + adj_a
    p_h, p_d, p_a = adj_h/s, adj_d/s, adj_a/s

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

# ========== 搵可用 sport key ==========
def resolve_sport_key(keys):
    """逐個試，返第一個 200 嘅 key"""
    for k in keys:
        try:
            r = requests.get(f"{ODDS_BASE}/sports/{k}/odds",
                             params={"apiKey": THE_ODDS_API_KEY,
                                     "regions": "eu", "markets": "h2h"},
                             timeout=15)
            if r.status_code == 200:
                log(f"  ✅ 使用 sport key: {k}")
                return k
            elif r.status_code == 404:
                log(f"  ⏭️ {k} 不存在(404)，試下一個")
            else:
                log(f"  ⚠️ {k} → HTTP {r.status_code}")
        except Exception as e:
            log(f"  ❌ {k} 探測失敗: {e}")
        time.sleep(1)
    return None

# ========== 掃描 ==========
def scan_league(cache, name, sport_key):
    msgs, new_ids = [], []
    today_hk = datetime.now(HK_TZ).strftime("%Y-%m-%d")

    try:
        r = requests.get(f"{ODDS_BASE}/sports/{sport_key}/odds",
                         params={"apiKey": THE_ODDS_API_KEY,
                                 "regions": "eu,uk", "markets": "h2h"},
                         timeout=15)
    except Exception as e:
        log(f"  ❌ 請求例外: {e}"); return msgs, new_ids

    if r.status_code == 404:
        log(f"  ⚠️ {sport_key} 唔存在(404)"); return msgs, new_ids
    if r.status_code != 200:
        log(f"  ❌ HTTP {r.status_code}: {r.text[:120]}"); return msgs, new_ids

    events = r.json()
    today_events = []
    for ev in events:
        try:
            hk = datetime.fromisoformat(
                ev["commence_time"].replace("Z", "+00:00")).astimezone(HK_TZ)
        except Exception:
            continue
        if hk.strftime("%Y-%m-%d") == today_hk:
            today_events.append((ev, hk))

    log(f"  📊 今日場數: {len(today_events)} / 總 {len(events)}")

    for ev, hk in today_events:
        eid = f"to_{sport_key}_{ev['id']}"
        if eid in cache:
            log(f"  ⏭️ 已發過，跳過: {ev['home_team']} vs {ev['away_team']}")
            continue

        home, away = ev["home_team"], ev["away_team"]
        o_h = o_d = o_a = None
        for bm in ev.get("bookmakers", []):
            for mkt in bm.get("markets", []):
                if mkt.get("key") == "h2h":
                    for out in mkt.get("outcomes", []):
                        n = out.get("name")
                        if n == home: o_h = float(out["price"])
                        elif n == away: o_a = float(out["price"])
                        elif n == "Draw": o_d = float(out["price"])
            if o_h and o_d and o_a: break

        if not (o_h and o_d and o_a):
            log(f"  ⚠️ 無 1X2 賠率: {home} vs {away}"); continue

        ev_v, side, odd_sel, p = calc_ev(o_h, o_d, o_a)

        if ev_v > EV_CAP:
            log(f"  🚫 EV {ev_v:.1f}% 超上限，當異常跳過: {home} vs {away}")
            continue
        if ev_v < EV_THRESHOLD:
            log(f"  ➖ EV {ev_v:.1f}% 未達標: {home} vs {away}")
            continue

        stake = kelly(odd_sel, p)
        msgs.append(
            f"🎯 <b>正 EV 信號</b>\n"
            f"🏆 {name}\n"
            f"⚽ {home} vs {away}\n"
            f"🕐 {hk.strftime('%H:%M')} (HK)\n"
            f"💰 賠率: {o_h} / {o_d} / {o_a}\n"
            f"📌 建議: <b>{side}</b> @ {odd_sel}\n"
            f"📈 EV: {ev_v:.1f}%\n"
            f"💵 注碼: ${stake} (資金${TOTAL_STAKE})\n"
            f"⚠️ 落注前核對馬會實賠"
        )
        new_ids.append(eid)
        log(f"  ✅ {home} vs {away} → {side} EV {ev_v:.1f}% 注${stake}")

    return msgs, new_ids

# ========== 主程式 ==========
def main():
    log("=" * 46)
    log(f"🚀 Scanner 啟動 | {datetime.now(HK_TZ).strftime('%Y-%m-%d %H:%M')} HK")
    log(f"🤖 TG: Token={'OK' if len(TG_TOKEN or '') > 10 else 'MISSING'} "
        f"Chat={'OK' if TG_CHAT else 'MISSING'}")
    log(f"🔑 Odds Key: {'OK' if THE_ODDS_API_KEY else 'MISSING'}")

    if not THE_ODDS_API_KEY:
        log("❌ 無 The Odds API Key，收工"); return

    cache = load_cache()
    log(f"📦 緩存已發: {len(cache)} 場")

    all_msgs, all_ids = [], []

    for name, keys in TARGET_LEAGUES:
        log(f"\n🔍 {name}")
        sk = resolve_sport_key(keys)
        if not sk:
            log(f"  ❌ 所有 key 都唔通，跳過 {name}")
            continue
        m, i = scan_league(cache, name, sk)
        all_msgs.extend(m)
        all_ids.extend(i)
        time.sleep(2)

    log("")
    if all_msgs:
        head = (f"⭐ <b>今日 EV 信號 ({len(all_msgs)} 場)</b>\n"
                f"📅 {datetime.now(HK_TZ).strftime('%Y-%m-%d')} HK\n\n")
        full = head + "\n\n---\n\n".join(all_msgs)
        if len(full) > 3500:
            for m in all_msgs:
                send_tg(m); time.sleep(1)
        else:
            send_tg(full)
        cache.extend(all_ids)
        save_cache(cache)
        push_cache()
        log(f"✅ 已發 {len(all_msgs)} 場，緩存 {len(cache)}")
    else:
        log("ℹ️ 今日無正 EV 信號（正常，唔係故障）")

if __name__ == "__main__":
    main()

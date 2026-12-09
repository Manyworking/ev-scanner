import os, json, time, requests
from datetime import datetime, timedelta, timezone

# ========== 配置 ==========
TG_TOKEN = os.getenv("TG_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT  = os.getenv("TG_CHAT") or os.getenv("TELEGRAM_CHAT_ID")
ODDS_KEY = os.getenv("ODDS_KEY") or os.getenv("THE_ODDS_API_KEY")

HK_TZ = timezone(timedelta(hours=8))
MIN_EV, MAX_EV = 2.0, 15.0
TOTAL_STAKE = 10000

# 聯賽配置（經實測全通）
TARGET_LEAGUES = [
    ("UEFA Champions League", "soccer_uefa_champs_league"),
    ("EFL Championship",      "soccer_efl_champ"),
    ("Premier League",        "soccer_epl"),
    ("La Liga",               "soccer_spain_la_liga"),
    ("Serie A",               "soccer_italy_serie_a"),
    ("Bundesliga",            "soccer_germany_bundesliga"),
    ("Ligue 1",               "soccer_france_ligue_one"),
]

CACHE_FILE = "sent_cache.json"
BET_LOG_PATH = "bet_log.json"

# ========== 工具 ==========
def hk_now():
    return datetime.now(HK_TZ)

def log(m):
    print(f"[{hk_now().strftime('%H:%M:%S')}] {m}", flush=True)

def send_tg(text):
    if not TG_TOKEN or not TG_CHAT: return
    try:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"}, timeout=10)
    except Exception as e:
        log(f"⚠️ TG 發送失敗: {e}")

def load_cache():
    try: return json.load(open(CACHE_FILE))
    except: return []

def save_cache(c):
    json.dump(c[-500:], open(CACHE_FILE, "w"))

def push_cache():
    try:
        os.system("git config user.email 'bot@actions' && git config user.name 'EV Bot'")
        os.system(f"git add {CACHE_FILE} && git diff --cached --quiet || (git commit -m 'chore: cache update [skip ci]' && git push)")
    except: pass

# ========== Bet Log（CLV 用） ==========
def load_bet_log():
    try: return json.load(open(BET_LOG_PATH))
    except: return []

def save_bet_log(data):
    json.dump(data, open(BET_LOG_PATH, "w"), ensure_ascii=False, indent=2)

def push_bet_log():
    try:
        os.system(f"git add {BET_LOG_PATH} && git diff --cached --quiet || (git commit -m 'chore: bet_log [skip ci]' && git push)")
    except: pass

def write_bet_log(eid, league_name, home, away, side, odd_sel, ev_v, stake, ko_str):
    """發信號時寫入 bet_log，等 closing.py 收盤"""
    bet_log = load_bet_log()
    if any(b.get("eid") == eid and b.get("side") == side for b in bet_log):
        return  # 已記錄過
    bet_log.append({
        "eid": eid,
        "league": league_name,
        "home": home,
        "away": away,
        "side": side,
        "take_odds": odd_sel,
        "take_time": hk_now().isoformat(),
        "ko": ko_str,
        "ev": round(ev_v, 2),
        "stake": stake,
        "close_odds": None,
        "clv": None,
        "status": "open"
    })
    save_bet_log(bet_log)
    push_bet_log()

# ========== EV 模型（市場錨定） ==========
def market_anchored_ev(o_h, o_d, o_a):
    raw_h, raw_d, raw_a = 1/o_h, 1/o_d, 1/o_a
    tot = raw_h + raw_d + raw_a
    m_h, m_d, m_a = raw_h/tot, raw_d/tot, raw_a/tot

    # 微調：主場 +2%，和局 -1%，客場 -1%
    adj_h = m_h * 1.02
    adj_d = m_d * 0.99
    adj_a = m_a * 0.99
    s = adj_h + adj_d + adj_a
    p_h, p_d, p_a = adj_h/s, adj_d/s, adj_a/s

    best_ev, best_side, best_odd, best_p = -999, None, 0, 0
    for side, odd, p in [("主", o_h, p_h), ("和", o_d, p_d), ("客", o_a, p_a)]:
        if odd <= 1.0: continue
        ev = (odd * p - 1) * 100
        if ev > best_ev:
            best_ev, best_side, best_odd, best_p = ev, side, odd, p
    return best_ev, best_side, best_odd, p_h, p_d, p_a

def kelly(odd, p):
    b = odd - 1
    if b <= 0 or p <= 0: return 0
    f = (b * p - (1 - p)) / b
    return max(1, int(TOTAL_STAKE * max(0, min(f, 0.25)) * 0.25))

# ========== 掃描單聯賽 ==========
def scan_league(cache, league_name, sport_key):
    msgs, new_ids = [], []
    try:
        url = f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds"
        r = requests.get(url, params={
            "apiKey": ODDS_KEY,
            "regions": "uk,eu",
            "markets": "h2h",
            "oddsFormat": "decimal",
            "dateFormat": "iso"
        }, timeout=15)

        if r.status_code == 404:
            log(f"  ⚠️ 404 唔存在，跳過"); return msgs, new_ids
        if r.status_code != 200:
            log(f"  ❌ HTTP {r.status_code}: {r.text[:80]}"); return msgs, new_ids

        data = r.json()
        if not isinstance(data, list):
            log(f"  ⚠️ 回傳非陣列"); return msgs, new_ids

        # 篩今日香港時間嘅波
        today_hk = hk_now().strftime("%Y-%m-%d")
        todays = []
        for ev in data:
            ct = ev.get("commence_time", "")
            if not ct: continue
            try:
                utc = datetime.fromisoformat(ct.replace("Z", "+00:00"))
                hk_date = utc.astimezone(HK_TZ).strftime("%Y-%m-%d")
                if hk_date == today_hk:
                    ev["_hk_time"] = utc.astimezone(HK_TZ).strftime("%H:%M")
                    ev["_hk_date"] = hk_date
                    todays.append(ev)
            except: pass

        log(f"  📊 今日場數: {len(todays)} / 總 {len(data)}")

        for ev in todays:
            home, away = ev["home_team"], ev["away_team"]
            eid = ev["id"]
            if eid in cache:
                log(f"  ⏭️ 已發過: {home} vs {away}")
                continue

            ko = ev["_hk_time"]
            ko_str = ev.get("commence_time", "")

            # 解析賠率（優先 bet365 / pinnacle）
            o_h = o_d = o_a = None
            for bm in ev.get("bookmakers", []):
                if bm.get("key") not in ["bet365", "pinnacle", "william_hill", "ladbrokes"]:
                    continue
                for mkt in bm.get("markets", []):
                    if mkt.get("key") == "h2h":
                        for out in mkt.get("outcomes", []):
                            n = out.get("name")
                            if n == home: o_h = float(out["price"])
                            elif n == away: o_a = float(out["price"])
                            elif n == "Draw": o_d = float(out["price"])
                if o_h and o_d and o_a: break

            if not (o_h and o_d and o_a):
                log(f"  ⚠️ 無完整賠率: {home} vs {away}")
                continue

            ev_v, side, odd_sel, p_h, p_d, p_a = market_anchored_ev(o_h, o_d, o_a)

            if ev_v > MAX_EV:
                log(f"  🚫 EV {ev_v:.1f}% 超上限，跳過: {home} vs {away}")
                continue
            if ev_v < MIN_EV:
                log(f"  ➖ EV {ev_v:.1f}% 未達標: {home} vs {away}")
                continue

            stake = kelly(odd_sel, {"主": p_h, "和": p_d, "客": p_a}[side])
            msgs.append(
                f"🎯 <b>正 EV 信號</b>\n"
                f"🏆 {league_name}\n"
                f"⚽ {home} vs {away}\n"
                f"🕐 {ko} HK\n"
                f"💰 賠率: {o_h} / {o_d} / {o_a}\n"
                f"📌 建議: <b>{side}</b> @ {odd_sel}\n"
                f"📈 EV: {ev_v:.1f}%\n"
                f"💵 注碼: ${stake} (資金${TOTAL_STAKE})\n"
                f"⚠️ 落注前核對馬會實賠"
            )
            new_ids.append(eid)
            log(f"  ✅ {home} vs {away} → {side} EV {ev_v:.1f}% 注${stake}")

            # ===== CLV：寫入 bet_log =====
            write_bet_log(eid, league_name, home, away, side, odd_sel, ev_v, stake, ko_str)

        time.sleep(1)

    except Exception as e:
        log(f"  ❌ {league_name} 錯誤: {e}")

    return msgs, new_ids

# ========== 主程式 ==========
def main():
    log("=" * 46)
    log(f"🚀 Scanner 啟動 | {hk_now().strftime('%Y-%m-%d %H:%M')} HK")
    log(f"🤖 TG: Token={'OK' if len(TG_TOKEN or '') > 10 else 'MISSING'} "
        f"Chat={'OK' if TG_CHAT else 'MISSING'}")
    log(f"🔑 Odds Key: {'OK' if ODDS_KEY else 'MISSING'}")

    if not ODDS_KEY:
        log("❌ 無 The Odds API Key，收工"); return

    cache = load_cache()
    log(f"📦 緩存已發: {len(cache)} 場")

    all_msgs, all_ids = [], []
    for name, sk in TARGET_LEAGUES:
        log(f"\n🔍 {name}")
        log(f"  ✅ 使用 sport key: {sk}")
        m, i = scan_league(cache, name, sk)
        all_msgs.extend(m)
        all_ids.extend(i)
        time.sleep(2)

    log("")
    if all_msgs:
        head = (f"⭐ <b>今日 EV 信號 ({len(all_msgs)} 場)</b>\n"
                f"📅 {hk_now().strftime('%Y-%m-%d')} HK\n\n")
        full = head + "\n\n---\n\n".join(all_msgs)
        if len(full) > 3500:
            for m in all_msgs:
                send_tg(m)
                time.sleep(1)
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

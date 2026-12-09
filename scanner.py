import os, json, time, math, requests
from datetime import datetime, timedelta, timezone

# ========== 配置 ==========
TG_TOKEN = os.getenv("TG_TOKEN")
TG_CHAT = os.getenv("TG_CHAT_ID")
ODDS_KEY = os.getenv("THE_ODDS_API_KEY")

TOTAL_STAKE = 10000
MIN_EV, MAX_EV = 2.0, 15.0
CACHE_FILE = "ev_cache.json"

# 最終寫死 Key（經實測全通）
TARGET_LEAGUES = [
    ("UEFA Champions League", "soccer_uefa_champs_league"),
    ("EFL Championship",       "soccer_efl_champ"),
    ("Premier League",         "soccer_epl"),
    ("La Liga",                "soccer_spain_la_liga"),
    ("Serie A",                "soccer_italy_serie_a"),
    ("Bundesliga",             "soccer_germany_bundesliga"),
    ("Ligue 1",                "soccer_france_ligue_one"),
]

# ========== 工具 ==========
def hk_now():
    return datetime.now(timezone(timedelta(hours=8)))

def log(msg):
    print(msg, flush=True)

def send_tg(text):
    if not TG_TOKEN: return
    try:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"},
                      timeout=10)
    except Exception as e:
        log(f"⚠️ TG 發送失敗: {e}")

def load_cache():
    try: return json.load(open(CACHE_FILE))
    except: return []

def save_cache(c):
    json.dump(c, open(CACHE_FILE, "w"))

def push_cache():
    # 如有需要可加 git push 邏輯，呢度留空保持簡潔
    pass

# ========== EV 計算 ==========
def implied_prob(odd):
    return 1.0 / odd if odd > 1 else 0

def market_anchored_ev(o_h, o_d, o_a):
    m_h, m_d, m_a = implied_prob(o_h), implied_prob(o_d), implied_prob(o_a)
    marg = m_h + m_d + m_a - 1.0
    p_h = m_h / (1 + marg)
    p_d = m_d / (1 + marg)
    p_a = m_a / (1 + marg)
    
    ev_h = (o_h * p_h - 1) * 100
    ev_d = (o_d * p_d - 1) * 100
    ev_a = (o_a * p_a - 1) * 100
    
    best_ev, side, sel = max((ev_h, "主", o_h), (ev_d, "和", o_d), (ev_a, "客", o_a))
    return best_ev, side, sel, p_h, p_d, p_a

def kelly(odd, prob, frac=0.25):
    b = odd - 1
    q = 1 - prob
    full = (b * prob - q) / b if b > 0 else 0
    return max(0, round(full * frac * TOTAL_STAKE))

# ========== 掃描 ==========
def scan_league(cache, league_name, sport_key):
    msgs, new_ids = [], []
    try:
        url = f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds"
        params = {
            "apiKey": ODDS_KEY,
            "regions": "uk",
            "markets": "h2h",
            "oddsFormat": "decimal"
        }
        r = requests.get(url, params=params, timeout=15)
        if r.status_code != 200:
            log(f"  ⚠️ {sport_key} HTTP {r.status_code}，跳過")
            return msgs, new_ids
        
        data = r.json()
        today_count = sum(1 for ev in data 
                         if ev.get("commence_time", "").startswith(hk_now().strftime("%Y-%m-%d")))
        log(f"  📊 今日場數: {today_count} / 總 {len(data)}")
        
        for ev in data:
            eid = ev["id"]
            if eid in cache: continue
            
            ko_utc = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            ko_hk = ko_utc.astimezone(timezone(timedelta(hours=8)))
            if ko_hk.strftime("%Y-%m-%d") != hk_now().strftime("%Y-%m-%d"): continue
            
            home, away = ev["home_team"], ev["away_team"]
            bookmakers = ev.get("bookmakers", [])
            if not bookmakers: continue
            
            outs = {o["name"]: o["price"] for o in bookmakers[0].get("markets", [])[0].get("outcomes", [])}
            if home not in outs or away not in outs or "Draw" not in outs: continue
            
            o_h, o_d, o_a = outs[home], outs["Draw"], outs[away]
            ev_v, side, odd_sel, ph, pd, pa = market_anchored_ev(o_h, o_d, o_a)
            
            if ev_v >= MIN_EV and ev_v <= MAX_EV:
                stake = kelly(odd_sel, {"主": ph, "和": pd, "客": pa}[side])
                msgs.append(
                    f"🎯 <b>正 EV 信號</b>\n"
                    f"🏆 {league_name}\n"
                    f"⚽ {home} vs {away}\n"
                    f"🕐 {ko_hk.strftime('%H:%M')} HK\n"
                    f"💰 {o_h}/{o_d}/{o_a}\n"
                    f"📌 <b>{side}</b> @ {odd_sel}\n"
                    f"📈 EV: {ev_v:.1f}%\n"
                    f"💵 注碼: ${stake} (資金${TOTAL_STAKE})\n"
                    f"⚠️ 核對實賠/無傷停"
                )
                new_ids.append(eid)
                log(f"  ✅ {home} vs {away} → {side} EV {ev_v:.1f}% 注${stake}")
            else:
                log(f"  ℹ️ {home} vs {away} EV {ev_v:.1f}% (未達標/超上限)")
            
            time.sleep(0.3)
            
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
        all_msgs.extend(m); all_ids.extend(i)
        time.sleep(1.5)

    log("")
    if all_msgs:
        head = (f"⭐ <b>今日 EV 信號 ({len(all_msgs)} 場)</b>\n"
                f"📅 {hk_now().strftime('%Y-%m-%d')} HK\n\n")
        full = head + "\n\n---\n\n".join(all_msgs)
        if len(full) > 3500:
            for m in all_msgs:
                send_tg(m); time.sleep(1)
        else:
            send_tg(full)
        cache.extend(all_ids)
        save_cache(cache); push_cache()
        log(f"✅ 已發 {len(all_msgs)} 場，緩存 {len(cache)}")
    else:
        log("ℹ️ 今日無正 EV 信號（正常，唔係故障）")

if __name__ == "__main__":
    main()

import os, time, json, math, requests
from datetime import datetime, timedelta, timezone

HK_TZ = timezone(timedelta(hours=8))
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID")
THE_ODDS_API_KEY = os.getenv("THE_ODDS_API_KEY")
API_FOOTBALL_KEY = os.getenv("API_FOOTBALL_KEY")

CACHE_FILE = ".cache_ids.json"
ODDS_API = "https://api.the-odds-api.com/v4"
TOTAL_STAKE = 332.0
MIN_EV, MAX_EV = 5.0, 40.0
HOME_ADJ = 0.02
DRAW_ADJ = 0.99
AWAY_ADJ = 0.99

# 英冠 Key 已修正為實測常見命名，優先試 soccer_championship
TARGET_LEAGUES = [
    ("UEFA Champions League", ["soccer_uefa_champs_league"]),
    ("EFL Championship",      ["soccer_championship", "soccer_uk_championship", "soccer_england_championship", "soccer_efl_championship"]),
]

def log(m): print(m, flush=True)

def hk_now(): return datetime.now(HK_TZ)

def load_cache():
    try: return json.load(open(CACHE_FILE))
    except: return []

def save_cache(c):
    json.dump(c, open(CACHE_FILE, "w"))

def push_cache():
    try:
        import subprocess
        subprocess.run(["git", "config", "--local", "user.email", "bot@example.com"], check=True)
        subprocess.run(["git", "config", "--local", "user.name", "EV Bot"], check=True)
        subprocess.run(["git", "add", CACHE_FILE], check=True)
        subprocess.run(["git", "commit", "-m", "chore: update cache [skip ci]"], check=True)
        subprocess.run(["git", "push"], check=True)
    except Exception as e:
        log(f"⚠️ 緩存回寫失敗(正常若無權限): {e}")

def send_tg(text):
    if not TG_TOKEN or not TG_CHAT: return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    try:
        requests.post(url, data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"}, timeout=10)
    except Exception as e:
        log(f"❌ TG 發送失敗: {e}")

def resolve_sport_key(keys):
    for k in keys:
        try:
            r = requests.get(f"{ODDS_API}/sports/{k}/odds", params={
                "apiKey": THE_ODDS_API_KEY, "regions": "uk", "markets": "h2h", "dateFormat": "iso"
            }, timeout=8)
            if r.status_code == 200:
                log(f"  ✅ 使用 sport key: {k}")
                return k
            elif r.status_code == 404:
                log(f"  ⏭️ {k} 不存在(404)")
            else:
                log(f"  ⚠️ {k} HTTP {r.status_code}")
        except Exception as e:
            log(f"  ❌ {k} 探測錯: {e}")
    return None

def market_anchored_ev(o_h, o_d, o_a):
    tot = 1/o_h + 1/o_d + 1/o_a
    m_h, m_d, m_a = (1/o_h)/tot, (1/o_d)/tot, (1/o_a)/tot
    p_h = m_h * HOME_ADJ; p_d = m_d * DRAW_ADJ; p_a = m_a * AWAY_ADJ
    s = p_h + p_d + p_a
    p_h, p_d, p_a = p_h/s, p_d/s, p_a/s
    
    best_ev, best_side, best_odd = -999, None, 0
    for side, odd, prob in [("主", o_h, p_h), ("和", o_d, p_d), ("客", o_a, p_a)]:
        ev = (odd * prob - 1) * 100
        if ev > best_ev:
            best_ev, best_side, best_odd = ev, side, odd
    return best_ev, best_side, best_odd, p_h, p_d, p_a

def kelly(odd, prob, frac=0.25):
    edge = odd * prob - 1
    if edge <= 0: return 0
    b = odd - 1
    k = edge / b * frac
    return max(1, min(TOTAL_STAKE * k, TOTAL_STAKE * 0.1))

def scan_league(cache, league_name, sport_key):
    msgs, new_ids = [], []
    today_hk = hk_now().strftime("%Y-%m-%d")
    try:
        r = requests.get(f"{ODDS_API}/sports/{sport_key}/odds", params={
            "apiKey": THE_ODDS_API_KEY, "regions": "uk", "markets": "h2h",
            "dateFormat": "iso", "oddsFormat": "decimal"
        }, timeout=15)
        if r.status_code != 200:
            log(f"  ❌ HTTP {r.status_code}: {r.text[:100]}"); return msgs, new_ids
        
        data = r.json()
        if not isinstance(data, list):
            log(f"  ⚠️ 回傳非陣列"); return msgs, new_ids
        
        today_events = []
        for ev in data:
            ct = ev.get("commence_time", "")
            try:
                utc = datetime.fromisoformat(ct.replace("Z", "+00:00"))
                hk_str = utc.astimezone(HK_TZ).strftime("%Y-%m-%d %H:%M")
                if hk_str.startswith(today_hk):
                    ev["hk_time"] = hk_str
                    today_events.append(ev)
            except: pass
        
        log(f"  📊 今日場數: {len(today_events)} / 總 {len(data)}")
        
        for ev in today_events:
            eid = ev["id"]
            if eid in cache: continue
            home, away = ev["home_team"], ev["away_team"]
            ko = ev["hk_time"].split(" ")[1]
            
            for b in ev.get("bookmakers", []):
                if b["key"] in ["bet365", "pinnacle"]:
                    outs = {o["name"]: float(o["price"]) for o in b["markets"][0]["outcomes"] if o["name"] in [home, away, "Draw"]}
                    if home in outs and away in outs and "Draw" in outs:
                        o_h, o_d, o_a = outs[home], outs["Draw"], outs[away]
                        ev_v, side, odd_sel, ph, pd, pa = market_anchored_ev(o_h, o_d, o_a)
                        
                        if ev_v >= MIN_EV and ev_v <= MAX_EV:
                            stake = kelly(odd_sel, {"主":ph,"和":pd,"客":pa}[side])
                            msgs.append(
                                f"🎯 <b>正 EV 信號</b>\n"
                                f"🏆 {league_name}\n"
                                f"⚽ {home} vs {away}\n"
                                f"🕐 {ko} HK\n"
                                f"💰 {o_h}/{o_d}/{o_a}\n"
                                f"📌 <b>{side}</b> @ {odd_sel}\n"
                                f"📈 EV: {ev_v:.1f}%\n"
                                f"💵 注碼: ${stake:.0f} (資金${TOTAL_STAKE})\n"
                                f"⚠️ 核對實賠/無傷停"
                            )
                            new_ids.append(eid)
                            log(f"  ✅ {home} vs {away} → {side} EV {ev_v:.1f}% 注${stake:.0f}")
                        else:
                            log(f"  ℹ️ {home} vs {away} EV {ev_v:.1f}% (未達標/超上限)")
                        break
            time.sleep(1)
    except Exception as e:
        log(f"  ❌ {league_name} 錯誤: {e}")
    return msgs, new_ids

def main():
    log("=" * 46)
    log(f"🚀 Scanner 啟動 | {hk_now().strftime('%Y-%m-%d %H:%M')} HK")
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
            log(f"  ❌ 所有 key 都唔通，跳過 {name}"); continue
        m, i = scan_league(cache, name, sk)
        all_msgs.extend(m); all_ids.extend(i)
        time.sleep(2)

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

import os, time, json, math, requests

API_KEY = os.getenv("API_FOOTBALL_KEY")
ODDS_KEY = os.getenv("THE_ODDS_API_KEY")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID")
TOTAL_STAKE = 332
CACHE_FILE = "sent_cache.json"

# API-Football 免費版僅支援 2022-2024，強制鎖定 2024 跑通流程
SEASON = 2024 
LEAGUES = {2: "UEFA Champions League", 40: "Championship"}

def send_tg(text):
    if not TG_TOKEN or not TG_CHAT: return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    requests.post(url, data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"}).json()

def log(m): print(m, flush=True)

def load_cache():
    try: return json.load(open(CACHE_FILE))
    except: return []

def save_cache(c): 
    with open(CACHE_FILE, "w") as f: json.dump(c, f)

def push_cache():
    # Actions 需開 Read+Write 權限才能回寫緩存
    try:
        import subprocess
        subprocess.run(["git", "config", "user.email", "bot@action.local"], check=True)
        subprocess.run(["git", "config", "user.name", "EV Bot"], check=True)
        subprocess.run(["git", "add", CACHE_FILE], check=True)
        subprocess.run(["git", "commit", "-m", "chore: update cache"], check=True)
        subprocess.run(["git", "push"], check=True)
    except Exception as e:
        log(f"⚠️ 緩存回寫失敗(確認Actions權限): {e}")

def api_get(endpoint, params):
    url = f"https://v3.football.api-sports.io/{endpoint}"
    h = {"x-apisports-key": API_KEY}
    try:
        r = requests.get(url, headers=h, params=params, timeout=15)
        d = r.json()
        if "errors" in d and d["errors"]:
            if "plan" in str(d["errors"]): 
                log(f"  ⚠️ 免費版權限限制跳過: {params.get('league')}")
                return []
            log(f"  ❌ API錯誤: {d['errors']}")
            return []
        return d.get("response", [])
    except Exception as e:
        log(f"  ❌ 請求失敗: {e}")
        return []

def parse_1x2(resp):
    for b in resp:
        if b.get("values"):
            v = {x["value"]: float(x["odd"]) for x in b["values"] if x["value"] in ["1","X","2"]}
            if "1" in v: return v["1"], v["X"], v["2"]
    return None, None, None

def calc_ev(o_h, o_d, o_a, inj_h, inj_a):
    # 簡化模型：主場微優 + 傷停微調，實戰建議換 xG
    p_h, p_d, p_a = 0.42 - inj_h*0.01 + inj_a*0.01, 0.26, 0.32 - inj_a*0.01 + inj_h*0.01
    s, o, p = max((p_h*o_h-1, "主", p_h), (p_d*o_d-1, "和", p_d), (p_a*o_a-1, "客", p_a))
    return (s*100, o, o_h if o=="主" else o_d if o=="和" else o_a, p) if s > 0 else None

def kelly(odd, p):
    # 1/4 Kelly 保守注碼
    b = odd - 1
    f = (b*p - (1-p)) / b
    return max(1, int(TOTAL_STAKE * max(0, f) * 0.25))

def scan_api_football(cache):
    msgs, new_ids = [], []
    if not API_KEY: return msgs, new_ids
    log(f"📅 賽季鎖定 {SEASON} (免費版限制)")
    for lid, lname in LEAGUES.items():
        log(f"🔍 聯賽 {lid}")
        fix = api_get("fixtures", {"league": lid, "season": SEASON, "date": time.strftime("%Y-%m-%d", time.localtime(time.time()+8*3600))})
        if not fix: continue
        for f in fix:
            fid = f["fixture"]["id"]
            if fid in cache: continue
            home, away = f["teams"]["home"]["name"], f["teams"]["away"]["name"]
            ko = f["fixture"]["date"][11:16]
            od = api_get("odds", {"fixture": fid, "bet": "1X2"})
            o_h, o_d, o_a = parse_1x2(od)
            if not o_h: continue
            inj_h = inj_a = 0 # 簡化，實戰拉 injuries 端點
            res = calc_ev(o_h, o_d, o_a, inj_h, inj_a)
            if not res: continue
            ev, side, odd_sel, p = res
            stake = kelly(odd_sel, p)
            msgs.append(f"🎯 <b>正 EV 信號</b>\n🏆 {lname}\n⚽ {home} vs {away}\n🕐 {ko}\n💰 賠率: {o_h}/{o_d}/{o_a}\n📌 建議: <b>{side}</b> @{odd_sel}\n📈 EV: {ev:.1f}%\n💵 注碼: ${stake}\n🚑 傷停: 簡化\n⚠️核對實賠")
            new_ids.append(fid)
            time.sleep(2)
    return msgs, new_ids

def scan_the_odds_api(cache):
    msgs, new_ids = [], []
    if not ODDS_KEY: return msgs, new_ids
    log("🔄 The Odds API (備用今日真實)")
    regions = "uk,eu"
    markets = "h2h"
    url = f"https://api.the-odds-api.com/v4/sports/soccer/odds?apiKey={ODDS_KEY}&regions={regions}&markets={markets}"
    try:
        r = requests.get(url, timeout=15)
        data = r.json()
        if not isinstance(data, list): return msgs, new_ids
        today = time.strftime("%Y-%m-%d", time.localtime(time.time()+8*3600))
        for ev in data:
            eid = ev["id"]
            if eid in cache: continue
            if today not in ev.get("commence_time", ""): continue
            home, away = ev["home_team"], ev["away_team"]
            ko = ev["commence_time"][11:16]
            for b in ev.get("bookmakers", []):
                if b["key"] in ["bet365", "pinnacle"]:
                    o = {o["name"]: float(o["price"]) for o in b["markets"][0]["outcomes"] if o["name"] in [home, away, "Draw"]}
                    if home in o and away in o and "Draw" in o:
                        o_h, o_d, o_a = o[home], o["Draw"], o[away]
                        res = calc_ev(o_h, o_d, o_a, 0, 0)
                        if res:
                            ev_v, side, odd_sel, p = res
                            stake = kelly(odd_sel, p)
                            msgs.append(f"🎯 <b>正 EV 信號(備用)</b>\n⚽ {home} vs {away}\n🕐 {ko}\n💰 {o_h}/{o_d}/{o_a}\n📌 <b>{side}</b> @{odd_sel}\n📈 EV: {ev_v:.1f}%\n💵 注碼: ${stake}\n⚠️無傷停/核對實賠")
                            new_ids.append(eid)
                        break
            time.sleep(1)
    except Exception as e:
        log(f"❌ Odds API: {e}")
    return msgs, new_ids

def main():
    log("="*40)
    log(f"🚀 啟動 | {time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time()+8*3600))} HK")
    cache = load_cache()
    log(f"📦 緩存: {len(cache)}")
    msgs, new_ids = [], []
    m1, i1 = scan_api_football(cache)
    msgs.extend(m1); new_ids.extend(i1)
    m2, i2 = scan_the_odds_api(cache)
    msgs.extend(m2); new_ids.extend(i2)
    
    if msgs:
        head = f"⭐ <b>今日 EV ({len(msgs)})</b>\n📅 {time.strftime('%Y-%m-%d')}\n\n"
        full = head + "\n\n---\n\n".join(msgs)
        if len(full) > 3500:
            for m in msgs: send_tg(m); time.sleep(1)
        else:
            send_tg(full)
        cache.extend(new_ids)
        save_cache(cache)
        push_cache()
        log(f"✅ 發 {len(msgs)} 場")
    else:
        log("ℹ️ 無信號收工")

if __name__ == "__main__":
    main()

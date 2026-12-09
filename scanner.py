import os, json, time, sys
import requests

# ========= 配置 =========
TOTAL_STAKE = 1000.0
KELLY_FRAC = 0.25
TARGET_LEAGUES = [2, 40]  # 2=歐冠, 40=英冠
CURRENT_SEASON = 2024     # API-Football 免費版僅支援 2022-2024
API_FOOTBALL_KEY = os.getenv("API_FOOTBALL_KEY")
THE_ODDS_API_KEY = os.getenv("THE_ODDS_API_KEY")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID")
CACHE_FILE = "sent_cache.json"

# ========= 工具 =========
def log(m): print(m, flush=True)

def api_get(base, endpoint, params):
    url = f"https://{base}/v3/{endpoint}"
    headers = {"x-apisports-key": API_FOOTBALL_KEY} if base == "api-football" else {"x-api-key": THE_ODDS_API_KEY}
    try:
        r = requests.get(url, headers=headers, params=params, timeout=15)
        log(f"  ↳ {endpoint} {params} → HTTP {r.status_code}")
        if r.status_code == 429:
            time.sleep(12); return api_get(base, endpoint, params)
        data = r.json()
        if isinstance(data, dict) and "errors" in data and data["errors"]:
            err = data["errors"]
            if "plan" in err and "Free plans" in str(err["plan"]):
                log(f"  ⚠️ 免費版權限限制，跳過: {err['plan'][:50]}...")
                return []
            log(f"  ❌ API錯誤: {err}")
            return []
        return data.get("response", [])
    except Exception as e:
        log(f"  ❌ 請求失敗: {e}")
        return []

def send_tg(text):
    if not TG_TOKEN: return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"}, timeout=10)
    except Exception as e:
        log(f"TG發送失敗: {e}")

def load_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE) as f: return json.load(f)
    return []

def save_cache(c):
    with open(CACHE_FILE, "w") as f: json.dump(c, f)

def push_cache():
    # GitHub Actions 回寫（需 Read+write 權限）
    try:
        import subprocess
        subprocess.run(["git", "config", "user.email", "bot@actions"], check=True)
        subprocess.run(["git", "config", "user.name", "EV Bot"], check=True)
        subprocess.run(["git", "add", CACHE_FILE], check=True)
        subprocess.run(["git", "commit", "-m", "Update cache"], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(["git", "push"], check=True)
        log("✅ 緩存已回寫")
    except Exception as e:
        log(f"⚠️ 緩存回寫失敗(正常若無權限): {e}")

# ========= 模型 =========
def parse_1x2(resp):
    for b in resp:
        if b.get("bookmaker") == "1" or b.get("market") == "1x2" or "Home" in str(b):
            for o in b.get("odds", []):
                if o.get("name") in ["Home", "Draw", "Away"]:
                    h = o["values"][0]["odd"] if o["name"]=="Home" else None
                    d = o["values"][0]["odd"] if o["name"]=="Draw" else None
                    a = o["values"][0]["odd"] if o["name"]=="Away" else None
                    if h and d and a: return float(h), float(d), float(a)
    # The Odds API 格式
    if isinstance(resp, list) and resp and "bookmakers" in resp[0]:
        for bm in resp[0]["bookmakers"]:
            for m in bm.get("markets", []):
                if m["key"] == "h2h":
                    h=d=a=None
                    for o in m["outcomes"]:
                        if o["name"] in ["Home", "Draw", "Away"]:
                            if o["name"]=="Home": h=float(o["price"])
                            elif o["name"]=="Draw": d=float(o["price"])
                            else: a=float(o["price"])
                    if h and d and a: return h, d, a
    return None, None, None

def calc_ev(o_h, o_d, o_a, inj_h=0, inj_a=0):
    # 簡化模型：基礎機率 + 傷停微調
    base_p_h, base_p_d, base_p_a = 0.33, 0.33, 0.34
    # 傷停影響（每傷停3人調整2%）
    adj = (inj_a - inj_h) * 0.0067
    p_h = min(max(base_p_h + adj, 0.1), 0.8)
    p_a = min(max(base_p_a - adj, 0.1), 0.8)
    p_d = 1 - p_h - p_a
    
    best_ev, best_side, best_odd, best_p = -999, None, 0, 0
    for side, odd, p in [("主", o_h, p_h), ("和", o_d, p_d), ("客", o_a, p_a)]:
        ev = (odd * p - 1) * 100
        if ev > best_ev: best_ev, best_side, best_odd, best_p = ev, side, odd, p
    if best_ev <= 0: return None
    return round(best_ev, 1), best_side, best_odd, best_p

def kelly(odd, true_p):
    b = odd - 1
    f = (b * true_p - (1 - true_p)) / b
    stake = TOTAL_STAKE * max(f, 0) * KELLY_FRAC
    return min(round(stake, 1), TOTAL_STAKE * 0.25)

# ========= 掃描 =========
def scan_api_football(cache):
    log("🔍 [API-Football] 掃描歷史(2024)...")
    msgs, new_ids = [], []
    for lid in TARGET_LEAGUES:
        lg_name = "UEFA Champions League" if lid==2 else "Championship"
        log(f"📡 聯賽 {lid} (賽季 {CURRENT_SEASON})")
        fix = api_get("api-football", "fixtures", {"league": lid, "season": CURRENT_SEASON})
        if not fix: continue
        # 篩今日（測試用，實際2024今日無波，留待真實日期匹配）
        today = time.strftime("%Y-%m-%d", time.localtime(time.time()+8*3600))
        for f in fix:
            date = f.get("fixture",{}).get("date","")[:10]
            if date != today: continue  # 僅當日（測試時可註釋此行看所有）
            fid = f"af_{lid}_{f['fixture']['id']}"
            if fid in cache: continue
            home, away = f["teams"]["home"]["name"], f["teams"]["away"]["name"]
            ko = f["fixture"]["date"][11:16]
            od = api_get("api-football", "odds", {"fixture": f["fixture"]["id"]})
            time.sleep(6)
            if not od: continue
            o_h, o_d, o_a = parse_1x2(od)
            if not o_h: continue
            inj = api_get("api-football", "injuries", {"league": lid, "season": CURRENT_SEASON})
            inj_h = sum(1 for i in inj if i.get("team",{}).get("id")==f["teams"]["home"]["id"])
            inj_a = sum(1 for i in inj if i.get("team",{}).get("id")==f["teams"]["away"]["id"])
            res = calc_ev(o_h, o_d, o_a, inj_h, inj_a)
            if not res: continue
            ev, side, odd_sel, p = res
            stake = kelly(odd_sel, p)
            msgs.append(
                f"🎯 <b>正 EV 信號</b> [AF歷史]\n🏆 {lg_name}\n⚽ {home} vs {away}\n🕐 {ko}\n"
                f"💰 賠率: {o_h}/{o_d}/{o_a}\n📌 建議: <b>{side}</b> @{odd_sel}\n📈 EV: {ev:.1f}%\n"
                f"💵 注碼: ${stake} (資金${TOTAL_STAKE})\n🚑 傷停: 主{inj_h}/客{inj_a}\n⚠️核對實賠"
            )
            new_ids.append(fid)
        time.sleep(6)
    return msgs, new_ids

def scan_the_odds_api(cache):
    if not THE_ODDS_API_KEY:
        log("⚠️ The Odds API Key 未設，跳過備用掃描")
        return [], []
    log("🔍 [The Odds API] 掃描今日真實賠率(無傷停)...")
    msgs, new_ids = [], []
    # 歐冠/英冠 sport key: soccer_uefa_champs_league / soccer_eng_champ
    sports = [("soccer_uefa_champs_league", "UEFA CL"), ("soccer_eng_champ", "Championship")]
    for sport, name in sports:
        log(f"📡 {name}")
        try:
            r = requests.get(
                f"https://api.the-odds-api.com/v4/sports/{sport}/odds",
                params={"apiKey": THE_ODDS_API_KEY, "regions": "eu", "markets": "h2h"},
                timeout=15
            )
            if r.status_code != 200:
                log(f"  ❌ HTTP {r.status_code}: {r.text[:100]}"); continue
            data = r.json()
            for ev in data:
                eid = f"to_{sport}_{ev['id']}"
                if eid in cache: continue
                home, away = ev["home_team"], ev["away_team"]
                ko = ev["commence_time"][11:16]
                o_h, o_d, o_a = parse_1x2([ev])
                if not o_h: continue
                res = calc_ev(o_h, o_d, o_a)  # 無傷停
                if not res: continue
                ev_v, side, odd_sel, p = res
                stake = kelly(odd_sel, p)
                msgs.append(
                    f"🎯 <b>正 EV 信號</b> [Odds實時]\n🏆 {name}\n⚽ {home} vs {away}\n🕐 {ko}\n"
                    f"💰 賠率: {o_h}/{o_d}/{o_a}\n📌 建議: <b>{side}</b> @{odd_sel}\n📈 EV: {ev_v:.1f}%\n"
                    f"💵 注碼: ${stake} (資金${TOTAL_STAKE})\n⚠️無傷停/核對實賠"
                )
                new_ids.append(eid)
            time.sleep(2)
        except Exception as e:
            log(f"  ❌ {e}")
    return msgs, new_ids

# ========= 主程式 =========
def main():
    log("="*40)
    log(f"🚀 Scanner 啟動 | {time.strftime('%Y-%m-%d %H:%M', time.localtime(time.time()+8*3600))} (HK)")
    log(f"🤖 TG Token={'OK' if TG_TOKEN else '缺'} Chat={'OK' if TG_CHAT else '缺'}")
    
    cache = load_cache()
    log(f"📦 緩存已發: {len(cache)} 場")
    
    msgs, new_ids = [], []
    # 1. API-Football (歷史驗證，今日大概率無數據)
    m1, i1 = scan_api_football(cache)
    msgs.extend(m1); new_ids.extend(i1)
    # 2. The Odds API (今日真實備用)
    m2, i2 = scan_the_odds_api(cache)
    msgs.extend(m2); new_ids.extend(i2)
    
    if msgs:
        header = f"⭐ <b>今日 EV 信號 ({len(msgs)} 場)</b>\n📅 {time.strftime('%Y-%m-%d')}\n\n"
        full = header + "\n\n---\n\n".join(msgs)
        if len(full) > 3500:
            for m in msgs: send_tg(m); time.sleep(1)
        else:
            send_tg(full)
        cache.extend(new_ids)
        save_cache(cache)
        push_cache()
        log(f"✅ 已發 {len(msgs)} 場，緩存 {len(cache)}")
    else:
        log("ℹ️ 無正 EV 信號，收工")

if __name__ == "__main__":
    main()

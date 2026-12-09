# scanner.py — EV 掃盤器 v2（真實 API + 回測校準）
import requests, os, json, math, sqlite3
from datetime import datetime, timedelta
import numpy as np

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
API_KEY = os.getenv("API_FOOTBALL_KEY", "")
ODDS_KEY = os.getenv("ODDS_API_KEY", "")

DB_PATH = "/tmp/history.db"
MARGIN = 0.128
MIN_EV = 0.03
BANKROLL = 5000
MAX_STAKE_PCT = 0.05

HEADERS = {"X-RapidAPI-Key": API_KEY, "X-RapidAPI-Host": "api-football-v1.p.rapidapi.com"}

# ==================== Telegram ====================
def send_telegram(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    if len(text) > 4000:
        for i in range(0, len(text), 4000):
            requests.post(url, json={"chat_id": CHAT_ID, "text": text[i:i+4000], "parse_mode": "HTML"})
    else:
        requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"})

# ==================== SQLite 回測 ====================
def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS predictions (
        date TEXT, home TEXT, away TEXT, league TEXT,
        market TEXT, model_prob REAL, odds REAL, ev REAL, grade TEXT,
        result INT DEFAULT NULL, lambda_h REAL, lambda_a REAL
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS calibration (
        team TEXT, league TEXT,
        avg_goals_for REAL DEFAULT 0, avg_goals_against REAL DEFAULT 0,
        matches INT DEFAULT 0, adj REAL DEFAULT 1.0
    )""")
    conn.commit()
    return conn

def save_predictions(conn, picks, fixtures_data):
    """記錄今日預測，等賽後對數"""
    today = datetime.now().strftime("%Y-%m-%d")
    for p, fdata in zip(picks, fixtures_data):
        conn.execute("INSERT INTO predictions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (today, p[0].split(" vs ")[0], p[0].split(" vs ")[1],
                      fdata.get("league",""), p[1], p[2], p[3], p[4], p[5],
                      None, fdata.get("lh",1.3), fdata.get("la",0.9)))
    conn.commit()

def update_results(conn):
    """拉過去 3 日賽果，更新 predictions.result"""
    if not API_KEY: return
    for d in range(1, 4):
        date_str = (datetime.now() - timedelta(days=d)).strftime("%Y-%m-%d")
        try:
            r = requests.get(f"https://api-football-v1.p.rapidapi.com/v3/fixtures?date={date_str}",
                             headers=HEADERS, timeout=15)
            for fix in r.json().get("response", []):
                if fix["fixture"]["status"]["short"] not in ["FT","AET","PEN"]: continue
                home = fix["teams"]["home"]["name"]
                away = fix["teams"]["away"]["name"]
                hg = fix["goals"]["home"] or 0
                ag = fix["goals"]["away"] or 0
                
                # 更新主客和結果
                result_map = {"主": 1 if hg>ag else 0, "和": 1 if hg==ag else 0, "客": 1 if hg<ag else 0}
                for market, res in result_map.items():
                    conn.execute("""UPDATE predictions SET result=? 
                                    WHERE date=? AND home=? AND away=? AND market=? AND result IS NULL""",
                                 (res, date_str, home, away, market))
                # 更新大細結果
                conn.execute("""UPDATE predictions SET result=? 
                                WHERE date=? AND home=? AND away=? AND market='大3.5' AND result IS NULL""",
                             (1 if hg+ag>3.5 else 0, date_str, home, away))
            conn.commit()
        except: pass

def calibrate(conn):
    """回測校準：計算每格 EV 區間嘅實際命中率，輸出偏差"""
    rows = conn.execute("SELECT model_prob, odds, ev, result FROM predictions WHERE result IS NOT NULL").fetchall()
    if len(rows) < 20:
        return {"status": f"樣本不足 ({len(rows)}/20)", "bias": {}}
    
    bins = {"低EV(3-8%)": [], "中EV(8-15%)": [], "高EV(15%+)": []}
    for prob, odds, ev, result in rows:
        if ev < 0.08: bins["低EV(3-8%)"].append((prob, result))
        elif ev < 0.15: bins["中EV(8-15%)"].append((prob, result))
        else: bins["高EV(15%+)"].append((prob, result))
    
    bias = {}
    for k, v in bins.items():
        if len(v) >= 5:
            predicted = np.mean([x[0] for x in v])
            actual = np.mean([x[1] for x in v])
            bias[k] = round(predicted - actual, 3)
    
    return {"status": "已校準", "n": len(rows), "bias": bias}

# ==================== API 拉取 ====================
def fetch_today_fixtures():
    """拉今日 + 明日嘅目標聯賽賽事"""
    if not API_KEY:
        return []
    
    fixtures = []
    target_leagues = [39, 140, 78, 135, 61, 88]  # EPL, La Liga, Serie A, Bundesliga, Ligue 1, UCL
    
    for offset in [0, 1]:
        date_str = (datetime.now() + timedelta(days=offset)).strftime("%Y-%m-%d")
        try:
            r = requests.get(f"https://api-football-v1.p.rapidapi.com/v3/fixtures",
                             headers=HEADERS, params={"date": date_str}, timeout=20)
            for fix in r.json().get("response", []):
                if fix["league"]["id"] not in target_leagues: continue
                if fix["fixture"]["status"]["short"] not in ["NS","1H","HT","2H"]: continue
                
                fid = fix["fixture"]["id"]
                home = fix["teams"]["home"]["name"]
                away = fix["teams"]["away"]["name"]
                league = fix["league"]["name"]
                kickoff = fix["fixture"]["date"][11:16]
                
                # 拉盤口
                odds_info = {}
                try:
                    or_ = requests.get(f"https://api-football-v1.p.rapidapi.com/v3/odds",
                                       headers=HEADERS, params={"fixture": fid}, timeout=15)
                    for bk in or_.json().get("response", []):
                        for b in bk.get("bookmakers", []):
                            for m in b.get("bets", []):
                                name = m["name"]
                                if name not in odds_info:
                                    odds_info[name] = {}
                                for v in m["values"]:
                                    try: odds_info[name][v["value"]] = float(v["odd"])
                                    except: pass
                except: pass
                
                # 拉傷停
                def_inj_h = def_inj_a = att_core = 0
                try:
                    ir = requests.get(f"https://api-football-v1.p.rapidapi.com/v3/injuries",
                                      headers=HEADERS, params={"fixture": fid}, timeout=15)
                    for inj in ir.json().get("response", []):
                        pos = inj.get("player",{}).get("position","")
                        team = inj.get("team",{}).get("id",0)
                        if pos in ["Defender","Goalkeeper"]:
                            if team == fix["teams"]["home"]["id"]: def_inj_h += 1
                            else: def_inj_a += 1
                        # 檢查弱隊進攻核心
                        if pos in ["Attacker","Midfielder"] and team == fix["teams"]["away"]["id"]:
                            att_core += 1
                except: pass
                
                fixtures.append({
                    "fid": fid, "home": home, "away": away, "league": league,
                    "kickoff": kickoff, "odds": odds_info,
                    "def_inj_h": def_inj_h, "def_inj_a": def_inj_a, "att_core": att_core,
                    "lh": 1.3, "la": 0.9  # 預設，校準後會覆蓋
                })
        except Exception as e:
            print(f"Error fetching {date_str}: {e}")
    
    return fixtures

# ==================== Dixon-Coles ====================
def dc_matrix(lh, la, rho=-0.10, max_g=7):
    M = np.zeros((max_g+1, max_g+1))
    for i in range(max_g+1):
        for j in range(max_g+1):
            p = math.exp(-lh) * (lh**i) / math.factorial(i)
            p *= math.exp(-la) * (la**j) / math.factorial(j)
            if i == 0 and j == 0: p *= (1 - rho*lh*la)
            elif i == 0 and j == 1: p *= (1 + rho*lh)
            elif i == 1 and j == 0: p *= (1 + rho*la)
            M[i][j] = p
    return M / M.sum()

def derive_lambda(fixture, conn):
    """從聯賽平均 + 傷停 + 歷史校準推導 λ"""
    lh, la = 1.3, 0.9
    
    # 聯賽調整
    league_adj = {
        "Premier League": (1.35, 0.95),
        "La Liga": (1.25, 0.85),
        "Serie A": (1.15, 0.80),
        "Bundesliga": (1.45, 1.05),
        "Ligue 1": (1.30, 0.90),
        "UEFA Champions League": (1.25, 0.85),
        "UEFA Europa League": (1.20, 0.85),
    }
    lh, la = league_adj.get(fixture["league"], (1.3, 0.9))
    
    # 傷停調整：強隊後防缺人 → 對手進攻期望升
    lh += fixture["def_inj_a"] * 0.08
    la += fixture["def_inj_h"] * 0.08
    
    # 歷史校準（從 DB 拎）
    row = conn.execute("SELECT adj FROM calibration WHERE team=? AND league=?",
                       (fixture["home"], fixture["league"])).fetchone()
    if row: lh *= row[0]
    row = conn.execute("SELECT adj FROM calibration WHERE team=? AND league=?",
                       (fixture["away"], fixture["league"])).fetchone()
    if row: la *= row[0]
    
    return lh, la

# ==================== 主邏輯 ====================
def scan():
    conn = init_db()
    
    # 1. 更新舊預測嘅賽果
    update_results(conn)
    
    # 2. 回測校準
    cal = calibrate(conn)
    
    # 3. 拉今日賽事
    fixtures = fetch_today_fixtures()
    
    # 如果冇 API Key 或拉唔到，用模擬數據
    if not fixtures:
        fixtures = [
            {"home":"維京","away":"費耶諾德","league":"UEFA Champions League","kickoff":"01:45",
             "odds":{"Match Winner":{"維京":2.30,"Draw":3.60,"費耶諾德":2.80},"Over/Under":{"Over 3.5":1.95}},
             "def_inj_h":1,"def_inj_a":2,"att_core":1,"lh":1.4,"la":1.1},
            {"home":"拜仁","away":"斯拉維亞","league":"UEFA Champions League","kickoff":"03:00",
             "odds":{"Match Winner":{"拜仁":1.15,"Draw":7.00,"斯拉維亞":15.0},"Over/Under":{"Over 3.5":1.45}},
             "def_inj_h":0,"def_inj_a":0,"att_core":0,"lh":2.8,"la":0.5},
        ]
    
    now = datetime.now()
    msg = f"🏟 <b>EV 掃盤 v2</b> | {now.strftime('%m-%d %H:%M')} HK\n"
    msg += f"📊 校準: {cal['status']}"
    if cal.get("bias"):
        msg += f" | 偏差: {json.dumps(cal['bias'], ensure_ascii=False)}"
    msg += f"\n{'━'*35}\n\n"
    
    picks = []
    fixtures_with_data = []
    
    for f in fixtures:
        match = f"{f['home']} vs {f['away']}"
        lh, la = derive_lambda(f, conn)
        f["lh"], f["la"] = lh, la
        
        M = dc_matrix(lh, la)
        prob_h = float(np.sum(np.triu(M, k=1)))
        prob_d = float(np.sum(np.diag(M)))
        prob_a = float(np.sum(np.tril(M, k=-1)))
        prob_o35 = float(sum(M[i][j] for i in range(7) for j in range(7) if i+j > 3.5))
        
        msg += f"🔸 <b>{match}</b> ({f['league']} {f['kickoff']})\n"
        msg += f"   λ: {lh:.2f}/{la:.2f} | 傷停: 主後{f['def_inj_h']} 客後{f['def_inj_a']}"
        if f['att_core']: msg += " 客有核心"
        msg += "\n"
        
        odds_mw = f["odds"].get("Match Winner", {})
        odds_ou = f["odds"].get("Over/Under", {})
        
        # --- 主客和 ---
        for key, label, prob in [("Home","主",prob_h),("Draw","和",prob_d),("Away","客",prob_a)]:
            if key not in odds_mw: continue
            o = odds_mw[key]
            ev = prob * o - 1
            if ev >= MIN_EV:
                grade = "⭐⭐⭐" if ev>=0.15 else "⭐⭐" if ev>=0.08 else "⭐"
                stake = int(BANKROLL * min(MAX_STAKE_PCT, max(0.01, ev*0.5)))
                picks.append((match, label, o, ev, grade, stake))
                msg += f"   ✅ {label} @{o} EV <b>{ev:+.1%}</b> {grade} 注${stake}\n"
        
        # --- 大3.5 (領先收縮) ---
        o35 = odds_ou.get("Over 3.5", 0)
        if o35:
            ev35 = prob_o35 * o35 - 1 - 0.05
            if ev35 >= MIN_EV:
                grade = "⭐⭐⭐" if ev35>=0.15 else "⭐⭐" if ev35>=0.08 else "⭐"
                stake = int(BANKROLL * min(MAX_STAKE_PCT, max(0.01, ev35*0.5)))
                picks.append((match, "大3.5", o35, ev35, grade, stake))
                msg += f"   ✅ 大3.5 @{o35} EV <b>{ev35:+.1%}</b> {grade} 注${stake}\n"
            elif ev35 > -0.05:
                msg += f"   ⚠️ 大3.5 @{o35} EV {ev35:+.1%}（邊緣）\n"
        
        # --- 0.5細 雙開關 ---
        gate_a = f['def_inj_h'] >= 2
        gate_b = f['att_core'] >= 1
        if gate_a or gate_b:
            reasons = []
            if gate_a: reasons.append(f"強隊後防缺{f['def_inj_h']}人")
            if gate_b: reasons.append("弱隊有進攻核心")
            msg += f"   ❌ 0.5細剔: {','.join(reasons)}\n"
        
        msg += "\n"
        fixtures_with_data.append(f)
    
    # ===== 總結 =====
    msg += f"{'━'*35}\n"
    msg += f"📋 <b>入池 {len(picks)} 格</b>\n\n"
    
    if picks:
        picks.sort(key=lambda x: x[3], reverse=True)
        total = 0
        for p in picks:
            msg += f"{p[4]} {p[0]} | {p[1]} @{p[2]} | EV {p[3]:+.1%} | 注${p[5]}\n"
            total += p[5]
        
        if len(picks) >= 3:
            msg += f"\n🎯 <b>3串4</b>（EV最高3格）:\n"
            for p in picks[:3]:
                msg += f"   {p[0]} {p[1]} @{p[2]}\n"
        
        msg += f"\n💰 總注碼: ${total}\n"
    else:
        msg += "今日無正EV，Pass 🛑\n"
    
    msg += f"\n⚠️ 落注前核對馬會實賠"
    send_telegram(msg)
    
    # 4. 儲存今日預測（等賽後對數）
    save_predictions(conn, picks, fixtures_with_data)
    conn.close()
    print("v2 scan done!")

if __name__ == "__main__":
    scan()

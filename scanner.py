import os, sys, json, time, math, requests
from datetime import datetime, timedelta, timezone

# ========== 配置 ==========
TG_TOKEN   = os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT    = os.getenv("TELEGRAM_CHAT_ID")
ODDS_KEY   = os.getenv("THE_ODDS_API_KEY")

HK_TZ = timezone(timedelta(hours=8))
TOTAL_STAKE = 332
MIN_EV, MAX_EV = 5.0, 40.0

# 目標聯賽：(顯示名, [可能嘅 sport key 候選])
# 英冠放最前方便測試，實際順序唔影響結果
TARGET_LEAGUES = [
    ("EFL Championship",     ["soccer_championship", "soccer_england_championship", 
                               "soccer_efl_championship", "soccer_uk_championship",
                               "soccer_eng_championship"]),
    ("UEFA Champions League",["soccer_uefa_champs_league"]),
]

CACHE_FILE = "sent_cache.json"
SPORTS_CACHE_FILE = "sports_cache.json"

# ========== 工具 ==========
def hk_now(): return datetime.now(HK_TZ)

def log(m): print(m, flush=True)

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
    json.dump(c, open(CACHE_FILE, "w"))

def push_cache():
    """GitHub Actions 無持久化，靠 git push 回庫存緩存"""
    try:
        os.system("git config user.email 'bot@action' && git config user.name 'EV Bot'")
        os.system(f"git add {CACHE_FILE} && git commit -m 'update cache' && git push")
    except: pass

# ========== 核心：拉取官方 Sports 清單（帶緩存） ==========
_sports_cache = None
_sports_cache_time = 0

def fetch_all_sports():
    global _sports_cache, _sports_cache_time
    if _sports_cache and time.time() - _sports_cache_time < 300:
        return _sports_cache
    try:
        r = requests.get("https://api.the-odds-api.com/v4/sports",
                         params={"apiKey": ODDS_KEY}, timeout=15)
        if r.status_code == 200:
            data = r.json()
            _sports_cache = {s["key"]: s["title"] for s in data}
            _sports_cache_time = time.time()
            log(f"  📋 拉到官方聯賽清單: {len(_sports_cache)} 個")
            return _sports_cache
        else:
            log(f"  ❌ 拉 sports 清單失敗 HTTP {r.status_code}")
            return {}
    except Exception as e:
        log(f"  ❌ 拉 sports 清單異常: {e}")
        return {}

def resolve_sport_key(league_name, candidates):
    """
    策略：
    1. 候選精確匹配
    2. 官方清單模糊匹配（包含 league_name 關鍵字）
    """
    all_sports = fetch_all_sports()
    if not all_sports:
        # 冇清單就 fallback 試候選
        for k in candidates:
            try:
                t = requests.get(f"https://api.the-odds-api.com/v4/sports/{k}",
                                 params={"apiKey": ODDS_KEY}, timeout=5).status_code
                if t == 200: return k
            except: pass
        return None

    # 1. 精確試候選
    for k in candidates:
        if k in all_sports: return k

    # 2. 模糊匹配：用 league_name 關鍵字（去空格轉小寫）
    keywords = league_name.lower().replace("championship", "champ").replace("league", "")
    keywords = [w for w in keywords.split() if len(w) > 2]
    
    best = None
    for key, title in all_sports.items():
        t_low = title.lower()
        # 英冠特別處理
        if "england" in t_low and ("champ" in t_low or "championship" in t_low):
            best = key; break
        if "efl" in t_low and "champ" in t_low:
            best = key; break
        # 通用模糊
        if all(k in t_low for k in keywords):
            if "soccer" in key:
                best = key; break
    
    return best

# ========== EV 模型（市場錨定 + 微調） ==========
def market_anchored_ev(o_h, o_d, o_a):
    tot = 1/o_h + 1/o_d + 1/o_a
    m_h, m_d, m_a = (1/o_h)/tot, (1/o_d)/tot, (1/o_a)/tot
    # 微調：主場 +2%，和局 -1%，客場 -1%
    p_h, p_d, p_a = m_h * 1.02, m_d * 0.99, m_a * 0.99
    s = p_h + p_d + p_a
    p_h, p_d, p_a = p_h/s, p_d/s, p_a/s
    
    ev_h = o_h * p_h - 1
    ev_d = o_d * p_d - 1
    ev_a = o_a * p_a - 1
    evs = [ev_h, ev_d, ev_a]
    idx = max(range(3), key=lambda i: evs[i])
    side = ["主","和","客"][idx]
    return evs[idx]*100, side, [o_h,o_d,o_a][idx], p_h, p_d, p_a

def kelly(odd, win_prob):
    b = odd - 1
    if b <= 0: return 0
    q = 1 - win_prob
    f = (b*win_prob - q) / b
    return max(0, f * TOTAL_STAKE * 0.25)  # 1/4 Kelly

# ========== 掃描單聯賽 ==========
def scan_league(cache, league_name, sport_key):
    msgs, new_ids = [], []
    try:
        r = requests.get(f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds",
                         params={"apiKey": ODDS_KEY,
                                 "regions": "eu,uk",
                                 "markets": "h2h",
                                 "oddsFormat": "decimal"}, timeout=20)
        if r.status_code != 200:
            log(f"  ❌ HTTP {r.status_code}: {r.text[:100]}"); return msgs, new_ids
        
        events = r.json()
        today_hk = hk_now().date()
        todays = []
        for ev in events:
            try:
                ct = datetime.fromisoformat(ev["commence_time"].replace("Z","+00:00"))
                if ct.astimezone(HK_TZ).date() == today_hk:
                    todays.append(ev)
            except: pass
        
        log(f"  📊 今日場數: {len(todays)} / 總 {len(events)}")
        
        for ev in todays:
            home, away = ev["home_team"], ev["away_team"]
            eid = f"{sport_key}:{home}-{away}"
            if eid in cache: continue
            
            ko = datetime.fromisoformat(ev["commence_time"].replace("Z","+00:00"))\
                         .astimezone(HK_TZ).strftime("%m-%d %H:%M")
            
            for book in ev.get("bookmakers", []):
                if book["title"] != "Betfair Exchange": continue
                outs = {o["name"]: o["price"] for o in book["markets"][0]["outcomes"]}
                if home in outs and away in outs and "Draw" in outs:
                    o_h, o_d, o_a = outs[home], outs["Draw"], outs[away]
                    ev_v, side, odd_sel, ph, pd, pa = market_anchored_ev(o_h, o_d, o_a)
                    
                    if MIN_EV <= ev_v <= MAX_EV:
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
            time.sleep(0.5)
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
    for name, keys in TARGET_LEAGUES:
        log(f"\n🔍 {name}")
        sk = resolve_sport_key(name, keys)
        if not sk:
            log(f"  ❌ 所有 key 都唔通，跳過 {name}"); continue
        log(f"  ✅ 使用 sport key: {sk}")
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

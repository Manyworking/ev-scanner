import os, json, time, math, re
import requests
from datetime import datetime, timedelta, timezone

# ========== 配置 ==========
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN")
TG_CHAT  = os.getenv("TELEGRAM_CHAT_ID")
ODDS_KEY = os.getenv("THE_ODDS_API_KEY")
HK_TZ = timezone(timedelta(hours=8))

REGION = "uk"
MARKET = "h2h"
BOOKMAKER = "pinnacle"  # 有就用量，冇就 API 默認
MIN_EV, MAX_EV = 5.0, 40.0
TOTAL_STAKE = 5000

# 英冠候選（按優先試，最後幾個係冷門推測）
EFL_CANDIDATES = [
    "soccer_england_championship", "soccer_efl_championship",
    "soccer_uk_championship", "soccer_championship",
    "soccer_england_league_championship", "soccer_efl_league_championship",
    "soccer_english_championship", "soccer_england_efl_championship"
]

TARGET_LEAGUES = [
    ("UEFA Champions League", ["soccer_uefa_champs_league", "soccer_uefa_champions_league"]),
    ("EFL Championship",      EFL_CANDIDATES),  # 智能匹配失敗時逐個試
]

CACHE_FILE = "sent_cache.json"

# ========== 工具 ==========
def hk_now(): return datetime.now(HK_TZ)

def log(m):
    ts = hk_now().strftime("%H:%M:%S")
    print(f"[{ts}] {m}", flush=True)

def send_tg(text):
    if not TG_TOKEN or not TG_CHAT: return
    try:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"},
                      timeout=15)
    except Exception as e:
        log(f"⚠️ TG 發送失敗: {e}")

def load_cache():
    try: return json.load(open(CACHE_FILE))
    except: return []

def save_cache(c):
    with open(CACHE_FILE, "w") as f: json.dump(c, f)

def push_cache():
    try:
        # 自動 commit 緩存返 GitHub
        import subprocess
        subprocess.run(["git", "config", "user.email", "bot@github"], check=False)
        subprocess.run(["git", "config", "user.name", "EV Bot"], check=False)
        subprocess.run(["git", "add", CACHE_FILE], check=False)
        subprocess.run(["git", "commit", "-m", "cache update"], check=False)
        subprocess.run(["git", "push"], check=False)
    except: pass

# ========== EV 模型（市場錨定 + 微調） ==========
def market_anchored_ev(o_h, o_d, o_a):
    # 隱含概率（去水）
    p_h, p_d, p_a = 1/o_h, 1/o_d, 1/o_a
    total = p_h + p_d + p_a
    ph, pd, pa = p_h/total, p_d/total, p_a/total

    # 微調：平手盤/低賠偏好（呢度保守，唔做太激進調整）
    adj_h = ph * 1.02
    adj_d = pd * 0.98
    adj_a = pa * 1.00
    s = adj_h + adj_d + adj_a
    ah, ad, aa = adj_h/s, adj_d/s, adj_a/s

    fair = {"主": 1/ah, "和": 1/ad, "客": 1/aa}
    best_ev, best_side, best_odd = -99, None, 0
    for side, odd in [("主", o_h), ("和", o_d), ("客", o_a)]:
        ev = odd / fair[side] - 1
        if ev > best_ev:
            best_ev, best_side, best_odd = ev, side, odd
    return best_ev*100, best_side, best_odd, ah, ad, aa

def kelly(odd, win_prob, frac=0.25):
    # 簡化 Kelly（分數 Kelly）
    b = odd - 1
    q = 1 - win_prob
    k = (b * win_prob - q) / b
    return max(50, min(TOTAL_STAKE * 0.05, TOTAL_STAKE * max(0, k) * frac))

# ========== Sport Key 解析（智能 + 硬編碼兜底） ==========
_official_keys_cache = None
def fetch_official_keys():
    global _official_keys_cache
    if _official_keys_cache is not None: return _official_keys_cache
    try:
        r = requests.get("https://api.the-odds-api.com/v4/sports",
                         params={"apiKey": ODDS_KEY}, timeout=10)
        if r.status_code == 200:
            _official_keys_cache = [s["key"] for s in r.json()]
            log(f"📋 拉到官方聯賽清單: {len(_official_keys_cache)} 個")
        else:
            _official_keys_cache = []
    except:
        _official_keys_cache = []
    return _official_keys_cache

def resolve_sport_key(name, candidates):
    off = fetch_official_keys()
    if not off:
        # 拉唔到清單，直接試候選
        for k in candidates:
            try:
                r = requests.get(f"https://api.the-odds-api.com/v4/sports/{k}",
                                 params={"apiKey": ODDS_KEY}, timeout=5)
                if r.status_code == 200: return k
            except: pass
        return None

    # 1. 精確匹配候選
    for k in candidates:
        if k in off: return k

    # 2. 智能模糊匹配（名稱含義）
    name_l = name.lower()
    keywords = name_l.replace("league", "").replace("championship", "").replace("uefa", "").strip().split()
    if "champ" in name_l or "championship" in name_l: keywords.append("champ")
    if "efl" in name_l: keywords.append("efl")
    if "uefa" in name_l: keywords.append("uefa")
    if "champions" in name_l: keywords.append("champs")

    best = None
    for k in off:
        k_l = k.lower()
        hit = sum(1 for kw in keywords if kw in k_l)
        if hit >= 2 and (best is None or len(k) < len(best)):
            best = k
    if best: return best

    # 3. 英冠專用兜底：強制掃描官方清單搵英冠相關
    if "efl" in name_l or "championship" in name_l:
        for k in off:
            kl = k.lower()
            # 英冠官方 key 可能係 soccer_england_league_xxx 或 soccer_efl_xxx
            if ("england" in kl or "english" in kl or "efl" in kl or "uk" in kl) and \
               ("champ" in kl or "league" in kl) and "league2" not in kl and "league1" not in kl:
                log(f"  🎯 英冠兜底命中: {k}")
                return k
        # 再試：單純含 champ 嘅英國賽事
        for k in off:
            kl = k.lower()
            if ("england" in kl or "efl" in kl) and "champ" in kl:
                return k

    return None

# ========== 掃描單聯賽 ==========
def scan_league(cache, league_name, sport_key):
    msgs, new_ids = [], []
    try:
        url = f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds"
        params = {
            "apiKey": ODDS_KEY,
            "regions": REGION,
            "markets": MARKET,
            "dateFormat": "iso",
            "oddsFormat": "decimal"
        }
        if BOOKMAKER:
            params["bookmakers"] = BOOKMAKER

        r = requests.get(url, params=params, timeout=15)
        if r.status_code == 404:
            log(f"  ⚠️ {sport_key} 404，跳過"); return msgs, new_ids
        if r.status_code != 200:
            log(f"  ❌ HTTP {r.status_code}: {r.text[:80]}"); return msgs, new_ids

        data = r.json()
        today = hk_now().date()
        todays = [e for e in data if hk_now().strftime("%Y-%m-%d") in e.get("commence_time", "")]
        # 寬鬆日期：今日香港時間，比賽時間喺未來 24hr 內都計
        if not todays:
            todays = [e for e in data if e.get("commence_time") and
                      abs((datetime.fromisoformat(e["commence_time"].replace("Z","+00:00")) - hk_now()).total_seconds()) < 86400]

        log(f"  📊 今日場數: {len(todays)} / 總 {len(data)}")

        for e in todays:
            home, away = e["home_team"], e["away_team"]
            eid = f"{sport_key}:{home}-{away}:{e.get('commence_time','')[:10]}"
            if eid in cache: continue

            ko = e.get("commence_time", "")[:16].replace("T", " ")
            outs = {}
            for bm in e.get("bookmakers", []):
                for m in bm.get("markets", []):
                    if m["key"] == "h2h":
                        outs = {o["name"]: o["price"] for o in m["outcomes"]}
                        break
                if outs: break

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
            else:
                log(f"  ⚠️ {home} vs {away} 賠率不完整")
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

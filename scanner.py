import os
import json
import time
import requests
from datetime import datetime, timedelta, timezone

# ========== 配置 ==========
API_FOOTBALL_KEY = os.getenv("API_FOOTBALL_KEY")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

TARGET_LEAGUES = [2, 40]        # 2=歐冠, 40=英冠
EV_THRESHOLD = 5.0              # EV% 門檻
TOTAL_STAKE = 1000              # 總資金
KELLY_FRACTION = 0.25           # 1/4 Kelly
MAX_STAKE_PCT = 0.25

CACHE_FILE = "sent_cache.json"
HK_TZ = timezone(timedelta(hours=8))
HEADERS = {"x-apisports-key": API_FOOTBALL_KEY}

def get_season(month):
    """歐洲賽季：8-12月屬當年球季，1-7月屬上一年球季"""
    y = datetime.now(HK_TZ).year
    return y if month >= 7 else y - 1

def log(msg):
    print(f"[{datetime.now(HK_TZ).strftime('%H:%M:%S')}] {msg}", flush=True)

# ========== API ==========
def api_get(endpoint, params, retries=3):
    url = f"https://v3.football.api-sports.io/{endpoint}"
    for i in range(retries):
        try:
            r = requests.get(url, headers=HEADERS, params=params, timeout=20)
            data = r.json()
            remaining = r.headers.get("x-ratelimit-requests-remaining", "?")
            log(f"  ↳ {endpoint} {params} → HTTP {r.status_code}, 剩額度 {remaining}")
            if r.status_code == 429:
                wait = 15 * (i + 1)
                log(f"  ⏳ 限流，睡 {wait}s")
                time.sleep(wait)
                continue
            if data.get("errors"):
                log(f"  ❌ errors: {data['errors']}")
            return data
        except Exception as e:
            log(f"  ❌ 例外: {e}")
            time.sleep(10)
    return None

def send_tg(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        log("⚠️ TG 未配置")
        return
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            data={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"},
            timeout=15
        )
        log(f"📤 TG HTTP {r.status_code}")
    except Exception as e:
        log(f"❌ TG 例外: {e}")

# ========== 緩存 ==========
def load_cache():
    try:
        with open(CACHE_FILE) as f:
            return json.load(f)
    except:
        return []

def save_cache(c):
    with open(CACHE_FILE, "w") as f:
        json.dump(c[-300:], f)

def push_cache():
    try:
        os.system("git config --global user.email 'bot@actions'")
        os.system("git config --global user.name 'EV Bot'")
        os.system(f"git add {CACHE_FILE} 2>/dev/null")
        os.system('git commit -m "chore: cache" 2>/dev/null || true')
        os.system("git push 2>/dev/null || true")
    except Exception as e:
        log(f"⚠️ 回寫失敗: {e}")

# ========== EV / Kelly ==========
def parse_1x2(odds_resp):
    """從 odds response 提取 1X2，兼容唔同 bookmaker 命名"""
    for entry in odds_resp:
        for bm in entry.get("bookmakers", []):
            for bet in bm.get("bets", []):
                vals = {v["value"]: float(v["odd"]) for v in bet.get("values", []) if v.get("odd")}
                # 常見寫法：Home/Draw/Away
                if all(k in vals for k in ("Home", "Draw", "Away")):
                    return vals["Home"], vals["Draw"], vals["Away"]
                # 備援：按順序頭三個
                if len(vals) == 3:
                    ks = list(vals.keys())
                    return vals[ks[0]], vals[ks[1]], vals[ks[2]]
    return None, None, None

def calc_ev(o_h, o_d, o_a, inj_h, inj_a):
    base_h, base_d = 0.38, 0.30
    adj_h = base_h - (inj_h / 5) * 0.03 + (inj_a / 5) * 0.02
    adj_a = (1 - base_h - base_d) - (inj_a / 5) * 0.03 + (inj_h / 5) * 0.02
    adj_d = 1 - adj_h - adj_a
    adj_d = max(0.15, min(0.45, adj_d))

    best = (0, None, None, None)
    for side, odd, p in [("主", o_h, adj_h), ("和", o_d, adj_d), ("客", o_a, adj_a)]:
        if odd and odd > 1.0:
            ev = (odd * p - 1) * 100
            if ev > best[0]:
                best = (ev, side, odd, p)
    return best if best[0] >= EV_THRESHOLD else None

def kelly(odd, p):
    b = odd - 1
    if b <= 0 or p <= 0:
        return 0
    f = max(0, min((b * p - (1 - p)) / b, MAX_STAKE_PCT)) * KELLY_FRACTION
    return round(TOTAL_STAKE * f, 1)

# ========== 主程式 ==========
def main():
    now = datetime.now(HK_TZ)
    log("=" * 46)
    log(f"🚀 Scanner 啟動 | {now.strftime('%Y-%m-%d %H:%M')} (HK)")
    log(f"🤖 TG Token={'OK' if len(TELEGRAM_BOT_TOKEN or '') > 10 else 'MISSING'} Chat={'OK' if TELEGRAM_CHAT_ID else 'MISSING'}")

    cache = load_cache()
    log(f"📦 緩存已發: {len(cache)} 場")

    today = now.strftime("%Y-%m-%d")
    season = get_season(now.month)
    log(f"📅 {today} | 賽季 {season}")

    msgs, new_ids = [], []

    for lid in TARGET_LEAGUES:
        log(f"\n🔍 聯賽 {lid}")
        time.sleep(6)

        # 1) 賽程（用 season，唔加 date，之後本地篩今日，避免部分聯賽返空）
        fx = api_get("fixtures", {"league": lid, "season": season})
        fixtures = [f for f in (fx or {}).get("response", [])
                    if f["fixture"]["date"][:10] == today]
        log(f"  📊 今日場數: {len(fixtures)}")

        if not fixtures:
            continue

        # 2) 傷停（按聯賽拉一次）
        time.sleep(6)
        inj = api_get("injuries", {"league": lid, "season": season}) or {}
        inj_map = {}
        for it in inj.get("response", []):
            tid = it.get("team", {}).get("id")
            if tid:
                inj_map[tid] = inj_map.get(tid, 0) + 1
        log(f"  🚑 傷停記錄: {sum(inj_map.values())} 條")

        # 3) 逐場分析
        for f in fixtures:
            fid = str(f["fixture"]["id"])
            if fid in cache:
                log(f"  ⏭️ {fid} 已發過，跳過")
                continue

            home = f["teams"]["home"]["name"]
            away = f["teams"]["away"]["name"]
            ko = f["fixture"]["date"][11:16]
            lg_name = f["league"]["name"]

            time.sleep(6)
            od = api_get("odds", {"fixture": fid})
            if not od or not od.get("response"):
                log(f"  ⚠️ {home} vs {away}: 無賠率")
                continue

            o_h, o_d, o_a = parse_1x2(od["response"])
            if not o_h:
                log(f"  ⚠️ {home} vs {away}: 賠率解析失敗")
                continue

            inj_h = inj_map.get(f["teams"]["home"]["id"], 0)
            inj_a = inj_map.get(f["teams"]["away"]["id"], 0)

            res = calc_ev(o_h, o_d, o_a, inj_h, inj_a)
            if not res:
                log(f"  ➖ {home} vs {away}: EV 未達標 ({o_h}/{o_d}/{o_a})")
                continue

            ev, side, odd_sel, p = res
            stake = kelly(odd_sel, p)
            msg = (
                f"🎯 <b>正 EV 信號</b>\n"
                f"🏆 {lg_name}\n"
                f"⚽ {home} vs {away}\n"
                f"🕐 {ko}\n"
                f"💰 賠率: {o_h} / {o_d} / {o_a}\n"
                f"📌 建議: <b>{side}</b> @ {odd_sel}\n"
                f"📈 EV: {ev:.1f}%\n"
                f"💵 建議注碼: ${stake} (資金${TOTAL_STAKE})\n"
                f"🚑 傷停: 主{inj_h} / 客{inj_a}\n"
                f"⚠️ 落注前核對馬會實賠"
            )
            msgs.append(msg)
            new_ids.append(fid)
            log(f"  ✅ {home} vs {away} → {side} EV {ev:.1f}% 注${stake}")

    # 發送
    log("")
    if msgs:
        head = f"⭐ <b>今日 EV 信號 ({len(msgs)} 場)</b>\n📅 {today}\n\n"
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
        log(f"✅ 已發 {len(msgs)} 場，緩存 {len(cache)}")
    else:
        log("ℹ️ 無正 EV 信號，收工")

if __name__ == "__main__":
    main()

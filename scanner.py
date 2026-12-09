import os
import json
import time
import math
import requests
from datetime import datetime, timedelta, timezone

# ========== 配置 ==========
API_FOOTBALL_KEY = os.getenv("API_FOOTBALL_KEY")
THE_ODDS_API_KEY = os.getenv("THE_ODDS_API_KEY", "")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

CURRENT_SEASON = 2024  # 修復 Season field is required
TARGET_LEAGUES = [2, 40]  # 2=UEFA Champions League, 40=Championship (可加其他)
EV_THRESHOLD = 5.0       # EV% 門檻
TOTAL_STAKE = 1000       # 總資金（Kelly 計算用）
KELLY_FRACTION = 0.25    # 1/4 Kelly（保守）
MAX_STAKE_PCT = 0.25     # 單場上限 25%

CACHE_FILE = "sent_cache.json"
HK_TZ = timezone(timedelta(hours=8))

# ========== API 工具 ==========
def api_get(endpoint, params, retries=3):
    headers = {"x-apisports-key": API_FOOTBALL_KEY}
    url = f"https://v3.football.api-sports.io/{endpoint}"
    for i in range(retries):
        try:
            r = requests.get(url, headers=headers, params=params, timeout=15)
            if r.status_code == 429:
                wait = 12 * (i + 1)
                print(f"⚠️ 限流 429，睡 {wait}s", flush=True)
                time.sleep(wait)
                continue
            r.raise_for_status()
            return r.json()
        except Exception as e:
            print(f"❌ API {endpoint} {params} 錯誤: {e}", flush=True)
            time.sleep(12)
    return None

def send_tg(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("⚠️ TG 未配置，跳過發送", flush=True)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    data = {"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"}
    try:
        r = requests.post(url, data=data, timeout=15)
        if r.status_code != 200:
            print(f"❌ TG 發送失敗: {r.text}", flush=True)
    except Exception as e:
        print(f"❌ TG 錯誤: {e}", flush=True)

# ========== 緩存（防重複） ==========
def load_cache():
    try:
        with open(CACHE_FILE, "r") as f:
            return json.load(f)
    except:
        return []

def save_cache(cache):
    with open(CACHE_FILE, "w") as f:
        json.dump(cache, f)

def upload_artifact():
    # 靠 git commit 回寫（需 Actions Workflow permissions = Read and write）
    try:
        os.system("git config --global user.email 'bot@actions'")
        os.system("git config --global user.name 'EV Bot'")
        os.system(f"git add {CACHE_FILE}")
        os.system('git commit -m "chore: update sent cache" || echo "no changes"')
        os.system("git push")
    except Exception as e:
        print(f"⚠️ 緩存回寫失敗（可能無 write 權限）: {e}", flush=True)

# ========== EV / Kelly 計算 ==========
def calc_ev(odd_h, odd_d, odd_a, base_p_h, base_p_a, inj_h, inj_a):
    """簡化模型：主場微優 + 傷停微調（佔位，實戰建議換 xG/歷史對戰）"""
    # 傷停影響：每 5 人傷停 ≈ 勝率調整 3%
    adj_h = base_p_h - (inj_h / 5) * 0.03 + (inj_a / 5) * 0.02
    adj_a = base_p_a - (inj_a / 5) * 0.03 + (inj_h / 5) * 0.02
    adj_d = 1.0 - adj_h - adj_a
    adj_d = max(0.15, min(0.45, adj_d))

    best_ev = 0
    best_side = None
    best_odd = None
    best_true_p = None

    for side, odd, true_p in [("主", odd_h, adj_h), ("和", odd_d, adj_d), ("客", odd_a, adj_a)]:
        if odd <= 1.0:
            continue
        ev = (odd * true_p - 1) * 100
        if ev > best_ev:
            best_ev = ev
            best_side = side
            best_odd = odd
            best_true_p = true_p

    if best_ev >= EV_THRESHOLD:
        return best_side, best_odd, best_ev, best_true_p
    return None

def kelly_stake(odd, true_prob):
    """簡化 Kelly：f = (bp - q) / b，其中 b = odd-1, p=true_prob, q=1-p"""
    b = odd - 1
    p = true_prob
    q = 1 - p
    if b <= 0 or p <= 0:
        return 0
    kelly_f = (b * p - q) / b
    kelly_f = max(0, min(kelly_f, MAX_STAKE_PCT)) * KELLY_FRACTION
    return round(TOTAL_STAKE * kelly_f, 1)

# ========== 主程式 ==========
def main():
    print(f"🚀 EV Scanner 啟動 | {datetime.now(HK_TZ).strftime('%Y-%m-%d %H:%M')}", flush=True)
    print(f"🤖 TG: Token={'OK' if TELEGRAM_BOT_TOKEN else 'MISSING'} Chat={'OK' if TELEGRAM_CHAT_ID else 'MISSING'}", flush=True)

    sent_cache = load_cache()
    print(f"📦 已發緩存: {len(sent_cache)} 場", flush=True)

    today = datetime.now(HK_TZ).strftime("%Y-%m-%d")
    all_msgs = []
    new_sent_ids = []

    for lid in TARGET_LEAGUES:
        print(f"\n🔍 掃描聯賽 {lid} | {today}", flush=True)
        time.sleep(6)  # 避開限流

        # 拉賽事（修復 season）
        fix = api_get("fixtures", {"league": lid, "season": CURRENT_SEASON, "date": today})
        if not fix or not fix.get("response"):
            print(f"⚠️ 聯賽 {lid} 無賽事/API故障", flush=True)
            send_tg(f"🚨 API 故障（聯賽 {lid}）: {fix.get('errors') if fix else '無回應'}")
            continue

        # 拉傷停（同樣加 season）
        inj = api_get("injuries", {"league": lid, "season": CURRENT_SEASON}) or {"response": []}
        inj_map = {}
        for it in inj.get("response", []):
            team_id = it.get("team", {}).get("id")
            if team_id:
                inj_map[team_id] = inj_map.get(team_id, 0) + 1

        for f in fix["response"]:
            fid = str(f["fixture"]["id"])
            if fid in sent_cache:
                continue  # 已發過，跳過

            home = f["teams"]["home"]["name"]
            away = f["teams"]["away"]["name"]
            home_id = f["teams"]["home"]["id"]
            away_id = f["teams"]["away"]["id"]
            time_str = f["fixture"]["date"][11:16]
            league_name = f["league"]["name"]

            odds = f.get("odds", {}).get("home") or {}
            # 若 fixture 冇即時賠率，另拉（簡化：跳過）
            o_h = odds.get("odd") if False else None  # placeholder
            # 實際：從 bookmakers 拎（簡化用預設結構，你現有邏輯若不同請保留）
            # 以下用常見結構（如你原本代碼有解析，請替換呢段）
            o_h, o_d, o_a = None, None, None
            for bm in f.get("odds", {}).get("bookmakers", [{}]):
                for bk in bm.get("bets", [{}]):
                    if bk.get("name") == "Match Winner":
                        for v in bk.get("values", []):
                            if v["value"] == "Home": o_h = float(v["odd"])
                            if v["value"] == "Draw": o_d = float(v["odd"])
                            if v["value"] == "Away": o_a = float(v["odd"])

            if not (o_h and o_d and o_a):
                # 另拉 odds（備用）
                odds_data = api_get("odds", {"fixture": fid, "season": CURRENT_SEASON})
                time.sleep(6)
                if odds_data and odds_data.get("response"):
                    for bm in odds_data["response"][0].get("bookmakers", []):
                        for bk in bm.get("bets", []):
                            if bk.get("name") == "Match Winner":
                                for v in bk.get("values", []):
                                    if v["value"] == "Home": o_h = float(v["odd"])
                                    if v["value"] == "Draw": o_d = float(v["odd"])
                                    if v["value"] == "Away": o_a = float(v["odd"])
            if not (o_h and o_d and o_a):
                continue

            inj_h = inj_map.get(home_id, 0)
            inj_a = inj_map.get(away_id, 0)

            # 基礎機率（佔位：主場微優）
            base_p_h = 0.38
            base_p_d = 0.30
            base_p_a = 0.32

            result = calc_ev(o_h, o_d, o_a, base_p_h, base_p_a, inj_h, inj_a)
            if result:
                side, odd_sel, ev, true_p = result
                stake = kelly_stake(odd_sel, true_p)
                msg = (
                    f"🎯 <b>正 EV 信號</b>\n"
                    f"🏆 {league_name}\n"
                    f"⚽ {home} vs {away}\n"
                    f"🕐 {time_str}\n"
                    f"💰 賠率: {o_h} / {o_d} / {o_a}\n"
                    f"📌 建議: <b>{side}</b> @ {odd_sel}\n"
                    f"📈 EV: {ev:.1f}%\n"
                    f"💵 建議注碼: ${stake}（總資金${TOTAL_STAKE}）\n"
                    f"🚑 傷停: 主{inj_h}人 / 客{inj_a}人\n"
                    f"⚠️ 落注前核對馬會實賠"
                )
                all_msgs.append(msg)
                new_sent_ids.append(fid)
                print(f"  ✅ {home} vs {away} -> {side} EV {ev:.1f}% 注${stake}", flush=True)

            time.sleep(6)  # 避免限流

    # 發送
    if all_msgs:
        header = f"⭐ <b>今日 EV 信號 ({len(all_msgs)} 場)</b>\n📅 {today}\n\n"
        full = header + "\n\n---\n\n".join(all_msgs)
        if len(full) > 3500:
            for m in all_msgs:
                send_tg(m)
                time.sleep(1)
        else:
            send_tg(full)
        sent_cache.extend(new_sent_ids)
        save_cache(sent_cache)
        upload_artifact()
        print(f"✅ 發送 {len(all_msgs)} 場，緩存更新", flush=True)
    else:
        print("ℹ️ 無目標賽事 / 無正 EV，收工", flush=True)

if __name__ == "__main__":
    main()

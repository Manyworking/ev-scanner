import os
import requests
import json
import time
from datetime import datetime, timedelta

# ========== 配置 ==========
API_FOOTBALL_KEY = os.getenv("API_FOOTBALL_KEY")
THE_ODDS_API_KEY = os.getenv("THE_ODDS_API_KEY")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")  # scan.yml 映射左 TELEGRAM_TOKEN -> TELEGRAM_BOT_TOKEN
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID")

EV_THRESHOLD = 5.0      # 最低 EV%
KELLY_FRACTION = 0.25   # 保守 Kelly（四分之一 Kelly，防過度投注）
TOTAL_STAKE = 1000      # 總資金假設（可自行改/傳入），用於算注碼

print(f"🚀 Scanner 啟動 {datetime.utcnow()}", flush=True)
print(f"🔑 API Key: {'OK' if API_FOOTBALL_KEY else 'MISSING'}", flush=True)
print(f"🤖 TG: Token={'OK' if TG_TOKEN else 'MISSING'} Chat={'OK' if TG_CHAT else 'MISSING'}", flush=True)

# ========== API 工具（含 Rate Limit 重試）==========
def api_get(endpoint, params):
    url = f"https://v3.football.api-sports.io/{endpoint}"
    headers = {"x-apisports-key": API_FOOTBALL_KEY}
    for i in range(3):
        try:
            r = requests.get(url, headers=headers, params=params, timeout=15)
            data = r.json()
            if r.status_code == 429 or "rateLimit" in str(data.get("errors", {})):
                wait = 12 * (i + 1)
                print(f"  ⏳ Rate limit，等 {wait}s 重試 ({i+1}/3)", flush=True)
                time.sleep(wait)
                continue
            return data
        except Exception as e:
            print(f"  ⚠️ API 異常: {e}", flush=True)
            time.sleep(5)
    return {"errors": "Max retries / API fail"}

# ========== Telegram ==========
def send_tg(text):
    if not TG_TOKEN or not TG_CHAT:
        print("⚠️ TG 未配置，跳過發送", flush=True)
        return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    payload = {"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"}
    try:
        r = requests.post(url, json=payload, timeout=10)
        if r.status_code != 200:
            print(f"⚠️ TG 發送失敗: {r.text}", flush=True)
    except Exception as e:
        print(f"⚠️ TG 異常: {e}", flush=True)

# ========== 防重複（Artifact 緩存）==========
CACHE_FILE = "sent_cache.json"
def load_cache():
    try:
        # GitHub Actions 每次新環境，cache 靠 artifact 下載；本地測試直接讀檔
        if os.path.exists(CACHE_FILE):
            with open(CACHE_FILE) as f:
                return json.load(f)
    except:
        pass
    return []

def save_cache(cache):
    with open(CACHE_FILE, "w") as f:
        json.dump(cache[-200:], f)  # 只留最近 200 條，防無限增大

def upload_artifact():
    # 用 GitHub CLI 上傳（Actions 環境自帶 gh，本地可忽略）
    if os.getenv("GITHUB_ACTIONS"):
        os.system("echo '{}' | gh api -X POST repos/{owner}/{repo}/actions/artifacts >/dev/null 2>&1 || true".format(
            os.getenv("GITHUB_REPOSITORY", "").replace("/", " ")
        ))
        # 簡化：直接 commit 回 repo（確保 workflow 有 write 權限）
        try:
            os.system("git config --global user.email 'bot@actions' && git config --global user.name 'EV Bot'")
            os.system(f"git add {CACHE_FILE} && git commit -m 'update cache' && git push || true")
        except:
            pass

# ========== EV 計算（簡化模型：歷史勝率佔位 + 傷停微調）==========
def calc_ev(odds_home, odds_draw, odds_away, implied_prob_home, implied_prob_away, inj_home, inj_away):
    """
    簡化模型：
    - implied_prob 係你模型預測真實機率（呢度用佔位：主場微優 + 傷停調整）
    - 實戰建議換成 xG / 歷史對戰真實機率
    """
    # 佔位：用賠率反推市場概率，再加主場/傷停微調（示例）
    market_prob_h = 1/odds_home
    market_prob_d = 1/odds_draw
    market_prob_a = 1/odds_away
    total_m = market_prob_h + market_prob_d + market_prob_a
    market_prob_h /= total_m
    market_prob_a /= total_m
    market_prob_d /= total_m

    # 傷停影響（簡化：每 5 人傷停 +/-1% 勝率）
    adj_h = implied_prob_home + (inj_away - inj_home) * 0.002  # 對方傷多 -> 我方勝率微升
    adj_a = implied_prob_away + (inj_home - inj_away) * 0.002
    adj_d = implied_prob_draw

    # 標準化
    total_adj = adj_h + adj_d + adj_a
    true_h = adj_h / total_adj
    true_a = adj_a / total_adj
    true_d = adj_d / total_adj

    ev_h = (true_h * odds_home - 1) * 100
    ev_d = (true_d * odds_draw - 1) * 100
    ev_a = (true_a * odds_away - 1) * 100

    best_ev = max(ev_h, ev_d, ev_a)
    if best_ev >= EV_THRESHOLD:
        if best_ev == ev_h:
            return ("主", odds_home, ev_h, true_h)
        elif best_ev == ev_d:
            return ("和", odds_draw, ev_d, true_d)
        else:
            return ("客", odds_away, ev_a, true_a)
    return None

def kelly_stake(odds, true_prob, bankroll=TOTAL_STAKE, frac=KELLY_FRACTION):
    """簡化 Kelly：f = (p*o - 1) / (o - 1)，再乘 frac 保守係數"""
    if odds <= 1:
        return 0
    f = (true_prob * odds - 1) / (odds - 1)
    f = max(0, min(f, 0.25))  # 上限 25% 單場
    return round(bankroll * f * frac, 0)

# ========== 主流程 ==========
def main():
    sent_cache = load_cache()
    today = datetime.utcnow().date()
    print(f"📅 日期: {today} (UTC)", flush=True)

    # 目標聯賽（示例：歐冠 + 英冠；可按需加）
    leagues = [2, 40]  # 2=UEFA Champions League, 40=Championship (API-Football ID)
    all_msgs = []
    new_sent_ids = []

    for lg in leagues:
        print(f"🔍 掃描聯賽 {lg}...", flush=True)
        data = api_get("fixtures", {"league": lg, "date": today.strftime("%Y-%m-%d")})
        if "errors" in data and data["errors"]:
            print(f"🚨 API 故障: {data['errors']}", flush=True)
            send_tg(f"🚨 API 故障（聯賽 {lg}）: {str(data['errors'])[:200]}")
            continue

        fixtures = data.get("response", [])
        for fx in fixtures:
            fid = fx["fixture"]["id"]
            if str(fid) in sent_cache:
                continue  # 已發過，跳過

            home = fx["teams"]["home"]["name"]
            away = fx["teams"]["away"]["name"]
            time_str = fx["fixture"]["date"][11:16]
            league_name = fx["league"]["name"]

            # 賠率
            odds_data = api_get("odds", {"fixture": fid})
            odd = odds_data.get("response", [{}])[0].get("bookmakers", [{}])[0].get("bets", [{}])[0].get("values", [])
            if not odd or len(odd) < 3:
                continue
            o_h = float(odd[0]["odd"])
            o_d = float(odd[1]["odd"])
            o_a = float(odd[2]["odd"])

            # 傷停（簡化：用 injuries endpoint，無就 0）
            inj = api_get("injuries", {"fixture": fid})
            inj_list = inj.get("response", [])
            inj_h = sum(1 for x in inj_list if x.get("team") == "home")
            inj_a = sum(1 for x in inj_list if x.get("team") == "away")

            # 佔位真實機率（實戰請換模型）
            base_prob_h = 0.4
            base_prob_a = 0.3
            base_prob_d = 0.3

            result = calc_ev(o_h, o_d, o_a, base_prob_h, base_prob_a, inj_h, inj_a)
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
                new_sent_ids.append(str(fid))
                print(f"  ✅ {home} vs {away} -> {side} EV {ev:.1f}% 注${stake}", flush=True)

            time.sleep(6)  # 避免 API 限流（10次/分鐘）

    # 發送
    if all_msgs:
        # 匯總（可單發或合併，呢度合併防刷屏）
        header = f"⭐ <b>今日 EV 信號 ({len(all_msgs)} 場)</b>\n📅 {today}\n\n"
        full = header + "\n\n---\n\n".join(all_msgs)
        # Telegram 單訊息限制 4096 字，超長就分拆
        if len(full) > 3500:
            for m in all_msgs:
                send_tg(m)
                time.sleep(1)
        else:
            send_tg(full)
        # 更新緩存
        sent_cache.extend(new_sent_ids)
        save_cache(sent_cache)
        upload_artifact()
        print(f"✅ 發送 {len(all_msgs)} 場，緩存更新", flush=True)
    else:
        print("ℹ️ 無目標賽事 / 無正 EV，收工", flush=True)

if __name__ == "__main__":
    main()

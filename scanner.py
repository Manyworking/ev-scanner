import os
import requests
from datetime import datetime

# ========== 讀取環境變數 ==========
API_KEY = os.environ.get("API_FOOTBALL_KEY", "")
ODDS_KEY = os.environ.get("THE_ODDS_API_KEY", "")
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")

API_BASE = "https://v3.football.api-sports.io"
API_HEADERS = {"x-apisports-key": API_KEY}

# ========== 目標聯賽（用 league id 精準匹配，唔再用名稱） ==========
# 39=英超 140=西甲 135=意甲 78=德甲 61=法甲
# 2=歐冠 3=歐聯 40=英冠 71=巴甲 9=阿甲
TARGET_LEAGUE_IDS = [2, 3, 39, 40, 61, 71, 78, 135, 140]

# ========== TG 發送（真實 call API，唔會假發送） ==========
def send_tg(msg):
    if not TG_TOKEN or not TG_CHAT:
        print("❌ TG 未配置，跳過發送", flush=True)
        return False
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    data = {"chat_id": TG_CHAT, "text": msg, "parse_mode": "HTML"}
    try:
        r = requests.post(url, data=data, timeout=10)
        print(f"📤 TG HTTP {r.status_code}", flush=True)
        if r.status_code != 200:
            print(f"   TG 回應: {r.text[:200]}", flush=True)
        return r.status_code == 200
    except Exception as e:
        print(f"📤 TG 例外: {e}", flush=True)
        return False

# ========== API 請求 ==========
def api(endpoint, params):
    url = f"{API_BASE}/{endpoint}"
    try:
        r = requests.get(url, headers=API_HEADERS, params=params, timeout=20)
        if r.status_code != 200:
            print(f"❌ HTTP {r.status_code} @ {endpoint}", flush=True)
            return None
        data = r.json()
        if data.get("errors"):
            print(f"❌ API ERRORS @ {endpoint}: {data['errors']}", flush=True)
            return None
        return data
    except Exception as e:
        print(f"❌ 例外 @ {endpoint}: {e}", flush=True)
        return None

# ========== EV 計算（簡化版，你之後可以換返自己嘅模型） ==========
def calc_ev(home_odd, draw_odd, away_odd, home_p, draw_p, away_p):
    """EV = 模型概率 × 賠率 - 1"""
    best_ev = -999
    best_pick = ""
    picks = [("主", home_odd, home_p), ("和", draw_odd, draw_p), ("客", away_odd, away_p)]
    for name, odd, prob in picks:
        if odd <= 1.0 or prob <= 0:
            continue
        ev = prob * odd - 1
        if ev > best_ev:
            best_ev = ev
            best_pick = name
    return round(best_ev, 4), best_pick

# ========== 主流程 ==========
def main():
    print("=" * 50, flush=True)
    print(f"🚀 Scanner 啟動 {datetime.now()}", flush=True)
    print(f"🔑 API Key: {'OK' if API_KEY else 'MISSING'}", flush=True)
    print(f"🤖 TG: Token={'OK' if len(TG_TOKEN)>10 else 'MISSING'} Chat={'OK' if TG_CHAT else 'MISSING'}", flush=True)

    today = datetime.now().strftime("%Y-%m-%d")
    print(f"📅 日期: {today}", flush=True)

    # 拉賽程
    fx_data = api("fixtures", {"date": today})
    if not fx_data:
        send_tg("🚨 API-Football 連線失敗！")
        return

    all_fx = fx_data.get("response", [])
    print(f"📊 總場數: {len(all_fx)}", flush=True)

    # 篩目標聯賽
    targets = [f for f in all_fx if f["league"]["id"] in TARGET_LEAGUE_IDS]
    print(f"⭐ 目標聯賽: {len(targets)} 場", flush=True)

    if not targets:
        print("💤 今日無目標聯賽，收工", flush=True)
        # 可選：每日心跳（取消下面註釋就會每日收一句）
        # send_tg(f"💤 {today} 無目標賽事（總 {len(all_fx)} 場），收工。")
        return

    signals = 0

    for f in targets:
        fid = f["fixture"]["id"]
        league = f["league"]["name"]
        home = f["teams"]["home"]["name"]
        away = f["teams"]["away"]["name"]
        ko = f["fixture"]["date"][11:16]

        print(f"\n🔍 {league}: {home} vs {away} ({ko})", flush=True)

        # 拉賠率
        odds_data = api("odds", {"fixture": fid})
        if not odds_data or not odds_data.get("response"):
            print("  ⚠️ 無賠率", flush=True)
            continue

        # 取第一間莊口嘅 1X2
        try:
            book = odds_data["response"][0]["bookmakers"][0]
            vals = book["bets"][0]["values"]
            h_odd = float(vals[0]["odd"])
            d_odd = float(vals[1]["odd"])
            a_odd = float(vals[2]["odd"])
        except (KeyError, IndexError, ValueError):
            print("  ⚠️ 賠率格式唔對", flush=True)
            continue

        # 拉傷停
        inj = api("injuries", {"fixture": fid})
        inj_count = len(inj.get("response", [])) if inj else 0

        # 簡化模型概率（佔位，你之後換返自己嘅）
        # 暫用：主場微優勢 + 傷停微調
        h_p = 0.42 - (inj_count * 0.01)
        d_p = 0.28
        a_p = 1.0 - h_p - d_p

        ev, pick = calc_ev(h_odd, d_odd, a_odd, h_p, d_p, a_p)

        print(f"  💵 {h_odd}/{d_odd}/{a_odd} | 模型 {h_p:.2f}/{d_p:.2f}/{a_p:.2f} | EV={ev:.3f} ({pick}) | 傷停={inj_count}", flush=True)

        # EV 達標 → 發 TG
        if ev >= 0.05:
            signals += 1
            msg = (
                f"🎯 <b>正 EV 信號</b>\n"
                f"🏆 {league}\n"
                f"⚽ {home} vs {away}\n"
                f"🕐 {ko}\n"
                f"💵 賠率: {h_odd} / {d_odd} / {a_odd}\n"
                f"🎲 建議: <b>{pick}</b>\n"
                f"📈 EV: <b>{ev*100:.1f}%</b>\n"
                f"🏥 傷停: {inj_count}人"
            )
            send_tg(msg)

    print(f"\n🏁 完成: {len(targets)} 場分析, {signals} 個信號", flush=True)

if __name__ == "__main__":
    main()

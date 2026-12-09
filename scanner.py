import os
import requests
from datetime import datetime, timedelta

# ========== 配置 ==========
API_FOOTBALL_KEY = os.getenv("API_FOOTBALL_KEY")
THE_ODDS_KEY = os.getenv("THE_ODDS_API_KEY")  # 可選，雙軌賠率

API_BASE = "https://v3.football.api-sports.io"
ODDS_BASE = "https://api.the-odds-api.com/v4"

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

# 目標聯賽（正 EV 主力場）
TARGET_LEAGUES = [
    "Premier League", "La Liga", "Serie A", "Bundesliga", "Ligue 1",
    "UEFA Champions League", "UEFA Europa League", "EFL Championship",
    "Copa del Rey", "FA Cup", "DFB Pokal", "Coppa Italia",
    "MLS", "Brasileirão", "Argentine Primera División"
]

# EV 閾值（按你原有邏輯調整）
EV_THRESHOLD = 0.05  # 5% 以上正 EV 先發信號

HEADERS_API = {
    "x-apisports-key": API_FOOTBALL_KEY,
    "Content-Type": "application/json"
}

# ========== API 工具 ==========
def api_get(endpoint, params, base=API_BASE, headers=None):
    """官方 API-Football 請求，帶錯誤處理"""
    if headers is None:
        headers = HEADERS_API
    url = f"{base}/{endpoint}"
    try:
        r = requests.get(url, headers=headers, params=params, timeout=20)
        if r.status_code != 200:
            print(f"❌ API HTTP {r.status_code}: {r.text[:300]}", flush=True)
            return None
        data = r.json()
        if data.get("errors"):
            print(f"❌ API ERRORS: {data['errors']}", flush=True)
            return None
        return data
    except Exception as e:
        print(f"❌ API EXCEPTION: {e}", flush=True)
        return None

def odds_api_get(sport="soccer", region="uk", mkt="h2h"):
    """The Odds API 備用賠率（雙軌交叉驗證）"""
    if not THE_ODDS_KEY:
        return None
    url = f"{ODDS_BASE}/sports/{sport}/odds"
    params = {
        "apiKey": THE_ODDS_KEY,
        "regions": region,
        "markets": mkt,
        "oddsFormat": "decimal"
    }
    try:
        r = requests.get(url, params=params, timeout=15)
        if r.status_code == 200:
            return r.json()
        else:
            print(f"⚠️ Odds API HTTP {r.status_code}: {r.text[:200]}", flush=True)
            return None
    except Exception as e:
        print(f"⚠️ Odds API EXCEPTION: {e}", flush=True)
        return None

# ========== TG 警報 ==========
def alert_telegram(msg, is_critical=False):
    """發 TG，critical=True 代表 API 掛咗（紅色警告）"""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("⚠️ TG 未配置，跳過發送", flush=True)
        return
    
    prefix = "🚨 **API 故障** 🚨\n" if is_critical else "🎯 **正 EV 信號**\n"
    full_msg = prefix + msg
    
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": full_msg,
        "parse_mode": "HTML"
    }
    try:
        requests.post(url, json=payload, timeout=10)
    except Exception as e:
        print(f"❌ TG 發送失敗: {e}", flush=True)

# ========== EV 計算（你原有邏輯，呢度留框架） ==========
def calc_ev(home_odds, draw_odds, away_odds, model_prob):
    """
    輸入：市場賠率 + 你模型概率
    輸出：EV 值（正數=有值博）
    呢度保留你原有計法，我放簡化版做佔位
    """
    # 市場隱含概率（去水）
    total_implied = (1/home_odds + 1/draw_odds + 1/away_odds)
    if total_implied <= 0:
        return 0
    
    market_prob = {
        "home": (1/home_odds) / total_implied,
        "draw": (1/draw_odds) / total_implied,
        "away": (1/away_odds) / total_implied
    }
    
    # 對比模型概率，搵最大 EV
    best_ev = 0
    best_pick = None
    for outcome, mkt_p in market_prob.items():
        model_p = model_prob.get(outcome, 0)
        # EV = (模型概率 × 賠率) - 1
        ev = (model_p * (1/market_prob[outcome] if False else home_odds if outcome=="home" else draw_odds if outcome=="draw" else away_odds)) - 1
        if ev > best_ev:
            best_ev = ev
            best_pick = outcome
    
    return best_ev, best_pick

def get_model_prob(fixture, injuries):
    """
    你原有嘅概率模型（根據球隊實力、傷停、主客場等）
    呢度返回佔位，你要補返真實邏輯
    """
    # TODO: 補你原有模型
    return {"home": 0.4, "draw": 0.3, "away": 0.3}

# ========== 主流程 ==========
def main():
    print("=" * 50, flush=True)
    print(f"🚀 Scanner 啟動 - {datetime.now()}", flush=True)
    
    # 檢查 Key
    if not API_FOOTBALL_KEY:
        alert_telegram("API_FOOTBALL_KEY 為空！", is_critical=True)
        exit(1)
    
    print(f"Key loaded: {API_FOOTBALL_KEY[:8]}...", flush=True)
    
    today = datetime.now().strftime("%Y-%m-%d")
    print(f"📅 掃描日期: {today}", flush=True)
    
    # 1. 拉今日賽程
    fx_data = api_get("fixtures", {"date": today})
    if fx_data is None:
        alert_telegram(f"API-Football 連線失敗！今日賽程拉唔到", is_critical=True)
        exit(1)
    
    fixtures = fx_data.get("response", [])
    print(f"📊 今日總場數: {len(fixtures)}", flush=True)
    
    # 2. 篩選目標聯賽
    target_fixtures = []
    for f in fixtures:
        league = f["league"]["name"]
        if league in TARGET_LEAGUES:
            target_fixtures.append(f)
    
    print(f"⭐ 目標聯賽場數: {len(target_fixtures)}", flush=True)
    
    if not target_fixtures:
        print("✅ 今日無目標聯賽賽事，收工（唔發警報）", flush=True)
        return
    
    # 3. 雙軌賠率：拉 The Odds API 做交叉（可選）
    odds_api_data = odds_api_get() if THE_ODDS_KEY else None
    if odds_api_data:
        print(f"📈 The Odds API 拉到 {len(odds_api_data)} 場賠率", flush=True)
    
    # 4. 逐場分析
    signals = []
    for f in target_fixtures:
        fid = f["fixture"]["id"]
        home = f["teams"]["home"]["name"]
        away = f["teams"]["away"]["name"]
        league = f["league"]["name"]
        kickoff = f["fixture"]["date"][11:16]
        
        print(f"\n🔍 [{league}] {home} vs {away} ({kickoff})", flush=True)
        
        # 拉賠率（官方 API）
        odds_data = api_get("odds", {"fixture": fid})
        if not odds_data or not odds_data.get("response"):
            print(f"  ⚠️ 無賠率，跳過", flush=True)
            continue
        
        odds_books = odds_data["response"]
        # 取第一間莊口嘅平均賠率（簡化）
        first_book = odds_books[0].get("bookmakers", [{}])[0]
        if not first_book:
            print(f"  ⚠️ 無莊家數據，跳過", flush=True)
            continue
        
        bets = first_book.get("bets", [{}])[0].get("values", [])
        if len(bets) < 3:
            print(f"  ⚠️ 賠率不完整，跳過", flush=True)
            continue
        
        home_odds = float(bets[0]["odd"])
        draw_odds = float(bets[1]["odd"])
        away_odds = float(bets[2]["odd"])
        
        # 拉傷停
        inj_data = api_get("injuries", {"fixture": fid})
        inj_count = len(inj_data.get("response", [])) if inj_data else 0
        
        # 模型概率（你原有邏輯）
        model_prob = get_model_prob(f, inj_count)
        
        # EV 計算
        ev_score, best_pick = calc_ev(home_odds, draw_odds, away_odds, model_prob)
        
        print(f"  📊 賠率 H/D/A: {home_odds}/{draw_odds}/{away_odds}", flush=True)
        print(f"  🤖 模型概率: {model_prob}", flush=True)
        print(f"  💰 EV: {ev_score:.3f} ({best_pick}) | 傷停: {inj_count}", flush=True)
        
        # 5. EV 達標 → 發信號
        if ev_score >= EV_THRESHOLD:
            msg = (
                f"🏆 <b>{league}</b>\n"
                f"⚽ {home} vs {away}\n"
                f"🕐 {kickoff}\n"
                f"💵 賠率: {home_odds} / {draw_odds} / {away_odds}\n"
                f"🎯 建議: <b>{best_pick.upper()}</b>\n"
                f"📈 EV: <b>{ev_score*100:.1f}%</b>\n"
                f"🏥 傷停: {inj_count}人"
            )
            signals.append(msg)
            alert_telegram(msg)
            print(f"  ✅ 發信號！EV={ev_score:.3f}", flush=True)
    
    # 總結
    print(f"\n🏁 掃描完成: {len(target_fixtures)} 場分析，{len(signals)} 個信號", flush=True)
    
    if not signals:
        print("💤 無正 EV 信號（正常，唔係 API 問題）", flush=True)

if __name__ == "__main__":
    main()

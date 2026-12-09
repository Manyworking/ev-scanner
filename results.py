import os, json, requests, math
from datetime import datetime, timezone, timedelta

HK_TZ = timezone(timedelta(hours=8))
ODDS_KEY = os.environ.get("ODDS_KEY") or os.environ.get("THE_ODDS_API_KEY")
TG_TOKEN = os.environ.get("TG_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN")
TG_CHAT = os.environ.get("TG_CHAT") or os.environ.get("TELEGRAM_CHAT_ID")

def hk_now(): return datetime.now(HK_TZ)

def send_tg(msg):
    if not TG_TOKEN: return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    requests.post(url, data={"chat_id": TG_CHAT, "text": msg, "parse_mode": "HTML"}, timeout=10)

def fetch_results(eid, sport_key):
    """用 The Odds API /scores 拉賽果"""
    url = f"https://api.the-odds-api.com/v4/sports/{sport_key}/scores"
    r = requests.get(url, params={"apiKey": ODDS_KEY, "daysFrom": 2, "eventIds": eid}, timeout=15)
    if r.status_code == 200:
        for ev in r.json():
            if ev["id"] == eid and ev.get("completed"):
                return ev.get("scores")  # [{"home": x, "away": y}]
    return None

def judge_result(side, scores):
    """根據主/和/客判輸贏"""
    h = scores[0]["home"]; a = scores[1]["away"]
    if side == "home": return h > a
    if side == "away": return a > h
    if side == "draw": return h == a
    return None

def brier_score(probs_list, outcomes_list):
    """Brier = mean((p - o)^2)，越接近0越準（好模型<0.24）"""
    return sum((p - o)**2 for p, o in zip(probs_list, outcomes_list)) / len(probs_list)

def main():
    bet_log = json.load(open("bet_log.json")) if os.path.exists("bet_log.json") else []
    open_bets = [b for b in bet_log if b["status"] == "open"]
    if not open_bets:
        print("📭 無 open 注"); return
    
    probs, outcomes, graded = [], [], []
    
    for b in open_bets:
        # 開賽後 >3h 先結算
        ko = datetime.fromisoformat(b["ko"]).astimezone(HK_TZ)
        if (hk_now() - ko).total_seconds() < 10800: continue
        
        scores = fetch_results(b["eid"], b["league"])
        if not scores: continue
        
        win = judge_result(b["side"], scores)
        b["result"] = "win" if win else "lose"
        b["status"] = "settled"
        b["scores"] = scores
        
        # Brier 用（呢度要你原本模型概率，簡化用 take_odds 反推）
        p_model = 1 / b["take_odds"] * 1.05  # 粗估（你應該用真 Dixon-Coles 概率）
        probs.append(p_model)
        outcomes.append(1.0 if win else 0.0)
        graded.append(b)
        time.sleep(0.5)
    
    if graded:
        json.dump(bet_log, open("bet_log.json", "w"), ensure_ascii=False, indent=2)
        os.system("git add bet_log.json && git diff --cached --quiet || (git commit -m 'chore: settle [skip ci]' && git push)")
        
        brier = brier_score(probs, outcomes) if probs else 0
        wins = sum(1 for b in graded if b["result"] == "win")
        roi = sum((b["stake"]*(b["take_odds"]-1) if b["result"]=="win" else -b["stake"]) for b in graded)
        
        # 判讀
        if brier < 0.22: judge = "🔥 概率極準"
        elif brier < 0.25: judge = "✅ 校準OK"
        else: judge = "⚠️ 概率偏差，要修 Dixon-Coles"
        
        report = (f"📊 <b>結算報告</b> {hk_now().strftime('%m-%d %H:%M')} HK\n"
                  f"結算: {len(graded)} 注 | 勝率 {wins}/{len(graded)} ({wins/len(graded):.0%})\n"
                  f"ROI: ${roi:+.2f} | Brier: {brier:.4f}\n{judge}")
        send_tg(report)
        print(report)

if __name__ == "__main__":
    main()

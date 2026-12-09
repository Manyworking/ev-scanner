import requests, os, json, math
from datetime import datetime, timedelta
import numpy as np

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
API_KEY = os.getenv("API_FOOTBALL_KEY", "")  # 暫時留空都得

MARGIN = 0.128
MIN_EV = 0.03
BANKROLL = 5000
MAX_STAKE_PCT = 0.05

def send_telegram(text):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    if len(text) > 4000:
        chunks = [text[i:i+4000] for i in range(0, len(text), 4000)]
        for c in chunks:
            requests.post(url, json={"chat_id": CHAT_ID, "text": c, "parse_mode": "HTML"})
    else:
        requests.post(url, json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"})

def dc_prob(lambda_h, lambda_a, rho=-0.10, max_g=6):
    """Dixon-Coles 比分概率矩陣"""
    matrix = np.zeros((max_g+1, max_g+1))
    for i in range(max_g+1):
        for j in range(max_g+1):
            p = math.exp(-lambda_h) * (lambda_h**i) / math.factorial(i)
            p *= math.exp(-lambda_a) * (lambda_a**j) / math.factorial(j)
            if i <= 1 and j <= 1:
                tau = 1 + rho * (1 if i==0 and j==0 else (rho*-1 if (i==0 and j==1) or (i==1 and j==0) else 0))
                p *= tau
            matrix[i][j] = p
    return matrix / matrix.sum()

def calc_stake(ev):
    """Kelly 半倉"""
    pct = min(MAX_STAKE_PCT, max(0.01, ev * 0.5))
    return int(BANKROLL * pct)

def ev_grade(ev):
    if ev >= 0.15: return "⭐⭐⭐"
    elif ev >= 0.08: return "⭐⭐"
    elif ev >= 0.03: return "⭐"
    else: return ""

def scan():
    now = datetime.now()
    msg = f"🏟 <b>EV 掃盤</b> | {now.strftime('%m-%d %H:%M')} HK\n"
    msg += f"{'━'*35}\n\n"
    
    # ===== 模擬數據（無 API Key 時用）=====
    # 格式：home, away, league, kickoff, lambda_h, lambda_a, odds_h, odds_d, odds_a, odds_o35, odds_u05_home, odds_u05_away, def_inj_h, def_inj_a, att_core_a
    fixtures = [
        {"home":"維京","away":"費耶諾德","league":"UCL","kickoff":"01:45","lh":1.4,"la":1.1,"oh":2.30,"od":3.60,"oa":2.80,"o35":1.95,"u05h":2.10,"u05a":1.80,"dih":1,"dia":2,"aca":1},
        {"home":"曼聯","away":"狼隊","league":"EPL","kickoff":"04:00","lh":1.8,"la":0.9,"oh":1.65,"od":4.20,"oa":4.50,"o35":1.72,"u05h":2.40,"u05a":1.55,"dih":3,"dia":1,"aca":0},
        {"home":"羅馬","away":"葡體","league":"UEL","kickoff":"04:00","lh":1.2,"la":1.0,"oh":2.10,"od":3.20,"oa":3.40,"o35":2.05,"u05h":1.90,"u05a":1.90,"dih":0,"dia":1,"aca":1},
        {"home":"拜仁","away":"斯拉維亞","league":"UCL","kickoff":"03:00","lh":2.8,"la":0.5,"oh":1.15,"od":7.00,"oa":15.0,"o35":1.45,"u05h":3.50,"u05a":1.22,"dih":0,"dia":0,"aca":0},
    ]
    
    picks = []
    skipped = []
    
    for f in fixtures:
        match = f"{f['home']} vs {f['away']}"
        msg += f"🔸 <b>{match}</b> ({f['league']} {f['kickoff']})\n"
        msg += f"   📊 傷停: 主後防{f['dih']}人 / 客後防{f['dia']}人"
        if f['aca']: msg += f" / 客有進攻核心"
        msg += "\n"
        
        M = dc_prob(f['lh'], f['la'])
        prob_h = float(np.sum(np.triu(M, k=1)))
        prob_d = float(np.sum(np.diag(M)))
        prob_a = float(np.sum(np.tril(M, k=-1)))
        prob_o35 = float(sum(M[i][j] for i in range(7) for j in range(7) if i+j > 3.5))
        
        # --- 主客和 ---
        for key, label, prob, odds in [("H","主",prob_h,f['oh']),("D","和",prob_d,f['od']),("A","客",prob_a,f['oa'])]:
            ev = prob * odds - 1
            if ev >= MIN_EV:
                grade = ev_grade(ev)
                stake = calc_stake(ev)
                picks.append((match, label, odds, ev, grade, stake, "主客和"))
                msg += f"   ✅ {label} @{odds} EV <b>{ev:+.1%}</b> {grade} 注${stake}\n"
            elif ev > -0.05:
                msg += f"   ⚠️ {label} @{odds} EV {ev:+.1%}\n"
        
        # --- 大3.5（領先收縮下調）---
        ev_o35 = prob_o35 * f['o35'] - 1
        ev_o35 -= 0.05  # 領先收縮
        if ev_o35 >= MIN_EV:
            grade = ev_grade(ev_o35)
            stake = calc_stake(ev_o35)
            picks.append((match, "大3.5", f['o35'], ev_o35, grade, stake, "大細"))
            msg += f"   ✅ 大3.5 @{f['o35']} EV <b>{ev_o35:+.1%}</b> {grade} 注${stake}\n"
        elif ev_o35 > -0.05:
            msg += f"   ⚠️ 大3.5 @{f['o35']} EV {ev_o35:+.1%}（領先收縮後）\n"
        else:
            skipped.append(f"{match} 大3.5 EV {ev_o35:+.1%}")
        
        # --- 0.5細 雙開關 ---
        gate_a = f['dih'] >= 2  # 強隊後防缺≥2
        gate_b = f['aca'] >= 1  # 弱隊有組織核心
        if gate_a or gate_b:
            reasons = []
            if gate_a: reasons.append(f"主後防缺{f['dih']}人")
            if gate_b: reasons.append("客有進攻核心")
            msg += f"   ❌ 0.5細剔走: {','.join(reasons)}\n"
        else:
            ev_u05 = (1-prob_o35*0.5) * f['u05h'] - 1  # 簡化
            if ev_u05 >= MIN_EV:
                grade = ev_grade(ev_u05)
                stake = calc_stake(ev_u05)
                picks.append((match, "0.5細", f['u05h'], ev_u05, grade, stake, "大細"))
                msg += f"   ✅ 0.5細 @{f['u05h']} EV <b>{ev_u05:+.1%}</b> {grade} 注${stake}\n"
        
        msg += "\n"
    
    # ===== 總結 =====
    msg += f"{'━'*35}\n"
    msg += f"📋 <b>入池 {len(picks)} 格</b>\n\n"
    
    if picks:
        # 按 EV 排序
        picks.sort(key=lambda x: x[3], reverse=True)
        total_stake = 0
        for p in picks:
            msg += f"{p[4]} {p[0]} | {p[1]} @{p[2]} | EV {p[3]:+.1%} | 注${p[5]}\n"
            total_stake += p[5]
        
        # 3串4 建議
        if len(picks) >= 3:
            top3 = picks[:3]
            msg += f"\n🎯 <b>3串4 建議</b>（取 EV 最高3格）:\n"
            for p in top3:
                msg += f"   {p[0]} {p[1]} @{p[2]}\n"
            combo_odds = top3[0][2] * top3[1][2] * top3[2][2]
            msg += f"   3串1賠率約 {combo_odds:.1f}\n"
        
        msg += f"\n💰 單注總建議: ${total_stake}\n"
    else:
        msg += "今日無正EV格，Pass 🛑\n"
    
    if skipped:
        msg += f"\n📝 剔除: {' | '.join(skipped[:3])}\n"
    
    msg += f"\n⚠️ 模擬數據版，實際落注前請核對馬會實賠\n"
    msg += f"⏰ 下次自動掃盤: 明日凌晨 00:00 HK"
    
    send_telegram(msg)
    print("Scan sent!")

if __name__ == "__main__":
    scan()

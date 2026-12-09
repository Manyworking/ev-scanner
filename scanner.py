import json, os, time
from pathlib import Path

BET_LOG = Path("bet_log.json")
MIN_EV, MAX_EV = 2.0, 15.0  # 你原有閾值

# ---------- Bet Log 持久化 ----------
def load_bet_log():
    if BET_LOG.exists():
        return json.loads(BET_LOG.read_text())
    return []

def save_bet_log(log):
    BET_LOG.write_text(json.dumps(log, ensure_ascii=False, indent=2))

def push_bet_log():
    # 沿用你 cache 嘅 git push 邏輯，呢度示範核心 git 指令
    os.system("git add bet_log.json && git diff --cached --quiet || (git commit -m 'chore: update bet_log [skip ci]' && git push)")

# ---------- CLV 計算 ----------
def calc_clv(take_odds, close_odds):
    """Raw CLV%; 正 = 你搶到好價，打贏收盤線"""
    if not close_odds: return None
    return (take_odds / close_odds) - 1

def rolling_clv(log, n=50):
    closed = [b for b in log if b.get("close_odds") and b["close_odds"]>0]
    if not closed: return 0, 0
    recent = closed[-n:]
    avg = sum(calc_clv(b["take_odds"], b["close_odds"]) for b in recent) / len(recent)
    return len(closed), avg

# ---------- 掃描：發信號 + 記錄 ----------
def scan_league(cache, league_name, sk):
    msgs, new_ids = [], []
    # ...（你原有拉賽事/賠率邏輯）...
    # 假設迴圈內有：home, away, eid, ko, o_h/o_d/o_a, ev_v, side, odd_sel
    
    if ev_v >= MIN_EV and ev_v <= MAX_EV:
        stake = kelly(odd_sel, {"主":ph,"和":pd,"客":pa}[side])
        msgs.append(f"🎯 <b>正 EV 信號</b> ...")  # 你原有格式
        new_ids.append(eid)
        log(f"  ✅ {home} vs {away} → {side} EV {ev_v:.1f}% 注${stake:.0f}")
        
        # ✅ 新增：記錄落注（Open）
        bet_log = load_bet_log()
        if not any(b["eid"]==eid and b["side"]==side for b in bet_log):
            bet_log.append({
                "eid": eid,
                "league": league_name,
                "home": home, "away": away,
                "side": side,
                "take_odds": odd_sel,
                "take_time": hk_now().isoformat(),
                "ko": ko.isoformat() if hasattr(ko,"isoformat") else str(ko),
                "ev": ev_v,
                "stake": stake,
                "close_odds": None,
                "status": "open"
            })
            save_bet_log(bet_log)
    # ...
    return msgs, new_ids

# ---------- 收盤掃描（賽前 1-3 小時跑最準）----------
def scan_closing():
    log("🔍 收盤 CLV 掃描")
    bet_log = load_bet_log()
    open_bets = [b for b in bet_log if b["status"]=="open"]
    if not open_bets:
        log("  ℹ️ 無 open 注，跳過"); return
    
    updated = False
    for b in open_bets:
        # 用你原有 API 拉最新賠率（同 sk + eid）
        sk = resolve_sk_from_league(b["league"])  # 你自行映射返 key
        try:
            data = fetch_odds(sk, b["eid"])  # 你原有 fetch 函數
            if data:
                close_o = data.get(b["side"])  # 對應主/和/客賠率
                if close_o:
                    b["close_odds"] = close_o
                    b["status"] = "closed"
                    clv = calc_clv(b["take_odds"], close_o)
                    b["clv"] = round(clv*100, 2)
                    log(f"  📊 {b['home']} vs {b['away']} {b['side']}: CLV {clv:+.2%}")
                    updated = True
        except Exception as e:
            log(f"  ❌ {b['eid']} 收盤拉取錯: {e}")
        time.sleep(0.5)
    
    if updated:
        save_bet_log(bet_log)
        push_bet_log()
    
    # 滾動統計
    total, avg50 = rolling_clv(bet_log, 50)
    _, avg100 = rolling_clv(bet_log, 100)
    log(f"📈 CLV 統計: 已收盤 {total} 注 | 近50注均值 {avg50:+.2%} | 近100注均值 {avg100:+.2%}")

# ---------- 主程式 ----------
def main():
    # ...（你原有啟動/TG/Key 檢查）...
    cache = load_cache()
    log(f"📦 緩存已發: {len(cache)} 場")
    
    # 階段 1：正常 EV 掃描（發信號 + 記錄）
    all_msgs, all_ids = [], []
    for name, sk in TARGET_LEAGUES:
        log(f"\n🔍 {name} | {sk}")
        m, i = scan_league(cache, name, sk)
        all_msgs.extend(m); all_ids.extend(i)
        time.sleep(1.5)
    
    # 發送 + 緩存（你原有）
    if all_msgs:
        # ... send_tg ...
        cache.extend(all_ids); save_cache(cache); push_cache()
    
    # 階段 2：收盤 CLV 更新（每日賽前 1-3 小時跑呢段最準）
    scan_closing()
    
    log("ℹ️ 今日無正 EV 信號（正常，唔係故障）" if not all_msgs else "✅ 完成")

if __name__ == "__main__":
    main()

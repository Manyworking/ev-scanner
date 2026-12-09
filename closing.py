import os, json, time, requests
from datetime import datetime, timedelta, timezone
from pathlib import Path

HK_TZ = timezone(timedelta(hours=8))
ODDS_KEY = os.getenv("THE_ODDS_API_KEY")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN")
TG_CHAT  = os.getenv("TELEGRAM_CHAT_ID")

BET_LOG = Path("bet_log.json")
ODDS_API = "https://api.the-odds-api.com/v4"

# 聯賽 key（同 scanner.py 保持一致）
LEAGUE_KEYS = {
    "UEFA Champions League": "soccer_uefa_champs_league",
    "EFL Championship":      "soccer_efl_champ",
    "Premier League":        "soccer_epl",
    "La Liga":               "soccer_spain_la_liga",
    "Serie A":               "soccer_italy_serie_a",
    "Bundesliga":            "soccer_germany_bundesliga",
    "Ligue 1":               "soccer_france_ligue_one",
}

def hk_now(): return datetime.now(HK_TZ)
def log(m): print(f"[{hk_now().strftime('%H:%M:%S')}] {m}", flush=True)

# ========== Bet Log ==========
def load_bet_log():
    if BET_LOG.exists():
        try: return json.loads(BET_LOG.read_text())
        except: return []
    return []

def save_bet_log(data):
    BET_LOG.write_text(json.dumps(data, ensure_ascii=False, indent=2))

def push_bet_log():
    try:
        import subprocess
        subprocess.run(["git", "config", "user.email", "bot@actions"], check=True)
        subprocess.run(["git", "config", "user.name", "EV Bot"], check=True)
        subprocess.run(["git", "add", str(BET_LOG)], check=True)
        # 冇改動就唔 commit，避免無限 loop
        r = subprocess.run(["git", "diff", "--cached", "--quiet"])
        if r.returncode != 0:
            subprocess.run(["git", "commit", "-m", "chore: update bet_log [skip ci]"], check=True)
            subprocess.run(["git", "push"], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            log("✅ bet_log 已回寫")
        else:
            log("ℹ️ bet_log 冇變動")
    except Exception as e:
        log(f"⚠️ 回寫失敗: {e}")

# ========== Telegram ==========
def send_tg(text):
    if not TG_TOKEN or not TG_CHAT: return
    try:
        requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                      data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"}, timeout=10)
    except Exception as e:
        log(f"⚠️ TG 失敗: {e}")

# ========== 拉賠率 ==========
def fetch_event_odds(sport_key, event_id):
    """用 event ID 直接拉單場最新賠率"""
    try:
        r = requests.get(f"{ODDS_API}/sports/{sport_key}/events/{event_id}/odds",
                         params={"apiKey": ODDS_KEY, "regions": "uk,eu",
                                 "markets": "h2h", "oddsFormat": "decimal"},
                         timeout=15)
        if r.status_code == 200:
            return r.json()
        elif r.status_code == 404:
            log(f"  ⚠️ event {event_id} 已過期/不存在")
        else:
            log(f"  ⚠️ HTTP {r.status_code}")
    except Exception as e:
        log(f"  ❌ 拉取失敗: {e}")
    return None

def extract_1x2(event_data, home, away):
    """從 event 數據提取 1X2 賠率（優先 bet365/pinnacle）"""
    if not event_data: return None, None, None
    bookmakers = event_data.get("bookmakers", [])
    # 優先次序：pinnacle > bet365 > 第一間
    priority = ["pinnacle", "bet365", "william_hill", "ladbrokes"]
    ordered = sorted(bookmakers,
                     key=lambda b: priority.index(b.get("key","")) if b.get("key") in priority else 99)
    for bm in ordered:
        for mkt in bm.get("markets", []):
            if mkt.get("key") == "h2h":
                o_h = o_d = o_a = None
                for out in mkt.get("outcomes", []):
                    n = out.get("name")
                    if n == home: o_h = float(out["price"])
                    elif n == away: o_a = float(out["price"])
                    elif n == "Draw": o_d = float(out["price"])
                if o_h and o_d and o_a:
                    return o_h, o_d, o_a
    return None, None, None

# ========== CLV ==========
def calc_clv(take_odds, close_odds):
    if not close_odds or close_odds <= 1.0: return None
    return (take_odds / close_odds) - 1

def rolling_stats(log, n):
    closed = [b for b in log if b.get("clv") is not None]
    if not closed: return 0, None
    recent = closed[-n:]
    avg = sum(b["clv"] for b in recent) / len(recent)
    return len(closed), avg

def verdict(avg_clv, n):
    if n < 20: return "🕐 樣本不足，繼續累積"
    if avg_clv >= 0.02: return "💪 edge 強，可考慮加注"
    if avg_clv >= 0.005: return "✅ 有輕微 edge，維持注碼"
    if avg_clv >= 0: return "⚖️ 打和邊緣，維持觀察"
    return "🚨 CLV 負數，EV 可能係假象，檢討模型"

# ========== 主程式 ==========
def main():
    log("=" * 46)
    log(f"🚀 CLV Closing Scanner | {hk_now().strftime('%Y-%m-%d %H:%M')} HK")
    log(f"🔑 Odds Key: {'OK' if ODDS_KEY else 'MISSING'}")

    if not ODDS_KEY:
        log("❌ 無 Key，收工"); return

    bet_log = load_bet_log()
    open_bets = [b for b in bet_log if b.get("status") == "open"]
    log(f"📋 總注數 {len(bet_log)} | 待收盤 {len(open_bets)}")

    if not open_bets:
        log("ℹ️ 無 open 注，收工")
        # 即使冇 open 注都印一次統計
        total, avg50 = rolling_stats(bet_log, 50)
        if total:
            log(f"📈 累計收盤 {total} 注 | 近50注 CLV {avg50:+.2%}")
        return

    updated = False
    clv_alerts = []

    for b in open_bets:
        sk = LEAGUE_KEYS.get(b.get("league"))
        eid = b.get("eid")
        if not sk or not eid:
            log(f"  ⚠️ 缺 key/eid，跳過: {b.get('home')} vs {b.get('away')}")
            continue

        # 離開賽超過 6 小時唔急住收（等臨場先準）
        try:
            ko = datetime.fromisoformat(b["ko"])
            hours_to_ko = (ko - hk_now()).total_seconds() / 3600
            if hours_to_ko > 6:
                log(f"  ⏳ {b['home']} vs {b['away']}: 仲有 {hours_to_ko:.1f}h，等臨場")
                continue
            if hours_to_ko < -3:
                # 開賽超過 3 小時都未收 -> 標記失效
                b["status"] = "expired"
                log(f"  ❌ {b['home']} vs {b['away']}: 已過期，標記 expired")
                updated = True
                continue
        except Exception:
            pass

        time.sleep(1)
        data = fetch_event_odds(sk, eid)
        if not data: continue

        o_h, o_d, o_a = extract_1x2(data, b["home"], b["away"])
        side = b["side"]
        close_odds = {"主": o_h, "和": o_d, "客": o_a}.get(side)

        if close_odds:
            clv = calc_clv(b["take_odds"], close_odds)
            b["close_odds"] = close_odds
            b["clv"] = round(clv, 4)
            b["status"] = "closed"
            b["closed_at"] = hk_now().isoformat()
            updated = True
            log(f"  📊 {b['home']} vs {b['away']} [{side}]: "
                f"{b['take_odds']} → {close_odds} | CLV {clv:+.2%}")
            clv_alerts.append(f"⚽ {b['home']} vs {b['away']} [{side}]\n"
                              f"   {b['take_odds']} → {close_odds} | CLV {clv:+.2%}")
        else:
            log(f"  ⚠️ 賠率不完整: {b['home']} vs {b['away']}")

    if updated:
        save_bet_log(bet_log)
        push_bet_log()

    # 滾動統計
    total, avg50 = rolling_stats(bet_log, 50)
    total100, avg100 = rolling_stats(bet_log, 100)
    log("")
    log("=" * 46)
    if total:
        log(f"📈 CLV 累計收盤: {total} 注")
        if avg50 is not None:  log(f"   近 50 注均值: {avg50:+.2%}")
        if avg100 is not None: log(f"   近 100 注均值: {avg100:+.2%}")
        v = verdict(avg100 if total100 >= 20 else (avg50 or 0),
                    total100 if total100 >= 20 else total)
        log(f"   {v}")

        # 每 10 注發一次 TG 報告
        if total % 10 == 0 or clv_alerts:
            report = (f"📊 <b>CLV 報告</b>\n"
                      f"累計收盤: {total} 注\n"
                      f"近50注均值: {avg50:+.2%}\n"
                      f"{'近100注均值: %+.2f%%' % (avg100*100) if avg100 else '近100注: 累積中'}\n"
                      f"{v}\n")
            if clv_alerts:
                report += "\n<b>本輪更新:</b>\n" + "\n".join(clv_alerts[:5])
            send_tg(report)
    else:
        log("📈 尚未累積收盤數據")

    log("🏁 完成")

if __name__ == "__main__":
    main()

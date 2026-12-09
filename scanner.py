#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
EV Scanner (強化版)
- 修復 ISO 時間 'Z' 尾綴 (pytz / fromisoformat 兼容)
- 歐冠 404 / UNKNOWN_SPORT 容錯
- 同場曝險限制 (防主勝+大球爆倉)
- 1/4 Kelly + 置信度衰減 + Edge 保守化
- CLV 預留寫入 bet_log
"""
import os, sys, json, time, math, requests
from datetime import datetime, timezone, timedelta

try:
    import pytz
    HK_TZ = pytz.timezone("Asia/Hong_Kong")
except ImportError:
    HK_TZ = timezone(timedelta(hours=8))

# ========== 配置 ==========
ODDS_KEY = os.getenv("THE_ODDS_API_KEY") or os.getenv("ODDS_KEY")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TG_TOKEN")
TG_CHAT  = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("TG_CHAT")

TOTAL_BANK = float(os.getenv("TOTAL_BANK", "1000"))
MIN_EDGE   = float(os.getenv("MIN_EDGE", "0.005"))      # 0.5%
MAX_SINGLE_EXP = float(os.getenv("MAX_SINGLE_EXP", "0.03")) # 單注 3%
MAX_DAILY_EXP  = float(os.getenv("MAX_DAILY_EXP", "0.15"))  # 每日 15%
MAX_GAME_EXP   = float(os.getenv("MAX_GAME_EXP", "0.05"))   # 同場 5%

CACHE_FILE = "sent_cache.json"
BET_LOG_FILE = "bet_log.json"

# (聯賽名, sport_key) — 歐冠如 404 會自動跳過；MLB 休季可註釋
TARGET_LEAGUES = [
    ("英超", "soccer_epl"),
    ("西甲", "soccer_spain_la_liga"),
    ("德甲", "soccer_germany_bundesliga"),
    ("意甲", "soccer_italy_serie_a"),
    ("法甲", "soccer_france_ligue_one"),
    ("歐冠", "soccer_uefa_champions_league"),
    ("NBA", "basketball_nba"),
    # ("MLB", "baseball_mlb"),
]

# ========== 工具 ==========
def hk_now():
    return datetime.now(HK_TZ)

def log(msg):
    print(msg, flush=True)

def parse_iso_safe(s):
    """兼容 'Z' 尾綴嘅 ISO 時間，轉 HK（修復 Invalid isoformat）"""
    try:
        s2 = s.replace("Z", "+00:00") if isinstance(s, str) and s.endswith("Z") else s
        dt = datetime.fromisoformat(s2)
        if dt.tzinfo is None:
            dt = pytz.utc.localize(dt)
        return dt.astimezone(HK_TZ)
    except Exception as e:
        raise ValueError(f"Invalid isoformat string: '{s}'") from e

def send_tg(text):
    if not TG_TOKEN or not TG_CHAT: return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"},
            timeout=10
        )
    except Exception as e:
        log(f"⚠️ TG 發送失敗: {e}")

def load_json(f):
    try: return json.load(open(f, encoding="utf-8"))
    except: return []

def save_json(f, d):
    json.dump(d, open(f, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def load_cache():
    return load_json(CACHE_FILE)

def save_cache(c):
    save_json(CACHE_FILE, c)

def push_cache():
    """commit sent_cache + bet_log，帶 [skip ci] 防 Actions loop"""
    try:
        os.system("git add sent_cache.json bet_log.json 2>/dev/null")
        os.system("git diff --cached --quiet || (git -c user.email='bot@ci' -c user.name='EV Bot' commit -m 'chore: cache [skip ci]' && git push)")
    except: pass

# ========== 安全 Kelly（同場曝險檢查） ==========
def calc_safe_kelly(odds, true_prob, n_bets_sample, daily_used_exp, game_used_exp):
    """
    odds: 莊家賠率
    true_prob: 模型真實概率（未計抽水）
    n_bets_sample: 累積樣本（降置信度）
    daily_used_exp: 今日已用曝光
    game_used_exp: 同場已用曝光
    """
    # 1. Edge
    edge = (odds * true_prob) - 1
    if edge < MIN_EDGE:
        return 0.0, f"Edge {edge:.2%} 太低 (<{MIN_EDGE:.1%})"

    # 2. 置信度（樣本少縮細注）
    confidence = min(1.0, n_bets_sample / 200.0)

    # 3. 保守化（假設 Edge 高估 40%）
    adjusted_edge = edge * confidence * 0.6

    # 4. 1/4 Kelly
    b = odds - 1
    if b <= 0: return 0.0, "無效賠率"
    kelly_f = (b * true_prob - (1 - true_prob)) / b
    kelly_f = max(0.0, min(kelly_f, MAX_SINGLE_EXP))
    quarter_kelly = kelly_f * 0.25

    # 5. 取較細，確保安全
    final_f = min(quarter_kelly, adjusted_edge * 0.5)
    final_f = max(0.0, min(final_f, MAX_SINGLE_EXP))

    # 6. 同場曝險上限（防主勝+大球同場爆倉）
    remaining_game = MAX_GAME_EXP - game_used_exp
    if remaining_game <= 0:
        return 0.0, f"同場曝險已達 {MAX_GAME_EXP:.0%} 上限"
    final_f = min(final_f, remaining_game)

    # 7. 每日曝險上限
    remaining_daily = MAX_DAILY_EXP - daily_used_exp
    if remaining_daily <= 0:
        return 0.0, f"今日曝險已達 {MAX_DAILY_EXP:.0%} 上限"
    final_f = min(final_f, remaining_daily)

    stake = round(TOTAL_BANK * final_f, 2)
    return stake, f"Kelly {final_f:.2%} (Edge {edge:.1%}, Conf {confidence:.1%})"

# ========== 掃描聯賽 ==========
def scan_league(cache, league_name, sk):
    msgs, new_ids = [], []
    game_exp_tracker = {}  # match_id -> 已用曝光（同場合併）
    daily_exp_used = 0.0   # 簡化：今次 run 累積（實際跨 run 要讀 bet_log 計）

    try:
        url = f"https://api.the-odds-api.com/v4/sports/{sk}/odds"
        params = {
            "apiKey": ODDS_KEY,
            "regions": "eu,uk,us",
            "markets": "h2h",
            "oddsFormat": "decimal"
        }
        r = requests.get(url, params=params, timeout=15)

        # 歐冠 404 / UNKNOWN_SPORT 容錯
        if r.status_code == 404:
            log(f"  ⚠️ {league_name} 404 唔支援/休季 (sk={sk})，跳過")
            return [], []
        if "UNKNOWN_SPORT" in r.text:
            log(f"  ⚠️ {league_name} UNKNOWN_SPORT (sk={sk})，跳過")
            return [], []
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list):
            log(f"  ⚠️ {league_name} 回傳異常: {data.get('message','')}")
            return [], []
        log(f"  🐦 取到 {len(data)} 場")

        for m in data:
            mid = m.get("id", "")
            if mid in cache: continue

            # 時間解析（修復 Z 尾綴）
            try:
                ko = parse_iso_safe(m.get("commence_time", ""))
            except ValueError as e:
                log(f"  ❌ {league_name} 錯誤: {e}")
                continue

            # 只睇未開賽
            if ko <= hk_now(): continue

            home, away = m.get("home_team", "?"), m.get("away_team", "?")
            bookmakers = m.get("bookmakers", [])
            if not bookmakers: continue

            # 只睇第一間合格莊家，最高 odds
            best_odd, best_side, best_book = 0, "", ""
            for bm in bookmakers[:3]:
                for market in bm.get("markets", []):
                    if market.get("key") != "h2h": continue
                    for outcome in market.get("outcomes", []):
                        odd = outcome.get("price", 0)
                        name = outcome.get("name", "")
                        if odd > best_odd:
                            best_odd, best_side, best_book = odd, name, bm.get("title", "")
                    break  # 只睇 h2h
                break  # 只睇第一間

            if best_odd <= 1.01: continue

            # 粗估 true_prob（你實際要換 Dixon-Coles / Elo 輸出）
            # 呢度用 1/odds * 1.05 做演示，真實環境請接入模型
            true_prob = min(0.95, (1 / best_odd) * 1.05)
            n_sample = max(50, len(load_json(BET_LOG_FILE)))  # 樣本數

            # 同場曝險追蹤
            g_exp = game_exp_tracker.get(mid, 0.0)

            stake, reason = calc_safe_kelly(
                best_odd, true_prob, n_sample,
                daily_exp_used, g_exp
            )

            if stake <= 0:
                log(f"  ⚠️ 跳過 {home}vs{away} {best_side}: {reason}")
                continue

            # 更新曝險（今次 run）
            f_exp = stake / TOTAL_BANK
            daily_exp_used += f_exp
            game_exp_tracker[mid] = g_exp + f_exp

            # 寫 bet_log（開單，等 closing.py / results.py 處理）
            bet_log = load_json(BET_LOG_FILE)
            bet_log.append({
                "id": mid,
                "league": league_name,
                "home": home, "away": away,
                "ko": ko.isoformat(),
                "side": best_side,
                "take_odds": best_odd,
                "book": best_book,
                "stake": stake,
                "true_prob": round(true_prob, 4),
                "status": "open",
                "open_time": hk_now().isoformat(),
                "clv": None, "result": None
            })
            save_json(BET_LOG_FILE, bet_log)

            # 組訊息
            msg = (f"⭐ <b>{league_name}</b> | {ko.strftime('%m-%d %H:%M')} HK\n"
                   f"{home} vs {away}\n"
                   f"🎯 <b>{best_side}</b> @ <b>{best_odd:.2f}</b> ({best_book})\n"
                   f"📐 模型概率: {true_prob:.1%} | Edge: {(best_odd*true_prob-1):.1%}\n"
                   f"💰 注碼: <b>${stake:.2f}</b> ({f_exp:.1%} bank)\n"
                   f"🔒 Kelly: {reason}")
            msgs.append(msg)
            new_ids.append(mid)
            log(f"  ✅ {home}vs{away} {best_side}@{best_odd:.2f} ${stake:.2f}")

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
    log(f"💰 資金: ${TOTAL_BANK} | 單注≤{MAX_SINGLE_EXP:.0%} | "
        f"每日≤{MAX_DAILY_EXP:.0%} | 同場≤{MAX_GAME_EXP:.0%}")

    if not ODDS_KEY:
        log("❌ 無 The Odds API Key，收工"); return

    cache = load_cache()
    log(f"📦 緩存已發: {len(cache)} 場")

    all_msgs, all_ids = [], []
    for name, sk in TARGET_LEAGUES:
        log(f"\n🔍 {name}")
        m, i = scan_league(cache, name, sk)
        all_msgs.extend(m)
        all_ids.extend(i)
        time.sleep(2)

    log("")
    if all_msgs:
        head = (f"⭐ <b>今日 EV 信號 ({len(all_msgs)} 場)</b>\n"
                f"📅 {hk_now().strftime('%Y-%m-%d')} HK\n\n")
        full = head + "\n\n---\n\n".join(all_msgs)
        if len(full) > 3500:
            for m in all_msgs:
                send_tg(m)
                time.sleep(1)
        else:
            send_tg(full)
        cache.extend(all_ids)
        save_cache(cache)
        push_cache()
        log(f"✅ 已發 {len(all_msgs)} 場，緩存 {len(cache)}")
    else:
        log("ℹ️ 今日無正 EV 信號（正常，唔係故障）")

if __name__ == "__main__":
    main()

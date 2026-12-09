#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
EV Scanner v3 — Dixon-Coles 整合版
- DC 模型概率優先，fallback 去水概率
- frozenset 同場曝險
- 跨聯賽每日曝險累積
- Pinnacle 優先莊家
- ISO 時間 Z 尾綴修復
- TG Token 多名兼容
"""
import os, json, time, requests
from datetime import datetime, timedelta, timezone
import pytz

HK_TZ = pytz.timezone("Asia/Hong_Kong")

# ========== 配置 ==========
ODDS_KEY = os.getenv("THE_ODDS_API_KEY") or os.getenv("ODDS_KEY")
TG_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN")
            or os.getenv("TG_TOKEN"))
TG_CHAT  = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("TG_CHAT")

TOTAL_BANK = float(os.getenv("TOTAL_BANK", "1000"))
MIN_EDGE       = float(os.getenv("MIN_EDGE", "0.02"))       # 2% edge
MIN_PROB_DIFF  = float(os.getenv("MIN_PROB_DIFF", "0.02"))  # 模型比市場高 2%
MAX_SINGLE_EXP = float(os.getenv("MAX_SINGLE_EXP", "0.03")) # 單注 3%
MAX_DAILY_EXP  = float(os.getenv("MAX_DAILY_EXP", "0.15"))  # 每日 15%
MAX_GAME_EXP   = float(os.getenv("MAX_GAME_EXP", "0.05"))   # 同場 5%

CACHE_FILE = "sent_cache.json"
BET_LOG_FILE = "bet_log.json"

TARGET_LEAGUES = [
    ("英超", "soccer_epl"),
    ("西甲", "soccer_spain_la_liga"),
    ("德甲", "soccer_germany_bundesliga"),
    ("意甲", "soccer_italy_serie_a"),
    ("法甲", "soccer_france_ligue_one"),
    ("歐冠", "soccer_uefa_champs_league"),
    ("NBA", "basketball_nba"),
]

BOOK_PRIORITY = ["pinnacle", "bet365", "william_hill", "ladbrokes", "betfair"]

# ========== 工具 ==========
def hk_now():
    return datetime.now(HK_TZ)

def log(msg):
    print(f"[{hk_now().strftime('%H:%M:%S')}] {msg}", flush=True)

def parse_iso_safe(s):
    try:
        s2 = s.replace("Z", "+00:00") if isinstance(s, str) and s.endswith("Z") else s
        dt = datetime.fromisoformat(s2)
        if dt.tzinfo is None:
            dt = pytz.utc.localize(dt)
        return dt.astimezone(HK_TZ)
    except Exception as e:
        raise ValueError(f"Invalid isoformat: '{s}'") from e

def send_tg(text):
    if not TG_TOKEN or not TG_CHAT:
        log(f"⚠️ TG 未設定 (Token={'OK' if len(TG_TOKEN or '') > 10 else 'MISSING'} "
            f"Chat={'OK' if TG_CHAT else 'MISSING'})")
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"},
            timeout=10
        )
    except Exception as e:
        log(f"⚠️ TG 失敗: {e}")

def load_json(f):
    try: return json.load(open(f, encoding="utf-8"))
    except: return []

def save_json(f, d):
    json.dump(d, open(f, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

def push_files():
    try:
        os.system("git add sent_cache.json bet_log.json dc_*.json 2>/dev/null")
        os.system("git diff --cached --quiet || "
                  "(git -c user.email='bot@ci' -c user.name='EV Bot' "
                  "commit -m 'chore: cache [skip ci]' && git push)")
    except: pass

# ========== DC 模型接口 ==========
def get_dc_probs(home, away, league_key):
    """嘗試載入 DC 模型，失敗返 None"""
    model_path = f"dc_{league_key}.json"
    if not os.path.exists(model_path):
        return None
    try:
        from model import DixonColesModel
        model = DixonColesModel.load(model_path)
        return model.predict(home, away)
    except Exception as e:
        log(f"  ⚠️ DC 模型載入失敗 ({model_path}): {e}")
        return None

# ========== 去水 ==========
def remove_vig(o_h, o_d, o_a):
    p_h, p_d, p_a = 1/o_h, 1/o_d, 1/o_a
    total = p_h + p_d + p_a
    return p_h/total, p_d/total, p_a/total

# ========== Kelly ==========
def calc_safe_kelly(odds, model_prob, daily_used, game_used):
    edge = (odds * model_prob) - 1
    if edge < MIN_EDGE:
        return 0.0, f"Edge {edge:.1%} 太低"

    b = odds - 1
    if b <= 0: return 0.0, "無效賠率"

    kelly_f = (b * model_prob - (1 - model_prob)) / b
    kelly_f = max(0.0, min(kelly_f, MAX_SINGLE_EXP)) * 0.25

    f = min(kelly_f, MAX_GAME_EXP - game_used, MAX_DAILY_EXP - daily_used)
    if f <= 0: return 0.0, "曝險達上限"

    return round(TOTAL_BANK * f, 2), f"Kelly {f:.2%} (Edge {edge:.1%})"

# ========== 掃描聯賽 ==========
def scan_league(cache, league_name, sk, daily_exp_used, game_exp_tracker):
    msgs, new_ids = [], []
    league_key = sk.replace("soccer_", "").replace("basketball_", "")

    try:
        url = f"https://api.the-odds-api.com/v4/sports/{sk}/odds"
        params = {"apiKey": ODDS_KEY, "regions": "uk,eu,us", "markets": "h2h", "oddsFormat": "decimal"}
        r = requests.get(url, params=params, timeout=15)

        if r.status_code == 404:
            log(f"  ⚠️ {league_name} 404 跳過"); return msgs, new_ids
        if "UNKNOWN_SPORT" in r.text:
            log(f"  ⚠️ {league_name} UNKNOWN_SPORT 跳過"); return msgs, new_ids
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list):
            log(f"  ⚠️ 回傳異常"); return msgs, new_ids

        log(f"  🐦 取到 {len(data)} 場")

        for ev in data:
            mid = ev.get("id", "")
            if mid in cache: continue

            try:
                ko = parse_iso_safe(ev.get("commence_time", ""))
            except ValueError:
                continue
            if ko <= hk_now(): continue

            home = ev.get("home_team", "?")
            away = ev.get("away_team", "?")
            game_key = frozenset([home, away])

            # 揀莊家
            best_outs = None
            best_book = ""
            for bm in ev.get("bookmakers", []):
                if bm.get("key") not in BOOK_PRIORITY: continue
                for mkt in bm.get("markets", []):
                    if mkt.get("key") == "h2h":
                        outs = {o["name"]: o["price"] for o in mkt["outcomes"]}
                        if home in outs and away in outs and "Draw" in outs:
                            best_outs = outs
                            best_book = bm.get("key", "")
                            break
                if best_outs: break

            if not best_outs: continue

            o_h, o_d, o_a = best_outs[home], best_outs["Draw"], best_outs[away]
            m_h, m_d, m_a = remove_vig(o_h, o_d, o_a)

            # ===== DC 模型概率（有就優先用）=====
            dc = get_dc_probs(home, away, league_key)
            if dc:
                mod_h, mod_d, mod_a = dc["home"], dc["draw"], dc["away"]
                model_source = "DC"
            else:
                # Fallback：市場去水（唔會出信號，因為偏差=0）
                mod_h, mod_d, mod_a = m_h, m_d, m_a
                model_source = "Market"

            # 逐邊檢查 EV
            for side, odd, mkt_p, mod_p in [
                ("主", o_h, m_h, mod_h),
                ("和", o_d, m_d, mod_d),
                ("客", o_a, m_a, mod_a)
            ]:
                prob_diff = mod_p - mkt_p
                if prob_diff < MIN_PROB_DIFF:
                    continue

                game_used = game_exp_tracker.get(game_key, 0.0)
                if game_used >= MAX_GAME_EXP: continue
                if daily_exp_used[0] >= MAX_DAILY_EXP: continue

                stake, reason = calc_safe_kelly(odd, mod_p, daily_exp_used[0], game_used)
                if stake <= 0: continue

                f_exp = stake / TOTAL_BANK
                daily_exp_used[0] += f_exp
                game_exp_tracker[game_key] = game_used + f_exp

                # 寫 bet_log
                bet_log = load_json(BET_LOG_FILE)
                bet_log.append({
                    "eid": mid, "league": league_name,
                    "home": home, "away": away, "side": side,
                    "take_odds": odd, "book": best_book,
                    "stake": stake, "ko": ko.isoformat(),
                    "ev": round((odd * mod_p - 1) * 100, 2),
                    "prob_diff": round(prob_diff * 100, 2),
                    "model": model_source,
                    "status": "open",
                    "take_time": hk_now().isoformat(),
                    "clv": None, "close_odds": None
                })
                save_json(BET_LOG_FILE, bet_log)

                msg = (f"🎯 <b>{league_name}</b>\n"
                       f"⚽ {home} vs {away}\n"
                       f"🕐 {ko.strftime('%m-%d %H:%M')} HK\n"
                       f"💰 {o_h:.2f}/{o_d:.2f}/{o_a:.2f} ({best_book})\n"
                       f"📌 <b>{side}</b> @ {odd:.2f} [{model_source}]\n"
                       f"📈 EV: {(odd*mod_p-1):.1%} | 偏差: {prob_diff:+.1%}\n"
                       f"💵 ${stake} ({f_exp:.1%} bank)\n"
                       f"🔒 {reason}")
                msgs.append(msg)
                new_ids.append(mid)
                log(f"  ✅ {home}vs{away} {side}@{odd} ${stake} "
                     f"(偏差{prob_diff:+.1%}, {model_source})")
                break

            time.sleep(0.3)

    except Exception as e:
        log(f"  ❌ {league_name}: {e}")

    return msgs, new_ids

# ========== 主程式 ==========
def main():
    log("=" * 46)
    log(f"🚀 Scanner v3 | {hk_now().strftime('%Y-%m-%d %H:%M')} HK")
    log(f"🤖 TG: Token={'OK' if len(TG_TOKEN or '') > 10 else 'MISSING'} "
        f"Chat={'OK' if TG_CHAT else 'MISSING'}")
    log(f"🔑 Odds Key: {'OK' if ODDS_KEY else 'MISSING'}")
    log(f"💰 資金: ${TOTAL_BANK} | 單注≤{MAX_SINGLE_EXP:.0%} | "
        f"每日≤{MAX_DAILY_EXP:.0%} | 同場≤{MAX_GAME_EXP:.0%}")

    if not ODDS_KEY:
        log("❌ 無 Key"); return

    cache = load_json(CACHE_FILE)
    log(f"📦 緩存: {len(cache)} 場")

    daily_exp_used = [0.0]
    game_exp_tracker = {}

    all_msgs, all_ids = [], []
    for name, sk in TARGET_LEAGUES:
        log(f"\n🔍 {name}")
        m, i = scan_league(cache, name, sk, daily_exp_used, game_exp_tracker)
        all_msgs.extend(m)
        all_ids.extend(i)
        time.sleep(1.5)

    log(f"\n💼 今日總曝險: {daily_exp_used[0]:.1%}")

    if all_msgs:
        head = (f"⭐ <b>今日 EV 信號 ({len(all_msgs)} 場)</b>\n"
                f"📅 {hk_now().strftime('%Y-%m-%d')} HK\n\n")
        full = head + "\n\n---\n\n".join(all_msgs)
        if len(full) > 3500:
            for m in all_msgs:
                send_tg(m); time.sleep(1)
        else:
            send_tg(full)
    else:
        log("ℹ️ 今日無正 EV 信號（正常）")

    cache.extend(all_ids)
    save_json(CACHE_FILE, cache)
    push_files()

if __name__ == "__main__":
    main()

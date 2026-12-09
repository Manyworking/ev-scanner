import os
import time
import json
import requests
from datetime import datetime, timedelta, timezone
import pytz

# ========== 配置 ==========
HK_TZ = pytz.timezone('Asia/Hong_Kong')
TOTAL_BANK = float(os.getenv("TOTAL_BANK", 1000))
MIN_EDGE = float(os.getenv("MIN_EDGE", 0.005))
MAX_SINGLE_EXPOSURE = float(os.getenv("MAX_SINGLE_EXP", 0.03))  # 單注最多 3% 資金
MAX_DAILY_EXPOSURE = float(os.getenv("MAX_DAILY_EXP", 0.15))    # 每日最多 15% 曝險
MAX_GAME_EXPOSURE = float(os.getenv("MAX_GAME_EXP", 0.05))      # 同場最多 5% 曝險

TG_TOKEN = os.getenv("TG_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT = os.getenv("TG_CHAT") or os.getenv("TELEGRAM_CHAT_ID")
ODDS_KEY = os.getenv("ODDS_KEY") or os.getenv("THE_ODDS_API_KEY")

TARGET_LEAGUES = [
    ("英超", "soccer_epl"),
    ("西甲", "soccer_spain_la_liga"),
    ("德甲", "soccer_germany_bundesliga"),
    ("意甲", "soccer_italy_serie_a"),
    ("法甲", "soccer_france_ligue_one"),
    ("歐冠", "soccer_uefa_champions_league"),
    ("NBA", "basketball_nba"),
    ("MLB", "baseball_mlb"),
]

ODDS_REGIONS = "uk,eu,us"
ODDS_MARKETS = "h2h,totals"
CACHE_FILE = "cache.json"
BET_LOG_FILE = "bet_log.json"

# ========== 工具函數 ==========
def hk_now():
    return datetime.now(HK_TZ)

def log(msg):
    print(f"[{hk_now().strftime('%H:%M:%S')}] {msg}", flush=True)

def send_tg(text):
    if not TG_TOKEN or not TG_CHAT: return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    try:
        requests.post(url, data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"}, timeout=15)
    except Exception as e:
        log(f"⚠️ TG 發送失敗: {e}")

def load_cache():
    try:
        return json.load(open(CACHE_FILE))
    except:
        return []

def save_cache(c):
    json.dump(c, open(CACHE_FILE, "w"))

def push_cache():
    try:
        os.system("git add cache.json && git diff --cached --quiet || (git commit -m 'chore: cache [skip ci]' && git push)")
    except: pass

def load_bet_log():
    try:
        return json.load(open(BET_LOG_FILE))
    except:
        return []

# ========== 核心：安全 Kelly + 同場曝險 ==========
def calc_safe_kelly(odds, true_prob, n_bets_sample, daily_used_exp, game_used_exp):
    """
    odds: 落注賠率
    true_prob: 模型認為真實概率（未計抽水，0~1）
    n_bets_sample: 目前模型累積樣本數
    daily_used_exp: 今日已用曝光比例（0.xx）
    game_used_exp: 同場已用曝光比例（0.xx）
    """
    # 1. 計原始 Edge
    edge = (odds * true_prob) - 1
    if edge < MIN_EDGE:
        return 0.0, f"Edge {edge:.2%} 太低 (<{MIN_EDGE:.1%})"
    
    # 2. 置信度衰減（樣本少就縮細注，200 場後才滿信心）
    confidence = min(1.0, n_bets_sample / 200.0) 
    
    # 3. 假設 Edge 高估 40%（保守化）
    adjusted_edge = edge * confidence * 0.6
    
    # 4. 1/4 Kelly 計算
    b = odds - 1
    if b <= 0: return 0.0, "無效賠率"
    kelly_f = (b * true_prob - (1 - true_prob)) / b
    kelly_f = max(0.0, min(kelly_f, MAX_SINGLE_EXPOSURE))
    quarter_kelly = kelly_f * 0.25
    
    # 5. 套用調整後 Edge（取兩者較細，確保安全）
    final_f = min(quarter_kelly, adjusted_edge * 0.5)
    final_f = max(0.0, min(final_f, MAX_SINGLE_EXPOSURE))
    
    # 6. 同場曝險上限檢查（防主勝+大球同場爆倉）
    remaining_game = MAX_GAME_EXPOSURE - game_used_exp
    if remaining_game <= 0:
        return 0.0, f"同場曝險已達 {MAX_GAME_EXPOSURE:.0%} 上限"
    final_f = min(final_f, remaining_game)
    
    # 7. 每日曝險上限檢查
    remaining_daily = MAX_DAILY_EXPOSURE - daily_used_exp
    if remaining_daily <= 0:
        return 0.0, f"今日曝險已達 {MAX_DAILY_EXPOSURE:.0%} 上限"
    final_f = min(final_f, remaining_daily)
    
    stake = round(TOTAL_BANK * final_f, 2)
    return stake, f"Kelly {final_f:.2%} (Edge {edge:.1%}, Conf {confidence:.1%}, GameExp {game_used_exp:.1%})"

# ========== 寫入 bet_log（CLV 追蹤） ==========
def write_bet_log(eid, league, home, away, side, odds, ev_v, stake, ko_iso):
    bet_log = load_bet_log()
    if any(b.get("eid") == eid and b.get("side") == side for b in bet_log):
        return  # 已存在，唔重複寫
    
    bet_log.append({
        "eid": eid,
        "league": league,
        "home": home,
        "away": away,
        "side": side,
        "take_odds": odds,
        "take_time": hk_now().isoformat(),
        "ko": ko_iso,
        "ev": round(ev_v, 2),
        "stake": stake,
        "close_odds": None,
        "clv": None,
        "status": "open"
    })
    json.dump(bet_log, open(BET_LOG_FILE, "w"), ensure_ascii=False, indent=2)
    
    # 順手 commit（[skip ci] 防 loop）
    try:
        os.system("git add bet_log.json && git diff --cached --quiet || (git commit -m 'chore: bet_log [skip ci]' && git push)")
    except: pass

# ========== 掃描單聯賽 ==========
def scan_league(cache, league_name, sport_key):
    msgs, new_ids = [], []
    
    # 今日已用曝險（簡化：用今日 bet_log 入面 open/settled 注碼總和 / TOTAL_BANK）
    bet_log = load_bet_log()
    today_str = hk_now().strftime('%Y-%m-%d')
    daily_used = sum(b["stake"] for b in bet_log 
                     if b.get("take_time", "").startswith(today_str)) / TOTAL_BANK
    
    # 同場已用曝險 tracker（呢輪掃描用）
    game_exp_tracker = {}
    
    try:
        url = f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds"
        params = {
            "apiKey": ODDS_KEY,
            "regions": ODDS_REGIONS,
            "markets": ODDS_MARKETS,
            "oddsFormat": "decimal",
            "dateFormat": "iso"
        }
        r = requests.get(url, params=params, timeout=20)
        if r.status_code != 200:
            log(f"  ❌ API {r.status_code}: {r.text[:100]}"); return msgs, new_ids
        
        events = r.json()
        log(f"  📡 取到 {len(events)} 場")
        
        for ev in events:
            eid = ev["id"]
            if eid in cache: continue
            
            home = ev["home_team"]
            away = ev["away_team"]
            ko = ev.get("commence_time", "")
            ko_dt = datetime.fromisoformat(ko).astimezone(HK_TZ) if ko else None
            if ko_dt and (ko_dt - hk_now()).total_seconds() < 3600: continue  # 1h內開賽跳過
            
            game_key = f"{league_name}:{home}vs{away}"
            if game_key not in game_exp_tracker:
                game_exp_tracker[game_key] = 0.0
            
            # 簡化：用 1/odds 做基礎概率（你實際要用 Dixon-Coles / Elo 模型取代呢步）
            for book in ev.get("bookmakers", []):
                if book["key"] not in ["pinnacle", "bet365", "williamhill"]: continue
                
                for market in book["markets"]:
                    if market["key"] == "h2h":
                        outs = {o["name"]: o["price"] for o in market["outcomes"]}
                        if home in outs and away in outs:
                            o_h, o_a = outs[home], outs[away]
                            # 粗估概率（未計抽水，你應該用真模型）
                            p_h = 1/o_h * 1.05
                            p_a = 1/o_a * 1.05
                            
                            for side, odds, p_mod in [(home, o_h, p_h), (away, o_a, p_a)]:
                                ev_v = (odds * p_mod - 1) * 100
                                if ev_v < MIN_EDGE * 100: continue
                                
                                # 計安全 Kelly（傳入同場已用曝險）
                                stake, reason = calc_safe_kelly(
                                    odds, p_mod, 
                                    n_bets_sample=len(bet_log),
                                    daily_used_exp=daily_used,
                                    game_used_exp=game_exp_tracker[game_key]
                                )
                                if stake <= 0:
                                    log(f"  ⚠️ {home}vs{away} {side}: {reason}")
                                    continue
                                
                                # 更新同場曝險 tracker
                                game_exp_tracker[game_key] += stake / TOTAL_BANK
                                daily_used += stake / TOTAL_BANK
                                
                                # 發 TG
                                msg = (f"⭐ <b>{league_name}</b>\n"
                                       f"🆚 {home} vs {away}\n"
                                       f"🕐 {ko_dt.strftime('%m-%d %H:%M') if ko_dt else 'N/A'} HK\n"
                                       f"💰 賠率: {o_h:.2f} / {outs.get('Draw','N/A')} / {o_a:.2f}\n"
                                       f"📌 建議: <b>{side}</b> @ {odds:.2f}\n"
                                       f"📈 EV: {ev_v:.1f}% | {reason}\n"
                                       f"💵 注碼: ${stake} (資金${TOTAL_BANK})\n"
                                       f"⚠️ 落注前核對馬會實賠")
                                msgs.append(msg)
                                new_ids.append(eid)
                                log(f"  ✅ {home}vs{away} → {side} EV {ev_v:.1f}% 注${stake}")
                                
                                # 寫 bet_log（CLV 追蹤）
                                write_bet_log(eid, league_name, home, away, side, odds, ev_v, stake, ko)
                                break  # 每場只取一邊（最高 EV 嗰邊）
                    break  # 每間莊家只睇 h2h
                break  # 每場只睇第一間合格莊家
            time.sleep(0.3)
        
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
    log(f"💰 資金: ${TOTAL_BANK} | 單注≤{MAX_SINGLE_EXPOSURE:.0%} | 每日≤{MAX_DAILY_EXPOSURE:.0%} | 同場≤{MAX_GAME_EXPOSURE:.0%}")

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

import os, json, time, requests
from datetime import datetime, timedelta, timezone

# ========== 配置 ==========
TG_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
TG_CHAT = os.environ.get("TELEGRAM_CHAT_ID")
ODDS_KEY = os.environ.get("THE_ODDS_API_KEY")

HK_TZ = timezone(timedelta(hours=8))
MIN_EV, MAX_EV = 5.0, 40.0
TOTAL_STAKE = 1000

# 英冠 key 已確認寫死為 soccer_efl_champ
TARGET_LEAGUES = [
    ("UEFA Champions League", ["soccer_uefa_champs_league"]),
    ("EFL Championship",      ["soccer_efl_champ"]),
]

CACHE_FILE = ".ev_cache.json"

# ========== 工具 ==========
def hk_now(): return datetime.now(HK_TZ)
def log(m): print(f"[{hk_now().strftime('%H:%M:%S')}] {m}", flush=True)

def send_tg(text):
    if not TG_TOKEN or not TG_CHAT: return
    requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                  data={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML"}, timeout=10)

def load_cache():
    try: return json.load(open(CACHE_FILE))
    except: return []

def save_cache(c): json.dump(c, open(CACHE_FILE, "w"))

def push_cache():
    # 如需自動 commit 緩存回庫可保留，否則可留空
    pass

# ========== EV / Kelly ==========
def market_anchored_ev(o_h, o_d, o_a):
    ph, pd, pa = 1/o_h, 1/o_d, 1/o_a
    marg = ph + pd + pa
    ph, pd, pa = ph/marg, pd/marg, pa/marg
    ev_h = o_h * ph - 1; ev_d = o_d * pd - 1; ev_a = o_a * pa - 1
    best = max(ev_h, ev_d, ev_a)
    side = ["主","和","客"][[ev_h, ev_d, ev_a].index(best)]
    odd = [o_h, o_d, o_a][[ev_h, ev_d, ev_a].index(best)]
    return best*100, side, odd, ph, pd, pa

def kelly(odd, p): return max(0, (odd*p - 1)/(odd-1)) * TOTAL_STAKE * 0.25

# ========== 掃描 ==========
def scan_league(cache, league_name, sport_key):
    msgs, new_ids = [], []
    try:
        url = f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds"
        r = requests.get(url, params={
            "apiKey": ODDS_KEY,
            "regions": "uk,eu",
            "markets": "h2h",
            "dateFormat": "iso"
        }, timeout=15)
        if r.status_code != 200:
            log(f"  ❌ HTTP {r.status_code}: {r.text[:80]}"); return msgs, new_ids
        
        data = r.json()
        today = hk_now().date()
        todays = [e for e in data if datetime.fromisoformat(e["commence_time"].replace("Z","+00:00")) + timedelta(hours=8) >= datetime(today.year, today.month, today.day, tzinfo=HK_TZ)]
        log(f"  📊 今日場數: {len(todays)} / 總 {len(data)}")
        
        for e in todays:
            eid = e["id"]
            if eid in cache: continue
            home, away = e["home_team"], e["away_team"]
            ko = (datetime.fromisoformat(e["commence_time"].replace("Z","+00:00")) + timedelta(hours=8)).strftime("%m-%d %H:%M")
            for book in e.get("bookmakers", []):
                outs = {o["name"]: o["price"] for o in book["markets"][0]["outcomes"]}
                if home in outs and away in outs and "Draw" in outs:
                    o_h, o_d, o_a = outs[home], outs["Draw"], outs[away]
                    ev_v, side, odd_sel, ph, pd, pa = market_anchored_ev(o_h, o_d, o_a)
                    if ev_v >= MIN_EV and ev_v <= MAX_EV:
                        stake = kelly(odd_sel, {"主":ph,"和":pd,"客":pa}[side])
                        msgs.append(
                            f"🎯 <b>正 EV 信號</b>\n"
                            f"🏆 {league_name}\n"
                            f"⚽ {home} vs {away}\n"
                            f"🕐 {ko} HK\n"
                            f"💰 {o_h}/{o_d}/{o_a}\n"
                            f"📌 <b>{side}</b> @ {odd_sel}\n"
                            f"📈 EV: {ev_v:.1f}%\n"
                            f"💵 注碼: ${stake:.0f} (資金${TOTAL_STAKE})\n"
                            f"⚠️ 核對實賠/無傷停"
                        )
                        new_ids.append(eid)
                        log(f"  ✅ {home} vs {away} → {side} EV {ev_v:.1f}% 注${stake:.0f}")
                    else:
                        log(f"  ℹ️ {home} vs {away} EV {ev_v:.1f}% (未達標/超上限)")
                    break
            time.sleep(0.5)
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

    if not ODDS_KEY:
        log("❌ 無 The Odds API Key，收工"); return

    cache = load_cache()
    log(f"📦 緩存已發: {len(cache)} 場")

    all_msgs, all_ids = [], []
    for name, keys in TARGET_LEAGUES:
        log(f"\n🔍 {name}")
        sk = keys[0]  # 直接寫死使用，唔再探測
        log(f"  ✅ 使用 sport key: {sk}")
        m, i = scan_league(cache, name, sk)
        all_msgs.extend(m); all_ids.extend(i)
        time.sleep(2)

    log("")
    if all_msgs:
        head = (f"⭐ <b>今日 EV 信號 ({len(all_msgs)} 場)</b>\n"
                f"📅 {hk_now().strftime('%Y-%m-%d')} HK\n\n")
        full = head + "\n\n---\n\n".join(all_msgs)
        if len(full) > 3500:
            for m in all_msgs:
                send_tg(m); time.sleep(1)
        else:
            send_tg(full)
        cache.extend(all_ids)
        save_cache(cache); push_cache()
        log(f"✅ 已發 {len(all_msgs)} 場，緩存 {len(cache)}")
    else:
        log("ℹ️ 今日無正 EV 信號（正常，唔係故障）")

if __name__ == "__main__":
    main()

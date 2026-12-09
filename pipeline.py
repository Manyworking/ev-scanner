#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一條龍 Pipeline v2
修復：daysFrom 上限 30 日 → 改為 30 日 + 累積 CSV
"""
import os, sys, json, time, requests
import pandas as pd
from datetime import datetime, timedelta, timezone
import pytz

HK_TZ = pytz.timezone("Asia/Hong_Kong")
ODDS_KEY = os.getenv("THE_ODDS_API_KEY") or os.getenv("ODDS_KEY")

LEAGUES = {
    "epl": "soccer_epl",
    "laliga": "soccer_spain_la_liga",
    "bundesliga": "soccer_germany_bundesliga",
    "seriea": "soccer_italy_serie_a",
    "ligue1": "soccer_france_ligue_one",
    "champs": "soccer_uefa_champs_league",
}

# API 最多 30 日
MAX_DAYS = 30

def log(msg):
    print(f"[{datetime.now(HK_TZ).strftime('%H:%M:%S')}] {msg}", flush=True)

# ========== Step 1: 拉歷史（改為 30 日 + 累積） ==========
def fetch_history(sport_key, days=MAX_DAYS):
    url = f"https://api.the-odds-api.com/v4/sports/{sport_key}/scores"
    params = {
        "apiKey": ODDS_KEY,
        "daysFrom": days,
        "dateFormat": "iso"
    }
    
    log(f"  📡 拉 {sport_key} 過去 {days} 日...")
    try:
        r = requests.get(url, params=params, timeout=30)
        if r.status_code != 200:
            log(f"  ❌ {r.status_code}: {r.text[:150]}")
            return pd.DataFrame()
        
        events = r.json()
        rows = []
        for ev in events:
            if not ev.get("completed"): continue
            scores = ev.get("scores", [])
            if len(scores) < 2: continue
            
            try:
                ko_str = ev.get("commence_time", "")
                if ko_str.endswith("Z"): ko_str = ko_str.replace("Z", "+00:00")
                ko = datetime.fromisoformat(ko_str)
            except: continue
            
            try:
                h_goals = int(scores[0].get("score", 0))
                a_goals = int(scores[1].get("score", 0))
            except: continue
            
            rows.append({
                "date": ko.strftime("%Y-%m-%d"),
                "home_team": ev.get("home_team", ""),
                "away_team": ev.get("away_team", ""),
                "home_goals": h_goals,
                "away_goals": a_goals,
            })
        
        df = pd.DataFrame(rows)
        log(f"  ✅ 取到 {len(df)} 場已完成賽事")
        return df
    
    except Exception as e:
        log(f"  ❌ 錯誤: {e}")
        return pd.DataFrame()

# ========== Step 2: 累積 CSV（append 唔覆蓋） ==========
def append_csv(df_new, league_key):
    path = f"history_{league_key}.csv"
    
    if os.path.exists(path):
        df_old = pd.read_csv(path, parse_dates=["date"])
        # 合併 + 去重（用 date+home+away 做 unique key）
        df_combined = pd.concat([df_old, df_new], ignore_index=True)
        df_combined = df_combined.drop_duplicates(
            subset=["date", "home_team", "away_team"], keep="last"
        )
    else:
        df_combined = df_new
    
    df_combined.to_csv(path, index=False)
    log(f"  💾 {path} 累積至 {len(df_combined)} 場")

# ========== Step 3: 訓練 DC ==========
def train_dc(league_key):
    csv_path = f"history_{league_key}.csv"
    if not os.path.exists(csv_path):
        log(f"  ⚠️ {csv_path} 唔存在")
        return False
    
    try:
        from model import DixonColesModel
        df = pd.read_csv(csv_path, parse_dates=["date"])
        
        if len(df) < 20:
            log(f"  ⚠️ 數據太少 ({len(df)} 場)，需要至少 20 場")
            return False
        
        log(f"  🏋️ 訓練中 ({len(df)} 場)...")
        model = DixonColesModel()
        model.fit(df)
        model.save(f"dc_{league_key}.json")
        log(f"  ✅ dc_{league_key}.json 完成 "
             f"(home_adv={model.home_adv:.3f}, ρ={model.rho:.3f})")
        return True
    except Exception as e:
        log(f"  ❌ 訓練失敗: {e}")
        return False

# ========== Step 4: 跑掃描 ==========
def run_scanner():
    log("\n" + "=" * 46)
    log("🔍 開始掃描 EV...")
    import subprocess
    result = subprocess.run([sys.executable, "scanner.py"], capture_output=True, text=True)
    print(result.stdout)
    if result.stderr:
        print(result.stderr)

# ========== 主 ==========
def main():
    log("=" * 46)
    log(f"🚀 Pipeline v2 | {datetime.now(HK_TZ).strftime('%Y-%m-%d %H:%M')} HK")
    
    if not ODDS_KEY:
        log("❌ 無 ODDS_KEY"); return
    
    # Step 1+2: 拉 30 日 + 累積到 CSV
    for key in LEAGUES.keys():
        df = fetch_history(LEAGUES[key], days=MAX_DAYS)
        if len(df) > 0:
            append_csv(df, key)
        time.sleep(2)  # API rate limit
    
    # Step 3: 訓練 DC
    log("\n🏋️ 訓練 Dixon-Coles 模型...")
    for key in LEAGUES.keys():
        train_dc(key)
        time.sleep(1)
    
    # Step 4: 掃描
    run_scanner()
    
    # Push
    os.system("git add *.csv dc_*.json 2>/dev/null")
    os.system("git diff --cached --quiet || "
              "(git -c user.email='bot@ci' -c user.name='EV Bot' "
              "commit -m 'chore: pipeline update [skip ci]' && git push)")

if __name__ == "__main__":
    main()

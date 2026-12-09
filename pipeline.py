#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一條龍 Pipeline
用法：python pipeline.py

步驟：
1. 從 The Odds API /scores 拉各聯賽歷史賽果（過去 180 日）
2. 儲存 CSV
3. 訓練 Dixon-Coles 模型 → dc_{league}.json
4. 跑 scanner.py 掃描今日 EV

GitHub Actions: 每日 00:05 HK 跑一次（訓練 + 掃描）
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

def log(msg):
    print(f"[{datetime.now(HK_TZ).strftime('%H:%M:%S')}] {msg}", flush=True)

# ========== Step 1: 拉歷史賽果 ==========
def fetch_history(sport_key, days=180):
    """
    用 /scores endpoint 拉已完成賽事
    返回 DataFrame
    """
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
            log(f"  ❌ {r.status_code}: {r.text[:100]}")
            return pd.DataFrame()
        
        events = r.json()
        rows = []
        for ev in events:
            if not ev.get("completed"): continue
            scores = ev.get("scores", [])
            if len(scores) < 2: continue
            
            # 解析時間
            try:
                ko_str = ev.get("commence_time", "")
                if ko_str.endswith("Z"): ko_str = ko_str.replace("Z", "+00:00")
                ko = datetime.fromisoformat(ko_str)
            except: continue
            
            # 入球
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

# ========== Step 2: 儲存 CSV ==========
def save_csv(df, league_key):
    path = f"history_{league_key}.csv"
    df.to_csv(path, index=False)
    log(f"  💾 儲存 {path} ({len(df)} 行)")

# ========== Step 3: 訓練 DC ==========
def train_dc(league_key):
    csv_path = f"history_{league_key}.csv"
    if not os.path.exists(csv_path):
        log(f"  ⚠️ {csv_path} 唔存在，跳過訓練")
        return False
    
    try:
        from model import DixonColesModel
        df = pd.read_csv(csv_path, parse_dates=["date"])
        
        if len(df) < 20:
            log(f"  ⚠️ 數據太少 ({len(df)} 場)，跳過")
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
    log(f"🚀 Pipeline 啟動 | {datetime.now(HK_TZ).strftime('%Y-%m-%d %H:%M')} HK")
    
    if not ODDS_KEY:
        log("❌ 無 ODDS_KEY"); return
    
    # Step 1+2: 拉歷史 + 儲存
    for key, sk in LEAGUES.items():
        log(f"\n📊 {key.upper()}")
        df = fetch_history(sk, days=180)
        if len(df) > 0:
            save_csv(df, key)
        time.sleep(2)
    
    # Step 3: 訓練 DC
    log("\n🏋️ 訓練 Dixon-Coles 模型...")
    for key in LEAGUES.keys():
        train_dc(key)
        time.sleep(1)
    
    # Step 4: 掃描
    run_scanner()
    
    # Push 所有生成檔案
    os.system("git add *.csv dc_*.json history_*.csv 2>/dev/null")
    os.system("git diff --cached --quiet || "
              "(git -c user.email='bot@ci' -c user.name='EV Bot' "
              "commit -m 'chore: pipeline update [skip ci]' && git push)")

if __name__ == "__main__":
    main()

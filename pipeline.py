#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pipeline: 拉歷史(或讀CSV) → 訓練 DC → 掃描 EV
邏輯：
  - history_{league}.csv 存在 → 直接用（唔 call API）
  - 唔存在 → call /scores?daysFrom=3（API 硬限制最大 3 日）
  - ≥20 場先訓練 DC，唔夠就跳過（scanner 會 fallback 去水概率）
"""
import os, sys, time, json, subprocess
import requests, pandas as pd
from datetime import datetime, timedelta, timezone

HK_TZ = timezone(timedelta(hours=8))
ODDS_KEY = os.getenv("THE_ODDS_API_KEY") or os.getenv("ODDS_KEY")
BASE = "https://api.the-odds-api.com/v4"

LEAGUES = {
    "epl":       "soccer_epl",
    "laliga":    "soccer_spain_la_liga",
    "bundesliga": "soccer_germany_bundesliga",
    "seriea":    "soccer_italy_serie_a",
    "ligue1":    "soccer_france_ligue_one",
    "champs":    "soccer_uefa_champs_league",
}

# API 硬限制：daysFrom 最大 3
MAX_DAYS = 3

def log(m): print(m, flush=True)

def fetch_scores(sport_key):
    """拉最近 3 日賽果（API 上限）"""
    url = f"{BASE}/sports/{sport_key}/scores"
    try:
        r = requests.get(url, params={
            "apiKey": ODDS_KEY,
            "daysFrom": MAX_DAYS,
            "dateFormat": "iso"
        }, timeout=30)
        if r.status_code != 200:
            log(f"  ❌ {r.status_code}: {r.text[:200]}")
            return []
        data = r.json()
        out = []
        for ev in data:
            if ev.get("completed"):
                dt = ev.get("commence_time", "")
                home = ev.get("home_team", "")
                away = ev.get("away_team", "")
                scores = ev.get("scores", [])
                hg = ag = None
                for s in scores:
                    if s.get("name") == home: hg = s.get("score")
                    if s.get("name") == away: ag = s.get("score")
                if hg is not None and ag is not None:
                    out.append({
                        "date": dt[:10],
                        "home_team": home,
                        "away_team": away,
                        "home_goals": int(hg),
                        "away_goals": int(ag),
                    })
        return out
    except Exception as e:
        log(f"  ❌ 拉取異常: {e}")
        return []

def load_or_fetch(league_key, sport_key):
    """
    優先讀本地 CSV；冇先拉 API（3日）
    返回 DataFrame，冇數據返 None
    """
    csv_path = f"history_{league_key}.csv"
    if os.path.exists(csv_path):
        df = pd.read_csv(csv_path, parse_dates=["date"])
        log(f"  📂 讀本地 {csv_path} ({len(df)} 場)")
        return df

    log(f"  📡 拉 {sport_key} 過去 {MAX_DAYS} 日...")
    rows = fetch_scores(sport_key)
    if not rows:
        log(f"  ⚠️ 無賽果")
        return None

    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"])
    df.to_csv(csv_path, index=False)
    log(f"  ✅ 取到 {len(df)} 場 → {csv_path}")
    return df

def train_dc(league_key):
    """夠 20 場先訓練，唔夠跳過"""
    csv_path = f"history_{league_key}.csv"
    if not os.path.exists(csv_path):
        log(f"  ⚠️ {csv_path} 唔存在，跳過")
        return False

    df = pd.read_csv(csv_path, parse_dates=["date"])
    if len(df) < 20:
        log(f"  ⚠️ 只有 {len(df)} 場（需≥20），跳過訓練")
        return False

    # 只取最近 18 個月
    cutoff = datetime.now(HK_TZ) - timedelta(days=540)
    df = df[df["date"] >= cutoff]
    if len(df) < 20:
        log(f"  ⚠️ 過濾後只剩 {len(df)} 場，跳過")
        return False

    try:
        from model import DixonColesModel
        log(f"  🏋️ 訓練 {league_key} ({len(df)} 場)...")
        model = DixonColesModel()
        model.fit(df)
        model.save(f"dc_{league_key}.json")
        log(f"  ✅ dc_{league_key}.json (home_adv={model.home_adv:.3f}, ρ={model.rho:.3f})")
        return True
    except Exception as e:
        log(f"  ❌ 訓練失敗: {e}")
        return False

def run_scanner():
    log("\n" + "=" * 46)
    log("🔍 開始掃描 EV...")
    result = subprocess.run(
        [sys.executable, "scanner.py"],
        capture_output=True, text=True
    )
    print(result.stdout, end="")
    if result.stderr:
        print(result.stderr, end="")

def main():
    log("=" * 46)
    log(f"🚀 Pipeline v3 | {datetime.now(HK_TZ).strftime('%Y-%m-%d %H:%M')} HK")

    if not ODDS_KEY:
        log("❌ 無 ODDS_KEY / THE_ODDS_API_KEY"); return

    # Step 1: 載入數據（本地 CSV 優先）
    all_dfs = {}
    for key, sk in LEAGUES.items():
        log(f"\n📊 {key.upper()}")
        df = load_or_fetch(key, sk)
        if df is not None:
            all_dfs[key] = df
        time.sleep(1.5)  # 防 rate limit

    # Step 2: 訓練 DC（夠 20 場先）
    log("\n🏋️ 訓練 Dixon-Coles 模型...")
    for key in LEAGUES.keys():
        train_dc(key)
        time.sleep(0.5)

    # Step 3: 掃描
    run_scanner()

    # Step 4: Push 生成檔（如果有新 CSV / 模型）
    os.system("git add *.csv dc_*.json 2>/dev/null")
    os.system('git diff --cached --quiet || '
              '(git -c user.email="bot@ci" -c user.name="EV Bot" '
              'commit -m "chore: pipeline update [skip ci]" && git push)')

if __name__ == "__main__":
    main()

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pipeline v4: 支援 football-data.co.uk 原始檔名 (E0.csv, SP1.csv 等)
邏輯：
  - 原始 CSV 存在 → 讀取 + 轉欄位 → 訓練 DC
  - 唔存在 → call /scores?daysFrom=3（API 上限）
  - ≥20 場先訓練 DC
"""
import os, sys, time, subprocess
import requests, pandas as pd
from datetime import datetime, timedelta, timezone

HK_TZ = timezone(timedelta(hours=8))
ODDS_KEY = os.getenv("THE_ODDS_API_KEY") or os.getenv("ODDS_KEY")
BASE = "https://api.the-odds-api.com/v4"

# ===== 聯賽映射：key → (sport_key, football-data.co.uk 檔名) =====
LEAGUES = {
    "epl":        ("soccer_epl",              "E0.csv"),
    "laliga":     ("soccer_spain_la_liga",    "SP1.csv"),
    "bundesliga": ("soccer_germany_bundesliga","D1.csv"),
    "seriea":     ("soccer_italy_serie_a",    "I1.csv"),
    "ligue1":     ("soccer_france_ligue_one", "F1.csv"),
    "champs":     ("soccer_uefa_champs_league", None),  # 冇單檔，用 history_champs.csv
}

MAX_DAYS = 3  # API 硬限制

def log(m): print(m, flush=True)

# ========== football-data.co.uk 欄位轉換 ==========
def convert_fd_csv(df):
    """
    football-data.co.uk 欄位 → 我哋格式
    原欄: Date, HomeTeam, AwayTeam, FTHG, FTAG
    目標: date, home_team, away_team, home_goals, away_goals
    """
    # 試吓常見欄位名（fd 有時用 Home / Away 代替 HomeTeam / AwayTeam）
    col_map = {}
    for c in df.columns:
        cl = c.lower().strip()
        if cl in ("date",):
            col_map[c] = "date"
        elif cl in ("hometeam", "home"):
            col_map[c] = "home_team"
        elif cl in ("awayteam", "away"):
            col_map[c] = "away_team"
        elif cl in ("fthg", "hgoal", "homegoals"):
            col_map[c] = "home_goals"
        elif cl in ("ftag", "agoal", "awaygoals"):
            col_map[c] = "away_goals"

    df2 = df.rename(columns=col_map)

    # 確保必要欄位存在
    needed = ["date", "home_team", "away_team", "home_goals", "away_goals"]
    missing = [c for c in needed if c not in df2.columns]
    if missing:
        raise ValueError(f"缺少欄位: {missing}，可用欄位: {list(df.columns)}")

    df2 = df2[needed].copy()
    df2["date"] = pd.to_datetime(df2["date"], dayfirst=True, errors="coerce")
    df2 = df2.dropna(subset=["date"])
    df2["home_goals"] = pd.to_numeric(df2["home_goals"], errors="coerce").astype("Int64")
    df2["away_goals"] = pd.to_numeric(df2["away_goals"], errors="coerce").astype("Int64")
    df2 = df2.dropna(subset=["home_goals", "away_goals"])

    return df2

# ========== API 拉取 ==========
def fetch_scores(sport_key):
    url = f"{BASE}/sports/{sport_key}/scores"
    try:
        r = requests.get(url, params={
            "apiKey": ODDS_KEY,
            "daysFrom": MAX_DAYS,
            "dateFormat": "iso"
        }, timeout=30)
        if r.status_code != 200:
            log(f"  ❌ {r.status_code}: {r.text[:200]}")
            return None
        data = r.json()
        rows = []
        for ev in data:
            if not ev.get("completed"): continue
            dt = ev.get("commence_time", "")
            home = ev.get("home_team", "")
            away = ev.get("away_team", "")
            scores = ev.get("scores", [])
            hg = ag = None
            for s in scores:
                if s.get("name") == home: hg = s.get("score")
                if s.get("name") == away: ag = s.get("score")
            if hg is not None and ag is not None:
                rows.append({
                    "date": dt[:10],
                    "home_team": home,
                    "away_team": away,
                    "home_goals": int(hg),
                    "away_goals": int(ag),
                })
        return pd.DataFrame(rows) if rows else None
    except Exception as e:
        log(f"  ❌ 拉取異常: {e}")
        return None

# ========== 載入數據 ==========
def load_data(league_key, sport_key, fd_file):
    """
    優先讀 football-data.co.uk CSV（原始檔名）
    冇就試 history_{league}.csv
    再冇就 call API
    """
    # 1. football-data.co.uk 原始檔
    if fd_file and os.path.exists(fd_file):
        try:
            df = pd.read_csv(fd_file, encoding="cp1252")
            df = convert_fd_csv(df)
            log(f"  📂 讀 {fd_file} ({len(df)} 場)")
            return df
        except Exception as e:
            log(f"  ⚠️ {fd_file} 讀取失敗: {e}")

    # 2. history fallback
    hist_path = f"history_{league_key}.csv"
    if os.path.exists(hist_path):
        df = pd.read_csv(hist_path, parse_dates=["date"])
        log(f"  📂 讀 {hist_path} ({len(df)} 場)")
        return df

    # 3. API
    log(f"  📡 拉 {sport_key} 過去 {MAX_DAYS} 日...")
    df = fetch_scores(sport_key)
    if df is not None and len(df) > 0:
        df["date"] = pd.to_datetime(df["date"])
        df.to_csv(hist_path, index=False)
        log(f"  ✅ 取到 {len(df)} 場 → {hist_path}")
        return df

    log(f"  ⚠️ 無數據")
    return None

# ========== 訓練 DC ==========
def train_dc(league_key, df):
    if df is None or len(df) < 20:
        log(f"  ⚠️ 唔夠 20 場（{len(df) if df is not None else 0} 場），跳過")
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

# ========== 跑掃描 ==========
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

# ========== 主 ==========
def main():
    log("=" * 46)
    log(f"🚀 Pipeline v4 | {datetime.now(HK_TZ).strftime('%Y-%m-%d %H:%M')} HK")

    if not ODDS_KEY:
        log("❌ 無 ODDS_KEY"); return

    # 載入 + 訓練
    data_map = {}
    log("\n📊 載入數據...")
    for key, (sk, fd_file) in LEAGUES.items():
        log(f"\n{'='*20} {key.upper()} {'='*20}")
        df = load_data(key, sk, fd_file)
        data_map[key] = df
        time.sleep(1.5)

    log("\n🏋️ 訓練 Dixon-Coles 模型...")
    for key, (sk, fd_file) in LEAGUES.items():
        train_dc(key, data_map.get(key))
        time.sleep(0.5)

    # 掃描
    run_scanner()

    # Push
    os.system("git add *.csv dc_*.json 2>/dev/null")
    os.system('git diff --cached --quiet || '
              '(git -c user.email="bot@ci" -c user.name="EV Bot" '
              'commit -m "chore: pipeline update [skip ci]" && git push)')

if __name__ == "__main__":
    main()

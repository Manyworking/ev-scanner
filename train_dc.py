#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
訓練 Dixon-Coles 模型
用法：python train_dc.py

需要：歷史賽果 CSV（或者從 API scores 拉）
CSV columns: date, home_team, away_team, home_goals, away_goals
"""
import pandas as pd
import os
from model import DixonColesModel

# 聯賽配置
LEAGUES = {
    "epl": "soccer_epl",
    "laliga": "soccer_spain_la_liga", 
    "bundesliga": "soccer_germany_bundesliga",
    "seriea": "soccer_italy_serie_a",
    "ligue1": "soccer_france_ligue_one",
}

def train_league(league_key, csv_path=None):
    """訓練單個聯賽"""
    print(f"\n{'='*40}")
    print(f"🏋️ 訓練 {league_key}")
    
    if csv_path and os.path.exists(csv_path):
        df = pd.read_csv(csv_path, parse_dates=["date"])
    else:
        print(f"  ⚠️ 冇 CSV，用 API 拉...")
        # TODO: 從 The Odds API /scores 拉歷史
        print(f"  ⚠️ 請先準備 {csv_path}")
        return
    
    # 只取最近 2 季數據
    cutoff = pd.Timestamp.now() - pd.DateOffset(months=18)
    df = df[df["date"] >= cutoff]
    
    print(f"  📊 使用 {len(df)} 場比賽")
    
    model = DixonColesModel()
    model.fit(df)
    
    model_path = f"dc_{league_key}.json"
    model.save(model_path)
    print(f"  ✅ 模型儲存至 {model_path}")

if __name__ == "__main__":
    # 例子：訓練英超
    train_league("epl", "epl_history.csv")
    # train_league("laliga", "laliga_history.csv")
    # ... 逐個聯賽跑

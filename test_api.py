import os
import requests
from datetime import datetime

KEY = os.getenv("API_FOOTBALL_KEY")

print("=" * 50, flush=True)
print(f"Key loaded: {'Yes (' + KEY[:8] + '...)' if KEY else 'NO!'}", flush=True)

if not KEY:
    print("FATAL: API_FOOTBALL_KEY is empty!", flush=True)
    exit(1)

# ✅ 官方接口：base url + x-apisports-key header
BASE = "https://v3.football.api-sports.io"
headers = {"x-apisports-key": KEY}

today = datetime.now().strftime("%Y-%m-%d")
print(f"Testing date: {today}", flush=True)
print(f"Base URL: {BASE}", flush=True)

# 測試 1：拉今日賽程
url = f"{BASE}/fixtures"
print(f"Calling: {url}?date={today}", flush=True)

try:
    r = requests.get(url, headers=headers, params={"date": today}, timeout=20)
    print(f"HTTP Status: {r.status_code}", flush=True)
    
    # 印 rate limit 剩餘
    print(f"Rate limit remaining: {r.headers.get('x-ratelimit-requests-remaining', 'N/A')}/100", flush=True)
    
    if r.status_code != 200:
        print(f"Response: {r.text[:500]}", flush=True)
        exit(1)
    
    data = r.json()
    
    if data.get("errors"):
        print(f"API ERRORS: {data['errors']}", flush=True)
        exit(1)
    
    fx = data.get("response", [])
    print(f"Total fixtures today: {len(fx)}", flush=True)
    
    # 印頭 5 場（睇吓有冇我哋目標聯賽）
    target_leagues = ["Premier League", "La Liga", "Serie A", "Bundesliga", "Ligue 1",
                      "UEFA Champions League", "UEFA Europa League", "EFL Championship"]
    for i, f in enumerate(fx[:10]):
        league = f["league"]["name"]
        home = f["teams"]["home"]["name"]
        away = f["teams"]["away"]["name"]
        kickoff = f["fixture"]["date"][11:16]
        marker = " ⭐" if league in target_leagues else ""
        print(f"  {i+1}. [{league}] {home} vs {away} ({kickoff}){marker}", flush=True)
    
    # 測試 2：拉第一場嘅賠率
    if fx:
        fid = fx[0]["fixture"]["id"]
        print(f"\nTesting odds for fixture {fid}...", flush=True)
        or_ = requests.get(f"{BASE}/odds", headers=headers, params={"fixture": fid}, timeout=15)
        print(f"Odds HTTP: {or_.status_code}", flush=True)
        if or_.status_code == 200:
            odds_data = or_.json()
            print(f"Odds books: {len(odds_data.get('response', []))}", flush=True)
    
    # 測試 3：拉第一場嘅傷停
    if fx:
        fid = fx[0]["fixture"]["id"]
        print(f"\nTesting injuries for fixture {fid}...", flush=True)
        inj_r = requests.get(f"{BASE}/injuries", headers=headers, params={"fixture": fid}, timeout=15)
        print(f"Injuries HTTP: {inj_r.status_code}", flush=True)
        if inj_r.status_code == 200:
            inj_data = inj_r.json()
            print(f"Injuries count: {len(inj_data.get('response', []))}", flush=True)
    
    print("\n✅ DONE - Official API working!", flush=True)
    
except Exception as e:
    print(f"EXCEPTION: {e}", flush=True)
    exit(1)

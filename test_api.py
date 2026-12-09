import os
import requests
from datetime import datetime

KEY = os.getenv("API_FOOTBALL_KEY")

print("=" * 40, flush=True)
print(f"Key loaded: {'Yes (' + KEY[:8] + '...)' if KEY else 'NO!'}", flush=True)

if not KEY:
    print("FATAL: API_FOOTBALL_KEY is empty!", flush=True)
    exit(1)

headers = {
    "X-RapidAPI-Key": KEY,
    "X-RapidAPI-Host": "api-football-v1.p.rapidapi.com"
}

today = datetime.now().strftime("%Y-%m-%d")
print(f"Testing date: {today}", flush=True)

# 測試 1：拉今日賽事
url = "https://api-football-v1.p.rapidapi.com/v3/fixtures"
print(f"Calling: {url}?date={today}", flush=True)

try:
    r = requests.get(url, headers=headers, params={"date": today}, timeout=20)
    print(f"HTTP Status: {r.status_code}", flush=True)
    
    if r.status_code != 200:
        print(f"Response: {r.text[:500]}", flush=True)
        exit(1)
    
    data = r.json()
    
    # 檢查錯誤
    if data.get("errors"):
        print(f"API ERRORS: {data['errors']}", flush=True)
        exit(1)
    
    if data.get("message"):
        print(f"API MESSAGE: {data['message']}", flush=True)
    
    # 印賽事數量
    fx = data.get("response", [])
    print(f"Total fixtures today: {len(fx)}", flush=True)
    
    # 印頭 5 場
    for i, f in enumerate(fx[:5]):
        league = f["league"]["name"]
        home = f["teams"]["home"]["name"]
        away = f["teams"]["away"]["name"]
        kickoff = f["fixture"]["date"][11:16]
        status = f["fixture"]["status"]["short"]
        print(f"  {i+1}. [{league}] {home} vs {away} ({kickoff}) [{status}]", flush=True)
    
    # 測試 2：睇吓有冇賠率
    if fx:
        fid = fx[0]["fixture"]["id"]
        print(f"\nTesting odds for fixture {fid}...", flush=True)
        or_ = requests.get("https://api-football-v1.p.rapidapi.com/v3/odds",
                         headers=headers, params={"fixture": fid}, timeout=15)
        print(f"Odds HTTP: {or_.status_code}", flush=True)
        if or_.status_code == 200:
            odds_data = or_.json()
            print(f"Odds books: {len(odds_data.get('response', []))}", flush=True)
    
    print("\nDONE - Key is working!", flush=True)
    
except Exception as e:
    print(f"EXCEPTION: {e}", flush=True)
    exit(1)

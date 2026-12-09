import os, requests

KEY = os.getenv("API_FOOTBALL_KEY")
print(f"Key loaded: {'Yes ('+KEY[:6]+'...)' if KEY else 'NO!'}", flush=True)

headers = {"X-RapidAPI-Key": KEY, "X-RapidAPI-Host": "api-football-v1.p.rapidapi.com"}
url = "https://api-football-v1.p.rapidapi.com/v3/fixtures"

# 拉今日賽事（唔限聯賽，測試用）
r = requests.get(url, headers=headers, params={"date": "2024-12-09"}, timeout=15)
print(f"HTTP {r.status_code}", flush=True)
data = r.json()

# RapidAPI 常見錯誤欄位
if data.get("errors"):
    print(f"ERRORS: {data['errors']}", flush=True)
else:
    fx = data.get("response", [])
    print(f"Fixtures today: {len(fx)}", flush=True)
    if fx:
        # 印頭 3 場睇吓聯賽/球隊
        for f in fx[:3]:
            print(f"  - {f['league']['name']}: {f['teams']['home']['name']} vs {f['teams']['away']['name']}", flush=True)

import requests, os, numpy as np
from datetime import datetime

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

def send(msg):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    requests.post(url, json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML"})

def scan():
    msg = f"""🎯 <b>EV 掃盤器連線成功！b>
✅ Token 驗證通過
✅ Chat ID 綁定成功
⏰ 每日 00:00 HK 自動推送掃盤表

<i>呢個係測試訊息，證明連線正常。
跟住落嚟我會幫你整合完整掃盤邏輯（Dixon-Coles + 領先收縮 + 0.5細雙開關）。b></i>"""
    send(msg)
    print("Sent!")

if __name__ == "__main__":
    scan()

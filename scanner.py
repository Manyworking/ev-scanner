import requests, os
from datetime import datetime

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

def send(msg):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    requests.post(url, json={"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML"})

def scan():
    msg = f"""🎯 EV 掃盤器連線成功！
✅ Token 驗證通過
✅ Chat ID 綁定成功
⏰ 每日 00:00 HK 自動推送掃盤表

<i>呢個係測試訊息，證明連線正常。</i>"""
    send(msg)
    print("Sent!")

if __name__ == "__main__":
    scan()

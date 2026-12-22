import asyncio
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GROQ_KEY = os.getenv("GROQ_KEY", "").strip()
VERCEL_TOKEN = os.getenv("VERCEL_TOKEN", "").strip()
PORT = int(os.getenv("PORT", "8080"))

TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "llama-3.3-70b-versatile"

user_state = {}
client = httpx.AsyncClient(timeout=120)

SYSTEM_PROMPT = """You are an expert web designer and developer.
Create a complete, modern, professional, responsive Arabic RTL website in a SINGLE index.html file.
Include CSS and JS inside index.html.
Make the design stunning, modern, fast, and mobile-friendly.
Return ONLY raw HTML code starting with <!doctype html>. No markdown, no explanations."""


async def groq_generate(desc: str) -> str:
    headers = {
        "Authorization": f"Bearer {GROQ_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"وصف الموقع: {desc}"},
        ],
        "temperature": 0.3,
    }
    r = await client.post(GROQ_URL, headers=headers, json=payload)
    r.raise_for_status()
    text = r.json()["choices"][0]["message"]["content"]
    text = re.sub(r"^```html\s*", "", text.strip())
    text = re.sub(r"^```\s*", "", text)
    text = re.sub(r"```$", "", text.strip())
    return text.strip()


async def deploy_vercel(html: str, name: str) -> str:
    if not VERCEL_TOKEN:
        raise RuntimeError("VERCEL_TOKEN مش موجود في .env")
    headers = {"Authorization": f"Bearer {VERCEL_TOKEN}"}
    payload = {
        "name": re.sub(r"[^a-z0-9-]", "", name.lower()) or "kanha-site",
        "files": [{"file": "index.html", "data": html}],
        "projectSettings": {"framework": None},
    }
    r = await client.post(
        "https://api.vercel.com/v13/deployments",
        headers=headers,
        json=payload,
    )
    if r.status_code >= 400:
        raise RuntimeError(r.text[:300])
    data = r.json()
    return "https://" + data["url"]


async def tg_send(chat_id: int, text: str):
    await client.post(
        f"{TG_API}/sendMessage",
        json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
    )


async def handle_update(upd: dict):
    msg = upd.get("message")
    if not msg:
        return
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()
    if not text:
        return

    if text in ("/start", "/help"):
        await tg_send(
            chat_id,
            "أهلاً يا كانها.\nاكتب /new وبعدها ابعت وصف الموقع اللي عايزه، وهعمله وأنشره وأبعتلك الرابط.",
        )
        return

    if text == "/new":
        user_state[chat_id] = "waiting_desc"
        await tg_send(chat_id, "تمام. ابعت وصف الموقع بالتفصيل (مثلاً: موقع لمطعم مشويات...).")
        return

    if user_state.get(chat_id) == "waiting_desc":
        user_state[chat_id] = None
        await tg_send(chat_id, "جاري بناء الموقع... استنى ثواني.")
        try:
            html = await groq_generate(text)
            await tg_send(chat_id, "جاري النشر...")
            url = await deploy_vercel(html, f"site-{chat_id}")
            await tg_send(chat_id, f"تم ✓\n{url}")
        except Exception as e:
            await tg_send(chat_id, f"حصل خطأ: {str(e)[:200]}")
        return

    await tg_send(chat_id, "اكتب /new عشان تعمل موقع جديد.")


async def poll_telegram():
    offset = 0
    while True:
        try:
            r = await client.get(
                f"{TG_API}/getUpdates",
                params={"offset": offset, "timeout": 30},
                timeout=40,
            )
            data = r.json()
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                asyncio.create_task(handle_update(upd))
        except Exception as e:
            print("poll error:", e)
            await asyncio.sleep(2)


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


def run_dummy_server():
    server = HTTPServer(("0.0.0.0", PORT), HealthHandler)
    server.serve_forever()


async def main():
    if not BOT_TOKEN:
        print("BOT_TOKEN missing")
        return
    if not GROQ_KEY:
        print("GROQ_KEY missing")
        return
    threading.Thread(target=run_dummy_server, daemon=True).start()
    print("Bot started...")
    await poll_telegram()


if __name__ == "__main__":
    asyncio.run(main())

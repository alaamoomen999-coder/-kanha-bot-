import asyncio
import json
import os
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
GROQ_KEY = os.getenv("GROQ_KEY", "").strip()
VERCEL_TOKEN = os.getenv("VERCEL_TOKEN", "").strip()
PORT = int(os.getenv("PORT", "8080"))

TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

PROJECTS = Path("projects")
PROJECTS.mkdir(exist_ok=True)

user_state = {}
client = httpx.AsyncClient(timeout=180)
picked_model = None

SYSTEM_SITE = """You are a senior web designer and front-end engineer.
Create a complete, modern, professional, responsive Arabic RTL website in a SINGLE index.html file.
Include CSS and JS inside index.html.
Modern design, smooth animations, mobile-first, accessible.
Return ONLY raw HTML starting with <!doctype html>. No markdown, no explanations."""

SYSTEM_PWA = """You are a senior web app engineer.
Create a complete, modern, professional, responsive Arabic RTL Progressive Web App in a SINGLE index.html file.
Include CSS and JS inside index.html. Add PWA meta tags.
Design it to feel like a native app: header, cards, buttons, bottom nav if useful.
Return ONLY raw HTML starting with <!doctype html>. No markdown, no explanations."""

SYSTEM_EDIT = """You are editing an existing website. Return ONLY the full updated index.html.
Keep everything that works. Apply the requested change cleanly.
Return ONLY raw HTML starting with <!doctype html>. No markdown, no explanations."""

MANIFEST_JSON = {
    "name": "Kanha App",
    "short_name": "Kanha",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#ffffff",
    "theme_color": "#111111",
    "icons": [
        {"src": "https://dummyimage.com/192x192/111/fff.png&text=K", "sizes": "192x192", "type": "image/png"},
        {"src": "https://dummyimage.com/512x512/111/fff.png&text=K", "sizes": "512x512", "type": "image/png"},
    ],
}

SW_JS = """self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => self.clients.claim());
self.addEventListener('fetch', e => {
  e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
});
"""

async def pick_groq_model() -> str:
    global picked_model
    if picked_model:
        return picked_model
    r = await client.get(
        "https://api.groq.com/openai/v1/models",
        headers={"Authorization": f"Bearer {GROQ_KEY}"},
    )
    models = [m["id"] for m in r.json().get("data", [])]
    preferred = ["llama-3.3-70b-versatile", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.1-8b-instant"]
    for p in preferred:
        if p in models:
            picked_model = p
            return p
    picked_model = models[0] if models else "llama-3.1-8b-instant"
    return picked_model

async def groq_generate(system: str, user: str) -> str:
    model = await pick_groq_model()
    headers = {"Authorization": f"Bearer {GROQ_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.3,
    }
    r = await client.post(GROQ_URL, headers=headers, json=payload)
    if r.status_code >= 400:
        raise RuntimeError(f"API {r.status_code}: {r.text[:250]}")
    text = r.json()["choices"][0]["message"]["content"]
    text = re.sub(r"^```html\s*", "", text.strip())
    text = re.sub(r"^```\s*", "", text)
    text = re.sub(r"```$", "", text.strip())
    return text.strip()

def inject_pwa(html: str) -> str:
    head_extra = '<link rel="manifest" href="/manifest.json">\n<meta name="theme-color" content="#111111">\n'
    if "</head>" in html:
        return html.replace("</head>", head_extra + "</head>", 1)
    return head_extra + html

async def deploy_vercel(files: dict, name: str) -> str:
    headers = {"Authorization": f"Bearer {VERCEL_TOKEN}"}
    payload = {
        "name": re.sub(r"[^a-z0-9-]", "-", name.lower())[:40] or "kanha-site",
        "files": [{"file": k, "data": v} for k, v in files.items()],
        "projectSettings": {"framework": None},
    }
    r = await client.post("https://api.vercel.com/v13/deployments", headers=headers, json=payload)
    if r.status_code >= 400:
        raise RuntimeError(f"Vercel {r.status_code}: {r.text[:300]}")
    return "https://" + r.json()["url"]

async def tg_send(chat_id: int, text: str):
    await client.post(f"{TG_API}/sendMessage", json={"chat_id": chat_id, "text": text, "disable_web_page_preview": False})

def save_project(pid: str, meta: dict, files: dict):
    d = PROJECTS / pid
    d.mkdir(exist_ok=True)
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    for k, v in files.items():
        (d / k).write_text(v, encoding="utf-8")

def load_project(pid: str) -> dict:
    d = PROJECTS / pid
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    files = {p.name: p.read_text(encoding="utf-8") for p in d.iterdir() if p.name != "meta.json"}
    meta["files"] = files
    return meta

def list_projects(uid: int) -> list:
    out = []
    for d in PROJECTS.iterdir():
        if not d.is_dir(): continue
        m = d / "meta.json"
        if not m.exists(): continue
        meta = json.loads(m.read_text(encoding="utf-8"))
        if meta.get("owner") == uid: out.append(meta)
    out.sort(key=lambda x: x.get("created", 0), reverse=True)
    return out

async def handle_new(chat_id: int, kind: str, desc: str):
    await tg_send(chat_id, "جاري بناء المشروع...")
    try:
        if kind == "app":
            html = await groq_generate(SYSTEM_PWA, f"وصف التطبيق: {desc}")
            html = inject_pwa(html)
            files = {"index.html": html, "manifest.json": json.dumps(MANIFEST_JSON, ensure_ascii=False, indent=2), "sw.js": SW_JS}
        else:
            html = await groq_generate(SYSTEM_SITE, f"وصف الموقع: {desc}")
            files = {"index.html": html}
        await tg_send(chat_id, "جاري النشر على Vercel...")
        pid = uuid.uuid4().hex[:6]
        url = await deploy_vercel(files, f"kanha-{pid}")
        meta = {"id": pid, "kind": kind, "desc": desc, "url": url, "owner": chat_id, "created": asyncio.get_event_loop().time()}
        save_project(pid, meta, files)
        await tg_send(chat_id, f"تم ✓\n\nالرابط: {url}\nID: {pid}")
    except Exception as e:
        await tg_send(chat_id, f"حصل خطأ: {str(e)[:300]}")

async def handle_edit(chat_id: int, pid: str, change: str):
    try:
        proj = load_project(pid)
    except Exception:
        await tg_send(chat_id, "المشروع مش موجود."); return
    if proj.get("owner") != chat_id:
        await tg_send(chat_id, "المشروع ده مش بتاعك."); return
    await tg_send(chat_id, "جاري التعديل...")
    try:
        user = f"الوصف الأصلي: {proj['desc']}\nالتغيير: {change}\nالكود الحالي:\n{proj['files'].get('index.html','')}"
        html = await groq_generate(SYSTEM_EDIT, user)
        files = dict(proj["files"])
        if proj["kind"] == "app": html = inject_pwa(html)
        files["index.html"] = html
        await tg_send(chat_id, "جاري إعادة النشر...")
        url = await deploy_vercel(files, f"kanha-{pid}")
        proj["url"] = url
        meta = {k: v for k, v in proj.items() if k != "files"}
        save_project(pid, meta, files)
        await tg_send(chat_id, f"تم التعديل ✓\n\nالرابط: {url}")
    except Exception as e:
        await tg_send(chat_id, f"حصل خطأ: {str(e)[:300]}")

async def handle_update(upd: dict):
    msg = upd.get("message")
    if not msg: return
    chat_id = msg["chat"]["id"]
    text = (msg.get("text") or "").strip()
    if not text: return
    if text in ("/start", "/help"):
        await tg_send(chat_id, "أهلاً يا كانها.\n/new site — موقع\n/new app — تطبيق\n/edit <id> <تغيير>\n/list — مشاريعي")
        return
    if text.startswith("/new"):
        kind = "app" if "app" in text.lower() else "site"
        user_state[chat_id] = {"step": "new", "kind": kind}
        await tg_send(chat_id, "ابعت الوصف بالتفصيل.")
        return
    if text.startswith("/edit"):
        parts = text.split(maxsplit=2)
        if len(parts) < 3: await tg_send(chat_id, "استخدام: /edit <id> <التغيير>"); return
        await handle_edit(chat_id, parts[1], parts[2]); return
    if text == "/list":
        items = list_projects(chat_id)
        if not items: await tg_send(chat_id, "مفيش مشاريع."); return
        await tg_send(chat_id, "\n".join([f"• {m['id']} — {m['kind']} — {m['url']}" for m in items[:20]]))
        return
    state = user_state.get(chat_id)
    if state and state.get("step") == "new":
        user_state[chat_id] = None
        await handle_new(chat_id, state["kind"], text); return
    await tg_send(chat_id, "اكتب /new site أو /new app.")

async def poll_telegram():
    offset = 0
    while True:
        try:
            r = await client.get(f"{TG_API}/getUpdates", params={"offset": offset, "timeout": 30}, timeout=40)
            for upd in r.json().get("result", []):
                offset = upd["update_id"] + 1
                asyncio.create_task(handle_update(upd))
        except Exception as e:
            print("poll error:", e); await asyncio.sleep(2)

class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *args): pass

def run_dummy_server():
    HTTPServer(("0.0.0.0", PORT), HealthHandler).serve_forever()

async def main():
    if not BOT_TOKEN: print("BOT_TOKEN missing"); return
    if not GROQ_KEY: print("GROQ_KEY missing"); return
    if not VERCEL_TOKEN: print("VERCEL_TOKEN missing"); return
    threading.Thread(target=run_dummy_server, daemon=True).start()
    print("Bot started...")
    await poll_telegram()

if __name__ == "__main__":
    asyncio.run(main())

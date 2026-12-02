import os, uuid, time, asyncio, html as html_lib
import httpx
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from playwright.async_api import async_playwright
from bs4 import BeautifulSoup

app = FastAPI()

LT_URL = os.getenv("LIBRETRANSLATE_URL", "http://libretranslate:5000/translate")
TARGET_LANG = os.getenv("TARGET_LANG", "fr")
EXPIRY_SECONDS = int(os.getenv("EXPIRY_SECONDS", "86400"))  # 24 hours default

# {page_id: {"html": str, "title": str, "url": str, "expires_at": float}}
TEMP_PAGES = {}

def cleanup_expired():
    now = time.time()
    expired_ids = [pid for pid, data in TEMP_PAGES.items() if now > data["expires_at"]]
    for pid in expired_ids:
        TEMP_PAGES.pop(pid, None)

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    cleanup_expired()
    base_url = str(request.base_url).rstrip("/")
    now = time.time()

    rows = ""
    for pid, data in reversed(list(TEMP_PAGES.items())):
        mins_left = max(1, int((data["expires_at"] - now) // 60))
        hours_left = mins_left // 60
        rem_mins = mins_left % 60
        time_str = f"{hours_left}h {rem_mins}m" if hours_left > 0 else f"{rem_mins}m"
        share_url = f"{base_url}/view/{pid}"
        safe_title = html_lib.escape(data["title"] or data["url"])

        rows += f"""
        <div style="border:1px solid #ddd;border-radius:8px;padding:12px;margin-bottom:10px;background:#fafafa;">
          <div style="font-weight:bold;margin-bottom:4px;">{safe_title}</div>
          <div style="font-size:12px;color:#666;margin-bottom:8px;word-break:break-all;">{html_lib.escape(data["url"])}</div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <input type="text" value="{share_url}" readonly onclick="this.select()" 
                   style="flex:1;min-width:200px;padding:6px;font-size:13px;">
            <a href="/view/{pid}" target="_blank" style="padding:6px 12px;background:#2563eb;color:#fff;text-decoration:none;border-radius:4px;font-size:13px;">Open</a>
            <form method="post" action="/delete/{pid}" style="margin:0;">
              <button type="submit" style="padding:6px 12px;background:#dc2626;color:#fff;border:none;border-radius:4px;cursor:pointer;font-size:13px;">Delete</button>
            </form>
          </div>
          <div style="font-size:12px;color:#555;margin-top:6px;">Expires in {time_str}</div>
        </div>
        """

    if not rows:
        rows = "<p style='color:#666;'>No active temporary pages right now.</p>"

    return f"""
    <html>
    <head><meta name="viewport" content="width=device-width, initial-scale=1"></head>
    <body style="font-family:sans-serif;max-width:640px;margin:40px auto;padding:0 15px;">
      <h2>Temporary Page Translator</h2>
      <form method="post" action="/translate" style="margin-bottom:30px;">
        <input type="url" name="url" placeholder="https://example.com" required 
               style="width:100%;padding:12px;margin-bottom:10px;font-size:16px;box-sizing:border-box;">
        <button type="submit" style="padding:12px 20px;font-size:16px;background:#16a34a;color:#fff;border:none;border-radius:6px;cursor:pointer;">
          Translate & Host (24h)
        </button>
      </form>

      <h3>Active Temporary Pages ({len(TEMP_PAGES)})</h3>
      {rows}
    </body></html>
    """

async def translate_block(client: httpx.AsyncClient, html_snippet: str) -> str:
    payload = {
        "q": html_snippet,
        "source": "en",
        "target": TARGET_LANG,
        "format": "html"
    }
    try:
        r = await client.post(LT_URL, json=payload, timeout=30.0)
        r.raise_for_status()
        return r.json().get("translatedText", html_snippet)
    except Exception:
        return html_snippet

@app.post("/translate")
async def translate_page(url: str = Form(...)):
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_timeout(1500)
        title = await page.title()
        html = await page.content()
        await browser.close()

    soup = BeautifulSoup(html, "html.parser")

    if not soup.find("base") and soup.head:
        soup.head.insert(0, soup.new_tag("base", href=url))

    blocks = [
        tag for tag in soup.find_all(["p", "h1", "h2", "h3", "h4", "li", "blockquote", "td"])
        if len(tag.get_text(strip=True)) > 2 and not tag.find(["p", "h1", "h2", "h3", "h4", "li"])
    ]

    async with httpx.AsyncClient() as client:
        for i in range(0, len(blocks), 15):
            batch = blocks[i:i+15]
            results = await asyncio.gather(*(translate_block(client, b.decode_contents()) for b in batch))
            for tag, translated_html in zip(batch, results):
                tag.clear()
                tag.append(BeautifulSoup(translated_html, "html.parser"))

    page_id = str(uuid.uuid4())[:8]
    TEMP_PAGES[page_id] = {
        "html": str(soup),
        "title": title,
        "url": url,
        "expires_at": time.time() + EXPIRY_SECONDS
    }

    return RedirectResponse(url="/", status_code=303)

@app.post("/delete/{page_id}")
async def delete_page(page_id: str):
    TEMP_PAGES.pop(page_id, None)
    return RedirectResponse(url="/", status_code=303)

@app.get("/view/{page_id}", response_class=HTMLResponse)
async def view_page(page_id: str):
    cleanup_expired()
    data = TEMP_PAGES.get(page_id)
    if not data:
        return HTMLResponse("<h3>This temporary translated page has expired or was deleted.</h3>", status_code=404)
    return HTMLResponse(data["html"])

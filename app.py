import os, uuid, time, asyncio
import httpx
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse
from playwright.async_api import async_playwright
from bs4 import BeautifulSoup

app = FastAPI()

LT_URL = os.getenv("LIBRETRANSLATE_URL", "http://libretranslate:5000/translate")
TARGET_LANG = os.getenv("TARGET_LANG", "fr")
EXPIRY_SECONDS = int(os.getenv("EXPIRY_SECONDS", "3600"))

TEMP_PAGES = {}

@app.get("/", response_class=HTMLResponse)
async def home():
    return """
    <html><body style="font-family:sans-serif;max-width:520px;margin:60px auto;padding:0 15px;">
      <h2>Temporary Page Translator</h2>
      <form method="post" action="/translate">
        <input type="url" name="url" placeholder="https://example.com" required 
               style="width:100%;padding:12px;margin-bottom:12px;font-size:16px;box-sizing:border-box;">
        <button type="submit" style="padding:12px 20px;font-size:16px;cursor:pointer;">
          Translate & Host Temporarily
        </button>
      </form>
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

@app.post("/translate", response_class=HTMLResponse)
async def translate_page(request: Request, url: str = Form(...)):
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await page.wait_for_timeout(1500)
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
    TEMP_PAGES[page_id] = (str(soup), time.time() + EXPIRY_SECONDS)
    share_url = f"{str(request.base_url).rstrip('/')}/view/{page_id}"

    return f"""
    <html><body style="font-family:sans-serif;max-width:520px;margin:60px auto;padding:0 15px;">
      <h3>Ready! Copy & send this link to your mom:</h3>
      <p><input type="text" value="{share_url}" readonly onclick="this.select()" 
                style="width:100%;padding:10px;font-size:16px;box-sizing:border-box;"></p>
      <p><a href="/view/{page_id}" target="_blank">Preview Translated Page</a></p>
      <p><small>Automatically expires in {EXPIRY_SECONDS // 60} minutes.</small></p>
    </body></html>
    """

@app.get("/view/{page_id}", response_class=HTMLResponse)
async def view_page(page_id: str):
    data = TEMP_PAGES.get(page_id)
    if not data or time.time() > data[1]:
        TEMP_PAGES.pop(page_id, None)
        return HTMLResponse("<h3>This temporary translated page has expired.</h3>", status_code=404)
    return HTMLResponse(data[0])

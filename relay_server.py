from __future__ import annotations

import hmac
import mimetypes
import os
import secrets
import time
import threading
from pathlib import Path
from typing import Dict

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

APP_NAME = "GhostShare Relay v1.0.0"
PUBLIC_BASE_URL = os.getenv("GHOSTSHARE_PUBLIC_URL", "").rstrip("/")
RELAY_KEY = os.getenv("GHOSTSHARE_RELAY_KEY", "")
DATA_DIR = Path(os.getenv("GHOSTSHARE_DATA_DIR", "./relay_data")).resolve()
DATA_DIR.mkdir(parents=True, exist_ok=True)
MAX_FILE_SIZE = int(os.getenv("GHOSTSHARE_MAX_FILE_BYTES", str(2 * 1024 * 1024 * 1024)))
SHARE_TTL_SECONDS = int(os.getenv("GHOSTSHARE_SHARE_TTL_SECONDS", str(24 * 60 * 60)))

app = FastAPI(title=APP_NAME, docs_url=None, redoc_url=None)
shares: Dict[str, dict] = {}


def require_sender(x_ghostshare_key: str | None):
    if not RELAY_KEY:
        raise HTTPException(status_code=503, detail="Relay is not configured")
    if not x_ghostshare_key or not hmac.compare_digest(x_ghostshare_key, RELAY_KEY):
        raise HTTPException(status_code=403, detail="Sender authentication failed")


def cleanup_expired():
    now = time.time()
    expired = [token for token, item in shares.items() if item["expires"] <= now]
    for token in expired:
        item = shares.pop(token, None)
        if item:
            item["path"].unlink(missing_ok=True)


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 ** 2:
        return f"{size / 1024:.1f} KB"
    if size < 1024 ** 3:
        return f"{size / 1024 ** 2:.1f} MB"
    return f"{size / 1024 ** 3:.2f} GB"


def expiry_worker():
    while True:
        time.sleep(60)
        cleanup_expired()


@app.on_event("startup")
def startup_check():
    if not PUBLIC_BASE_URL.startswith("https://"):
        print("WARNING: Set GHOSTSHARE_PUBLIC_URL to your HTTPS public URL before production use.")
    if not RELAY_KEY:
        print("WARNING: GHOSTSHARE_RELAY_KEY is missing; uploads will be rejected.")
    threading.Thread(target=expiry_worker, daemon=True, name="ghostshare-expiry").start()


@app.get("/health")
def health():
    return {"ok": True, "service": "GhostShare Relay"}


@app.post("/api/upload")
async def upload(file: UploadFile = File(...), x_ghostshare_key: str | None = Header(default=None)):
    require_sender(x_ghostshare_key)
    if not PUBLIC_BASE_URL.startswith("https://"):
        raise HTTPException(status_code=503, detail="Relay public HTTPS URL is not configured")
    cleanup_expired()
    filename = Path(file.filename or "shared-file").name
    if not filename or filename in {".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid filename")

    token = secrets.token_urlsafe(32)
    path = DATA_DIR / token
    size = 0
    try:
        with path.open("wb") as dest:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_FILE_SIZE:
                    raise HTTPException(status_code=413, detail="File exceeds the relay file-size limit")
                dest.write(chunk)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    shares[token] = {
        "path": path,
        "name": filename,
        "size": size,
        "mime": file.content_type or mimetypes.guess_type(filename)[0] or "application/octet-stream",
        "created": time.time(),
        "expires": time.time() + SHARE_TTL_SECONDS,
    }
    return {
        "token": token,
        "name": filename,
        "size": size,
        "share_url": f"{PUBLIC_BASE_URL}/s/{token}",
        "download_path": f"/d/{token}",
        "expires_at": int(shares[token]["expires"]),
    }


@app.get("/s/{token}", response_class=HTMLResponse)
def receive_page(token: str):
    cleanup_expired()
    item = shares.get(token)
    if not item:
        raise HTTPException(status_code=404, detail="This share has expired or was revoked")
    name = (item["name"].replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#090914">
<title>Receive file · GhostShare</title><style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:22px;background:radial-gradient(ellipse at 75% 0%,#28204c,transparent 40%),#090914;color:#f5f4ff;font-family:Segoe UI,Arial,sans-serif}}
.card{{width:min(460px,100%);padding:32px;border:1px solid #302b50;border-radius:24px;background:linear-gradient(145deg,#19172d,#10101d);box-shadow:0 24px 80px #0008;text-align:center}}
.logo{{width:54px;height:54px;margin:0 auto 18px;border-radius:17px;display:grid;place-items:center;background:linear-gradient(135deg,#9865ff,#4c9dff);font-size:25px}}
.eyebrow{{font-size:11px;letter-spacing:2px;color:#b69aff;font-weight:700}}h1{{font-size:25px;margin:12px 0}}.filename{{padding:15px;border:1px solid #302b50;background:#0c0c19;border-radius:13px;overflow-wrap:anywhere;font-weight:600}}.size{{color:#a4a0bf;font-size:13px;margin:10px 0 22px}}
a{{display:block;padding:14px 18px;border-radius:12px;background:linear-gradient(100deg,#8755ed,#397eea);color:white;text-decoration:none;font-weight:700}}.foot{{font-size:11px;color:#8885a6;margin-top:20px;line-height:1.5}}
</style></head><body><main class="card"><div class="logo">↗</div><div class="eyebrow">GHOSTSHARE · SECURE RELAY</div><h1>A file is ready for you</h1>
<div class="filename">{name}</div><div class="size">{format_size(item['size'])}</div><a href="/d/{token}">Download file</a>
<div class="foot">This temporary share expires automatically. The sender can revoke it earlier.</div></main></body></html>"""


@app.get("/d/{token}")
def download(token: str):
    cleanup_expired()
    item = shares.get(token)
    if not item:
        raise HTTPException(status_code=404, detail="This share has expired or was revoked")
    return FileResponse(item["path"], filename=item["name"], media_type=item["mime"],
                        content_disposition_type="attachment")


@app.delete("/api/shares/{token}")
def revoke(token: str, x_ghostshare_key: str | None = Header(default=None)):
    require_sender(x_ghostshare_key)
    item = shares.get(token)
    if not item:
        raise HTTPException(status_code=404, detail="Share not found")
    item["path"].unlink(missing_ok=True)
    del shares[token]
    return {"ok": True}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("relay_server:app", host="0.0.0.0", port=int(os.getenv("PORT", "8000")))

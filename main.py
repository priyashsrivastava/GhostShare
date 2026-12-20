from __future__ import annotations

import mimetypes
import zipfile
from pathlib import PurePosixPath
import json
import httpx
import secrets
import socket
import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Dict
from urllib.parse import quote

import qrcode
import uvicorn
import webview
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

APP_NAME = "GhostShare"
VERSION = "1.0.0"
BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
SHARE_DIR = Path.home() / "GhostShare" / "SharedFiles"
SHARE_DIR.mkdir(parents=True, exist_ok=True)
MAX_FILE_SIZE = 2 * 1024 * 1024 * 1024  # 2 GB per upload
CONFIG_PATH = BASE_DIR / "relay_config.json"


def load_relay_config() -> dict:
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return {"relay_url": str(config.get("relay_url", "")).rstrip("/"),
                "api_key": str(config.get("api_key", ""))}
    except (OSError, json.JSONDecodeError, AttributeError):
        return {"relay_url": "", "api_key": ""}


RELAY_CONFIG = load_relay_config()

app = FastAPI(title=APP_NAME, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
shares: Dict[str, dict] = {}
shares_lock = threading.Lock()


def get_lan_ip() -> str:
    """Best-effort LAN address discovery; no application data is sent."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()




def safe_archive_name(raw: str, fallback: str) -> str:
    raw = (raw or fallback).replace("\\", "/")
    parts = [part for part in PurePosixPath(raw).parts if part not in ("", ".", "..", "/")]
    return "/".join(parts) or fallback


async def write_upload_bundle(files: list[UploadFile], destination: Path) -> tuple[int, int]:
    total = 0
    count = 0
    try:
        with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for index, upload in enumerate(files, start=1):
                archive_name = safe_archive_name(upload.filename or f"file-{index}", f"file-{index}")
                # Keep each entry streamed into the archive instead of loading it all into RAM.
                with archive.open(archive_name, "w") as entry:
                    while chunk := await upload.read(1024 * 1024):
                        total += len(chunk)
                        if total > MAX_FILE_SIZE:
                            raise HTTPException(status_code=413, detail="Combined upload exceeds the 2 GB limit")
                        entry.write(chunk)
                count += 1
    finally:
        for upload in files:
            await upload.close()
    return total, count

def public_share_url(token: str) -> str:
    # QR codes are intended for another device on the same local network.
    return f"http://{get_lan_ip()}:8765/s/{token}"


@app.get("/", response_class=HTMLResponse)
def home():
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


@app.get("/api/status")
def status():
    ip = get_lan_ip()
    return {
        "name": APP_NAME,
        "version": VERSION,
        "local_url": "http://127.0.0.1:8765",
        "lan_url": f"http://{ip}:8765",
        "lan_ip": ip,
        "share_folder": str(SHARE_DIR),
        "mode": "internet-relay" if RELAY_CONFIG["relay_url"] and RELAY_CONFIG["api_key"] else "local-network",
        "relay_configured": bool(RELAY_CONFIG["relay_url"] and RELAY_CONFIG["api_key"]),
        "qr_sharing": True,
    }


@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    original_name = Path(file.filename or "shared-file").name
    if not original_name or original_name in {".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid filename")
    mime_type = file.content_type or mimetypes.guess_type(original_name)[0] or "application/octet-stream"

    if RELAY_CONFIG["relay_url"] and RELAY_CONFIG["api_key"]:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=15.0)) as client:
                response = await client.post(
                    f"{RELAY_CONFIG['relay_url']}/api/upload",
                    headers={"X-GhostShare-Key": RELAY_CONFIG["api_key"]},
                    files={"file": (original_name, file.file, mime_type)},
                )
            if response.status_code >= 400:
                detail = "Relay rejected the upload"
                try:
                    detail = response.json().get("detail", detail)
                except Exception:
                    pass
                raise HTTPException(status_code=response.status_code, detail=detail)
            result = response.json()
            token = result["token"]
            with shares_lock:
                shares[token] = {"path": None, "name": original_name,
                    "size": result.get("size", 0), "mime": mime_type,
                    "created": time.time(), "remote": True, "share_url": result["share_url"]}
            return {"token": token, "name": original_name, "size": result.get("size", 0),
                    "share_url": result["share_url"], "download_path": result.get("download_path", ""),
                    "mode": "internet-relay"}
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Could not reach relay: {exc.__class__.__name__}")
        finally:
            await file.close()

    token = secrets.token_urlsafe(24)
    disk_path = SHARE_DIR / token
    size = 0
    try:
        with disk_path.open("wb") as destination:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_FILE_SIZE:
                    raise HTTPException(status_code=413, detail="File exceeds the 2 GB limit")
                destination.write(chunk)
    except Exception:
        disk_path.unlink(missing_ok=True)
        raise
    finally:
        await file.close()
    with shares_lock:
        shares[token] = {"path": disk_path, "name": original_name, "size": size,
            "mime": mime_type, "created": time.time(), "remote": False,
            "share_url": public_share_url(token)}
    return {"token": token, "name": original_name, "size": size,
            "share_url": public_share_url(token), "download_path": f"/d/{token}",
            "mode": "local-network"}

@app.post("/api/upload-bundle")
async def upload_bundle(files: list[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="Choose at least one file")
    token = secrets.token_urlsafe(24)
    archive_name = "GhostShare-Bundle.zip"
    if RELAY_CONFIG["relay_url"] and RELAY_CONFIG["api_key"]:
        try:
            # Build a temporary ZIP locally, then forward it as one relay share.
            temp_path = SHARE_DIR / (token + ".zip.tmp")
            original_size, count = await write_upload_bundle(files, temp_path)
            try:
                async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=20.0)) as client:
                    with temp_path.open("rb") as stream:
                        response = await client.post(
                            f"{RELAY_CONFIG['relay_url']}/api/upload",
                            headers={"X-GhostShare-Key": RELAY_CONFIG["api_key"]},
                            files={"file": (archive_name, stream, "application/zip")},
                        )
                response.raise_for_status()
                result = response.json()
            finally:
                temp_path.unlink(missing_ok=True)
            with shares_lock:
                shares[result["token"]] = {"path": None, "name": archive_name, "size": result.get("size", 0),
                    "mime": "application/zip", "created": time.time(), "remote": True, "share_url": result["share_url"]}
            return {"token": result["token"], "name": archive_name, "size": result.get("size", 0),
                "share_url": result["share_url"], "mode": "internet-relay", "file_count": count, "original_size": original_size}
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Relay upload failed: {exc.__class__.__name__}")
    disk_path = SHARE_DIR / token
    try:
        original_size, count = await write_upload_bundle(files, disk_path)
    except Exception:
        disk_path.unlink(missing_ok=True)
        raise
    with shares_lock:
        shares[token] = {"path": disk_path, "name": archive_name, "size": disk_path.stat().st_size,
            "mime": "application/zip", "created": time.time(), "remote": False, "share_url": public_share_url(token)}
    return {"token": token, "name": archive_name, "size": disk_path.stat().st_size,
        "share_url": public_share_url(token), "mode": "local-network", "file_count": count, "original_size": original_size}

@app.get("/api/shares")
def list_shares():
    with shares_lock:
        items = list(shares.items())
    return [{"token": token, "name": item["name"], "size": item["size"],
             "created": item["created"], "share_url": item.get("share_url") or public_share_url(token)}
            for token, item in items
            if item.get("remote") or (item.get("path") and item["path"].exists())]

@app.get("/api/qr/{token}")
def share_qr(token: str):
    with shares_lock:
        item = shares.get(token)
    if not item or (not item.get("remote") and (not item.get("path") or not item["path"].is_file())):
        raise HTTPException(status_code=404, detail="This share is no longer available")

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=3,
    )
    qr.add_data(item.get("share_url") or public_share_url(token))
    qr.make(fit=True)
    image = qr.make_image(fill_color="#171329", back_color="#ffffff").convert("RGB")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return Response(content=buffer.getvalue(), media_type="image/png", headers={"Cache-Control": "no-store"})


@app.get("/s/{token}", response_class=HTMLResponse)
def receive_page(token: str):
    with shares_lock:
        item = shares.get(token)
    if not item or item.get("remote") or not item.get("path") or not item["path"].is_file():
        raise HTTPException(status_code=404, detail="This share is not stored locally")

    name = (item["name"].replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))
    size = item["size"]
    if size < 1024:
        readable = f"{size} B"
    elif size < 1024 ** 2:
        readable = f"{size / 1024:.1f} KB"
    elif size < 1024 ** 3:
        readable = f"{size / 1024 ** 2:.1f} MB"
    else:
        readable = f"{size / 1024 ** 3:.2f} GB"

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#090914"><title>Receive file · GhostShare</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;min-height:100vh;display:grid;place-items:center;padding:22px;background:radial-gradient(ellipse at 75% 0%,#28204c,transparent 40%),#090914;color:#f5f4ff;font-family:Segoe UI,Arial,sans-serif}}
.card{{width:min(460px,100%);padding:32px;border:1px solid #302b50;border-radius:24px;background:linear-gradient(145deg,#19172d,#10101d);box-shadow:0 24px 80px #0008;text-align:center}}
.logo{{width:54px;height:54px;margin:0 auto 18px;border-radius:17px;display:grid;place-items:center;background:linear-gradient(135deg,#9865ff,#4c9dff);font-size:25px}}
.eyebrow{{font-size:11px;letter-spacing:2px;color:#b69aff;font-weight:700}}h1{{font-size:25px;margin:12px 0}}.filename{{padding:15px;border:1px solid #302b50;background:#0c0c19;border-radius:13px;overflow-wrap:anywhere;font-weight:600}}.size{{color:#a4a0bf;font-size:13px;margin:10px 0 22px}}
a{{display:block;padding:14px 18px;border-radius:12px;background:linear-gradient(100deg,#8755ed,#397eea);color:white;text-decoration:none;font-weight:700}}.foot{{font-size:11px;color:#8885a6;margin-top:20px;line-height:1.5}}
</style></head><body><main class="card"><div class="logo">↗</div><div class="eyebrow">GHOSTSHARE · PRIVATE TRANSFER</div><h1>A file is ready for you</h1>
<div class="filename">{name}</div><div class="size">{readable}</div><a href="/d/{token}">Download file</a>
<div class="foot">The sender's GhostShare app must remain running until your download finishes.</div></main></body></html>"""


@app.delete("/api/shares/{token}")
async def delete_share(token: str):
    with shares_lock:
        item = shares.pop(token, None)
    if not item:
        raise HTTPException(status_code=404, detail="Share not found")
    if item.get("remote"):
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.delete(f"{RELAY_CONFIG['relay_url']}/api/shares/{token}",
                    headers={"X-GhostShare-Key": RELAY_CONFIG["api_key"]})
                response.raise_for_status()
        except httpx.HTTPError:
            raise HTTPException(status_code=502, detail="Could not revoke the relay share")
    elif item.get("path"):
        item["path"].unlink(missing_ok=True)
    return {"ok": True}

@app.get("/d/{token}")
def download(token: str):
    with shares_lock:
        item = shares.get(token)
    if not item or item.get("remote") or not item.get("path") or not item["path"].is_file():
        raise HTTPException(status_code=404, detail="This share is not stored locally")
    return FileResponse(
        path=item["path"],
        filename=item["name"],
        media_type=item["mime"],
        content_disposition_type="attachment",
    )


@app.get("/health")
def health():
    return {"ok": True}


def run_server():
    config = uvicorn.Config(app, host="0.0.0.0", port=8765, log_level="warning", access_log=False)
    uvicorn.Server(config).run()


if __name__ == "__main__":
    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()
    for _ in range(50):
        try:
            with socket.create_connection(("127.0.0.1", 8765), timeout=0.25):
                break
        except OSError:
            time.sleep(0.15)
    webview.create_window(
        APP_NAME,
        "http://127.0.0.1:8765",
        width=1200,
        height=820,
        min_size=(920, 650),
        background_color="#090914",
    )
    webview.start()

"""Digital delivery API routes (master prompt §10).

Public, customer-facing endpoints (no admin auth): gallery metadata, password
unlock, photo listing and download — all enforcing expiry + password protection.
Plus admin endpoints to inspect galleries and drive the offline upload queue.

These endpoints are synchronous (the delivery store is plain SQLite); FastAPI
runs them in a threadpool so they never block the async event loop.
"""

from __future__ import annotations

from collections import defaultdict, deque
import html
import io
import os
import threading
import time
import zipfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from PIL import Image
from pydantic import BaseModel

from qr_engine import QRManager
from qr_engine.store import DeliveryStore
from storage_engine.cloud import LocalCloudProvider, base_url, get_cloud_provider
from storage_engine.upload_queue import UploadQueue
from api.auth import require_admin, require_operator

router = APIRouter()

_store = DeliveryStore()
_qr = QRManager(store=_store)
_queue = UploadQueue(store=_store)

# ── public gallery rate limiter (Master Prompt §9) ──────────────────────────
_rate_lock = threading.Lock()
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)


def reset_rate_limiter() -> None:
    with _rate_lock:
        _rate_buckets.clear()


def _enforce_rate_limit(request: Request) -> None:
    max_req = int(os.environ.get("GALLERY_RATE_LIMIT_MAX", "120") or "120")
    window_sec = float(os.environ.get("GALLERY_RATE_LIMIT_WINDOW_SECONDS", "60") or "60")
    if max_req <= 0:
        return
    ip = (request.client.host if request.client else None) or "unknown"
    now = time.monotonic()
    cutoff = now - window_sec
    with _rate_lock:
        bucket = _rate_buckets[ip]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= max_req:
            raise HTTPException(
                status_code=429,
                detail="Too many gallery requests; please wait and try again.",
            )
        bucket.append(now)


class UnlockRequest(BaseModel):
    password: Optional[str] = None


class SetPasswordRequest(BaseModel):
    password: Optional[str] = None


def _metadata(g) -> dict:
    return {
        "gallery_id": g.gallery_id,
        "share_code": g.share_code,
        "session_id": g.session_id,
        "title": g.title,
        "created_at": g.created_at.isoformat(),
        "expires_at": g.expires_at.isoformat() if g.expires_at else None,
        "is_expired": g.is_expired,
        "is_active": g.is_active,
        "password_protected": g.password_protected,
        "is_public": g.is_public,
        "photo_count": len(g.photo_paths),
        "customer_url": f"{base_url()}/g/{g.gallery_id}",
    }


def _require_access(gallery_id: str, token: Optional[str]):
    g = _qr.get_gallery(gallery_id)
    if g is None:
        raise HTTPException(status_code=404, detail="Gallery not found")
    if not g.is_active:
        raise HTTPException(status_code=410, detail="Gallery disabled")
    if g.is_expired:
        raise HTTPException(status_code=410, detail="Gallery expired")
    if not _qr.check_token_access(gallery_id, token):
        raise HTTPException(status_code=401, detail="Password required / invalid token")
    return g


# ── public: gallery metadata ────────────────────────────────────────────────

@router.get("/api/gallery/code/{share_code}")
def gallery_by_share_code(share_code: str, request: Request):
    _enforce_rate_limit(request)
    g = _qr.get_gallery_by_share_code(share_code)
    if g is None:
        raise HTTPException(status_code=404, detail="Gallery not found")
    return _metadata(g)


@router.get("/api/gallery/{gallery_id}")
def gallery_metadata(gallery_id: str, request: Request):
    _enforce_rate_limit(request)
    g = _qr.get_gallery(gallery_id)
    if g is None:
        raise HTTPException(status_code=404, detail="Gallery not found")
    return _metadata(g)


@router.get("/api/gallery/session/{session_id}")
def gallery_by_session(session_id: str, request: Request):
    _enforce_rate_limit(request)
    galleries = _qr.get_galleries_by_session(session_id)
    if not galleries:
        raise HTTPException(status_code=404, detail="No gallery for session")
    return _metadata(galleries[-1])


@router.post("/api/gallery/{gallery_id}/unlock")
def unlock_gallery(gallery_id: str, payload: UnlockRequest, request: Request):
    _enforce_rate_limit(request)
    g = _qr.get_gallery(gallery_id)
    if g is None:
        raise HTTPException(status_code=404, detail="Gallery not found")
    if not g.is_active or g.is_expired:
        raise HTTPException(status_code=410, detail="Gallery expired or disabled")
    token = _qr.unlock_gallery(gallery_id, payload.password)
    if token is None:
        raise HTTPException(status_code=401, detail="Incorrect password")
    return {"token": token, "expires_in": 3600}


@router.get("/api/gallery/{gallery_id}/photos")
def gallery_photos(
    gallery_id: str,
    request: Request,
    token: Optional[str] = Query(None),
):
    _enforce_rate_limit(request)
    g = _require_access(gallery_id, token)
    photos = []
    token_q = f"&token={token}" if token else ""
    token_only_q = f"?token={token}" if token else ""
    for i, path in enumerate(g.photo_paths):
        base = f"{base_url()}/api/gallery/{gallery_id}/download/{i}"
        orig_url = f"{base}?variant=original{token_q}"
        prev_url = f"{base}?variant=preview{token_q}"
        legacy_url = f"{base}{token_only_q}"
        photos.append({
            "index": i,
            "name": os.path.basename(path),
            "download_url": legacy_url,
            "original_url": orig_url,
            "preview_url": prev_url,
        })
    return {
        "gallery_id": gallery_id,
        "share_code": g.share_code,
        "expires_at": g.expires_at.isoformat() if g.expires_at else None,
        "download_all_url": f"{base_url()}/api/gallery/{gallery_id}/download-all{token_only_q}",
        "photos": photos,
    }


@router.get("/api/gallery/{gallery_id}/download-all")
def download_all_photos(
    gallery_id: str,
    request: Request,
    token: Optional[str] = Query(None),
):
    """Stream all session photos as a single ZIP archive (Master Prompt §9)."""
    _enforce_rate_limit(request)
    g = _require_access(gallery_id, token)
    buf = io.BytesIO()
    added = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, path in enumerate(g.photo_paths):
            if os.path.exists(path):
                ext = Path(path).suffix or ".jpg"
                zf.write(path, arcname=f"photo_{i + 1:02d}{ext}")
                added += 1
    if added == 0:
        raise HTTPException(status_code=404, detail="No photo files available")
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="xinoobie-{gallery_id}.zip"',
            "X-Delivery-Variant": "archive",
        },
    )


def _render_preview_bytes(photo_path: str, max_dim: int = 640) -> bytes:
    with Image.open(photo_path) as img:
        preview = img.convert("RGB")
        preview.thumbnail((max_dim, max_dim), Image.LANCZOS)
        buf = io.BytesIO()
        preview.save(buf, format="JPEG", quality=80)
        return buf.getvalue()


@router.get("/api/gallery/{gallery_id}/download/{index}")
def download_photo(
    gallery_id: str,
    index: int,
    request: Request,
    token: Optional[str] = Query(None),
    variant: str = Query("original", pattern="^(original|preview)$"),
):
    _enforce_rate_limit(request)
    g = _require_access(gallery_id, token)
    if index < 0 or index >= len(g.photo_paths):
        raise HTTPException(status_code=404, detail="Photo not found")
    path = g.photo_paths[index]
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Photo file missing")
    if variant == "preview":
        data = _render_preview_bytes(path)
        return Response(
            content=data,
            media_type="image/jpeg",
            headers={"X-Delivery-Variant": "preview"},
        )
    return FileResponse(
        path,
        filename=os.path.basename(path),
        headers={"X-Delivery-Variant": "original"},
    )


# ── public: responsive mobile Customer Gallery web page (Master Prompt §9) ──

def _render_mobile_gallery_html(g, token: Optional[str]) -> str:
    safe_title = html.escape(g.title or "Xinoobie Photobooth Gallery")
    safe_code = html.escape(g.share_code or g.gallery_id)
    safe_exp = html.escape(g.expires_at.strftime("%Y-%m-%d %H:%M UTC") if g.expires_at else "No expiration")
    has_access = _qr.check_token_access(g.gallery_id, token)
    tok_q = f"&token={html.escape(token)}" if token else ""
    tok_only = f"?token={html.escape(token)}" if token else ""

    if g.is_expired or not g.is_active:
        body_html = (
            '<div class="card notice"><h2>Galeri Kedaluwarsa</h2>'
            "<p>Tautan unduhan foto ini sudah tidak aktif.</p></div>"
        )
    elif not has_access:
        gid = html.escape(g.gallery_id)
        body_html = (
            '<div class="card">'
            "<h2>Masukkan PIN / Password Galeri</h2>"
            '<form id="unlockForm">'
            '<input id="pw" type="password" placeholder="Password galeri" required />'
            '<button type="submit" class="btn">Buka Galeri</button>'
            '<p id="err" class="err"></p>'
            "</form>"
            "<script>"
            "document.getElementById('unlockForm').addEventListener('submit',async(e)=>{"
            "e.preventDefault();"
            f"const r=await fetch('/api/gallery/{gid}/unlock',{{method:'POST',"
            "headers:{'Content-Type':'application/json'},"
            "body:JSON.stringify({password:document.getElementById('pw').value})});"
            "if(r.ok){const d=await r.json();location.search='?token='+encodeURIComponent(d.token);}"
            "else{document.getElementById('err').textContent='Password salah.';}"
            "});</script></div>"
        )
    else:
        gid = html.escape(g.gallery_id)
        cards = []
        for idx in range(len(g.photo_paths)):
            prev_u = f"/api/gallery/{gid}/download/{idx}?variant=preview{tok_q}"
            orig_u = f"/api/gallery/{gid}/download/{idx}?variant=original{tok_q}"
            cards.append(
                f'<div class="photo-card">'
                f'<img src="{prev_u}" alt="Foto {idx + 1}" loading="lazy" />'
                f'<a class="btn-sm" href="{orig_u}" download>Unduh Foto #{idx + 1}</a>'
                f"</div>"
            )
        dl_all = f"/api/gallery/{gid}/download-all{tok_only}"
        body_html = (
            f'<div class="actions"><a class="btn" href="{dl_all}" download>'
            f"Unduh Semua Foto ({len(g.photo_paths)} .ZIP)</a></div>"
            f'<div class="grid">{"".join(cards)}</div>'
        )

    return (
        "<!DOCTYPE html><html lang='id'><head><meta charset='utf-8'/>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'/>"
        f"<title>{safe_title}</title>"
        "<style>"
        "body{margin:0;font-family:system-ui,-apple-system,sans-serif;background:#0f172a;color:#f8fafc;}"
        ".wrap{max-width:720px;margin:0 auto;padding:20px 16px 40px;}"
        "header{text-align:center;margin-bottom:20px;}"
        "h1{margin:0 0 6px;font-size:1.4rem;} .meta{color:#94a3b8;font-size:0.88rem;}"
        ".badge{display:inline-block;background:#1e293b;border:1px solid #334155;"
        "padding:4px 10px;border-radius:999px;font-weight:700;letter-spacing:0.08em;margin-top:8px;}"
        ".actions{text-align:center;margin-bottom:20px;}"
        ".btn,.btn-sm{display:inline-block;background:#6366f1;color:#fff;text-decoration:none;"
        "border:none;border-radius:10px;padding:12px 20px;font-weight:600;cursor:pointer;}"
        ".btn-sm{display:block;text-align:center;padding:9px 12px;margin-top:8px;font-size:0.9rem;}"
        ".grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:14px;}"
        ".photo-card{background:#1e293b;border-radius:14px;padding:10px;}"
        ".photo-card img{width:100%;aspect-ratio:3/4;object-fit:cover;border-radius:8px;display:block;}"
        ".card{background:#1e293b;border-radius:14px;padding:24px;text-align:center;}"
        "input{width:100%;max-width:280px;padding:11px;border-radius:8px;border:1px solid #475569;"
        "background:#0f172a;color:#fff;margin:10px 0;box-sizing:border-box;}"
        ".err{color:#f87171;font-size:0.9rem;}"
        "</style></head><body><div class='wrap'>"
        f"<header><h1>{safe_title}</h1>"
        f"<div class='meta'>Berlaku hingga: {safe_exp}</div>"
        f"<div class='badge'>Kode: {safe_code}</div></header>"
        f"{body_html}</div></body></html>"
    )


@router.get("/g/{gallery_id}", response_class=HTMLResponse)
def customer_mobile_gallery(
    gallery_id: str,
    request: Request,
    token: Optional[str] = Query(None),
):
    _enforce_rate_limit(request)
    g = _qr.get_gallery(gallery_id)
    if g is None:
        raise HTTPException(status_code=404, detail="Gallery not found")
    return HTMLResponse(content=_render_mobile_gallery_html(g, token))


@router.get("/g/code/{share_code}", response_class=HTMLResponse)
def customer_mobile_gallery_by_code(
    share_code: str,
    request: Request,
    token: Optional[str] = Query(None),
):
    _enforce_rate_limit(request)
    g = _qr.get_gallery_by_share_code(share_code)
    if g is None:
        raise HTTPException(status_code=404, detail="Gallery not found")
    return HTMLResponse(content=_render_mobile_gallery_html(g, token))


# ── public: locally-served "cloud" files ────────────────────────────────────

@router.get("/api/cloud/{key:path}")
def serve_cloud_file(key: str):
    provider = LocalCloudProvider()
    path = provider.local_path_for(key)
    # Prevent path traversal (including sibling-prefix bypasses) outside cloud root.
    root = provider.root.resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise HTTPException(status_code=403, detail="Forbidden")
    if not resolved.exists():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(str(resolved), filename=resolved.name)


# ── admin: galleries + upload queue ─────────────────────────────────────────

@router.get("/api/galleries", dependencies=[Depends(require_operator)])
def list_galleries():
    return [_metadata(g) for g in
            (_qr._from_record(r) for r in _store.all_galleries())]


@router.post("/api/gallery/{gallery_id}/password", dependencies=[Depends(require_admin)])
def set_gallery_password(gallery_id: str, payload: SetPasswordRequest):
    if not _qr.set_gallery_password(gallery_id, payload.password):
        raise HTTPException(status_code=404, detail="Gallery not found")
    return {"ok": True}


@router.post("/api/gallery/{gallery_id}/deactivate", dependencies=[Depends(require_admin)])
def deactivate_gallery(gallery_id: str):
    if not _qr.deactivate_gallery(gallery_id):
        raise HTTPException(status_code=404, detail="Gallery not found")
    return {"ok": True}


@router.get("/api/upload-queue", dependencies=[Depends(require_operator)])
def upload_queue_status():
    return {"stats": _queue.stats(), "items": _store.queue_items()}


@router.post("/api/upload-queue/process", dependencies=[Depends(require_admin)])
def process_upload_queue(drain_all: bool = False):
    return _queue.process_pending(provider=get_cloud_provider(), drain_all=drain_all)


@router.post("/api/upload-queue/retry", dependencies=[Depends(require_admin)])
def retry_upload_queue():
    return {"reset": _queue.retry_failed()}

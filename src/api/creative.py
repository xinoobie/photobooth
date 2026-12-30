"""Creative Assets API: frames, filters, and layouts management (Phase 8).

Read endpoints require ``require_operator``; create/update endpoints require
``require_creative`` (owner, admin, or creative_operator) and emit audit logs.
All asset paths are validated against path traversal.
"""

from __future__ import annotations

import base64
import io
import json
import re
import uuid
from pathlib import Path
from typing import AsyncIterator, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from PIL import Image
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.audit_logger import record_audit
from api.auth import require_creative, require_operator
from app_core.config import Config
from database.database import get_db
from database.models import Filter, Frame, Layout

router = APIRouter(prefix="/api/creative", tags=["creative"])

_ALLOWED_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


async def _session() -> AsyncIterator[AsyncSession]:
    async for session in get_db().get_session():
        yield session


def _validate_asset_path(raw_path: str) -> str:
    cleaned = (raw_path or "").strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="Asset image_path is required")
    if ".." in Path(cleaned).parts or cleaned.startswith(("/", "\\")):
        raise HTTPException(
            status_code=400, detail="Asset path must be relative without path traversal"
        )
    if Path(cleaned).suffix.lower() not in _ALLOWED_IMAGE_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported asset image extension (allowed: {sorted(_ALLOWED_IMAGE_EXTS)})",
        )
    return cleaned


class FrameCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: Optional[str] = None
    image_path: str = Field(..., min_length=1, max_length=512)
    category: Optional[str] = None
    is_enabled: bool = True
    price: Optional[float] = Field(default=0.0, ge=0)
    sort_order: int = 0


class FrameUploadPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    filename: str = Field(..., min_length=1, max_length=255)
    content_base64: str = Field(..., min_length=8)
    description: Optional[str] = None
    category: Optional[str] = "studio"
    is_enabled: bool = True
    price: Optional[float] = Field(default=0.0, ge=0)
    sort_order: int = 0


class FrameUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=128)
    description: Optional[str] = None
    image_path: Optional[str] = None
    category: Optional[str] = None
    is_enabled: Optional[bool] = None
    price: Optional[float] = Field(None, ge=0)
    sort_order: Optional[int] = None


class FilterCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    key: str = Field(..., min_length=1, max_length=64)
    description: Optional[str] = None
    parameters: dict = Field(default_factory=dict)
    is_enabled: bool = True
    order_index: int = 0


class FilterUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=128)
    description: Optional[str] = None
    parameters: Optional[dict] = None
    is_enabled: Optional[bool] = None
    order_index: Optional[int] = None


class LayoutCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    description: Optional[str] = None
    type: str = Field(..., pattern="^(strip|single|grid|custom)$")
    width: int = Field(..., ge=64, le=8192)
    height: int = Field(..., ge=64, le=8192)
    photo_count: int = Field(..., ge=1, le=16)
    is_enabled: bool = True
    config: dict = Field(default_factory=dict)


@router.get("/frames", dependencies=[Depends(require_operator)])
async def list_frames(
    enabled_only: bool = False,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(_session),
):
    stmt = select(Frame)
    if enabled_only:
        stmt = stmt.where(Frame.is_enabled)
    rows = (
        await session.execute(
            stmt.order_by(Frame.sort_order, Frame.id).offset(offset).limit(limit)
        )
    ).scalars().all()
    return [
        {
            "id": r.id,
            "name": r.name,
            "description": r.description,
            "image_path": r.image_path,
            "category": r.category,
            "is_enabled": r.is_enabled,
            "price": r.price,
            "sort_order": r.sort_order,
        }
        for r in rows
    ]


@router.post("/frames/upload")
async def upload_frame(
    payload: FrameUploadPayload,
    request: Request,
    actor: dict = Depends(require_creative),
    session: AsyncSession = Depends(_session),
):
    """Upload a real PNG/JPG/WebP frame image file (base64) and register it in DB."""
    orig_name = Path(payload.filename).name
    ext = Path(orig_name).suffix.lower()
    if ext not in _ALLOWED_IMAGE_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported frame image extension (allowed: {sorted(_ALLOWED_IMAGE_EXTS)})",
        )

    b64_data = payload.content_base64.strip()
    if "," in b64_data and b64_data.lower().startswith("data:"):
        b64_data = b64_data.split(",", 1)[1]
    try:
        raw = base64.b64decode(b64_data, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid base64 image payload")

    if not raw or len(raw) > _MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Image file must be between 1 byte and {_MAX_UPLOAD_BYTES // (1024 * 1024)} MB",
        )

    # Verify image bytes actually decode as a valid raster image (blocks spoofed payloads).
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.verify()
    except Exception:
        raise HTTPException(status_code=400, detail="Uploaded file is not a valid image")

    stem = re.sub(r"[^a-zA-Z0-9_-]+", "_", Path(orig_name).stem).strip("_") or "frame"
    safe_filename = f"{stem[:48]}_{uuid.uuid4().hex[:8]}{ext}"
    frames_dir = Path(Config.instance().data_dir) / "assets" / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    dest = (frames_dir / safe_filename).resolve()
    if not dest.is_relative_to(frames_dir.resolve()):
        raise HTTPException(status_code=400, detail="Invalid destination path")
    dest.write_bytes(raw)

    rel_path = f"frames/{safe_filename}"
    frame = Frame(
        name=payload.name.strip(),
        description=payload.description,
        image_path=rel_path,
        category=payload.category,
        is_enabled=payload.is_enabled,
        price=payload.price,
        sort_order=payload.sort_order,
    )
    session.add(frame)
    await session.flush()
    await record_audit(
        session,
        action="creative.frame_uploaded",
        user_id=actor["id"],
        target_type="frame",
        target_id=frame.id,
        after={"name": frame.name, "image_path": rel_path, "size_bytes": len(raw)},
        request=request,
    )
    await session.commit()
    await session.refresh(frame)
    return {
        "id": frame.id,
        "name": frame.name,
        "image_path": frame.image_path,
        "category": frame.category,
        "is_enabled": frame.is_enabled,
        "size_bytes": len(raw),
    }


@router.post("/frames")
async def create_frame(
    payload: FrameCreate,
    request: Request,
    actor: dict = Depends(require_creative),
    session: AsyncSession = Depends(_session),
):
    safe_path = _validate_asset_path(payload.image_path)
    frame = Frame(
        name=payload.name,
        description=payload.description,
        image_path=safe_path,
        category=payload.category,
        is_enabled=payload.is_enabled,
        price=payload.price,
        sort_order=payload.sort_order,
    )
    session.add(frame)
    await session.flush()
    await record_audit(
        session,
        action="creative.frame_created",
        user_id=actor["id"],
        target_type="frame",
        target_id=frame.id,
        after={"name": frame.name, "image_path": safe_path},
        request=request,
    )
    await session.commit()
    await session.refresh(frame)
    return {"id": frame.id, "name": frame.name, "image_path": frame.image_path, "is_enabled": frame.is_enabled}


@router.put("/frames/{frame_id}")
async def update_frame(
    frame_id: int,
    payload: FrameUpdate,
    request: Request,
    actor: dict = Depends(require_creative),
    session: AsyncSession = Depends(_session),
):
    frame = (
        await session.execute(select(Frame).where(Frame.id == frame_id))
    ).scalars().first()
    if frame is None:
        raise HTTPException(status_code=404, detail="Frame not found")
    changes = payload.model_dump(exclude_unset=True)
    if "image_path" in changes and changes["image_path"] is not None:
        changes["image_path"] = _validate_asset_path(changes["image_path"])
    before = {k: getattr(frame, k, None) for k in changes}
    for k, v in changes.items():
        setattr(frame, k, v)
    await record_audit(
        session,
        action="creative.frame_updated",
        user_id=actor["id"],
        target_type="frame",
        target_id=frame.id,
        before=before,
        after=changes,
        request=request,
    )
    await session.commit()
    await session.refresh(frame)
    return {"id": frame.id, "name": frame.name, "image_path": frame.image_path, "is_enabled": frame.is_enabled}


@router.get("/filters/catalog", dependencies=[Depends(require_operator)])
async def filter_engine_catalog():
    """Return all built-in algorithmic filters available in the image engine."""
    from image_processing_engine.filters import FILTER_REGISTRY, REQUIRED_MASTER_FILTERS

    required = set(REQUIRED_MASTER_FILTERS)
    return [
        {
            "name": name,
            "key": name.lower().replace(" ", "_").replace("&", "and"),
            "required_master": name in required,
            "default_intensity": 1.0,
        }
        for name in FILTER_REGISTRY
    ]


@router.get("/filters", dependencies=[Depends(require_operator)])
async def list_filters(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(_session),
):
    rows = (
        await session.execute(
            select(Filter).order_by(Filter.order_index, Filter.id).offset(offset).limit(limit)
        )
    ).scalars().all()
    out = []
    for r in rows:
        try:
            params = json.loads(r.parameters) if isinstance(r.parameters, str) and r.parameters else {}
        except ValueError:
            params = {}
        out.append(
            {
                "id": r.id,
                "name": r.name,
                "key": r.key,
                "description": r.description,
                "parameters": params,
                "is_enabled": r.is_enabled,
                "order_index": r.order_index,
            }
        )
    return out


@router.put("/filters/{filter_id}")
async def update_filter(
    filter_id: int,
    payload: FilterUpdate,
    request: Request,
    actor: dict = Depends(require_creative),
    session: AsyncSession = Depends(_session),
):
    flt = (
        await session.execute(select(Filter).where(Filter.id == filter_id))
    ).scalars().first()
    if flt is None:
        raise HTTPException(status_code=404, detail="Filter not found")
    changes = payload.model_dump(exclude_unset=True)
    before = {k: getattr(flt, k, None) for k in changes}
    for k, v in changes.items():
        if k == "parameters" and isinstance(v, dict):
            setattr(flt, k, json.dumps(v))
        else:
            setattr(flt, k, v)
    await record_audit(
        session,
        action="creative.filter_updated",
        user_id=actor["id"],
        target_type="filter",
        target_id=flt.id,
        before=before,
        after=changes,
        request=request,
    )
    await session.commit()
    await session.refresh(flt)
    return {"id": flt.id, "name": flt.name, "key": flt.key, "is_enabled": flt.is_enabled}


@router.post("/filters")
async def create_filter(
    payload: FilterCreate,
    request: Request,
    actor: dict = Depends(require_creative),
    session: AsyncSession = Depends(_session),
):
    flt = Filter(
        name=payload.name,
        key=payload.key,
        description=payload.description,
        parameters=json.dumps(payload.parameters),
        is_enabled=payload.is_enabled,
        order_index=payload.order_index,
    )
    session.add(flt)
    await session.flush()
    await record_audit(
        session,
        action="creative.filter_created",
        user_id=actor["id"],
        target_type="filter",
        target_id=flt.id,
        after={"name": flt.name, "key": flt.key},
        request=request,
    )
    await session.commit()
    await session.refresh(flt)
    return {"id": flt.id, "name": flt.name, "key": flt.key, "is_enabled": flt.is_enabled}


@router.get("/layouts", dependencies=[Depends(require_operator)])
async def list_layouts(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(_session),
):
    rows = (
        await session.execute(
            select(Layout).order_by(Layout.id).offset(offset).limit(limit)
        )
    ).scalars().all()
    return [
        {
            "id": r.id,
            "name": r.name,
            "type": r.type,
            "width": r.width,
            "height": r.height,
            "photo_count": r.photo_count,
            "is_enabled": r.is_enabled,
        }
        for r in rows
    ]


@router.post("/layouts")
async def create_layout(
    payload: LayoutCreate,
    request: Request,
    actor: dict = Depends(require_creative),
    session: AsyncSession = Depends(_session),
):
    layout = Layout(
        name=payload.name,
        description=payload.description,
        type=payload.type,
        width=payload.width,
        height=payload.height,
        photo_count=payload.photo_count,
        is_enabled=payload.is_enabled,
        config=json.dumps(payload.config),
    )
    session.add(layout)
    await session.flush()
    await record_audit(
        session,
        action="creative.layout_created",
        user_id=actor["id"],
        target_type="layout",
        target_id=layout.id,
        after={"name": layout.name, "type": layout.type, "photo_count": layout.photo_count},
        request=request,
    )
    await session.commit()
    await session.refresh(layout)
    return {
        "id": layout.id,
        "name": layout.name,
        "type": layout.type,
        "width": layout.width,
        "height": layout.height,
        "photo_count": layout.photo_count,
    }

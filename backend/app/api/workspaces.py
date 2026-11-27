"""Workspace configuration, branding, and embed key endpoints."""

from __future__ import annotations

import re
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session

from app.auth.security import (
    generate_embed_key,
    get_current_admin,
    resolve_public_workspace,
)
from app.chat.llm import resolve_llm_provider
from app.config import settings
from app.db.models import AdminUser, Document, Workspace
from app.db.session import get_db
from app.retrieval.embeddings import resolve_embed_provider

router = APIRouter(tags=["workspaces"])

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")


def _validate_hex_color(value: str) -> str:
    cleaned = value.strip()
    if not _HEX_COLOR_RE.match(cleaned):
        raise ValueError("primary_color must be a valid hex color such as #2563eb")
    return cleaned


class WorkspaceCreate(BaseModel):
    name: str
    slug: Optional[str] = None
    bot_name: str = "KA Assistant"
    greeting: str = "Hi! Ask me anything about our uploaded Knowledge Articles."
    primary_color: str = "#2563eb"
    allowed_origins: List[str] = ["*"]

    @field_validator("primary_color")
    @classmethod
    def check_color(cls, v: str) -> str:
        return _validate_hex_color(v)


class WorkspaceUpdate(BaseModel):
    name: Optional[str] = None
    bot_name: Optional[str] = None
    greeting: Optional[str] = None
    primary_color: Optional[str] = None
    allowed_origins: Optional[List[str]] = None
    system_prompt_override: Optional[str] = None

    @field_validator("primary_color")
    @classmethod
    def check_color(cls, v: Optional[str]) -> Optional[str]:
        return _validate_hex_color(v) if v is not None else None


def _serialize_workspace(ws: Workspace, db: Session, *, include_embed_key: bool = True) -> dict:
    doc_count = (
        db.query(Document)
        .filter(
            Document.workspace_id == ws.id,
            Document.is_active.is_(True),
            Document.status == "indexed",
        )
        .count()
    )
    data = {
        "id": ws.id,
        "name": ws.name,
        "slug": ws.slug,
        "bot_name": ws.bot_name,
        "greeting": ws.greeting,
        "primary_color": ws.primary_color,
        "allowed_origins": ws.allowed_origins_json or ["*"],
        "system_prompt_override": ws.system_prompt_override,
        "active_document_count": doc_count,
        "created_at": ws.created_at.isoformat(),
    }
    if include_embed_key:
        data["embed_key"] = ws.embed_key
    return data


@router.get("/api/v1/workspaces/public")
def get_public_workspace_config(
    bot_key: Optional[str] = Query(default=None),
    x_bot_key: Optional[str] = Header(default=None),
    ws: Workspace = Depends(resolve_public_workspace),
    db: Session = Depends(get_db),
):
    # Only return embed_key if caller already proved possession of it or accessed the single default workspace
    caller_key = (x_bot_key or bot_key or "").strip()
    expose_key = bool(caller_key and caller_key == ws.embed_key) or (
        ws.slug == settings.default_workspace_slug
    )
    data = _serialize_workspace(ws, db, include_embed_key=expose_key)
    data.pop("system_prompt_override", None)
    data["llm_provider"] = resolve_llm_provider()
    data["embed_provider"] = resolve_embed_provider()
    return data


@router.get("/api/v1/admin/workspaces")
def list_workspaces(
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    workspaces = db.query(Workspace).order_by(Workspace.id.asc()).all()
    return [_serialize_workspace(ws, db) for ws in workspaces]


@router.post("/api/v1/admin/workspaces")
def create_workspace(
    payload: WorkspaceCreate,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    raw_slug = payload.slug or payload.name
    slug = re.sub(r"[^a-z0-9-]+", "-", raw_slug.lower()).strip("-") or "workspace"
    if db.query(Workspace).filter(Workspace.slug == slug).first():
        raise HTTPException(status_code=409, detail=f"Workspace slug '{slug}' already exists")

    ws = Workspace(
        name=payload.name.strip(),
        slug=slug,
        bot_name=payload.bot_name.strip(),
        greeting=payload.greeting.strip(),
        primary_color=payload.primary_color.strip(),
        embed_key=generate_embed_key(),
        allowed_origins_json=payload.allowed_origins or ["*"],
    )
    db.add(ws)
    db.commit()
    db.refresh(ws)
    return _serialize_workspace(ws, db)


@router.patch("/api/v1/admin/workspaces/{ws_id}")
def update_workspace(
    ws_id: int,
    payload: WorkspaceUpdate,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    ws = db.get(Workspace, ws_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    if payload.name is not None:
        ws.name = payload.name.strip()
    if payload.bot_name is not None:
        ws.bot_name = payload.bot_name.strip()
    if payload.greeting is not None:
        ws.greeting = payload.greeting.strip()
    if payload.primary_color is not None:
        ws.primary_color = payload.primary_color.strip()
    if payload.allowed_origins is not None:
        ws.allowed_origins_json = payload.allowed_origins
    if payload.system_prompt_override is not None:
        ws.system_prompt_override = payload.system_prompt_override
    db.commit()
    db.refresh(ws)
    return _serialize_workspace(ws, db)


@router.post("/api/v1/admin/workspaces/{ws_id}/rotate-key")
def rotate_embed_key(
    ws_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    ws = db.get(Workspace, ws_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    ws.embed_key = generate_embed_key()
    db.commit()
    db.refresh(ws)
    return _serialize_workspace(ws, db)

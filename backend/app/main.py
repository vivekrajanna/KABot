"""FastAPI application entrypoint serving API, Admin Portal, Standalone Chat, and Widget."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api import analytics, auth, chat, documents, feedback, pages, workspaces
from app.auth.security import verify_password
from app.chat.llm import resolve_llm_provider
from app.config import settings
from app.db.bootstrap import seed_initial_data
from app.db.models import AdminUser, Workspace
from app.db.session import SessionLocal, init_db
from app.ingestion.worker import IngestionWorkerManager
from app.retrieval.embeddings import resolve_embed_provider

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ka-bot.main")

worker_manager: Optional[IngestionWorkerManager] = None


def _warn_insecure_defaults(db) -> None:
    if settings.jwt_secret.startswith("change-me"):
        logger.warning(
            "SECURITY WARNING: Default JWT_SECRET is active. Set a strong JWT_SECRET in .env before production use."
        )
    default_admin = (
        db.query(AdminUser)
        .filter(AdminUser.email == settings.default_admin_email)
        .first()
    )
    if default_admin and verify_password("admin123", default_admin.password_hash):
        logger.warning(
            "SECURITY WARNING: Default admin password ('admin123') is active for %s. "
            "Change it via /api/v1/auth/change-password before exposing KA Bot.",
            default_admin.email,
        )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global worker_manager
    settings.ensure_dirs()
    init_db()
    db = SessionLocal()
    try:
        seed_initial_data(db)
        _warn_insecure_defaults(db)
    finally:
        db.close()

    if settings.enable_background_worker:
        worker_manager = IngestionWorkerManager(concurrency=settings.parse_concurrency)
        worker_manager.start()

    yield

    if worker_manager:
        await worker_manager.stop()
        worker_manager = None


app = FastAPI(
    title=settings.app_name,
    version=__version__,
    description=(
        "Open-source Knowledge Article (KA) PDF parsing and employee chatbot platform "
        "powered by LiteParse + OCRia-nano-1."
    ),
    lifespan=lifespan,
)

# Preflight CORS headers; per-workspace allowed_origins_json is strictly enforced
# in resolve_public_workspace() and pages.py for all cross-origin requests.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Bot-Key"],
)

app.include_router(auth.router)
app.include_router(workspaces.router)
app.include_router(documents.router)
app.include_router(pages.router)
app.include_router(chat.router)
app.include_router(feedback.router)
app.include_router(analytics.router)


@app.get("/api/v1/health")
def health():
    return {
        "status": "ok",
        "version": __version__,
        "ocr_backend": settings.ocr_backend,
        "llm_provider": resolve_llm_provider(),
        "embed_provider": resolve_embed_provider(),
    }


def _find_frontend_dist() -> Optional[Path]:
    if settings.frontend_dist_dir and settings.frontend_dist_dir.exists():
        return settings.frontend_dist_dir
    candidates = [
        Path(__file__).resolve().parents[2] / "static",
        Path(__file__).resolve().parents[3] / "frontend" / "dist",
    ]
    for c in candidates:
        if c.exists() and (c / "index.html").exists():
            return c
    return None


@app.get("/widget.js")
def serve_widget_js():
    dist = _find_frontend_dist()
    if dist and (dist / "widget.js").exists():
        return FileResponse(
            dist / "widget.js",
            media_type="application/javascript",
            headers={"Cache-Control": "public, max-age=300"},
        )
    raise HTTPException(status_code=404, detail="widget.js not built; run frontend build or Docker.")


_dist = _find_frontend_dist()
if _dist and (_dist / "assets").exists():
    app.mount("/assets", StaticFiles(directory=_dist / "assets"), name="assets")


def _build_embed_csp_headers(request: Request) -> dict[str, str]:
    """Emit Content-Security-Policy frame-ancestors based on workspace allowed_origins."""
    key = (request.query_params.get("key") or request.query_params.get("bot_key") or "").strip()
    db = SessionLocal()
    try:
        ws = (
            db.query(Workspace).filter(Workspace.embed_key == key).first()
            if key
            else db.query(Workspace).filter(Workspace.slug == settings.default_workspace_slug).first()
        )
        if not ws:
            return {"Content-Security-Policy": "frame-ancestors 'self'"}
        allowed = [o.strip() for o in (ws.allowed_origins_json or []) if o and o.strip()]
        if not allowed or "*" in allowed:
            return {}
        sanitized = []
        for origin in allowed:
            parsed = urlparse(origin)
            if parsed.scheme in ("http", "https") and parsed.netloc:
                sanitized.append(f"{parsed.scheme}://{parsed.netloc}")
        ancestors = " ".join(["'self'", *sanitized])
        return {"Content-Security-Policy": f"frame-ancestors {ancestors}"}
    finally:
        db.close()


@app.get("/{full_path:path}", include_in_schema=False)
def serve_spa(full_path: str, request: Request):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")
    dist = _find_frontend_dist()
    if dist and (dist / "index.html").exists():
        dist_root = dist.resolve()
        rel_path = full_path.lstrip("/")
        if rel_path:
            candidate = (dist_root / rel_path).resolve()
            if candidate.is_relative_to(dist_root) and candidate.is_file():
                return FileResponse(candidate)
        headers = _build_embed_csp_headers(request) if rel_path.startswith("embed") else {}
        return FileResponse(dist_root / "index.html", headers=headers)
    return HTMLResponse(
        "<h2>KA Bot API is running</h2>"
        "<p>API docs: <a href='/docs'>/docs</a>. Build the frontend (or run via Docker) "
        "to serve the Admin Portal, Standalone Chat, and Widget UI.</p>"
    )

"""Lazy PDF page screenshot rendering and inline source PDF serving."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.auth.security import enforce_allowed_origin, get_admin_from_token
from app.config import settings
from app.db.models import Document, DocumentPage, Workspace
from app.db.session import get_db
from app.ingestion.parser import render_page_screenshot

router = APIRouter(prefix="/api/v1/pages", tags=["pages"])


def _authorize_document_access(
    request: Request,
    doc: Document,
    *,
    bot_key: Optional[str],
    x_bot_key: Optional[str],
    authorization: Optional[str],
    db: Session,
) -> bool:
    # Admin auth strictly via Authorization header (never query string to prevent JWT log leaks)
    if authorization and authorization.lower().startswith("bearer "):
        jwt_token = authorization.split(" ", 1)[1].strip()
        if get_admin_from_token(jwt_token, db):
            return True

    key = (x_bot_key or bot_key or "").strip()
    if key:
        ws = db.query(Workspace).filter(Workspace.embed_key == key).first()
        if ws and ws.id == doc.workspace_id and doc.is_active:
            enforce_allowed_origin(ws, request)
            return True

    return False


@router.get("/{doc_id}/file")
def get_document_pdf(
    doc_id: int,
    request: Request,
    bot_key: Optional[str] = Query(default=None),
    x_bot_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """Serve the original source PDF inline so employees can open citations directly at #page=N."""
    doc = db.get(Document, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    if not _authorize_document_access(
        request, doc, bot_key=bot_key, x_bot_key=x_bot_key, authorization=authorization, db=db
    ):
        raise HTTPException(status_code=401, detail="Unauthorized to view document")

    pdf_path = Path(doc.file_path)
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="Source PDF file no longer exists on disk")

    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=doc.filename,
        content_disposition_type="inline",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/{doc_id}/{page_num}/image")
def get_page_image(
    doc_id: int,
    page_num: int,
    request: Request,
    bot_key: Optional[str] = Query(default=None),
    x_bot_key: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    doc = db.get(Document, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    if not _authorize_document_access(
        request, doc, bot_key=bot_key, x_bot_key=x_bot_key, authorization=authorization, db=db
    ):
        raise HTTPException(status_code=401, detail="Unauthorized to view document page")

    if page_num < 1 or (doc.page_count > 0 and page_num > doc.page_count):
        raise HTTPException(status_code=404, detail=f"Page {page_num} out of range")

    pdf_path = Path(doc.file_path)
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="Source PDF file no longer exists on disk")

    out_path = settings.screenshots_dir / str(doc.id) / f"page_{page_num}.png"
    password = (doc.parse_config_json or {}).get("password") or None
    try:
        rendered = render_page_screenshot(pdf_path, page_num, out_path, password=password)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=f"Could not render page {page_num}: {exc}") from exc

    page_row = (
        db.query(DocumentPage)
        .filter(DocumentPage.document_id == doc.id, DocumentPage.page_num == page_num)
        .first()
    )
    if page_row and not page_row.screenshot_path:
        page_row.screenshot_path = str(rendered)
        db.commit()

    return FileResponse(
        path=rendered,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=3600"},
    )

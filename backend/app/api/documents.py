"""Admin document upload (single PDF or bulk ZIP), batch tracking, parse editing, and cascade delete."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth.security import get_current_admin
from app.db.models import (
    AdminUser,
    Chunk,
    Document,
    DocumentPage,
    IngestionBatch,
    IngestionJob,
    Workspace,
)
from app.db.session import get_db
from app.ingestion.zip_handler import delete_document_files, enqueue_uploaded_file
from app.retrieval.embeddings import embed_query_sync, pack_vector

router = APIRouter(prefix="/api/v1/admin", tags=["documents"])


class DocumentUpdate(BaseModel):
    is_active: Optional[bool] = None
    tags: Optional[List[str]] = None
    parse_config: Optional[Dict[str, Any]] = None


class ChunkUpdate(BaseModel):
    content: str
    section_heading: Optional[str] = None


def _serialize_document(doc: Document, chunk_count: Optional[int] = None) -> dict:
    raw_cfg = dict(doc.parse_config_json or {})
    parse_warnings = list(raw_cfg.pop("_parse_warnings", []) or [])
    return {
        "id": doc.id,
        "workspace_id": doc.workspace_id,
        "batch_id": doc.batch_id,
        "filename": doc.filename,
        "sha256": doc.sha256,
        "tags": doc.tags_json or [],
        "status": doc.status,
        "error_message": doc.error_message,
        "page_count": doc.page_count,
        "chunk_count": chunk_count,
        "is_active": doc.is_active,
        "parse_config": raw_cfg,
        "parse_warnings": parse_warnings,
        "needs_review": len(parse_warnings) > 0,
        "parse_duration_ms": doc.parse_duration_ms,
        "created_at": doc.created_at.isoformat(),
        "updated_at": doc.updated_at.isoformat(),
    }


def _serialize_batch(batch: IngestionBatch) -> dict:
    return {
        "id": batch.id,
        "workspace_id": batch.workspace_id,
        "source_filename": batch.source_filename,
        "total_files": batch.total_files,
        "queued_count": batch.queued_count,
        "indexed_count": batch.indexed_count,
        "duplicate_count": batch.duplicate_count,
        "skipped_count": batch.skipped_count,
        "failed_count": batch.failed_count,
        "skipped_files": batch.skipped_files_json or [],
        "created_at": batch.created_at.isoformat(),
    }


@router.post("/workspaces/{ws_id}/upload")
def upload_pdf_or_zip(
    ws_id: int,
    file: UploadFile = File(...),
    tags: Optional[str] = Form(default=None),
    dpi: Optional[float] = Form(default=None),
    table_model: Optional[str] = Form(default=None),
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    ws = db.get(Workspace, ws_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")

    tag_list = [t.strip() for t in (tags or "").split(",") if t.strip()]
    parse_config: Dict[str, Any] = {}
    if dpi is not None:
        parse_config["dpi"] = dpi
    if table_model is not None:
        parse_config["table_model"] = table_model

    return enqueue_uploaded_file(
        db, ws, file, tags=tag_list, parse_config=parse_config
    )


@router.get("/workspaces/{ws_id}/batches")
def list_batches(
    ws_id: int,
    limit: int = Query(default=20, le=100),
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    batches = (
        db.query(IngestionBatch)
        .filter(IngestionBatch.workspace_id == ws_id)
        .order_by(IngestionBatch.id.desc())
        .limit(limit)
        .all()
    )
    return [_serialize_batch(b) for b in batches]


@router.get("/batches/{batch_id}")
def get_batch_detail(
    batch_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    batch = db.get(IngestionBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    docs = (
        db.query(Document)
        .filter(Document.batch_id == batch_id)
        .order_by(Document.id.asc())
        .all()
    )
    payload = _serialize_batch(batch)
    payload["documents"] = [_serialize_document(d) for d in docs]
    return payload


@router.post("/batches/{batch_id}/retry-failed")
def retry_failed_batch_jobs(
    batch_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    batch = db.get(IngestionBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    failed_docs = (
        db.query(Document)
        .filter(Document.batch_id == batch_id, Document.status == "failed")
        .all()
    )
    retried = 0
    for doc in failed_docs:
        doc.status = "queued"
        doc.error_message = None
        job = db.query(IngestionJob).filter(IngestionJob.document_id == doc.id).first()
        if job:
            job.status = "queued"
            job.error_message = None
        else:
            db.add(IngestionJob(document_id=doc.id, status="queued"))
        retried += 1
    batch.failed_count = 0
    batch.queued_count += retried
    db.commit()
    return {"batch_id": batch_id, "retried": retried}


@router.post("/batches/{batch_id}/cancel")
def cancel_queued_batch_jobs(
    batch_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    batch = db.get(IngestionBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    docs = (
        db.query(Document)
        .filter(Document.batch_id == batch_id, Document.status == "queued")
        .all()
    )
    cancelled = 0
    for doc in docs:
        doc.status = "failed"
        doc.error_message = "Cancelled by admin"
        job = db.query(IngestionJob).filter(IngestionJob.document_id == doc.id).first()
        if job and job.status == "queued":
            job.status = "cancelled"
        cancelled += 1
    batch.queued_count = max(0, batch.queued_count - cancelled)
    batch.failed_count += cancelled
    db.commit()
    return {"batch_id": batch_id, "cancelled": cancelled}


@router.delete("/batches/{batch_id}")
def delete_batch(
    batch_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    batch = db.get(IngestionBatch, batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="Batch not found")
    docs = db.query(Document).filter(Document.batch_id == batch_id).all()
    docs_to_clean = list(docs)
    for doc in docs:
        db.delete(doc)
    db.delete(batch)
    db.commit()
    for doc in docs_to_clean:
        delete_document_files(doc)
    return {"deleted_batch_id": batch_id, "deleted_documents": len(docs_to_clean)}


@router.get("/workspaces/{ws_id}/documents")
def list_documents(
    ws_id: int,
    status: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    q = db.query(Document).filter(Document.workspace_id == ws_id)
    if status:
        q = q.filter(Document.status == status)
    if search:
        q = q.filter(Document.filename.ilike(f"%{search.strip()}%"))
    docs = q.order_by(Document.id.desc()).all()

    doc_ids = [d.id for d in docs]
    chunk_counts: Dict[int, int] = {}
    if doc_ids:
        rows = (
            db.query(Chunk.document_id, func.count(Chunk.id))
            .filter(Chunk.document_id.in_(doc_ids))
            .group_by(Chunk.document_id)
            .all()
        )
        chunk_counts = {int(did): int(cnt) for did, cnt in rows}

    return [_serialize_document(doc, chunk_count=chunk_counts.get(doc.id, 0)) for doc in docs]


@router.get("/documents/{doc_id}")
def get_document_detail(
    doc_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    doc = db.get(Document, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    pages = (
        db.query(DocumentPage)
        .filter(DocumentPage.document_id == doc_id)
        .order_by(DocumentPage.page_num.asc())
        .all()
    )
    chunks = (
        db.query(Chunk)
        .filter(Chunk.document_id == doc_id)
        .order_by(Chunk.page_num.asc(), Chunk.chunk_index.asc())
        .all()
    )
    data = _serialize_document(doc, chunk_count=len(chunks))
    data["pages"] = [
        {
            "id": p.id,
            "page_num": p.page_num,
            "width": p.width,
            "height": p.height,
            "needs_ocr": p.needs_ocr,
            "markdown": p.markdown,
            "page_image_url": f"/api/v1/pages/{doc.id}/{p.page_num}/image",
        }
        for p in pages
    ]
    data["chunks"] = [
        {
            "id": c.id,
            "page_num": c.page_num,
            "chunk_index": c.chunk_index,
            "section_heading": c.section_heading,
            "block_type": c.block_type,
            "content": c.content,
            "bbox": c.bbox_json,
            "is_admin_edited": c.is_admin_edited,
        }
        for c in chunks
    ]
    return data


@router.patch("/documents/{doc_id}")
def update_document(
    doc_id: int,
    payload: DocumentUpdate,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    doc = db.get(Document, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    if payload.is_active is not None:
        doc.is_active = payload.is_active
    if payload.tags is not None:
        doc.tags_json = sorted({t.strip() for t in payload.tags if t.strip()})
    if payload.parse_config is not None:
        merged = dict(doc.parse_config_json or {})
        merged.update(payload.parse_config)
        doc.parse_config_json = merged
    db.commit()
    db.refresh(doc)
    return _serialize_document(doc)


@router.post("/documents/{doc_id}/reparse")
def reparse_document(
    doc_id: int,
    parse_config: Optional[Dict[str, Any]] = None,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    doc = db.get(Document, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    job = db.query(IngestionJob).filter(IngestionJob.document_id == doc.id).first()
    if job and job.status == "processing":
        raise HTTPException(
            status_code=409,
            detail="Document is currently being parsed; wait for completion before re-parsing.",
        )
    if parse_config:
        merged = dict(doc.parse_config_json or {})
        merged.update(parse_config)
        doc.parse_config_json = merged
    doc.status = "queued"
    doc.error_message = None

    if job:
        job.status = "queued"
        job.error_message = None
    else:
        db.add(IngestionJob(document_id=doc.id, status="queued"))
    db.commit()
    db.refresh(doc)
    return _serialize_document(doc)


@router.patch("/chunks/{chunk_id}")
def update_chunk(
    chunk_id: int,
    payload: ChunkUpdate,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Allow admins to directly fix OCR/table parsing errors in a chunk and re-index it."""
    chunk = db.get(Chunk, chunk_id)
    if not chunk:
        raise HTTPException(status_code=404, detail="Chunk not found")
    chunk.content = payload.content.strip()
    if payload.section_heading is not None:
        chunk.section_heading = payload.section_heading.strip() or None
    chunk.is_admin_edited = True

    vec = embed_query_sync(chunk.content)
    if vec:
        chunk.embedding_blob = pack_vector(vec)
        chunk.embedding_dim = len(vec)

    db.commit()
    db.refresh(chunk)
    return {
        "id": chunk.id,
        "page_num": chunk.page_num,
        "section_heading": chunk.section_heading,
        "block_type": chunk.block_type,
        "content": chunk.content,
        "is_admin_edited": chunk.is_admin_edited,
    }


@router.delete("/documents/{doc_id}")
def delete_document(
    doc_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Permanently delete PDF, parsed pages, chunks, FTS5 entries, embeddings, and screenshots."""
    doc = db.get(Document, doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    db.delete(doc)
    db.commit()
    delete_document_files(doc)
    return {"deleted_document_id": doc_id}

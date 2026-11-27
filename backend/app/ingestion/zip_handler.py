"""Streaming single-PDF and bulk-ZIP upload handler with safety guards and deduplication."""

from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import Document, IngestionBatch, IngestionJob, Workspace

_CHUNK_BYTES = 1024 * 1024  # 1 MB streaming copy


def _sanitize_filename(name: str) -> str:
    base = Path(name).name
    safe = re.sub(r"[^A-Za-z0-9._ -]+", "_", base).strip()
    return safe or "document.pdf"


def _is_safe_zip_member(member_name: str) -> bool:
    if not member_name or member_name.endswith("/"):
        return False
    posix = PurePosixPath(member_name)
    if posix.is_absolute() or ".." in posix.parts:
        return False
    if any(part.startswith("__MACOSX") or part.startswith(".") for part in posix.parts):
        return False
    if "\\" in member_name or ":" in member_name:
        return False
    return True


def _extract_folder_tags(member_name: str) -> List[str]:
    posix = PurePosixPath(member_name)
    tags = []
    for part in posix.parts[:-1]:
        cleaned = part.strip()
        if cleaned and cleaned not in (".", ".."):
            tags.append(cleaned)
    return tags


def _stream_upload_to_tempfile(upload: UploadFile) -> Path:
    suffix = Path(upload.filename or "upload").suffix.lower()
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
    tmp_path = Path(tmp.name)
    written = 0
    try:
        while True:
            chunk = upload.file.read(_CHUNK_BYTES)
            if not chunk:
                break
            written += len(chunk)
            if written > settings.max_upload_bytes:
                raise HTTPException(
                    status_code=413,
                    detail="Uploaded file exceeds maximum allowed upload size.",
                )
            tmp.write(chunk)
    except Exception:
        tmp.close()
        tmp_path.unlink(missing_ok=True)
        raise
    else:
        tmp.close()
    return tmp_path


def _save_pdf_stream(
    src_stream,
    workspace_id: int,
    original_filename: str,
    *,
    max_bytes: int,
) -> Tuple[Path, str, int]:
    """Stream bytes to workspace upload dir while computing SHA-256 and enforcing a hard byte cap."""
    ws_dir = settings.uploads_dir / str(workspace_id)
    ws_dir.mkdir(parents=True, exist_ok=True)
    safe_name = _sanitize_filename(original_filename)
    dest_path = ws_dir / f"{uuid.uuid4().hex[:12]}_{safe_name}"

    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with dest_path.open("wb") as out:
            while True:
                buf = src_stream.read(_CHUNK_BYTES)
                if not buf:
                    break
                total_bytes += len(buf)
                if total_bytes > max_bytes:
                    raise HTTPException(
                        status_code=400,
                        detail="Decompressed file exceeded configured safety limit.",
                    )
                hasher.update(buf)
                out.write(buf)
    except Exception:
        dest_path.unlink(missing_ok=True)
        raise
    return dest_path, hasher.hexdigest(), total_bytes


def enqueue_uploaded_file(
    db: Session,
    workspace: Workspace,
    upload: UploadFile,
    *,
    tags: Optional[List[str]] = None,
    parse_config: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Accept a single PDF or a ZIP archive of 100s of PDFs and enqueue parse jobs."""
    settings.ensure_dirs()
    base_tags = [t.strip() for t in (tags or []) if t.strip()]
    cfg = parse_config or {}
    filename = upload.filename or "upload.pdf"
    lower_name = filename.lower()

    if not (lower_name.endswith(".pdf") or lower_name.endswith(".zip")):
        raise HTTPException(
            status_code=400,
            detail="Only .pdf files or .zip archives containing PDFs are supported.",
        )

    tmp_path = _stream_upload_to_tempfile(upload)
    try:
        if lower_name.endswith(".pdf"):
            return _enqueue_single_pdf(db, workspace, tmp_path, filename, base_tags, cfg)
        return _enqueue_zip_archive(db, workspace, tmp_path, filename, base_tags, cfg)
    finally:
        tmp_path.unlink(missing_ok=True)


def _enqueue_single_pdf(
    db: Session,
    workspace: Workspace,
    tmp_path: Path,
    filename: str,
    base_tags: List[str],
    parse_config: Dict[str, Any],
) -> Dict[str, Any]:
    with tmp_path.open("rb") as f:
        dest_path, sha256, _ = _save_pdf_stream(
            f, workspace.id, filename, max_bytes=settings.max_upload_bytes
        )

    existing = (
        db.query(Document)
        .filter(Document.workspace_id == workspace.id, Document.sha256 == sha256)
        .first()
    )
    if existing:
        dest_path.unlink(missing_ok=True)
        return {
            "batch_id": None,
            "source_filename": filename,
            "total_files": 1,
            "queued": 0,
            "duplicates": 1,
            "skipped": 0,
            "document_ids": [existing.id],
            "duplicate_document_ids": [existing.id],
        }

    batch = IngestionBatch(
        workspace_id=workspace.id,
        source_filename=filename,
        total_files=1,
        queued_count=1,
    )
    db.add(batch)
    db.flush()

    doc = Document(
        workspace_id=workspace.id,
        batch_id=batch.id,
        filename=_sanitize_filename(filename),
        sha256=sha256,
        file_path=str(dest_path),
        tags_json=sorted(set(base_tags)),
        status="queued",
        parse_config_json=parse_config,
    )
    db.add(doc)
    db.flush()

    job = IngestionJob(document_id=doc.id, status="queued")
    db.add(job)
    db.commit()

    return {
        "batch_id": batch.id,
        "source_filename": filename,
        "total_files": 1,
        "queued": 1,
        "duplicates": 0,
        "skipped": 0,
        "document_ids": [doc.id],
        "duplicate_document_ids": [],
    }


def _enqueue_zip_archive(
    db: Session,
    workspace: Workspace,
    zip_path: Path,
    source_filename: str,
    base_tags: List[str],
    parse_config: Dict[str, Any],
) -> Dict[str, Any]:
    if not zipfile.is_zipfile(zip_path):
        raise HTTPException(status_code=400, detail="Uploaded .zip file is not a valid ZIP archive.")

    batch = IngestionBatch(
        workspace_id=workspace.id,
        source_filename=source_filename,
    )
    db.add(batch)
    db.flush()

    existing_hashes = {
        row[0]: row[1]
        for row in db.query(Document.sha256, Document.id)
        .filter(Document.workspace_id == workspace.id)
        .all()
    }

    queued_doc_ids: List[int] = []
    duplicate_doc_ids: List[int] = []
    in_batch_duplicates = 0
    skipped_files: List[Dict[str, str]] = []
    seen_in_batch: set[str] = set()
    created_files: List[Path] = []
    declared_uncompressed = 0
    actual_total_uncompressed = 0
    processed_entries = 0

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > settings.max_zip_files * 3:
                raise HTTPException(
                    status_code=400,
                    detail=f"ZIP archive contains too many entries (limit: {settings.max_zip_files} PDFs).",
                )

            for info in infos:
                if info.is_dir():
                    continue

                if not _is_safe_zip_member(info.filename):
                    if ".." in PurePosixPath(info.filename).parts or PurePosixPath(info.filename).is_absolute():
                        skipped_files.append({"file": info.filename, "reason": "unsafe_path"})
                    continue

                if not info.filename.lower().endswith(".pdf"):
                    skipped_files.append({"file": info.filename, "reason": "not_a_pdf"})
                    continue

                processed_entries += 1
                if processed_entries > settings.max_zip_files:
                    skipped_files.append({"file": info.filename, "reason": "max_file_limit_exceeded"})
                    continue

                if info.file_size > settings.max_zip_uncompressed_bytes:
                    skipped_files.append({"file": info.filename, "reason": "file_too_large"})
                    continue

                declared_uncompressed += info.file_size
                if declared_uncompressed > settings.max_zip_uncompressed_bytes:
                    raise HTTPException(
                        status_code=400,
                        detail="ZIP uncompressed size exceeds configured safety limit.",
                    )

                remaining_budget = settings.max_zip_uncompressed_bytes - actual_total_uncompressed
                if remaining_budget <= 0:
                    raise HTTPException(
                        status_code=400,
                        detail="ZIP decompressed size exceeded configured safety limit.",
                    )

                with zf.open(info, "r") as member_stream:
                    dest_path, sha256, actual_bytes = _save_pdf_stream(
                        member_stream,
                        workspace.id,
                        info.filename,
                        max_bytes=remaining_budget,
                    )

                actual_total_uncompressed += actual_bytes

                if sha256 in existing_hashes or sha256 in seen_in_batch:
                    dest_path.unlink(missing_ok=True)
                    if sha256 in existing_hashes:
                        duplicate_doc_ids.append(existing_hashes[sha256])
                    else:
                        in_batch_duplicates += 1
                    continue

                created_files.append(dest_path)
                seen_in_batch.add(sha256)
                folder_tags = _extract_folder_tags(info.filename)
                merged_tags = sorted(set(base_tags + folder_tags))

                doc = Document(
                    workspace_id=workspace.id,
                    batch_id=batch.id,
                    filename=_sanitize_filename(info.filename),
                    sha256=sha256,
                    file_path=str(dest_path),
                    tags_json=merged_tags,
                    status="queued",
                    parse_config_json=parse_config,
                )
                db.add(doc)
                db.flush()
                db.add(IngestionJob(document_id=doc.id, status="queued"))
                queued_doc_ids.append(doc.id)

        total_duplicates = len(duplicate_doc_ids) + in_batch_duplicates
        batch.total_files = len(queued_doc_ids) + total_duplicates + len(skipped_files)
        batch.queued_count = len(queued_doc_ids)
        batch.duplicate_count = total_duplicates
        batch.skipped_count = len(skipped_files)
        batch.skipped_files_json = skipped_files[:100]
        db.commit()
    except Exception:
        db.rollback()
        for path in created_files:
            path.unlink(missing_ok=True)
        raise

    return {
        "batch_id": batch.id,
        "source_filename": source_filename,
        "total_files": batch.total_files,
        "queued": len(queued_doc_ids),
        "duplicates": total_duplicates,
        "skipped": len(skipped_files),
        "document_ids": queued_doc_ids,
        "duplicate_document_ids": duplicate_doc_ids,
    }


def delete_document_files(doc: Document) -> None:
    """Remove original PDF and any cached page screenshots from disk."""
    try:
        Path(doc.file_path).unlink(missing_ok=True)
    except OSError:
        pass
    shot_dir = settings.screenshots_dir / str(doc.id)
    if shot_dir.exists():
        shutil.rmtree(shot_dir, ignore_errors=True)

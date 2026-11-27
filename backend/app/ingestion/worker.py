"""Durable SQL-backed ingestion worker pool with crash recovery."""

from __future__ import annotations

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from sqlalchemy import update

from app.config import settings
from app.db.models import Chunk, Document, DocumentPage, IngestionBatch, IngestionJob, utcnow
from app.db.session import SessionLocal
from app.ingestion.chunker import chunk_parsed_pages
from app.ingestion.parser import parse_pdf_document
from app.retrieval.embeddings import embed_texts_sync, pack_vector

logger = logging.getLogger("ka-bot.worker")


def _refresh_batch_counters(db, batch_id: Optional[int]) -> None:
    if not batch_id:
        return
    db.flush()
    batch = db.get(IngestionBatch, batch_id)
    if not batch:
        return
    docs = db.query(Document.status).filter(Document.batch_id == batch_id).all()
    statuses = [s[0] for s in docs]
    batch.queued_count = sum(1 for s in statuses if s in ("queued", "parsing", "indexing"))
    batch.indexed_count = sum(1 for s in statuses if s == "indexed")
    batch.failed_count = sum(1 for s in statuses if s == "failed")


def recover_interrupted_jobs() -> int:
    """Reset any jobs left in 'processing' after an unclean container restart."""
    db = SessionLocal()
    try:
        stuck = db.query(IngestionJob).filter(IngestionJob.status == "processing").all()
        for job in stuck:
            job.status = "queued"
            if job.document:
                job.document.status = "queued"
        db.commit()
        return len(stuck)
    finally:
        db.close()


def claim_next_job_id() -> Optional[int]:
    """Atomically claim the next queued ingestion job's document_id."""
    db = SessionLocal()
    try:
        candidate = (
            db.query(IngestionJob.id, IngestionJob.document_id)
            .filter(IngestionJob.status == "queued")
            .order_by(IngestionJob.id.asc())
            .first()
        )
        if not candidate:
            return None
        job_id, document_id = candidate
        res = db.execute(
            update(IngestionJob)
            .where(IngestionJob.id == job_id, IngestionJob.status == "queued")
            .values(
                status="processing",
                attempts=IngestionJob.attempts + 1,
                started_at=utcnow(),
                error_message=None,
            )
        )
        if res.rowcount != 1:
            db.rollback()
            return None

        doc = db.get(Document, document_id)
        if not doc:
            db.execute(
                update(IngestionJob)
                .where(IngestionJob.id == job_id)
                .values(status="failed", error_message="Document record missing")
            )
            db.commit()
            return None
        doc.status = "parsing"
        doc.error_message = None
        _refresh_batch_counters(db, doc.batch_id)
        db.commit()
        return doc.id
    finally:
        db.close()


def process_document_sync(document_id: int) -> None:
    """Parse one document with LiteParse + OCRia-nano-1, chunk, embed, and store in SQL."""
    db = SessionLocal()
    try:
        doc = db.get(Document, document_id)
        if not doc:
            return
        file_path = Path(doc.file_path)
        parse_config = dict(doc.parse_config_json or {})
        workspace_id = doc.workspace_id
        batch_id = doc.batch_id
    finally:
        db.close()

    try:
        parsed = parse_pdf_document(file_path, parse_config=parse_config)
        chunk_drafts = chunk_parsed_pages(
            parsed.pages, max_chunk_chars=settings.max_chunk_chars
        )

        # Compute embeddings outside the DB write transaction so SQLite stays unlocked
        embeddings = embed_texts_sync([c.content for c in chunk_drafts])

        db = SessionLocal()
        try:
            doc = db.get(Document, document_id)
            if not doc:
                # Document was deleted while parsing; discard cleanly
                return

            # Clear previous pages/chunks (supports re-parsing with new settings)
            db.query(Chunk).filter(Chunk.document_id == document_id).delete()
            db.query(DocumentPage).filter(DocumentPage.document_id == document_id).delete()
            db.flush()

            for pg in parsed.pages:
                db.add(
                    DocumentPage(
                        document_id=document_id,
                        page_num=pg.page_num,
                        width=pg.width,
                        height=pg.height,
                        needs_ocr=pg.needs_ocr,
                        markdown=pg.markdown,
                        blocks_json=pg.blocks,
                    )
                )

            for idx, draft in enumerate(chunk_drafts):
                vec = embeddings[idx] if idx < len(embeddings) else None
                db.add(
                    Chunk(
                        document_id=document_id,
                        workspace_id=workspace_id,
                        page_num=draft.page_num,
                        chunk_index=draft.chunk_index,
                        section_heading=draft.section_heading,
                        block_type=draft.block_type,
                        content=draft.content,
                        bbox_json=draft.bbox,
                        embedding_blob=pack_vector(vec) if vec else None,
                        embedding_dim=len(vec) if vec else 0,
                        is_admin_edited=False,
                    )
                )

            doc.status = "indexed"
            doc.page_count = parsed.total_pages
            doc.parse_duration_ms = parsed.duration_ms
            doc.error_message = None
            cfg_meta = dict(doc.parse_config_json or {})
            cfg_meta["_parse_warnings"] = parsed.warnings
            doc.parse_config_json = cfg_meta

            job = db.query(IngestionJob).filter(IngestionJob.document_id == document_id).first()
            if job:
                job.status = "done"
                job.finished_at = utcnow()
                job.error_message = None

            _refresh_batch_counters(db, batch_id)
            db.commit()
            logger.info(
                "Indexed document %s (%s): %d pages, %d chunks in %dms",
                document_id,
                doc.filename,
                parsed.total_pages,
                len(chunk_drafts),
                parsed.duration_ms,
            )
        finally:
            db.close()

    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:
        logger.exception("Failed to parse document %s: %s", document_id, exc)
        db = SessionLocal()
        try:
            doc = db.get(Document, document_id)
            if doc:
                doc.status = "failed"
                doc.error_message = str(exc)[:1000]
                _refresh_batch_counters(db, doc.batch_id)
            job = db.query(IngestionJob).filter(IngestionJob.document_id == document_id).first()
            if job:
                job.status = "failed"
                job.error_message = str(exc)[:1000]
                job.finished_at = utcnow()
            db.commit()
        finally:
            db.close()


class IngestionWorkerManager:
    """Manages bounded background PDF parsing workers inside the FastAPI process."""

    def __init__(self, concurrency: int) -> None:
        self.concurrency = max(1, concurrency)
        self._executor = ThreadPoolExecutor(
            max_workers=self.concurrency, thread_name_prefix="kabot-parse"
        )
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        self._in_flight: set[asyncio.Future] = set()

    def start(self) -> None:
        recovered = recover_interrupted_jobs()
        if recovered:
            logger.info("Recovered %d interrupted ingestion job(s).", recovered)
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="kabot-ingestion-loop")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._executor.shutdown(wait=False, cancel_futures=True)

    async def _loop(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._stop_event.is_set():
            try:
                self._in_flight = {f for f in self._in_flight if not f.done()}

                dispatched = False
                while len(self._in_flight) < self.concurrency:
                    doc_id = await loop.run_in_executor(None, claim_next_job_id)
                    if doc_id is None:
                        break
                    fut = loop.run_in_executor(self._executor, process_document_sync, doc_id)
                    self._in_flight.add(fut)
                    dispatched = True

                await asyncio.sleep(0.25 if dispatched else 1.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Transient error in ingestion worker loop: %s", exc)
                await asyncio.sleep(2.0)

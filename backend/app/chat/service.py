"""Chat orchestration: conversation persistence, verified Q&A lookup, hybrid RAG, citations, and SSE."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.chat.llm import expand_search_queries, generate_answer, stream_answer
from app.db.models import Conversation, DocumentPage, Message, Workspace
from app.db.session import SessionLocal
from app.retrieval.embeddings import embed_query_sync
from app.retrieval.search import (
    RetrievedChunk,
    _tokenize,
    assess_retrieval_confidence,
    hybrid_search,
    search_verified_qa,
)

_FOLLOWUP_PATTERNS = re.compile(
    r"\b(what about|how about|and for|what if|tell me more|more detail|elaborate|"
    r"explain that|that plan|this plan|that document|this document|those|same plan|"
    r"out[- ]of[- ]network|in[- ]network|for family|for individual)\b",
    re.IGNORECASE,
)


def _select_relevant_history(
    question: str,
    history: List[Dict[str, str]],
) -> List[Dict[str, str]]:
    """Include recent turns ONLY when the new question is a genuine follow-up."""
    if not history:
        return []
    q_stripped = question.strip()
    q_tokens = set(_tokenize(q_stripped))

    if _FOLLOWUP_PATTERNS.search(q_stripped):
        return history[-4:]

    last_user = next((m["content"] for m in reversed(history) if m.get("role") == "user"), "")
    prev_tokens = set(_tokenize(last_user))
    if len(q_tokens & prev_tokens) >= 2:
        return history[-4:]
    return []


def _filter_used_citations(
    answer: str, citations: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Keep only citations actually referenced via [n] in the answer (fallback to all if none cited)."""
    if not citations or not answer:
        return citations
    cited_refs = {int(m) for m in re.findall(r"\[(\d+)\]", answer)}
    if not cited_refs:
        return citations
    used = [c for c in citations if c.get("ref") in cited_refs]
    return used or citations


def _build_citations(chunks: List[RetrievedChunk], bot_key: str) -> List[Dict[str, Any]]:
    citations: List[Dict[str, Any]] = []
    for idx, ch in enumerate(chunks, start=1):
        snippet = ch.content.strip()
        if len(snippet) > 360:
            snippet = snippet[:360].rstrip() + "..."
        citations.append(
            {
                "ref": idx,
                "chunk_id": ch.chunk_id,
                "document_id": ch.document_id,
                "filename": ch.filename,
                "page_num": ch.page_num,
                "page_width": ch.page_width,
                "page_height": ch.page_height,
                "section_heading": ch.section_heading,
                "block_type": ch.block_type,
                "snippet": snippet,
                "bbox": ch.bbox,
                "page_image_url": (
                    f"/api/v1/pages/{ch.document_id}/{ch.page_num}/image?bot_key={bot_key}"
                ),
                "document_url": (
                    f"/api/v1/pages/{ch.document_id}/file?bot_key={bot_key}#page={ch.page_num}"
                ),
            }
        )
    return citations


def _get_or_create_conversation(
    db: Session,
    workspace_id: int,
    session_token: Optional[str],
    channel: str,
) -> Tuple[Conversation, List[Dict[str, str]]]:
    safe_token = (session_token or "").strip()[:96] or None
    conv = None
    if safe_token:
        conv = (
            db.query(Conversation)
            .filter(
                Conversation.workspace_id == workspace_id,
                Conversation.session_token == safe_token,
            )
            .first()
        )
    if not conv:
        conv = Conversation(
            workspace_id=workspace_id,
            session_token=safe_token or secrets.token_urlsafe(18),
            channel=channel,
        )
        db.add(conv)
        db.flush()
        return conv, []

    recent = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.id.desc())
        .limit(6)
        .all()
    )
    history = [{"role": m.role, "content": m.content} for m in reversed(recent)]
    return conv, history


def _run_retrieval_sync(
    workspace_id: int,
    embed_key: str,
    question: str,
    expanded_queries: List[str],
    tags: Optional[List[str]],
    document_ids: Optional[List[int]],
) -> Dict[str, Any]:
    """Run sync embedding + verified QA + hybrid search inside a worker thread with its own session."""
    query_vec = embed_query_sync(question)
    db = SessionLocal()
    try:
        verified = search_verified_qa(db, workspace_id, question, query_vec=query_vec)
        if verified:
            citations: List[Dict[str, Any]] = []
            if verified.source_document_id and verified.source_filename:
                page_num = verified.source_page_num or 1
                pg = (
                    db.query(DocumentPage)
                    .filter(
                        DocumentPage.document_id == verified.source_document_id,
                        DocumentPage.page_num == page_num,
                    )
                    .first()
                )
                citations.append(
                    {
                        "ref": 1,
                        "chunk_id": None,
                        "document_id": verified.source_document_id,
                        "filename": verified.source_filename,
                        "page_num": page_num,
                        "page_width": float(pg.width) if pg else 612.0,
                        "page_height": float(pg.height) if pg else 792.0,
                        "section_heading": "Admin Verified Answer",
                        "block_type": "verified_qa",
                        "snippet": verified.answer[:360],
                        "bbox": None,
                        "page_image_url": (
                            f"/api/v1/pages/{verified.source_document_id}/{page_num}/image"
                            f"?bot_key={embed_key}"
                        ),
                        "document_url": (
                            f"/api/v1/pages/{verified.source_document_id}/file"
                            f"?bot_key={embed_key}#page={page_num}"
                        ),
                    }
                )
            return {
                "is_verified": True,
                "answer": verified.answer,
                "citations": citations,
                "chunks": [],
                "confidence": "verified",
            }

        chunks = hybrid_search(
            db,
            workspace_id,
            question,
            tags=tags,
            document_ids=document_ids,
            query_vec=query_vec,
            extra_queries=expanded_queries,
        )
        confidence = assess_retrieval_confidence(chunks)
        citations = _build_citations(chunks, embed_key)
        return {
            "is_verified": False,
            "answer": None,
            "citations": citations,
            "chunks": chunks,
            "confidence": confidence,
        }
    finally:
        db.close()


async def handle_chat_turn(
    db: Session,
    workspace: Workspace,
    question: str,
    *,
    session_token: Optional[str] = None,
    channel: str = "standalone",
    tags: Optional[List[str]] = None,
    document_ids: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """Run one complete non-streaming chat turn without blocking the asyncio event loop."""
    t0 = time.perf_counter()
    ws_id = workspace.id
    embed_key = workspace.embed_key
    prompt_override = workspace.system_prompt_override

    conv, history = _get_or_create_conversation(db, ws_id, session_token, channel)
    db.add(Message(conversation_id=conv.id, role="user", content=question))
    db.commit()
    conv_id = conv.id
    conv_token = conv.session_token

    expanded_queries = await expand_search_queries(question)
    ret = await asyncio.to_thread(
        _run_retrieval_sync,
        ws_id,
        embed_key,
        question,
        expanded_queries,
        tags,
        document_ids,
    )

    if ret["is_verified"]:
        answer = ret["answer"]
        citations = ret["citations"]
        confidence = "verified"
        provider = "verified_qa"
        chunk_ids: List[int] = []
    else:
        chunks: List[RetrievedChunk] = ret["chunks"]
        citations = ret["citations"]
        confidence = ret["confidence"]
        chunk_ids = [c.chunk_id for c in chunks]
        if confidence == "low" and not any(c.lexical_hit for c in chunks[:3]):
            answer = (
                "I could not find confident information about that topic in the uploaded "
                "Knowledge Articles. Please verify with your HR / benefits administrator or "
                "check the full plan documents directly."
            )
            citations = []
            provider = "abstained-low-confidence"
        else:
            answer, provider = await generate_answer(
                question,
                chunks,
                history=_select_relevant_history(question, history),
                system_prompt_override=prompt_override,
            )
            citations = _filter_used_citations(answer, citations)

    latency_ms = int((time.perf_counter() - t0) * 1000)
    bot_msg = Message(
        conversation_id=conv_id,
        role="assistant",
        content=answer,
        citations_json=citations,
        retrieved_chunk_ids_json=chunk_ids,
        provider_used=provider,
        latency_ms=latency_ms,
    )
    db.add(bot_msg)
    db.commit()
    db.refresh(bot_msg)

    return {
        "conversation_id": conv_id,
        "session_token": conv_token,
        "message_id": bot_msg.id,
        "answer": answer,
        "citations": citations,
        "confidence": confidence,
        "expanded_queries": expanded_queries,
        "provider_used": provider,
        "latency_ms": latency_ms,
    }


async def handle_chat_stream(
    workspace_id: int,
    embed_key: str,
    system_prompt_override: Optional[str],
    question: str,
    *,
    session_token: Optional[str] = None,
    channel: str = "standalone",
    tags: Optional[List[str]] = None,
    document_ids: Optional[List[int]] = None,
) -> AsyncIterator[str]:
    """Run one streaming SSE chat turn using short-lived DB sessions (never holding pool connections)."""
    t0 = time.perf_counter()

    db = SessionLocal()
    try:
        conv, history = _get_or_create_conversation(db, workspace_id, session_token, channel)
        db.add(Message(conversation_id=conv.id, role="user", content=question))
        db.commit()
        conv_id = conv.id
        conv_token = conv.session_token
    finally:
        db.close()

    expanded_queries = await expand_search_queries(question)
    ret = await asyncio.to_thread(
        _run_retrieval_sync,
        workspace_id,
        embed_key,
        question,
        expanded_queries,
        tags,
        document_ids,
    )

    if ret["is_verified"]:
        answer = ret["answer"]
        citations = ret["citations"]
        confidence = "verified"
        provider = "verified_qa"
        chunk_ids: List[int] = []
        yield f"event: token\ndata: {json.dumps({'token': answer})}\n\n"
    else:
        chunks: List[RetrievedChunk] = ret["chunks"]
        citations = ret["citations"]
        confidence = ret["confidence"]
        chunk_ids = [c.chunk_id for c in chunks]
        if confidence == "low" and not any(c.lexical_hit for c in chunks[:3]):
            answer = (
                "I could not find confident information about that topic in the uploaded "
                "Knowledge Articles. Please verify with your HR / benefits administrator or "
                "check the full plan documents directly."
            )
            citations = []
            provider = "abstained-low-confidence"
            yield f"event: token\ndata: {json.dumps({'token': answer})}\n\n"
        else:
            provider_box, token_iter = await stream_answer(
                question,
                chunks,
                history=_select_relevant_history(question, history),
                system_prompt_override=system_prompt_override,
            )
            parts: List[str] = []
            async for tok in token_iter:
                parts.append(tok)
                yield f"event: token\ndata: {json.dumps({'token': tok})}\n\n"
            answer = "".join(parts).strip()
            provider = provider_box[0]
            citations = _filter_used_citations(answer, citations)

    latency_ms = int((time.perf_counter() - t0) * 1000)
    db = SessionLocal()
    try:
        bot_msg = Message(
            conversation_id=conv_id,
            role="assistant",
            content=answer,
            citations_json=citations,
            retrieved_chunk_ids_json=chunk_ids,
            provider_used=provider,
            latency_ms=latency_ms,
        )
        db.add(bot_msg)
        db.commit()
        msg_id = bot_msg.id
    finally:
        db.close()

    done_payload = {
        "conversation_id": conv_id,
        "session_token": conv_token,
        "message_id": msg_id,
        "citations": citations,
        "confidence": confidence,
        "expanded_queries": expanded_queries,
        "provider_used": provider,
        "latency_ms": latency_ms,
    }
    yield f"event: done\ndata: {json.dumps(done_payload)}\n\n"

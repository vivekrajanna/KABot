"""Admin analytics summary endpoint."""

from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.auth.security import get_current_admin
from app.chat.llm import resolve_llm_provider
from app.db.models import (
    AdminUser,
    Chunk,
    Conversation,
    Document,
    EvalCase,
    Feedback,
    Message,
    RemediationProposal,
    VerifiedQA,
)
from app.db.session import get_db
from app.retrieval.embeddings import resolve_embed_provider

router = APIRouter(prefix="/api/v1/admin", tags=["analytics"])


@router.get("/workspaces/{ws_id}/analytics")
def get_workspace_analytics(
    ws_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    total_docs = db.query(Document).filter(Document.workspace_id == ws_id).count()
    indexed_docs = (
        db.query(Document)
        .filter(Document.workspace_id == ws_id, Document.status == "indexed")
        .count()
    )
    failed_docs = (
        db.query(Document)
        .filter(Document.workspace_id == ws_id, Document.status == "failed")
        .count()
    )
    total_chunks = db.query(Chunk).filter(Chunk.workspace_id == ws_id).count()
    verified_qas = db.query(VerifiedQA).filter(VerifiedQA.workspace_id == ws_id).count()
    eval_cases_count = db.query(EvalCase).filter(EvalCase.workspace_id == ws_id).count()
    pending_remediations = (
        db.query(RemediationProposal)
        .filter(
            RemediationProposal.workspace_id == ws_id,
            RemediationProposal.status == "pending_review",
        )
        .count()
    )

    bot_msgs = (
        db.query(Message)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .filter(
            Conversation.workspace_id == ws_id,
            Message.role == "assistant",
            Conversation.channel != "eval",
        )
        .all()
    )
    total_questions = len(bot_msgs)
    latencies = [m.latency_ms for m in bot_msgs if m.latency_ms is not None]
    avg_latency_ms = int(sum(latencies) / len(latencies)) if latencies else 0

    citation_counter: Counter[str] = Counter()
    for m in bot_msgs:
        for cit in m.citations_json or []:
            fname = cit.get("filename")
            if fname:
                citation_counter[fname] += 1

    feedback_rows = (
        db.query(Feedback)
        .join(Message, Message.id == Feedback.message_id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .filter(Conversation.workspace_id == ws_id)
        .all()
    )
    upvotes = sum(1 for f in feedback_rows if f.vote == 1)
    downvotes = sum(1 for f in feedback_rows if f.vote == -1)
    unresolved_downvotes = sum(1 for f in feedback_rows if f.vote == -1 and not f.resolved)
    total_votes = upvotes + downvotes
    upvote_rate = round((upvotes / total_votes) * 100, 1) if total_votes else None

    return {
        "total_documents": total_docs,
        "indexed_documents": indexed_docs,
        "failed_documents": failed_docs,
        "total_chunks": total_chunks,
        "verified_qas": verified_qas,
        "eval_cases": eval_cases_count,
        "pending_remediations": pending_remediations,
        "total_questions": total_questions,
        "upvotes": upvotes,
        "downvotes": downvotes,
        "unresolved_downvotes": unresolved_downvotes,
        "upvote_rate": upvote_rate,
        "avg_latency_ms": avg_latency_ms,
        "top_cited_documents": [
            {"filename": name, "citations": count}
            for name, count in citation_counter.most_common(8)
        ],
        "llm_provider": resolve_llm_provider(),
        "embed_provider": resolve_embed_provider(),
    }

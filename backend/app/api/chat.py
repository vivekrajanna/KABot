"""Employee-facing chat endpoints: both plain JSON and SSE streaming."""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.security import resolve_public_workspace
from app.chat.service import handle_chat_stream, handle_chat_turn
from app.db.models import Conversation, Feedback, Message, Workspace
from app.db.session import get_db

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=4000)
    session_token: Optional[str] = Field(default=None, max_length=96)
    channel: str = Field(default="standalone", max_length=32)  # standalone | widget | embed | api
    tags: Optional[List[str]] = None
    document_ids: Optional[List[int]] = None


@router.post("")
async def chat_json(
    payload: ChatRequest,
    ws: Workspace = Depends(resolve_public_workspace),
    db: Session = Depends(get_db),
):
    q = payload.question.strip()
    if not q:
        raise HTTPException(status_code=400, detail="Question cannot be empty")
    return await handle_chat_turn(
        db,
        ws,
        q,
        session_token=payload.session_token,
        channel=payload.channel,
        tags=payload.tags,
        document_ids=payload.document_ids,
    )


@router.post("/stream")
async def chat_stream(
    payload: ChatRequest,
    ws: Workspace = Depends(resolve_public_workspace),
):
    q = payload.question.strip()
    if not q:
        raise HTTPException(status_code=400, detail="Question cannot be empty")
    # Pass scalar workspace fields so the route's DB session closes before SSE streaming begins
    generator = handle_chat_stream(
        ws.id,
        ws.embed_key,
        ws.system_prompt_override,
        q,
        session_token=payload.session_token,
        channel=payload.channel,
        tags=payload.tags,
        document_ids=payload.document_ids,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/history")
def get_chat_history(
    session_token: str = Query(..., max_length=96),
    ws: Workspace = Depends(resolve_public_workspace),
    db: Session = Depends(get_db),
):
    conv = (
        db.query(Conversation)
        .filter(
            Conversation.workspace_id == ws.id,
            Conversation.session_token == session_token,
            Conversation.channel != "eval",
        )
        .first()
    )
    if not conv:
        return {"conversation_id": None, "messages": []}

    messages = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.id.asc())
        .all()
    )
    result = []
    for m in messages:
        fb = db.query(Feedback).filter(Feedback.message_id == m.id).first()
        result.append(
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "citations": m.citations_json or [],
                "provider_used": m.provider_used,
                "latency_ms": m.latency_ms,
                "vote": fb.vote if fb else None,
                "created_at": m.created_at.isoformat(),
            }
        )
    return {"conversation_id": conv.id, "session_token": conv.session_token, "messages": result}

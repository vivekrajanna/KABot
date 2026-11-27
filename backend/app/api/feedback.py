"""Employee upvote/downvote feedback, AI-triggered remediation proposals, Verified Q&As, and Golden Evals."""

from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.security import get_current_admin, resolve_public_workspace
from app.chat.remediation import (
    approve_remediation_proposal,
    generate_remediation_for_feedback,
)
from app.chat.service import handle_chat_turn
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
    Workspace,
    utcnow,
)
from app.db.session import get_db
from app.retrieval.embeddings import embed_query_sync, pack_vector

router = APIRouter(tags=["feedback"])


class FeedbackSubmit(BaseModel):
    message_id: int
    vote: int  # +1 or -1
    session_token: Optional[str] = Field(default=None, max_length=96)
    reason: Optional[str] = Field(default=None, max_length=200)
    comment: Optional[str] = Field(default=None, max_length=2000)


class FeedbackResolve(BaseModel):
    resolved: bool
    resolution_note: Optional[str] = None


class RemediationApproveRequest(BaseModel):
    final_answer: Optional[str] = None
    source_document_id: Optional[int] = None
    source_page_num: Optional[int] = None
    eval_override: Optional[Dict[str, Any]] = None
    add_verified_qa: bool = True
    add_eval_case: bool = True


class VerifiedQACreate(BaseModel):
    question: str
    answer: str
    source_document_id: Optional[int] = None
    source_page_num: Optional[int] = None


class EvalCaseCreate(BaseModel):
    question: str
    expected_pdf: Optional[str] = None
    expected_pages: List[int] = []
    must_contain: List[Any] = []
    must_not_contain: List[str] = []
    expect_abstain: bool = False


def _serialize_proposal(prop: RemediationProposal, db: Session) -> dict:
    src_doc = db.get(Document, prop.source_document_id) if prop.source_document_id else None
    return {
        "id": prop.id,
        "feedback_id": prop.feedback_id,
        "message_id": prop.message_id,
        "status": prop.status,
        "diagnosis": prop.diagnosis,
        "suggested_answer": prop.suggested_answer,
        "source_document_id": prop.source_document_id,
        "source_filename": src_doc.filename if src_doc else None,
        "source_page_num": prop.source_page_num,
        "suggested_eval": prop.suggested_eval_json or {},
        "reviewed_by": prop.reviewed_by,
        "reviewed_at": prop.reviewed_at.isoformat() if prop.reviewed_at else None,
        "created_at": prop.created_at.isoformat(),
    }


def _serialize_eval_case(ev: EvalCase) -> dict:
    return {
        "id": ev.id,
        "workspace_id": ev.workspace_id,
        "source_proposal_id": ev.source_proposal_id,
        "case_key": ev.case_key,
        "question": ev.question,
        "expected_pdf": ev.expected_pdf,
        "expected_pages": ev.expected_pages_json or [],
        "must_contain": ev.must_contain_json or [],
        "must_not_contain": ev.must_not_contain_json or [],
        "expect_abstain": ev.expect_abstain,
        "last_status": ev.last_status,
        "last_details": ev.last_details,
        "last_run_at": ev.last_run_at.isoformat() if ev.last_run_at else None,
        "created_at": ev.created_at.isoformat(),
    }


@router.post("/api/v1/feedback")
def submit_feedback(
    payload: FeedbackSubmit,
    background_tasks: BackgroundTasks,
    ws: Workspace = Depends(resolve_public_workspace),
    db: Session = Depends(get_db),
):
    if payload.vote not in (-1, 1):
        raise HTTPException(status_code=400, detail="vote must be 1 (upvote) or -1 (downvote)")

    msg = db.get(Message, payload.message_id)
    if not msg or msg.role != "assistant":
        raise HTTPException(status_code=404, detail="Assistant message not found")

    conv = db.get(Conversation, msg.conversation_id)
    if not conv or conv.workspace_id != ws.id:
        raise HTTPException(status_code=403, detail="Message does not belong to this workspace")
    if payload.session_token and payload.session_token.strip() != conv.session_token:
        raise HTTPException(status_code=403, detail="Session token does not match conversation")

    fb = db.query(Feedback).filter(Feedback.message_id == msg.id).first()
    if fb:
        fb.vote = payload.vote
        fb.reason = payload.reason
        fb.comment = payload.comment
    else:
        fb = Feedback(
            message_id=msg.id,
            vote=payload.vote,
            reason=payload.reason,
            comment=payload.comment,
        )
        db.add(fb)
    db.flush()

    remediation_triggered = False
    if payload.vote == -1:
        prop = (
            db.query(RemediationProposal)
            .filter(RemediationProposal.feedback_id == fb.id)
            .first()
        )
        # Never overwrite an already-reviewed (approved/rejected) or in-flight proposal from public input
        if not prop:
            prop = RemediationProposal(
                workspace_id=ws.id,
                feedback_id=fb.id,
                message_id=msg.id,
                status="generating",
            )
            db.add(prop)
            remediation_triggered = True
        elif prop.status == "failed":
            prop.status = "generating"
            remediation_triggered = True

    db.commit()
    db.refresh(fb)

    if remediation_triggered:
        background_tasks.add_task(generate_remediation_for_feedback, fb.id)

    return {
        "id": fb.id,
        "message_id": fb.message_id,
        "vote": fb.vote,
        "reason": fb.reason,
        "comment": fb.comment,
        "remediation_triggered": remediation_triggered,
    }


@router.get("/api/v1/admin/workspaces/{ws_id}/qa-logs")
def list_qa_logs(
    ws_id: int,
    vote: str = Query(default="all"),  # all | up | down | none
    resolved: Optional[bool] = Query(default=None),
    limit: int = Query(default=100, le=300),
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Return assistant Q&A logs with paired user question, citations, vote, and AI remediation proposal."""
    q = (
        db.query(Message, Conversation, Feedback)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .outerjoin(Feedback, Feedback.message_id == Message.id)
        .filter(
            Conversation.workspace_id == ws_id,
            Message.role == "assistant",
            Conversation.channel != "eval",
        )
    )
    if vote == "up":
        q = q.filter(Feedback.vote == 1)
    elif vote == "down":
        q = q.filter(Feedback.vote == -1)
    elif vote == "none":
        q = q.filter(Feedback.id.is_(None))
    if resolved is not None:
        q = q.filter(Feedback.resolved.is_(resolved))

    rows = q.order_by(Message.id.desc()).limit(limit).all()

    items = []
    for bot_msg, conv, fb in rows:
        user_msg = (
            db.query(Message)
            .filter(
                Message.conversation_id == conv.id,
                Message.role == "user",
                Message.id < bot_msg.id,
            )
            .order_by(Message.id.desc())
            .first()
        )
        citations = []
        for cit in bot_msg.citations_json or []:
            doc_id = cit.get("document_id")
            still_exists = bool(doc_id and db.get(Document, doc_id))
            citations.append({**cit, "source_deleted": not still_exists})

        chunk_ids = bot_msg.retrieved_chunk_ids_json or []
        retrieved_chunks = []
        if chunk_ids:
            chunks = db.query(Chunk).filter(Chunk.id.in_(chunk_ids)).all()
            chunk_map = {c.id: c for c in chunks}
            for cid in chunk_ids:
                ch = chunk_map.get(cid)
                if ch:
                    retrieved_chunks.append(
                        {
                            "chunk_id": ch.id,
                            "document_id": ch.document_id,
                            "page_num": ch.page_num,
                            "section_heading": ch.section_heading,
                            "content": ch.content,
                        }
                    )

        proposal_data = None
        if fb:
            prop = (
                db.query(RemediationProposal)
                .filter(RemediationProposal.feedback_id == fb.id)
                .first()
            )
            if prop:
                proposal_data = _serialize_proposal(prop, db)

        items.append(
            {
                "message_id": bot_msg.id,
                "conversation_id": conv.id,
                "channel": conv.channel,
                "question": user_msg.content if user_msg else "",
                "answer": bot_msg.content,
                "citations": citations,
                "retrieved_chunks": retrieved_chunks,
                "provider_used": bot_msg.provider_used,
                "latency_ms": bot_msg.latency_ms,
                "created_at": bot_msg.created_at.isoformat(),
                "feedback": (
                    {
                        "id": fb.id,
                        "vote": fb.vote,
                        "reason": fb.reason,
                        "comment": fb.comment,
                        "resolved": fb.resolved,
                        "resolution_note": fb.resolution_note,
                        "proposal": proposal_data,
                    }
                    if fb
                    else None
                ),
            }
        )
    return items


@router.post("/api/v1/admin/feedback/{feedback_id}/suggest-fix")
async def trigger_remediation_suggestion(
    feedback_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Run (or re-run) AI diagnosis + suggested fix + draft Golden Eval case for a downvoted answer."""
    fb = db.get(Feedback, feedback_id)
    if not fb:
        raise HTTPException(status_code=404, detail="Feedback entry not found")
    prop_id = await generate_remediation_for_feedback(feedback_id)
    if not prop_id:
        raise HTTPException(status_code=500, detail="Could not generate remediation suggestion")
    db.expire_all()
    prop = db.get(RemediationProposal, prop_id)
    return _serialize_proposal(prop, db)


@router.post("/api/v1/admin/remediations/{proposal_id}/approve")
def approve_remediation(
    proposal_id: int,
    payload: RemediationApproveRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Human admin verifies & approves AI suggestion -> publishes VerifiedQA + adds Golden Eval case."""
    prop = db.get(RemediationProposal, proposal_id)
    if not prop:
        raise HTTPException(status_code=404, detail="Remediation proposal not found")
    return approve_remediation_proposal(
        db,
        prop,
        admin_email=admin.email,
        final_answer=payload.final_answer,
        source_document_id=payload.source_document_id,
        source_page_num=payload.source_page_num,
        eval_override=payload.eval_override,
        add_verified_qa=payload.add_verified_qa,
        add_eval_case=payload.add_eval_case,
    )


@router.post("/api/v1/admin/remediations/{proposal_id}/reject")
def reject_remediation(
    proposal_id: int,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    prop = db.get(RemediationProposal, proposal_id)
    if not prop:
        raise HTTPException(status_code=404, detail="Remediation proposal not found")
    prop.status = "rejected"
    prop.reviewed_by = admin.email
    prop.reviewed_at = utcnow()
    db.commit()
    return {"proposal_id": prop.id, "status": prop.status}


@router.patch("/api/v1/admin/feedback/{feedback_id}")
def resolve_feedback(
    feedback_id: int,
    payload: FeedbackResolve,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    fb = db.get(Feedback, feedback_id)
    if not fb:
        raise HTTPException(status_code=404, detail="Feedback entry not found")
    fb.resolved = payload.resolved
    if payload.resolution_note is not None:
        fb.resolution_note = payload.resolution_note
    db.commit()
    db.refresh(fb)
    return {
        "id": fb.id,
        "resolved": fb.resolved,
        "resolution_note": fb.resolution_note,
    }


@router.get("/api/v1/admin/workspaces/{ws_id}/verified-qas")
def list_verified_qas(
    ws_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(VerifiedQA)
        .filter(VerifiedQA.workspace_id == ws_id)
        .order_by(VerifiedQA.id.desc())
        .all()
    )
    out = []
    for qa in rows:
        doc = db.get(Document, qa.source_document_id) if qa.source_document_id else None
        out.append(
            {
                "id": qa.id,
                "workspace_id": qa.workspace_id,
                "question": qa.question,
                "answer": qa.answer,
                "source_document_id": qa.source_document_id,
                "source_filename": doc.filename if doc else None,
                "source_page_num": qa.source_page_num,
                "created_by": qa.created_by,
                "created_at": qa.created_at.isoformat(),
            }
        )
    return out


@router.post("/api/v1/admin/workspaces/{ws_id}/verified-qas")
def create_verified_qa(
    ws_id: int,
    payload: VerifiedQACreate,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    ws = db.get(Workspace, ws_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    if payload.source_document_id is not None:
        src_doc = db.get(Document, payload.source_document_id)
        if not src_doc or src_doc.workspace_id != ws_id:
            raise HTTPException(
                status_code=404, detail="Source document not found in this workspace"
            )
    vec = embed_query_sync(payload.question.strip())
    qa = VerifiedQA(
        workspace_id=ws_id,
        question=payload.question.strip(),
        answer=payload.answer.strip(),
        source_document_id=payload.source_document_id,
        source_page_num=payload.source_page_num,
        embedding_blob=pack_vector(vec) if vec else None,
        embedding_dim=len(vec) if vec else 0,
        created_by=admin.email,
    )
    db.add(qa)
    db.commit()
    db.refresh(qa)
    return {
        "id": qa.id,
        "workspace_id": qa.workspace_id,
        "question": qa.question,
        "answer": qa.answer,
        "source_document_id": qa.source_document_id,
        "source_page_num": qa.source_page_num,
        "created_by": qa.created_by,
        "created_at": qa.created_at.isoformat(),
    }


@router.delete("/api/v1/admin/verified-qas/{qa_id}")
def delete_verified_qa(
    qa_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    qa = db.get(VerifiedQA, qa_id)
    if not qa:
        raise HTTPException(status_code=404, detail="Verified Q&A not found")
    db.delete(qa)
    db.commit()
    return {"deleted_id": qa_id}


@router.get("/api/v1/admin/workspaces/{ws_id}/eval-cases")
def list_eval_cases(
    ws_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(EvalCase)
        .filter(EvalCase.workspace_id == ws_id)
        .order_by(EvalCase.id.desc())
        .all()
    )
    return [_serialize_eval_case(r) for r in rows]


@router.post("/api/v1/admin/workspaces/{ws_id}/eval-cases")
def create_eval_case(
    ws_id: int,
    payload: EvalCaseCreate,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    ws = db.get(Workspace, ws_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    ev = EvalCase(
        workspace_id=ws_id,
        case_key=f"manual-{utcnow().strftime('%Y%m%d%H%M%S')}",
        question=payload.question.strip(),
        expected_pdf=payload.expected_pdf,
        expected_pages_json=payload.expected_pages,
        must_contain_json=payload.must_contain,
        must_not_contain_json=payload.must_not_contain,
        expect_abstain=payload.expect_abstain,
    )
    db.add(ev)
    db.commit()
    db.refresh(ev)
    return _serialize_eval_case(ev)


@router.delete("/api/v1/admin/eval-cases/{case_id}")
def delete_eval_case(
    case_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    ev = db.get(EvalCase, case_id)
    if not ev:
        raise HTTPException(status_code=404, detail="Eval case not found")
    db.delete(ev)
    db.commit()
    return {"deleted_id": case_id}


@router.post("/api/v1/admin/workspaces/{ws_id}/eval-cases/run")
async def run_workspace_eval_cases(
    ws_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """Execute all saved Golden Eval cases for this workspace and persist pass/fail results."""
    ws = db.get(Workspace, ws_id)
    if not ws:
        raise HTTPException(status_code=404, detail="Workspace not found")
    cases = (
        db.query(EvalCase)
        .filter(EvalCase.workspace_id == ws_id)
        .order_by(EvalCase.id.asc())
        .all()
    )
    results = []
    passed_count = 0
    for ev in cases:
        res = await handle_chat_turn(
            db,
            ws,
            ev.question,
            session_token=f"eval-{ev.id}-{secrets.token_hex(6)}",
            channel="eval",
        )
        ans_low = (res.get("answer") or "").lower()
        cits = res.get("citations") or []
        provider = res.get("provider_used") or ""
        conf = res.get("confidence") or ""

        if ev.expect_abstain:
            ok = (
                provider == "abstained-low-confidence"
                or conf == "low"
                or any(
                    p in ans_low
                    for p in (
                        "could not find",
                        "not mentioned",
                        "not found",
                        "not listed",
                        "not covered in the provided",
                        "not covered in the uploaded",
                    )
                )
            )
            details = "Abstained cleanly" if ok else f"Unexpected answer: {res.get('answer', '')[:120]}"
        else:
            notes = []
            if ev.expected_pdf:
                matched = [c for c in cits if ev.expected_pdf.lower() in (c.get("filename") or "").lower()]
                if not matched:
                    notes.append(f"missing PDF '{ev.expected_pdf}'")
                elif ev.expected_pages_json and not any(
                    c.get("page_num") in ev.expected_pages_json for c in matched
                ):
                    notes.append(f"missing page {ev.expected_pages_json}")
            missing = []
            for req in ev.must_contain_json or []:
                if isinstance(req, list):
                    if not any(str(opt).lower() in ans_low for opt in req):
                        missing.append(" OR ".join(str(x) for x in req))
                elif str(req).lower() not in ans_low:
                    missing.append(str(req))
            if missing:
                notes.append(f"missing facts: {missing}")
            forbidden = [b for b in (ev.must_not_contain_json or []) if str(b).lower() in ans_low]
            if forbidden:
                notes.append(f"forbidden terms: {forbidden}")
            ok = len(notes) == 0
            details = "PASS" if ok else "; ".join(notes)

        ev.last_status = "pass" if ok else "fail"
        ev.last_details = details
        ev.last_run_at = utcnow()
        if ok:
            passed_count += 1
        results.append(_serialize_eval_case(ev))

    db.commit()
    return {
        "total": len(cases),
        "passed": passed_count,
        "failed": len(cases) - passed_count,
        "pass_rate": round((passed_count / len(cases)) * 100, 1) if cases else None,
        "results": results,
    }

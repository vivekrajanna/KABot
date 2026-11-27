"""AI-assisted downvote diagnosis, suggested correction, and auto-generated Golden Eval case."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.chat.llm import (
    _complete_gemini,
    _complete_ollama,
    _complete_openai,
    build_extractive_answer,
    expand_search_queries,
    resolve_llm_provider,
)
from app.db.models import (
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
from app.db.session import SessionLocal
from app.retrieval.embeddings import embed_query_sync, pack_vector, sanitize_error_text
from app.retrieval.search import RetrievedChunk, hybrid_search

logger = logging.getLogger("ka-bot.remediation")

_REMEDIATION_SYSTEM_PROMPT = """You are a senior Knowledge Base QA Engineer reviewing a downvoted chatbot answer.
You are given:
- The employee's original question
- The bot's downvoted answer
- The employee's downvote reason and comment
- Deeper retrieved excerpts from the Knowledge Articles (numbered [1], [2], ...)

Your job is to return a valid JSON object ONLY (no markdown code fences, no extra prose) with these exact keys:
{
  "diagnosis": "1-2 sentences explaining why the original answer was wrong, incomplete, or off-topic.",
  "suggested_answer": "A clear, accurate, well-structured corrected answer strictly grounded in the excerpts with inline [1] citations.",
  "best_source_ref": 1,
  "must_contain": ["key exact number, term, or fact that any correct future answer must include"],
  "must_not_contain": ["any irrelevant/wrong term from the bad answer to guard against"],
  "expect_abstain": false
}

Rules:
- If the excerpts genuinely do not contain the answer, set "expect_abstain": true, keep "must_contain": [], and write a polite abstention in "suggested_answer".
- Keep "must_contain" to 1-3 short, concrete strings (like "$3,400", "20%", "60 visits", "physical therapy") that actually appear in your "suggested_answer".
- Return strictly valid JSON."""


def _extract_json_object(raw: str) -> Optional[Dict[str, Any]]:
    text = raw.strip()
    # Strip optional ```json ... ``` fences
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None


def _extract_fallback_facts(text: str) -> List[str]:
    """Pull key dollar amounts / percentages as deterministic eval assertions in Zero-LLM mode."""
    found: List[str] = []
    for m in re.findall(r"\$[\d,]+(?:\.\d+)?|\b\d{1,3}%", text):
        if m not in found:
            found.append(m)
        if len(found) >= 3:
            break
    return found


async def generate_remediation_for_feedback(feedback_id: int) -> Optional[int]:
    """Run deeper retrieval + AI remediation on a downvoted answer and store as pending_review."""
    db: Session = SessionLocal()
    try:
        fb = db.get(Feedback, feedback_id)
        if not fb or fb.vote != -1:
            return None
        bot_msg = db.get(Message, fb.message_id)
        if not bot_msg:
            return None
        conv = db.get(Conversation, bot_msg.conversation_id)
        if not conv:
            return None
        ws = db.get(Workspace, conv.workspace_id)
        if not ws:
            return None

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
        question = user_msg.content if user_msg else ""
        if not question.strip():
            return None

        proposal = (
            db.query(RemediationProposal)
            .filter(RemediationProposal.feedback_id == fb.id)
            .first()
        )
        if not proposal:
            proposal = RemediationProposal(
                workspace_id=ws.id,
                feedback_id=fb.id,
                message_id=bot_msg.id,
                status="generating",
            )
            db.add(proposal)
        else:
            proposal.status = "generating"
        db.commit()
        db.refresh(proposal)
        proposal_id = proposal.id
        ws_id = ws.id
        orig_answer = bot_msg.content
        reason = fb.reason or ""
        comment = fb.comment or ""
    finally:
        db.close()

    try:
        # Deeper search combining original question + employee feedback hint
        search_hint = question
        if comment:
            search_hint = f"{question} {comment}"
        expanded = await expand_search_queries(search_hint)

        def _search_sync() -> List[RetrievedChunk]:
            s_db = SessionLocal()
            try:
                return hybrid_search(
                    s_db,
                    ws_id,
                    question,
                    top_k=10,
                    extra_queries=expanded + ([comment] if comment else []),
                )
            finally:
                s_db.close()

        chunks: List[RetrievedChunk] = await asyncio.to_thread(_search_sync)

        provider = resolve_llm_provider()
        diagnosis = ""
        suggested_answer = ""
        best_chunk: Optional[RetrievedChunk] = chunks[0] if chunks else None
        must_contain: List[str] = []
        must_not_contain: List[str] = []
        expect_abstain = len(chunks) == 0

        if provider != "none" and chunks:
            context_blocks = []
            for idx, ch in enumerate(chunks[:8], start=1):
                hdr = f"[{idx}] {ch.filename} | Page {ch.page_num}"
                if ch.section_heading:
                    hdr += f" | {ch.section_heading}"
                context_blocks.append(f"{hdr}\n{ch.content[:1200]}")

            user_prompt = (
                f"Original Question: {question}\n\n"
                f"Downvoted Answer:\n{orig_answer[:1200]}\n\n"
                f"Employee Feedback Reason: {reason or 'Not specified'}\n"
                f"Employee Feedback Comment: {comment or 'None'}\n\n"
                f"Deeper Retrieved Excerpts:\n\n" + "\n\n---\n\n".join(context_blocks)
            )
            messages = [
                {"role": "system", "content": _REMEDIATION_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]
            raw = ""
            if provider == "ollama":
                raw = await _complete_ollama(messages, timeout=90.0)
            elif provider == "openai":
                raw = await _complete_openai(messages, timeout=90.0)
            elif provider == "gemini":
                raw = await _complete_gemini(messages, timeout=90.0)

            parsed = _extract_json_object(raw)
            if parsed:
                diagnosis = str(parsed.get("diagnosis") or "").strip()
                suggested_answer = str(parsed.get("suggested_answer") or "").strip()
                expect_abstain = bool(parsed.get("expect_abstain", False))
                raw_mc = parsed.get("must_contain") or []
                must_contain = [str(x).strip() for x in raw_mc if str(x).strip()][:5]
                raw_mnc = parsed.get("must_not_contain") or []
                must_not_contain = [str(x).strip() for x in raw_mnc if str(x).strip()][:5]
                ref_idx = parsed.get("best_source_ref")
                if isinstance(ref_idx, int) and 1 <= ref_idx <= len(chunks):
                    best_chunk = chunks[ref_idx - 1]

        # Clean fallback if Zero-LLM mode or model returned malformed JSON
        if not suggested_answer:
            if chunks:
                diagnosis = diagnosis or (
                    f"Re-ran deeper retrieval ({len(chunks)} chunks) based on downvote"
                    + (f" ({reason})" if reason else "")
                    + ". Review and refine the grounded excerpt below before approving."
                )
                suggested_answer = build_extractive_answer(question, chunks[:3])
                must_contain = must_contain or _extract_fallback_facts(chunks[0].content)
            else:
                diagnosis = (
                    "No matching Knowledge Article chunks were found for this question. "
                    "Approve as an abstention eval case or upload the missing PDF."
                )
                suggested_answer = (
                    "I could not find information about this topic in the uploaded Knowledge Articles. "
                    "Please verify with your HR or benefits administrator."
                )
                expect_abstain = True

        eval_draft: Dict[str, Any] = {
            "question": question,
            "expected_pdf": best_chunk.filename if (best_chunk and not expect_abstain) else None,
            "expected_pages": [best_chunk.page_num] if (best_chunk and not expect_abstain) else [],
            "must_contain": must_contain if not expect_abstain else [],
            "must_not_contain": must_not_contain,
            "expect_abstain": expect_abstain,
        }

        db = SessionLocal()
        try:
            proposal = db.get(RemediationProposal, proposal_id)
            if not proposal:
                return None
            proposal.status = "pending_review"
            proposal.diagnosis = diagnosis
            proposal.suggested_answer = suggested_answer
            proposal.source_document_id = (
                best_chunk.document_id if (best_chunk and not expect_abstain) else None
            )
            proposal.source_page_num = (
                best_chunk.page_num if (best_chunk and not expect_abstain) else None
            )
            proposal.suggested_eval_json = eval_draft
            db.commit()
            logger.info(
                "Generated AI remediation proposal #%d for feedback #%d (awaiting human verification).",
                proposal_id,
                feedback_id,
            )
            return proposal_id
        finally:
            db.close()

    except Exception as exc:
        safe_err = sanitize_error_text(exc)[:400]
        logger.warning("Failed generating remediation for feedback #%d: %s", feedback_id, safe_err)
        db = SessionLocal()
        try:
            proposal = db.get(RemediationProposal, proposal_id)
            if proposal:
                proposal.status = "failed"
                proposal.diagnosis = f"AI remediation failed: {safe_err}"
                db.commit()
        finally:
            db.close()
        return None


def approve_remediation_proposal(
    db: Session,
    proposal: RemediationProposal,
    *,
    admin_email: str,
    final_answer: Optional[str] = None,
    source_document_id: Optional[int] = None,
    source_page_num: Optional[int] = None,
    eval_override: Optional[Dict[str, Any]] = None,
    add_verified_qa: bool = True,
    add_eval_case: bool = True,
) -> Dict[str, Any]:
    """Human admin approves a suggestion -> applies VerifiedQA fix + adds persistent Golden Eval case."""
    if proposal.status == "approved":
        raise HTTPException(
            status_code=409,
            detail="Remediation proposal has already been approved.",
        )
    answer = (final_answer if final_answer is not None else proposal.suggested_answer).strip()
    doc_id = source_document_id if source_document_id is not None else proposal.source_document_id
    page_num = source_page_num if source_page_num is not None else proposal.source_page_num

    eval_cfg = dict(proposal.suggested_eval_json or {})
    if eval_override:
        eval_cfg.update(eval_override)

    question = str(eval_cfg.get("question") or "").strip()
    if not question:
        bot_msg = db.get(Message, proposal.message_id)
        if bot_msg:
            u_msg = (
                db.query(Message)
                .filter(
                    Message.conversation_id == bot_msg.conversation_id,
                    Message.role == "user",
                    Message.id < bot_msg.id,
                )
                .order_by(Message.id.desc())
                .first()
            )
            question = u_msg.content if u_msg else ""

    verified_qa_id: Optional[int] = None
    if add_verified_qa and question and answer:
        vec = embed_query_sync(question)
        vqa = VerifiedQA(
            workspace_id=proposal.workspace_id,
            question=question,
            answer=answer,
            source_document_id=doc_id,
            source_page_num=page_num,
            embedding_blob=pack_vector(vec) if vec else None,
            embedding_dim=len(vec) if vec else 0,
            created_by=admin_email,
        )
        db.add(vqa)
        db.flush()
        verified_qa_id = vqa.id

    eval_case_id: Optional[int] = None
    if add_eval_case and question:
        expected_pdf = eval_cfg.get("expected_pdf")
        if not expected_pdf and doc_id:
            src_doc = db.get(Document, doc_id)
            expected_pdf = src_doc.filename if src_doc else None
        slug = re.sub(r"[^a-z0-9]+", "-", question.lower()).strip("-")[:40] or f"fix-{proposal.id}"
        ev = EvalCase(
            workspace_id=proposal.workspace_id,
            source_proposal_id=proposal.id,
            case_key=f"downvote-{proposal.id}-{slug}",
            question=question,
            expected_pdf=expected_pdf,
            expected_pages_json=list(eval_cfg.get("expected_pages") or ([page_num] if page_num else [])),
            must_contain_json=list(eval_cfg.get("must_contain") or []),
            must_not_contain_json=list(eval_cfg.get("must_not_contain") or []),
            expect_abstain=bool(eval_cfg.get("expect_abstain", False)),
        )
        db.add(ev)
        db.flush()
        eval_case_id = ev.id

    proposal.suggested_answer = answer
    proposal.source_document_id = doc_id
    proposal.source_page_num = page_num
    proposal.suggested_eval_json = eval_cfg
    proposal.status = "approved"
    proposal.reviewed_by = admin_email
    proposal.reviewed_at = utcnow()

    fb = db.get(Feedback, proposal.feedback_id)
    if fb:
        fb.resolved = True
        fb.resolution_note = (
            f"Approved AI fix by {admin_email}"
            + (f" (VerifiedQA #{verified_qa_id})" if verified_qa_id else "")
            + (f" + EvalCase #{eval_case_id}" if eval_case_id else "")
        )

    db.commit()
    return {
        "proposal_id": proposal.id,
        "status": proposal.status,
        "verified_qa_id": verified_qa_id,
        "eval_case_id": eval_case_id,
    }

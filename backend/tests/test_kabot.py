"""End-to-end backend tests for KA Bot (PDF/ZIP ingestion, OCRia-nano-1, citations, feedback, cascade delete)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.db.bootstrap import seed_initial_data
from app.db.models import Chunk, Document, DocumentPage
from app.db.session import SessionLocal, init_db, reconfigure_database
from app.ingestion.worker import claim_next_job_id, process_document_sync
from app.main import app


def make_sample_pdf(title: str, rows: list[tuple[str, str, str]]) -> bytes:
    """Create a valid born-digital PDF with an SBC-style ruled 3-column table."""
    lines = [
        f"BT /F1 14 Tf 40 750 Td ({title}) Tj ET",
        "BT /F1 10 Tf 40 730 Td (Coverage Period: 01/01/2026 - 12/31/2026 | Plan Type: PPO) Tj ET",
        "0.5 w",
    ]
    top_y = 690
    row_h = 30
    total_rows = len(rows) + 1
    bottom_y = top_y - total_rows * row_h

    for i in range(total_rows + 1):
        y = top_y - i * row_h
        lines.append(f"40 {y} m 570 {y} l S")
    for x in (40, 210, 370, 570):
        lines.append(f"{x} {top_y} m {x} {bottom_y} l S")

    # Header
    hy = top_y - 20
    lines.append(f"BT /F1 9 Tf 45 {hy} Td (Important Questions) Tj ET")
    lines.append(f"BT /F1 9 Tf 215 {hy} Td (Answers) Tj ET")
    lines.append(f"BT /F1 9 Tf 375 {hy} Td (Why This Matters:) Tj ET")

    for idx, (c1, c2, c3) in enumerate(rows, start=1):
        ry = top_y - idx * row_h - 20
        lines.append(f"BT /F1 9 Tf 45 {ry} Td ({c1}) Tj ET")
        lines.append(f"BT /F1 9 Tf 215 {ry} Td ({c2}) Tj ET")
        lines.append(f"BT /F1 9 Tf 375 {ry} Td ({c3}) Tj ET")

    stream = "\n".join(lines).encode("latin-1")
    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("latin-1")
        + stream
        + b"\nendstream\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("latin-1"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "latin-1"
        )
    )
    return bytes(out)


@pytest.fixture()
def client(tmp_path: Path):
    settings.data_dir = tmp_path / "data"
    settings.database_url = None
    settings.llm_provider = "none"
    settings.embed_provider = "none"
    settings.enable_background_worker = False
    settings.ensure_dirs()
    reconfigure_database(settings.resolved_database_url)
    init_db()
    db = SessionLocal()
    try:
        seed_initial_data(db)
    finally:
        db.close()

    with TestClient(app) as tc:
        yield tc


def _admin_headers(client: TestClient) -> dict:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": settings.default_admin_email, "password": settings.default_admin_password},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _drain_worker_queue() -> int:
    processed = 0
    while True:
        doc_id = claim_next_job_id()
        if doc_id is None:
            break
        process_document_sync(doc_id)
        processed += 1
    return processed


def test_full_lifecycle_pdf_chat_citations_feedback_and_cascade_delete(client: TestClient):
    headers = _admin_headers(client)
    ws = client.get("/api/v1/admin/workspaces", headers=headers).json()[0]
    ws_id = ws["id"]
    bot_key = ws["embed_key"]

    # 1. Upload an SBC PDF
    pdf_bytes = make_sample_pdf(
        "Acme Health PPO Plan Summary",
        [
            ("What is the overall deductible?", "$1,500 Ind / $3,000 Fam", "Pay costs up to deductible."),
            ("Emergency room copay?", "$250 per visit", "Waived if admitted."),
            ("Out-of-pocket limit?", "$5,000 Ind / $10,000 Fam", "Most you could pay."),
        ],
    )
    up = client.post(
        f"/api/v1/admin/workspaces/{ws_id}/upload",
        headers=headers,
        files={"file": ("acme_ppo_sbc.pdf", pdf_bytes, "application/pdf")},
        data={"tags": "benefits,2026"},
    )
    assert up.status_code == 200, up.text
    up_data = up.json()
    assert up_data["queued"] == 1
    doc_id = up_data["document_ids"][0]

    # Run ingestion worker synchronously
    assert _drain_worker_queue() == 1

    # Verify document detail has pages & table chunks
    detail = client.get(f"/api/v1/admin/documents/{doc_id}", headers=headers).json()
    assert detail["status"] == "indexed"
    assert detail["page_count"] == 1
    assert len(detail["chunks"]) >= 1
    assert any(c["block_type"] == "table" for c in detail["chunks"])

    # 2. Employee asks a question via plain JSON chat
    chat_resp = client.post(
        f"/api/v1/chat?bot_key={bot_key}",
        json={"question": "What is the overall deductible?", "channel": "standalone"},
    )
    assert chat_resp.status_code == 200, chat_resp.text
    chat_data = chat_resp.json()
    assert "$1,500" in chat_data["answer"]
    assert len(chat_data["citations"]) >= 1
    cit = chat_data["citations"][0]
    assert cit["filename"] == "acme_ppo_sbc.pdf"
    assert cit["page_num"] == 1
    assert cit["bbox"] is not None

    # 3. Verify lazy visual page screenshot AND direct inline PDF endpoints work with bot_key
    img_resp = client.get(cit["page_image_url"])
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"] == "image/png"
    assert img_resp.content[:8] == b"\x89PNG\r\n\x1a\n"

    pdf_resp = client.get(cit["document_url"].split("#")[0])
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert pdf_resp.content[:5] == b"%PDF-"

    # 4. Employee asks via SSE stream endpoint
    stream_resp = client.post(
        f"/api/v1/chat/stream?bot_key={bot_key}",
        json={
            "question": "Emergency room copay",
            "session_token": chat_data["session_token"],
            "channel": "widget",
        },
    )
    assert stream_resp.status_code == 200
    assert "text/event-stream" in stream_resp.headers["content-type"]
    assert "$250" in stream_resp.text
    assert "event: done" in stream_resp.text

    # 5. Employee downvotes first answer -> automatically triggers AI remediation proposal (awaiting human verify)
    msg_id = chat_data["message_id"]
    fb_resp = client.post(
        f"/api/v1/feedback?bot_key={bot_key}",
        json={"message_id": msg_id, "vote": -1, "reason": "Missing detail", "comment": "Clarify family limit"},
    )
    assert fb_resp.status_code == 200
    assert fb_resp.json()["remediation_triggered"] is True

    logs = client.get(
        f"/api/v1/admin/workspaces/{ws_id}/qa-logs?vote=down", headers=headers
    ).json()
    assert len(logs) == 1
    assert logs[0]["feedback"]["vote"] == -1
    assert logs[0]["question"] == "What is the overall deductible?"
    prop = logs[0]["feedback"]["proposal"]
    assert prop is not None
    assert prop["status"] == "pending_review"
    assert prop["suggested_answer"]
    assert prop["suggested_eval"]["question"] == "What is the overall deductible?"

    # Human Admin verifies & approves AI suggestion -> creates VerifiedQA + Golden Eval case atomically
    approve_resp = client.post(
        f"/api/v1/admin/remediations/{prop['id']}/approve",
        headers=headers,
        json={
            "final_answer": "Verified: Individual deductible is $1,500 and Family deductible is $3,000 in-network.",
            "eval_override": {"must_contain": ["$1,500", "$3,000"]},
            "add_verified_qa": True,
            "add_eval_case": True,
        },
    )
    assert approve_resp.status_code == 200, approve_resp.text
    approve_data = approve_resp.json()
    assert approve_data["verified_qa_id"] is not None
    assert approve_data["eval_case_id"] is not None

    # Running workspace Golden Eval suite passes the newly added regression test!
    eval_run = client.post(
        f"/api/v1/admin/workspaces/{ws_id}/eval-cases/run", headers=headers
    )
    assert eval_run.status_code == 200, eval_run.text
    assert eval_run.json()["total"] == 1
    assert eval_run.json()["passed"] == 1

    # Asking again now returns the Admin Verified Answer
    chat2 = client.post(
        f"/api/v1/chat?bot_key={bot_key}",
        json={"question": "What is the overall deductible?"},
    ).json()
    assert chat2["provider_used"] == "verified_qa"
    assert "Verified: Individual deductible is $1,500" in chat2["answer"]

    # 6. Admin inline chunk edit updates FTS5 immediately
    first_chunk_id = detail["chunks"][0]["id"]
    edit_resp = client.patch(
        f"/api/v1/admin/chunks/{first_chunk_id}",
        headers=headers,
        json={"content": "Updated dental orthodontia benefit: $2,000 lifetime maximum."},
    )
    assert edit_resp.status_code == 200
    chat3 = client.post(
        f"/api/v1/chat?bot_key={bot_key}",
        json={"question": "dental orthodontia lifetime maximum"},
    ).json()
    assert "$2,000 lifetime maximum" in chat3["answer"]

    # 7. Admin analytics reflects votes and documents
    stats = client.get(f"/api/v1/admin/workspaces/{ws_id}/analytics", headers=headers).json()
    assert stats["indexed_documents"] == 1
    assert stats["downvotes"] == 1
    assert stats["verified_qas"] == 1

    # 8. Admin deletes document -> cascades completely (zero stale chunks/FTS5/files)
    del_resp = client.delete(f"/api/v1/admin/documents/{doc_id}", headers=headers)
    assert del_resp.status_code == 200

    db = SessionLocal()
    try:
        assert db.query(Document).filter(Document.id == doc_id).count() == 0
        assert db.query(DocumentPage).filter(DocumentPage.document_id == doc_id).count() == 0
        assert db.query(Chunk).filter(Chunk.document_id == doc_id).count() == 0
    finally:
        db.close()

    # Querying removed content now finds nothing
    chat4 = client.post(
        f"/api/v1/chat?bot_key={bot_key}",
        json={"question": "dental orthodontia lifetime maximum"},
    ).json()
    assert chat4["citations"] == []


def test_bulk_zip_upload_safety_dedupe_and_error_isolation(client: TestClient):
    headers = _admin_headers(client)
    ws = client.get("/api/v1/admin/workspaces", headers=headers).json()[0]
    ws_id = ws["id"]

    pdf_a = make_sample_pdf(
        "Dental Policy 2026",
        [("Annual maximum?", "$2,000 per member", "Resets Jan 1.")],
    )
    pdf_b = make_sample_pdf(
        "Vision Policy 2026",
        [("Eye exam copay?", "$15 copay", "Once every 12 months.")],
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("2026/Dental/dental.pdf", pdf_a)
        zf.writestr("2026/Dental/dental_duplicate.pdf", pdf_a)  # duplicate hash
        zf.writestr("2026/Vision/vision.pdf", pdf_b)
        zf.writestr("2026/corrupt.pdf", b"not-a-valid-pdf-stream")
        zf.writestr("notes.txt", b"should be skipped")
        zf.writestr("__MACOSX/._hidden.pdf", pdf_a)
        zf.writestr("../escape.pdf", pdf_a)  # zip-slip attempt
    buf.seek(0)

    up = client.post(
        f"/api/v1/admin/workspaces/{ws_id}/upload",
        headers=headers,
        files={"file": ("company_kas.zip", buf.getvalue(), "application/zip")},
    )
    assert up.status_code == 200, up.text
    res = up.json()
    assert res["queued"] == 3  # dental, vision, corrupt
    assert res["skipped"] == 2  # notes.txt + ../escape.pdf

    # Drain worker: 2 valid PDFs index cleanly, 1 corrupt PDF fails without stopping others
    assert _drain_worker_queue() == 3

    batch = client.get(f"/api/v1/admin/batches/{res['batch_id']}", headers=headers).json()
    assert batch["indexed_count"] == 2
    assert batch["failed_count"] == 1

    # Verify folder-to-tags worked
    docs = client.get(f"/api/v1/admin/workspaces/{ws_id}/documents", headers=headers).json()
    dental_doc = next(d for d in docs if d["filename"] == "dental.pdf")
    assert "2026" in dental_doc["tags"]
    assert "Dental" in dental_doc["tags"]

    # Delete entire batch cleanly
    del_batch = client.delete(f"/api/v1/admin/batches/{res['batch_id']}", headers=headers)
    assert del_batch.status_code == 200
    assert del_batch.json()["deleted_documents"] == 3


def test_security_hardening_regressions(client: TestClient, tmp_path: Path):
    from app.retrieval.embeddings import sanitize_error_text

    headers = _admin_headers(client)

    # 1. Secret sanitizer redacts keys & tokens completely
    leaked = sanitize_error_text(
        "Client error for url 'https://api.example.com/v1?key=AIzaSySecret123456789012345' Bearer eyJhbGciOi.abc.def sk-secretkey1234567890"
    )
    assert "AIzaSy" not in leaked
    assert "eyJhbGciOi" not in leaked
    assert "sk-secretkey" not in leaked

    # 2. SPA catch-all blocks path traversal outside frontend_dist_dir
    fake_dist = tmp_path / "dist"
    fake_dist.mkdir()
    (fake_dist / "index.html").write_text("<html>SPA</html>", encoding="utf-8")
    secret_outside = tmp_path / "secret.txt"
    secret_outside.write_text("TOP_SECRET_DATA", encoding="utf-8")
    orig_dist = settings.frontend_dist_dir
    settings.frontend_dist_dir = fake_dist
    try:
        r_trav = client.get("/../secret.txt")
        assert "TOP_SECRET_DATA" not in r_trav.text
        r_abs = client.get("//etc/passwd")
        assert "root:" not in r_abs.text
    finally:
        settings.frontend_dist_dir = orig_dist

    # 3. Workspace isolation & allowed_origins + CSP enforcement
    exec_ws = client.post(
        "/api/v1/admin/workspaces",
        headers=headers,
        json={
            "name": "Executive Only",
            "slug": "exec-only",
            "allowed_origins": ["https://intranet.acme.com"],
        },
    ).json()
    # Unauthenticated slug lookup MUST be rejected (cannot steal embed_key)
    unauth_slug = client.get("/api/v1/workspaces/public?workspace_slug=exec-only")
    assert unauth_slug.status_code == 401

    # Disallowed cross-origin browser request MUST be rejected with 403
    bad_origin = client.get(
        f"/api/v1/workspaces/public?bot_key={exec_ws['embed_key']}",
        headers={"Origin": "https://evil.example"},
    )
    assert bad_origin.status_code == 403

    # Allowed origin succeeds
    good_origin = client.get(
        f"/api/v1/workspaces/public?bot_key={exec_ws['embed_key']}",
        headers={"Origin": "https://intranet.acme.com"},
    )
    assert good_origin.status_code == 200

    # /embed emits strict CSP frame-ancestors header
    settings.frontend_dist_dir = fake_dist
    try:
        embed_resp = client.get(f"/embed?key={exec_ws['embed_key']}")
        csp = embed_resp.headers.get("content-security-policy", "")
        assert "frame-ancestors 'self' https://intranet.acme.com" in csp
    finally:
        settings.frontend_dist_dir = orig_dist

    # 4. Admin JWT is rejected in ?token= query param on /api/v1/pages/..., accepted in Header, Cache-Control is private
    pdf_bytes = make_sample_pdf("Exec Bonus 2026", [("Bonus target?", "25%", "Annual target.")])
    up = client.post(
        f"/api/v1/admin/workspaces/{exec_ws['id']}/upload",
        headers=headers,
        files={"file": ("exec_bonus.pdf", pdf_bytes, "application/pdf")},
    ).json()
    doc_id = up["document_ids"][0]
    assert _drain_worker_queue() == 1

    raw_jwt = headers["Authorization"].split(" ", 1)[1]
    assert client.get(f"/api/v1/pages/{doc_id}/1/image?token={raw_jwt}").status_code == 401
    ok_img = client.get(f"/api/v1/pages/{doc_id}/1/image", headers=headers)
    assert ok_img.status_code == 200
    assert "private" in ok_img.headers.get("cache-control", "")
    assert client.get(f"/api/v1/pages/{doc_id}/99/image", headers=headers).status_code == 404

    # 5. Password rotation works & invalidates old password
    chg = client.post(
        "/api/v1/auth/change-password",
        headers=headers,
        json={"current_password": settings.default_admin_password, "new_password": "NewStrongPassword!2026"},
    )
    assert chg.status_code == 200
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": settings.default_admin_email, "password": settings.default_admin_password},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"email": settings.default_admin_email, "password": "NewStrongPassword!2026"},
        ).status_code
        == 200
    )


def test_document_focus_prevents_unrelated_document_leakage(client: TestClient):
    """Asking about a specific named topic ('harvard document') must not leak unrelated docs containing 'document'/'know'."""
    headers = _admin_headers(client)
    ws = client.get("/api/v1/admin/workspaces", headers=headers).json()[0]
    ws_id = ws["id"]
    bot_key = ws["embed_key"]

    harvard_pdf = make_sample_pdf(
        "Harvard Business School Digital Transformation",
        [
            ("Platform trust?", "Platforms fail without two-sided trust.", "Core Harvard finding."),
            ("Network effects?", "Scale reinforces ecosystem defensibility.", "Strategic advantage."),
        ],
    )
    handbook_pdf = make_sample_pdf(
        "Employee Handbook",
        [
            ("Employment document?", "All staff must know employment documentation rules.", "Required policy."),
            ("Meal breaks?", "30-minute unpaid meal break after 5 hours.", "Know your breaks."),
        ],
    )

    for fname, data in [
        ("article-bundle-digital-transformation.pdf", harvard_pdf),
        ("Employee-Handbook-for-Nonprofits-and-Small-Businesses.pdf", handbook_pdf),
    ]:
        up = client.post(
            f"/api/v1/admin/workspaces/{ws_id}/upload",
            headers=headers,
            files={"file": (fname, data, "application/pdf")},
        )
        assert up.status_code == 200, up.text
    assert _drain_worker_queue() == 2

    chat = client.post(
        f"/api/v1/chat?bot_key={bot_key}",
        json={"question": "what should I know from harvard document"},
    )
    assert chat.status_code == 200, chat.text
    payload = chat.json()
    cited_files = {c["filename"] for c in payload["citations"]}
    assert cited_files == {"article-bundle-digital-transformation.pdf"}, cited_files



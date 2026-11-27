# KA Bot — System Architecture & Design

This document describes the end-to-end architecture, data flows, SQL data model, and engineering design decisions of **KA Bot**.

---

## 1. High-Level Deployment Architecture

KA Bot is packaged as a **single multi-stage Docker container** backed by one persistent volume (`/data`), with zero external broker or database containers required to start.

```mermaid
flowchart TB
    subgraph Clients["Clients & Integrations"]
        AdminUI["Admin Portal (/admin)\nUpload PDF/ZIP · Parse Inspector\nQ&A Review · AI Fixes · Golden Evals"]
        ChatUI["Standalone Employee Chat (/chat)\nBatched SSE · Grouped Citations\nVisual BBox Drawer · Direct PDF Links"]
        HostApp["Any Company Web App\nShadow-DOM /widget.js or /embed iframe"]
    end

    subgraph Container["Single Docker Container (FastAPI + Uvicorn :8000)"]
        API["REST & SSE API (/api/v1/*)"]
        Worker["Durable Background Worker Pool\nLiteParse + baked-in OCRia-nano-1"]
        RAG["Retrieval & Grounded Chat Engine\nTopic-Switch Filter · Multi-Query RRF\nConfidence Scoring · Verified Q&A"]
        Remediator["AI Downvote Remediation Engine\nDeeper Search · Diagnosis · Auto-Eval"]
        Static["Built React SPA + widget.js (/app/static)"]
    end

    subgraph Storage["Persistent Volume (/data)"]
        SQLite[("SQLite /data/kabot.db\nWAL + FTS5 + JSON\n(SQLAlchemy -> Postgres-ready)")]
        Uploads["/data/uploads/{ws_id}/*.pdf"]
        Shots["/data/screenshots/{doc_id}/page_N.png\n(Lazily rendered & cached)"]
    end

    LLM["Pluggable AI Provider\nOllama ($0 local) · Zero-LLM Extractive\nGemini API · OpenAI-Compatible API"]

    AdminUI & ChatUI & HostApp --> API
    AdminUI & ChatUI & HostApp --> Static
    API --> RAG
    API --> Remediator
    API --> SQLite
    Worker --> SQLite
    Worker --> Uploads
    API --> Shots
    RAG --> SQLite
    RAG --> LLM
    Remediator --> SQLite
    Remediator --> LLM
```

---

## 2. Ingestion & Resilient Parsing Pipeline

Designed to handle both single PDFs and **bulk `.zip` archives of 100s–1,000+ PDFs** safely on CPU without blocking live employee chat:

```mermaid
flowchart LR
    Up["Upload .pdf or .zip"] --> Guard["Streaming Unpack & Guards\nZip-Bomb · Zip-Slip · __MACOSX skip\nSubfolder -> Tags · SHA-256 Dedupe"]
    Guard --> Queue["SQL Durable Queue\ningestion_batches + ingestion_jobs"]
    Queue --> Pool["Bounded Worker Pool\nPARSE_CONCURRENCY=2\nStartup Crash Recovery"]
    Pool --> Parse["LiteParse + OCRia-nano-1\nparse_batches(25) + tablenet.bin\nAuto Per-Page Panic Fallback\nParse Audit Warnings (Needs Review)"]
    Parse --> Chunk["Structure-Aware Chunker\nStrip Repeated Running Headers\nReset Page Headings · Repeat Table Headers\nUnion Bounding Boxes (bbox_json)"]
    Chunk --> Embed["Pluggable Embeddings\nNomic search_document: prefix\nBatched with Backoff"]
    Embed --> Commit["Single Short SQLite TX\ndocument_pages + chunks + FTS5 triggers"]
```

### Key Parsing Safeguards
- **Per-Page Panic Recovery (`backend/app/ingestion/parser.py`):** If a complex carrier PDF triggers a native `PanicException` inside LiteParse's `tablenet.bin` on a specific page, the parser automatically recovers page-by-page—preserving full `OCRia-nano-1 + tablenet.bin` output on healthy pages while falling back cleanly to LiteParse's heuristic Markdown/table parser on the affected page, and records a **`Needs Review`** warning in `/admin`.
- **Running Header Deduplication (`backend/app/ingestion/chunker.py`):** Automatically detects headings repeating across pages (e.g., carrier banners on every page of an SBC) and removes them from chunks and section headings.
- **Table Fidelity:** Large tables split across row groups while repeating the Markdown header row in every chunk and preserving union bounding boxes (`x, y, width, height`).
- **Lazy Page Screenshots (`backend/app/api/pages.py`):** Page PNGs are rendered on-demand on first citation preview or Parse Inspector open (`LiteParse.screenshot()`) and cached to `/data/screenshots/`, saving disk and CPU on bulk ZIP uploads.
- **Atomic Cascading Delete:** Deleting a PDF or entire batch removes `documents`, `document_pages`, `chunks`, `chunks_fts` (via SQLite triggers), embeddings, original PDF files, and cached screenshots in one operation—preventing stale citations.

---

## 3. Retrieval, Topic-Switch Isolation & Grounded Chat Pipeline

```mermaid
flowchart TD
    Q["Employee Question"] --> VQA{"Admin Verified Q&A\nMatch (>= 0.78)?"}
    VQA -- Yes --> ReturnVQA["Return Admin Verified Answer\nconfidence='verified' + linked PDF citation"]
    VQA -- No --> Expand["LLM Multi-Query Expansion\n(2-3 formal policy search phrases)"]
    Expand --> Hybrid["Hybrid Retrieval (RRF)\nSQLite FTS5 BM25 + Cosine Vector (>= 0.42)\nSynonym Expansion + Plan-Category & Table Ranking"]
    Hybrid --> Conf["Confidence Calibration\nhigh · medium · low"]
    Conf -- "low + no lexical hit" --> Abstain["Safe Abstention\n(No hallucination or irrelevant padding)"]
    Conf -- "high / medium" --> Hist["Topic-Switch History Filter\nOnly pass prior turns on true follow-ups"]
    Hist --> Gen["Document-Agnostic Grounded LLM\n(Ollama / Gemini / OpenAI / Zero-LLM Extractive)\nPlain JSON (/chat) or Batched SSE (/chat/stream)"]
    Gen --> Cite["Grouped Per-Document Citations\nUnique Page Pills + BBox Highlight + Direct #page=N PDF"]
```

### Key Retrieval & UX Design Decisions
- **Document-Agnostic Prompting:** Adapts to any uploaded document (business articles, employee handbooks, HR policies, insurance SBCs, SOPs). Only renders comparison tables when the source excerpts themselves contain them.
- **Topic-Switch Isolation (`_select_relevant_history`):** Prevents cross-topic bleed when an employee switches from one PDF/subject to another within the same chat session.
- **Nomic Task Prefixes (`backend/app/retrieval/embeddings.py`):** Automatically applies `search_document:` at index time and `search_query:` at query time when using `nomic-embed-text`.
- **Smooth Streaming & Grouped Citations (`frontend/src/pages/ChatPage.tsx`):** Fixed `h-screen` scroll container with 75ms batched token flushes (no scroll jitter) and citations grouped into one compact row per document with deduplicated page buttons (`p.11`, `p.12`) + **Open PDF ↗**.

---

## 4. Human-in-the-Loop Downvote Remediation & Golden Evals

```mermaid
flowchart LR
    Down["Employee Downvotes (👎)\n+ reason & optional comment"] --> Bg["Background AI Remediation\nDeeper Search (top_k=10)\nDiagnosis + Corrected Answer + Draft Eval"]
    Bg --> Queue["remediation_proposals\nstatus='pending_review'\n(Awaiting Human Verification)"]
    Queue --> Review["Admin Portal (/admin)\nReview Diagnosis · Edit Answer\nEdit must_contain Eval Assertions"]
    Review -- "Verify, Apply Fix & Add Eval" --> Apply["Atomic Publish:\n1. Create VerifiedQA override\n2. Add EvalCase to Golden Suite\n3. Mark Feedback Resolved"]
    Review -- "Reject" --> Rej["Dismiss Proposal\n(Live KB untouched)"]
    Apply --> RunEval["In-App & CLI Golden Eval Runner\nRecall@K · Fact Accuracy · Abstention Guard"]
```

---

## 5. SQL Database Schema

Managed via **SQLAlchemy 2.0** (`backend/app/db/models.py`). Runs on **SQLite** (WAL mode, `foreign_keys=ON`, FTS5 triggers) out of the box and switches to **PostgreSQL** via `DATABASE_URL`:

| Table | Role & Cascade Behavior |
|---|---|
| `workspaces` | Multi-company/bot tenant config: branding, `embed_key`, `allowed_origins_json`, `system_prompt_override` |
| `admin_users` | Admin accounts using stdlib PBKDF2-SHA256 (`310,000` iterations) + JWT Bearer auth |
| `ingestion_batches` | Bulk PDF/ZIP upload batch telemetry (`queued`, `indexed`, `duplicate`, `skipped`, `failed`) |
| `documents` | Uploaded PDF metadata, `sha256`, `tags_json`, `status`, `parse_config_json` (including `_parse_warnings`), `is_active` |
| `ingestion_jobs` | Durable SQL job queue (`queued` → `processing` → `done` / `failed` / `cancelled`) |
| `document_pages` | Per-page viewport dimensions, `needs_ocr`, Markdown, `blocks_json`, cached `screenshot_path` (`CASCADE` on doc delete) |
| `chunks` | Citation-ready text/table units with `section_heading`, `bbox_json`, packed float32 `embedding_blob`, `is_admin_edited` (`CASCADE` on doc delete) |
| `chunks_fts` | SQLite FTS5 virtual table synced automatically via `INSERT`/`UPDATE`/`DELETE` triggers on `chunks` |
| `verified_qas` | Admin-approved authoritative Q&A overrides linked to source PDF/page (`SET NULL` on doc delete) |
| `conversations` | Chat sessions (`standalone`, `widget`, `embed`, `api`, `eval`) |
| `messages` | User/assistant turns storing `citations_json`, `retrieved_chunk_ids_json`, `provider_used`, `latency_ms` |
| `feedback` | Employee `+1` / `-1` votes, reason, comment, resolution status |
| `remediation_proposals` | AI-generated diagnosis, corrected answer, and draft eval case awaiting human verification |
| `eval_cases` | Persistent Golden Evaluation test cases with `last_status`, `last_details`, `last_run_at` |

---

## 6. Planned Architecture Extensions

- **Document-Level Access Control (RBAC / ABAC) & SSO/OIDC:** See [docs/RFC-001-document-access-control.md](docs/RFC-001-document-access-control.md) for the pre-retrieval ACL design covering standalone OIDC and signed User Context JWTs for embedded widgets.
- **PostgreSQL + `pgvector` Scale Profile:** Swap `DATABASE_URL` and replace in-Python cosine scanning with HNSW vector indexes and `FOR UPDATE SKIP LOCKED` multi-replica workers.

# KA Bot

**Open-source Knowledge Article (KA) PDF parsing & employee chatbot platform** powered by [LiteParse](https://github.com/run-llama/liteparse) + **OCRia-nano-1**, packaged to run in a **single Docker container** with a SQL database.

Companies upload their Knowledge Articles (employee handbooks, HR policies, SBC insurance plan summaries, IT SOPs, business articles, or compliance guides) as single PDFs or bulk `.zip` archives of 100s of PDFs, and instantly get:

- **Employee-Facing Chatbot (Standalone or Embedded):** Use the standalone `/chat` app, embed a 1-line Shadow-DOM floating widget (`<script src="/widget.js">`), embed an `<iframe>` (`/embed`), or integrate via REST/SSE APIs.
- **Grouped Visual & Direct PDF Citations:** Citations group cleanly by document with deduplicated page pills (`p.11`, `p.12`)—clicking any page pill previews the rendered PDF page with the exact cited bounding box highlighted, and clicking **Open PDF ↗** jumps directly to `#page=N` in the original PDF.
- **Resilient Carrier-Grade Parsing:** Powered by `LiteParse + OCRia-nano-1` baked into the image, with automatic repeated-header stripping, header-preserving table chunking, automatic per-page fallback recovery, and upload-time **Needs Review** audit flags.
- **AI-Triggered Downvote Remediation & Human Verification:** When an employee downvotes an answer, KA Bot runs deeper retrieval, diagnoses the failure, drafts a corrected answer + a **Golden Eval regression test**, and queues it in `/admin` as **Awaiting Human Verification**. Approving in one click publishes the `VerifiedQA` fix and adds the regression test to the workspace's **Golden Evals** suite.
- **Topic-Switch Safe & Document-Agnostic:** Works cleanly across mixed PDF types (handbooks, business articles, SBC tables) without cross-topic history bleed when employees switch questions.
- **Flexible $0 Local or Cloud AI Modes:** Works out of the box in **Zero-LLM Extractive Mode** (100% offline), upgrades to **local Ollama** ($0 API cost, private), or plugs into **Gemini / OpenAI-compatible** APIs via `.env`.

See [ARCHITECTURE.md](ARCHITECTURE.md) for detailed system diagrams, ingestion/retrieval pipelines, and the full SQL schema.

---

## Quick Start (Single Docker Container)

### 1. Run with Docker Compose (Zero-LLM Extractive Mode — $0, 100% Offline)

```bash
git clone https://github.com/<your-org>/ka-bot.git
cd ka-bot
cp .env.example .env
docker compose up --build
```

Open (defaults to port `8100`, override with `PORT=8200` in `.env`):
- **Admin Portal:** `http://localhost:8100/admin` (default: `admin@kabot.local` / `admin123` — change in `.env`)
- **Standalone Employee Chat:** `http://localhost:8100/chat`
- **API Docs (OpenAPI):** `http://localhost:8100/docs`

### 2. Enable Conversational Answers with Local Ollama ($0 API Cost, 100% Private)

By default (with no LLM configured), KA Bot runs in **Zero-LLM Extractive Mode**—returning structured excerpts, tables, and citations with zero API cost.

For **conversational synthesized answers**, multi-query semantic search (e.g., *"physiotherapy"* matching *"outpatient short-term rehabilitation / physical therapy"*), and AI-drafted downvote fixes at **$0 API cost**:

```bash
# macOS (uses Apple Silicon GPU directly):
brew install ollama
ollama serve &

# Linux:
# curl -fsSL https://ollama.com/install.sh | sh

# Pull chat + embedding models (use qwen2.5:7b for sharper accuracy on dense tables):
ollama pull qwen2.5:3b
ollama pull nomic-embed-text
```

Set in `.env`:

```env
OLLAMA_URL=http://host.docker.internal:11434
OLLAMA_MODEL=qwen2.5:3b
OLLAMA_EMBED_MODEL=nomic-embed-text
```

Restart KA Bot (`docker compose up -d`). You can also customize the assistant persona per workspace via `system_prompt_override` in `/admin`.

### 3. Or Plug In Gemini / OpenAI API (Zero Local GPU Needed)

```env
GEMINI_API_KEY=your_key_here
# or
OPENAI_API_KEY=your_key_here
```

*(Note: After enabling an embedding provider for the first time, click the re-parse button on previously uploaded PDFs in `/admin` to populate vector embeddings alongside FTS5.)*

---

## Embedding KA Bot Into Any Web App

In `/admin` → **Standalone & Widget Embed**, copy any integration snippet for your workspace:

**Option 1 — 1-Line Floating Widget (Shadow-DOM isolated, zero CSS conflicts):**
```html
<script src="https://your-kabot-host/widget.js" data-bot-key="kb_pub_xxx"></script>
```

**Option 2 — Inline Iframe (Confluence, SharePoint, HR portals, React/Next apps):**
```html
<iframe src="https://your-kabot-host/embed?key=kb_pub_xxx" style="width:100%;height:620px;border:1px solid #e2e8f0;border-radius:12px;"></iframe>
```

**Option 3 — Headless API (Plain JSON or Streaming SSE):**
```bash
# Plain JSON
curl -X POST "http://localhost:8100/api/v1/chat?bot_key=kb_pub_xxx" \
  -H "Content-Type: application/json" \
  -d '{"question": "What is the overall deductible?"}'

# Streaming SSE
curl -N -X POST "http://localhost:8100/api/v1/chat/stream?bot_key=kb_pub_xxx" \
  -H "Content-Type: application/json" \
  -d '{"question": "What is the emergency room copay?"}'
```

---

## Bulk ZIP Upload (100s of PDFs)

Admins can upload a `.zip` containing hundreds of PDFs directly in `/admin`:
- **Safe streaming unpack:** Anti-zip-bomb size/count limits, Zip Slip protection, automatic `__MACOSX` & non-PDF skipping.
- **Auto-tagging:** Subfolder paths inside the ZIP (e.g., `2026/Benefits/PPO_SBC.pdf`) become document tags automatically.
- **SHA-256 deduplication:** Identical PDFs are skipped automatically.
- **Durable SQL queue:** Survives container restarts, bounds CPU concurrency (`PARSE_CONCURRENCY=2`) so employee chat stays responsive, and isolates corrupt/encrypted PDFs without failing the batch.
- **Clean cascading deletion:** Deleting a document or batch cascades across `documents`, `document_pages`, `chunks`, `chunks_fts`, and deletes original PDFs & cached screenshots from disk.

---

## Trust, Verification & Golden Evaluation

To validate answer accuracy before rolling KA Bot out to employees (or when benchmarking models like `qwen2.5:3b` vs. `qwen2.5:7b` vs. Gemini):

1. **Multi-Query Expansion & Confidence Badges:** Every question is expanded into formal search phrases (generalized for any industry) and tagged with **`Admin Verified`**, **`High`**, **`Medium`**, or **`Low confidence`** (low-confidence queries automatically abstain rather than hallucinating).
2. **AI-Triggered Downvote Remediation & Human Verification:** Downvoted answers automatically trigger deeper search, an AI root-cause diagnosis, a suggested fix, and a draft Golden Eval test waiting for human admin sign-off in `/admin → Q&A Review & Votes`.
3. **Upload-Time Parse Audit (`Needs Review`):** Pages that hit a table-model fallback or extracted blank text are automatically flagged in `/admin` and inside the Parse Inspector.
4. **Golden Evaluation Suite (In-App + CLI):** Run saved workspace evals in `/admin → Golden Evals` or run custom JSON suites from the CLI:
   ```bash
   python backend/eval/run_eval.py \
     --base-url http://localhost:8100 \
     --cases backend/eval/sample_sbc_eval.json
   ```
   Measures **Retrieval Recall@K**, **Fact Accuracy**, **Noise/Hallucination Guard**, **Abstention Guard**, and **Latency**.

---

## Inspecting the SQL Database

Inside Docker, the live SQLite database is stored at `/data/kabot.db` (persisted in the `ka_bot_data` volume). To export a clean snapshot for DB Browser / TablePlus / DBeaver:

```bash
docker exec ka-bot python -c "
import sqlite3
src = sqlite3.connect('/data/kabot.db'); dst = sqlite3.connect('/tmp/kabot_snapshot.db')
src.backup(dst); dst.close(); src.close()
"
docker cp ka-bot:/tmp/kabot_snapshot.db ./kabot_snapshot.db
```

To use **PostgreSQL** instead of SQLite, install `backend/requirements-postgres.txt` (`psycopg[binary]`) and set `DATABASE_URL=postgresql+psycopg://...` in `.env`.

---

## Local Development (Without Docker)

```bash
# Backend
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
lit models pull ocria-nano@latest
uvicorn app.main:app --reload --port 8100

# Run backend tests
pytest -v

# Frontend (requires Node 20+)
cd ../frontend
npm install
npm run dev
```

---

## Future Extensions & Roadmap

Contributions are very welcome! Planned community extensions include:

### Parsing & Document Formats
- [ ] **Office & Web Connectors:** Extend ingestion beyond PDFs to `.docx`, `.xlsx`, `.pptx` (already supported by LiteParse), Confluence spaces, SharePoint libraries, Notion, and Google Drive sync connectors.
- [ ] **Visual Template & Anchor Rule Builder:** Let admins draw bounding-box extraction rules on a PDF page and batch re-parse matching documents.
- [ ] **OCR Post-Correction Dictionaries:** Per-workspace glyph/acronym correction rules applied automatically after OCRia-nano-1.
- [ ] **Document Versioning & Diffing:** Upload a new plan-year PDF over an existing one, highlight changed figures/policies, and auto-archive superseded versions.

### Retrieval, Reasoning & Scale
- [ ] **Built-In Local ONNX Embeddings & Cross-Encoder Reranker:** Bake a lightweight CPU ONNX embedding/reranker directly into the image so semantic search works with zero Ollama or API setup.
- [ ] **PostgreSQL + `pgvector` Production Profile:** First-class `docker-compose.postgres.yml` with `pgvector` HNSW indexes and `FOR UPDATE SKIP LOCKED` multi-replica workers.
- [ ] **Multi-Document Comparison Mode:** Side-by-side comparison tables across uploaded PDFs (e.g., *"Compare PPO vs. HDHP deductibles and out-of-pocket limits"*).

### Enterprise Security & Integrations
- [ ] **Document-Level Access Control (RBAC / ABAC) & SSO/OIDC:** Restrict sensitive PDFs to specific groups/users with pre-retrieval SQL filtering, signed User Context JWTs for embedded widgets, OIDC (Okta / Entra ID / Google), and audit logging — see full design plan in [docs/RFC-001-document-access-control.md](docs/RFC-001-document-access-control.md).
- [ ] **ChatOps Connectors:** Native Slack, Microsoft Teams, and Google Chat bots reusing `/api/v1/chat`.
- [ ] **Audit Export & PII Redaction:** Redact employee PII from chat logs and export analytics/feedback CSVs for compliance teams.
- [ ] **Multilingual Support:** Leverage OCRia-nano-1's Latin, CJK, RTL, and world-script recognizers for global employee handbooks.

---

## Contributing & Security

- Read [CONTRIBUTING.md](CONTRIBUTING.md), [ARCHITECTURE.md](ARCHITECTURE.md), and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) before opening a PR.
- See [SECURITY.md](SECURITY.md) for vulnerability reporting and production hardening guidance.

## License

- **KA Bot source code:** Licensed under the [Apache License 2.0](LICENSE).
- **OCRia-nano-1 model weights:** Downloaded during setup/build via `lit models pull ocria-nano@latest` and governed separately by LlamaIndex's **OCRia-nano-1 Model License** (installed alongside the weights as `LICENSE`). See [huggingface.co/llamaindex/OCRia-nano-1](https://huggingface.co/llamaindex/OCRia-nano-1) for details.

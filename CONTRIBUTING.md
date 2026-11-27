# Contributing to KA Bot

Thank you for considering contributing to **KA Bot**!

Before diving in, skim [ARCHITECTURE.md](ARCHITECTURE.md) to understand the single-container layout, ingestion/parsing pipeline, hybrid RRF retrieval, and SQL schema.

## Development Setup

### Backend (Python 3.10+)
```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
lit models pull ocria-nano@latest
pytest -v
```

### Frontend (Node 20+)
```bash
cd frontend
npm install
npm run dev
```

### Full Single-Docker Build & Golden Eval
```bash
cp .env.example .env
docker compose up --build

# Optional: run Golden Evaluation benchmark against your running instance
python backend/eval/run_eval.py --base-url http://localhost:8100 --cases backend/eval/sample_sbc_eval.json
```

## Contribution Guidelines
1. Fork the repository and create a feature branch (`feat/your-feature` or `fix/your-bug`).
2. Keep changes focused and add/update `pytest` tests in `backend/tests/` for any API, parsing, chunking, retrieval, remediation, or database change.
3. Preserve both **SQLite** (default single-Docker) and standard **PostgreSQL** SQLAlchemy compatibility when modifying `backend/app/db/models.py`.
4. Never commit `.env` files, API keys, `.db` snapshots, or proprietary PDFs—generate synthetic test PDFs in tests instead.
5. Update `README.md` and `ARCHITECTURE.md` if you add new endpoints, tables, or environment variables.
6. Open a Pull Request describing the motivation, behavior change, and how you tested it.

## High-Impact Areas & RFCs
- **Document-Level RBAC / SSO / Signed Widget Tokens:** See [docs/RFC-001-document-access-control.md](docs/RFC-001-document-access-control.md).
- **Roadmap:** Check **Future Extensions & Roadmap** in [README.md](README.md) for Office/Confluence/SharePoint connectors, local ONNX embeddings, PostgreSQL + `pgvector`, and ChatOps bots.

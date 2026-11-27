# RFC-001: Document-Level Access Control (RBAC / ABAC) for Sensitive PDFs

> **Status:** Planned (Future Open-Source Extension — not yet implemented)  
> **Goal:** Allow organizations to upload sensitive Knowledge Articles (e.g., executive compensation, manager-only HR policies, region-specific plans, legal/M&A docs) into KA Bot while guaranteeing that **only authorized employees** can retrieve, view citations for, or open those documents—across both standalone `/chat` and embedded web app widgets.

---

## Core Security Principle: Pre-Retrieval Enforcement Everywhere

In a RAG chatbot, access control **must never** happen *after* the LLM generates an answer (otherwise the LLM can leak sensitive numbers in prose even if citations are hidden). Every read path must enforce permissions **before** data enters retrieval, generation, or file streaming:

1. **Hybrid Search (`chunks` & `chunks_fts`)** — Filter allowed `document_id`s inside SQL `WHERE` clauses prior to FTS5 BM25 and vector cosine scoring.
2. **Admin Verified Q&As (`verified_qas`)** — Inherit the ACL of `source_document_id` (plus optional explicit group restrictions) so curated answers from sensitive docs never leak.
3. **PDF & Page Preview Endpoints (`/api/v1/pages/{doc_id}/file` & `/image`)** — Re-verify the caller's signed identity against the document's ACL on every request to prevent direct URL / IDOR enumeration.
4. **Zero Existence Leakage** — When an unauthorized employee asks about a restricted PDF, return the exact same abstention as an unanswered question (*"I could not find information about that topic..."*), never *"Access denied to Executive_Bonus.pdf"*.

---

## 1. Identity Propagation (Standalone + Embedded Widget)

Never trust raw client-supplied group parameters (e.g., `?group=exec`). Identity must be cryptographically verified server-side:

| Deployment Channel | How Employee Identity & Groups Are Verified |
|---|---|
| **Standalone `/chat`** | **SSO / OIDC** (Okta, Microsoft Entra ID, Google Workspace, Keycloak). OIDC ID token provides verified `sub`, `email`, and `groups` / `department` / `location` claims. |
| **Embedded Widget (`widget.js` / `<iframe>`)** | **Signed User Context JWT:** The host company's backend signs a short-lived (5–15 min) HS256/RS256 JWT using a per-workspace `user_signing_secret` containing `{ "sub": "emp_123", "email": "alice@co.com", "groups": ["hr", "us-ca"], "exp": ... }` and passes it via `data-user-token` (or `postMessage` for token refresh). |
| **Anonymous / Public KAs** | Requests with only `embed_key` (no user token) are treated as `anonymous` and can **only** access documents marked `visibility = "public"`. |

---

## 2. Proposed SQL Schema Additions

All new tables remain compatible with both SQLite and PostgreSQL:

- **`documents` (new columns):**
  - `visibility`: `"public"` (all workspace users) | `"restricted"` (default-deny; requires explicit permission match)
  - `sensitivity_level`: `"standard"` | `"confidential"` | `"restricted"` (optional audit tag)
- **`access_groups`:**
  - `id`, `workspace_id`, `name` (e.g., `"Executives"`, `"California Employees"`, `"Managers"`), `external_idp_group_id` (maps directly to Okta/Entra group IDs)
- **`document_permissions`:**
  - `id`, `document_id` (`ON DELETE CASCADE`), `principal_type` (`"group"` | `"user_email"` | `"role"`), `principal_value`
- **`verified_qa_permissions`:**
  - Same structure for standalone Verified Q&As without a linked `source_document_id`
- **`access_audit_logs`:**
  - `id`, `workspace_id`, `actor_sub`, `actor_email`, `action` (`"chat_retrieve"` | `"open_pdf"` | `"view_page"` | `"admin_upload"` | `"acl_change"`), `document_id`, `allowed` (`bool`), `created_at`

---

## 3. Retrieval Enforcement Pattern

Before executing FTS5 or vector search:

```sql
SELECT id FROM documents
WHERE workspace_id = :ws_id
  AND is_active = 1
  AND status = 'indexed'
  AND (
    visibility = 'public'
    OR EXISTS (
      SELECT 1 FROM document_permissions dp
      WHERE dp.document_id = documents.id
        AND (
          (dp.principal_type = 'user_email' AND dp.principal_value = :user_email)
          OR (dp.principal_type = 'group' AND dp.principal_value IN (:user_groups))
        )
    )
  );
```

- The resulting `allowed_doc_ids` set is passed directly into `_fts5_search_chunk_ids`, `_vector_search_chunk_scores`, and `search_verified_qa`.
- **Fail-closed default:** If token verification fails or expires, `user_groups = []` and `user_email = None`, restricting access strictly to `visibility = 'public'` documents (or returning `401` if the workspace disables anonymous access).

---

## 4. How Admins Assign Roles & Permissions (Upload, Bulk ZIP & Post-Upload)

Admins do **not** need to manage individual employee accounts inside KA Bot. They assign role/group names to documents that match the verified `roles` / `groups` / `email` claims coming from SSO/OIDC or the host web app's signed User Context JWT.

### 4.1 Upload Bar UI & API Contract (`POST /api/v1/admin/workspaces/{ws_id}/upload`)
Extend the upload form (next to `Tags`) with explicit access controls:
- **Visibility selector:** `All Employees (public)` vs. `Restricted (restricted)`
  - Workspaces handling sensitive docs can enable a workspace-level **`default_document_visibility = "restricted"`** (fail-closed) setting so admins cannot accidentally upload a confidential PDF as public.
- **Allowed Roles / Groups / Emails picker:** Multi-select chips (e.g., `managers`, `hr`, `executives`, `us-california`, or specific user emails like `cfo@company.com`).
- **Multipart form fields added to `/upload`:**
  - `visibility`: `"public"` | `"restricted"` (defaults to workspace `default_document_visibility`)
  - `allowed_roles`: comma-separated role names (e.g. `"manager,hr"`)
  - `allowed_groups`: comma-separated IdP group names/IDs
  - `allowed_emails`: comma-separated individual user emails

### 4.2 Bulk ZIP Folder-to-Role Mapping (100s of PDFs)
When uploading a `.zip` archive, optional folder prefixes automatically set per-file permissions without tagging files one by one:
- `public/benefits/PPO_SBC.pdf` → `visibility = "public"`
- `restricted/managers/review_guide.pdf` → `visibility = "restricted"`, `role = "managers"`
- `restricted/hr+executives/comp_plan.pdf` → `visibility = "restricted"`, `roles = ["hr", "executives"]`
- Files outside `public/` or `restricted/` inherit whatever `visibility` & `allowed_roles` the admin selected on the upload bar.

### 4.3 Post-Upload Access Editor (Zero Re-Parsing Required)
- Add an **Access** column (`All Employees` vs. `Restricted: managers, hr`) to `/admin → Knowledge Articles`.
- Add `PUT /api/v1/admin/documents/{doc_id}/permissions` so admins can grant/revoke roles, groups, or emails at any time—takes effect immediately on the next query without re-parsing or re-embedding the PDF.

### 4.4 Scoped Administration & Testing
- **Scoped Admin Roles:** Extend `admin_users` with workspace/group-scoped roles (`super_admin`, `workspace_admin`, `group_admin`) so HR admins cannot view Finance's restricted PDFs and vice versa.
- **"Test As Role / Group" Simulator:** Let admins preview `/chat` as a specific role/group (e.g., *"Test as Contractor"* vs. *"Test as Manager"*) and run the **Golden Evaluation Suite** with per-role ACL assertions verifying zero data leakage to unauthorized groups.

---

## 5. Phased Implementation Roadmap (For Contributors)

1. **Stage A — Schema & ACL Filter Layer:** Add `visibility` + `document_permissions` tables, enforce `allowed_doc_ids` in `search.py`, `verified_qas`, and `pages.py`, and add ACL security tests (including cross-user leakage & IDOR tests) to `backend/tests/`.
2. **Stage B — Signed User Context JWT for Widget & API:** Add per-workspace `user_signing_secret`, JWT verification dependency, and `data-user-token` support in `widget.ts`.
3. **Stage C — OIDC / SSO Login for Standalone `/chat` & `/admin`:** Integrate standard OIDC (Okta / Entra ID / Google) with automatic group claim syncing.
4. **Stage D — Admin ACL UI, Audit Logs & Security Evals:** Add group management, per-doc ACL controls, audit log viewer, and ACL assertions in `backend/eval/run_eval.py`.

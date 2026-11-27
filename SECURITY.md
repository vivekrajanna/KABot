# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in **KA Bot**, please do **not** open a public GitHub issue. Instead, report it privately to the maintainers with:
- A description of the issue and affected component/endpoint
- Steps to reproduce or a proof-of-concept
- Suggested remediation (if known)

We will acknowledge receipt promptly and coordinate a fix before public disclosure.

---

## Production Hardening Checklist

Before deploying KA Bot outside local development:

1. **Change default credentials & secrets in `.env`:**
   - Replace `JWT_SECRET` with a high-entropy random value (`openssl rand -hex 32`).
   - Change `DEFAULT_ADMIN_EMAIL` and `DEFAULT_ADMIN_PASSWORD` immediately.
2. **Restrict embed origins:**
   - In `/admin → Standalone & Widget Embed`, replace `*` in `Allowed Embed Origins` with your exact intranet/web-app origins.
3. **Run behind HTTPS / TLS:**
   - Terminate TLS via a reverse proxy (Caddy, Nginx, Traefik, or cloud load balancer) and keep `X-Accel-Buffering: no` for SSE streaming endpoints.
4. **Sensitive documents & Access Control:**
   - The current `v0.1.0` release isolates documents at the **workspace** level via `embed_key`. Do not mix public and executive-only PDFs inside the same workspace until Document-Level RBAC/OIDC ([docs/RFC-001-document-access-control.md](docs/RFC-001-document-access-control.md)) is implemented—instead, create separate workspaces with separate embed keys.
5. **ZIP upload safeguards:**
   - KA Bot enforces streaming extraction, Zip Slip path-traversal blocking, `__MACOSX`/hidden file filtering, and configurable `MAX_ZIP_FILES` and `MAX_ZIP_UNCOMPRESSED_BYTES` limits. Keep those limits tight for your workload.
6. **Never commit secrets or user data:**
   - `.env`, `data/`, and `*.db*` files are excluded in `.gitignore` and `.dockerignore`.

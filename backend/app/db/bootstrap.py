"""Initial database seeding (default admin account & default workspace)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.auth.security import generate_embed_key, hash_password
from app.config import settings
from app.db.models import AdminUser, Workspace


def seed_initial_data(db: Session) -> Workspace:
    admin = db.query(AdminUser).filter(AdminUser.email == settings.default_admin_email).first()
    if not admin:
        admin = AdminUser(
            email=settings.default_admin_email,
            password_hash=hash_password(settings.default_admin_password),
            role="admin",
        )
        db.add(admin)

    ws = (
        db.query(Workspace)
        .filter(Workspace.slug == settings.default_workspace_slug)
        .first()
    )
    if not ws:
        ws = Workspace(
            name=settings.default_workspace_name,
            slug=settings.default_workspace_slug,
            bot_name="KA Assistant",
            greeting="Hi! Ask me any question about our uploaded Knowledge Articles and I'll answer with exact page citations.",
            primary_color="#2563eb",
            embed_key=generate_embed_key(),
            allowed_origins_json=["*"],
        )
        db.add(ws)

    db.commit()
    db.refresh(ws)
    return ws

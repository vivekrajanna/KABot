"""Application configuration via environment variables."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "KA Bot"
    environment: str = "production"
    data_dir: Path = Path("./data")
    database_url: Optional[str] = None

    # Auth
    jwt_secret: str = "change-me-in-production-ka-bot-secret"
    jwt_expire_hours: int = 24
    default_admin_email: str = "admin@kabot.local"
    default_admin_password: str = "admin123"
    default_workspace_name: str = "Default Knowledge Base"
    default_workspace_slug: str = "default"

    # Parsing & Bulk ZIP Ingestion
    ocr_backend: str = "ocria-nano"
    default_dpi: float = 250.0
    parse_concurrency: int = 2
    parse_timeout_seconds: int = 180
    parse_batch_pages: int = 25
    max_upload_bytes: int = 512 * 1024 * 1024  # 512 MB raw upload cap
    max_zip_uncompressed_bytes: int = 2 * 1024 * 1024 * 1024  # 2 GB
    max_zip_files: int = 1000
    max_chunk_chars: int = 1600
    enable_background_worker: bool = True

    # LLM Provider: auto | ollama | gemini | openai | none
    # "auto" picks ollama if OLLAMA_URL is reachable/set, gemini if GEMINI_API_KEY,
    # openai if OPENAI_API_KEY, else zero-LLM extractive mode.
    llm_provider: str = "auto"
    ollama_url: Optional[str] = None
    ollama_model: str = "qwen2.5:3b"
    gemini_api_key: Optional[str] = None
    gemini_model: str = "gemini-2.5-flash"
    openai_api_key: Optional[str] = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"

    # Embeddings Provider: auto | ollama | gemini | openai | none
    embed_provider: str = "auto"
    ollama_embed_model: str = "nomic-embed-text"
    gemini_embed_model: str = "gemini-embedding-001"
    openai_embed_model: str = "text-embedding-3-small"
    embed_batch_size: int = 32

    # Retrieval
    retrieval_top_k: int = 6
    verified_qa_threshold: float = 0.78
    enable_query_expansion: bool = True

    # Static frontend directory (populated in Docker build)
    frontend_dist_dir: Optional[Path] = None

    @property
    def resolved_data_dir(self) -> Path:
        return self.data_dir.expanduser().resolve()

    @property
    def uploads_dir(self) -> Path:
        return self.resolved_data_dir / "uploads"

    @property
    def screenshots_dir(self) -> Path:
        return self.resolved_data_dir / "screenshots"

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        db_path = self.resolved_data_dir / "kabot.db"
        return f"sqlite:///{db_path}"

    def ensure_dirs(self) -> None:
        self.resolved_data_dir.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)


settings = Settings()

"""LiteParse + OCRia-nano-1 PDF parsing and lazy screenshot rendering."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from liteparse import AnnotationRect, LayoutBlock, LayoutCell, LiteParse

from app.config import settings

logger = logging.getLogger("ka-bot.parser")

DEFAULT_TABLENET_PATH = (
    Path.home() / ".cache" / "liteparse" / "models" / "ocria-nano" / "tablenet.bin"
)


@dataclass
class ParsedPageData:
    page_num: int
    width: float
    height: float
    needs_ocr: bool
    markdown: str
    text: str
    blocks: List[Dict[str, Any]]


@dataclass
class ParsedDocumentData:
    pages: List[ParsedPageData]
    total_pages: int
    duration_ms: int
    warnings: List[str]


def _rect_to_dict(rect: Optional[AnnotationRect]) -> Optional[Dict[str, float]]:
    if rect is None:
        return None
    return {
        "x": round(float(rect.x), 2),
        "y": round(float(rect.y), 2),
        "width": round(float(rect.width), 2),
        "height": round(float(rect.height), 2),
    }


def _cell_to_dict(cell: LayoutCell) -> Dict[str, Any]:
    return {
        "text": cell.text,
        "bbox": _rect_to_dict(cell.bbox),
    }


def _block_to_dict(block: LayoutBlock) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "kind": block.kind,
        "bbox": _rect_to_dict(block.bbox),
    }
    if block.text is not None:
        data["text"] = block.text
    if block.level is not None:
        data["level"] = block.level
    if block.lines is not None:
        data["lines"] = block.lines
    if block.header is not None:
        data["header"] = [_cell_to_dict(c) for c in block.header]
    if block.rows is not None:
        data["rows"] = [[_cell_to_dict(c) for c in row] for row in block.rows]
    return data


def _resolve_table_model(parse_config: Dict[str, Any]) -> Optional[Path]:
    """Restrict table_model strictly to 'auto' or 'none' (no arbitrary filesystem paths)."""
    setting = str(parse_config.get("table_model", "auto") or "auto").lower().strip()
    if setting == "none":
        return None
    return DEFAULT_TABLENET_PATH if DEFAULT_TABLENET_PATH.exists() else None


def _parse_single_page_without_tablenet(
    pdf_path: Path,
    page_num: int,
    cfg: Dict[str, Any],
) -> ParsedPageData:
    """Fallback for pages where LiteParse's tablenet.bin hits a Rust sort panic.

    Runs LiteParse in an isolated subprocess with a fresh temp cache dir so it uses
    PDFium native extraction + heuristic layout/table parsing without loading tablenet.bin.
    Config (including any PDF password) is passed via stdin rather than argv.
    """
    script = r"""
import json, sys
from liteparse import LiteParse

payload = json.loads(sys.stdin.read())
pdf_path = payload["pdf_path"]
page_num_str = str(payload["page_num"])
cfg = payload["cfg"]

parser = LiteParse(
    ocr_enabled=False,
    output_format="markdown",
    keep_clipped_text=bool(cfg.get("keep_clipped_text", True)),
    preserve_very_small_text=bool(cfg.get("preserve_very_small_text", True)),
    keep_headers_footers=bool(cfg.get("keep_headers_footers", False)),
    extract_blocks=True,
    include_complexity=True,
    continue_on_page_error=True,
    target_pages=page_num_str,
    password=cfg.get("password") or None,
    quiet=True,
)
res = parser.parse(pdf_path)
if not res.pages:
    print(json.dumps({
        "page_num": int(page_num_str),
        "width": 612.0,
        "height": 792.0,
        "needs_ocr": False,
        "markdown": "",
        "text": "",
        "blocks": [],
    }))
    sys.exit(0)

pg = res.pages[0]

def rect(r):
    if r is None:
        return None
    return {"x": round(float(r.x), 2), "y": round(float(r.y), 2), "width": round(float(r.width), 2), "height": round(float(r.height), 2)}

def cell(c):
    return {"text": c.text, "bbox": rect(c.bbox)}

blocks = []
for b in (pg.blocks or []):
    d = {"kind": b.kind, "bbox": rect(b.bbox)}
    if b.text is not None: d["text"] = b.text
    if b.level is not None: d["level"] = b.level
    if b.lines is not None: d["lines"] = b.lines
    if b.header is not None: d["header"] = [cell(c) for c in b.header]
    if b.rows is not None: d["rows"] = [[cell(c) for c in row] for row in b.rows]
    blocks.append(d)

print(json.dumps({
    "page_num": pg.page_num,
    "width": float(pg.width),
    "height": float(pg.height),
    "needs_ocr": bool(pg.complexity.needs_ocr) if pg.complexity else False,
    "markdown": pg.markdown or "",
    "text": pg.text or "",
    "blocks": blocks,
}))
"""
    with tempfile.TemporaryDirectory(prefix="kabot_notablenet_") as empty_cache:
        sub_env = os.environ.copy()
        sub_env["HOME"] = empty_cache
        sub_env["XDG_CACHE_HOME"] = empty_cache
        proc = subprocess.run(
            [sys.executable, "-c", script],
            input=json.dumps({"pdf_path": str(pdf_path), "page_num": page_num, "cfg": cfg}),
            env=sub_env,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
    data = json.loads(proc.stdout)
    return ParsedPageData(
        page_num=data["page_num"],
        width=data["width"],
        height=data["height"],
        needs_ocr=data["needs_ocr"],
        markdown=data["markdown"],
        text=data["text"],
        blocks=data["blocks"],
    )


def _make_parser(cfg: Dict[str, Any], target_pages: Optional[str] = None) -> LiteParse:
    return LiteParse(
        ocr_enabled=bool(cfg.get("ocr_enabled", True)),
        ocr_backend=str(cfg.get("ocr_backend", settings.ocr_backend)),
        dpi=float(cfg.get("dpi", settings.default_dpi)),
        output_format="markdown",
        table_model=_resolve_table_model(cfg),
        keep_clipped_text=bool(cfg.get("keep_clipped_text", True)),
        preserve_very_small_text=bool(cfg.get("preserve_very_small_text", True)),
        keep_headers_footers=bool(cfg.get("keep_headers_footers", False)),
        extract_blocks=True,
        include_complexity=True,
        continue_on_page_error=True,
        target_pages=target_pages,
        password=cfg.get("password") or None,
        quiet=True,
    )


def _convert_page(pg: Any) -> ParsedPageData:
    needs_ocr = bool(pg.complexity.needs_ocr) if pg.complexity is not None else False
    blocks = [_block_to_dict(b) for b in (pg.blocks or [])]
    return ParsedPageData(
        page_num=pg.page_num,
        width=float(pg.width),
        height=float(pg.height),
        needs_ocr=needs_ocr,
        markdown=pg.markdown or "",
        text=pg.text or "",
        blocks=blocks,
    )


def parse_pdf_document(
    pdf_path: Path,
    parse_config: Optional[Dict[str, Any]] = None,
) -> ParsedDocumentData:
    """Parse a PDF using LiteParse + OCRia-nano-1, with automatic per-page panic recovery."""
    cfg = parse_config or {}
    t0 = time.perf_counter()
    parser = _make_parser(cfg)

    pages: List[ParsedPageData] = []
    warnings: List[str] = []
    total_pages = 0

    try:
        for batch in parser.parse_batches(pdf_path, batch_size=settings.parse_batch_pages):
            total_pages = max(total_pages, batch.total_pages)
            for pg in batch.result.pages:
                pages.append(_convert_page(pg))
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:
        if type(exc).__name__ != "PanicException" and "table model" not in str(exc).lower():
            raise

        logger.warning(
            "LiteParse table-model panic on %s (%s); recovering page-by-page.",
            pdf_path.name,
            exc,
        )
        complexity_list = LiteParse(
            ocr_enabled=False, password=cfg.get("password") or None, quiet=True
        ).is_complex(pdf_path)
        total_pages = len(complexity_list)
        pages = []

        for pg_num in range(1, total_pages + 1):
            try:
                single = _make_parser(cfg, target_pages=str(pg_num)).parse(pdf_path)
                if single.pages:
                    pages.append(_convert_page(single.pages[0]))
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as page_exc:
                logger.warning(
                    "Page %d of %s panicked in OCRia-nano table model (%s); falling back to heuristic parser.",
                    pg_num,
                    pdf_path.name,
                    page_exc,
                )
                warnings.append(
                    f"Page {pg_num}: used heuristic table fallback (verify table alignment)"
                )
                pages.append(_parse_single_page_without_tablenet(pdf_path, pg_num, cfg))

    for pg in pages:
        if not (pg.markdown.strip() or pg.text.strip()):
            warnings.append(f"Page {pg.page_num}: no text extracted (blank or unreadable scan)")

    duration_ms = int((time.perf_counter() - t0) * 1000)
    return ParsedDocumentData(
        pages=pages,
        total_pages=total_pages or len(pages),
        duration_ms=duration_ms,
        warnings=warnings,
    )


def render_page_screenshot(
    pdf_path: Path,
    page_num: int,
    out_path: Path,
    dpi: float = 150.0,
    password: Optional[str] = None,
) -> Path:
    """Lazily render a single PDF page to PNG and atomically cache it on disk."""
    if out_path.exists() and out_path.stat().st_size > 0:
        return out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    parser = LiteParse(ocr_enabled=False, dpi=dpi, password=password, quiet=True)
    shots = parser.screenshot(pdf_path, page_numbers=[page_num])
    if not shots:
        raise FileNotFoundError(f"Unable to render page {page_num} of {pdf_path.name}")
    tmp_path = out_path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
    tmp_path.write_bytes(shots[0].image_bytes)
    os.replace(tmp_path, out_path)
    return out_path

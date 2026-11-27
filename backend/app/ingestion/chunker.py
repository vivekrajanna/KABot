"""Structure-aware chunker preserving section headings, tables, and bounding boxes."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

from app.ingestion.parser import ParsedPageData


def _detect_repeated_headers(pages: List[ParsedPageData]) -> Set[str]:
    """Identify running page headers/footers that repeat across multiple pages."""
    if len(pages) < 3:
        return set()
    page_heading_counts: Counter[str] = Counter()
    for page in pages:
        seen_on_page: Set[str] = set()
        for block in page.blocks or []:
            if block.get("kind") == "heading":
                txt = _clean(block.get("text"))
                if txt:
                    seen_on_page.add(txt.lower())
        for h in seen_on_page:
            page_heading_counts[h] += 1
    threshold = max(3, int(len(pages) * 0.5))
    return {h for h, cnt in page_heading_counts.items() if cnt >= threshold}


@dataclass
class ChunkDraft:
    page_num: int
    chunk_index: int
    section_heading: Optional[str]
    block_type: str  # "text" | "table"
    content: str
    bbox: Optional[Dict[str, float]]


def _clean(text: Optional[str]) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _union_bboxes(bboxes: List[Optional[Dict[str, float]]]) -> Optional[Dict[str, float]]:
    valid = [b for b in bboxes if b and b.get("width", 0) >= 0 and b.get("height", 0) >= 0]
    if not valid:
        return None
    min_x = min(b["x"] for b in valid)
    min_y = min(b["y"] for b in valid)
    max_x = max(b["x"] + b["width"] for b in valid)
    max_y = max(b["y"] + b["height"] for b in valid)
    return {
        "x": round(min_x, 2),
        "y": round(min_y, 2),
        "width": round(max(0.0, max_x - min_x), 2),
        "height": round(max(0.0, max_y - min_y), 2),
    }


def _escape_md_cell(text: str) -> str:
    return _clean(text).replace("|", "\\|")


def _render_table_chunks(
    block: Dict[str, Any],
    page_num: int,
    section_heading: Optional[str],
    max_chars: int,
) -> List[ChunkDraft]:
    raw_header = block.get("header") or []
    raw_rows = block.get("rows") or []

    if raw_header:
        header_cells = raw_header
        data_rows = raw_rows
    elif raw_rows:
        # merged_table stores the header row as rows[0]
        header_cells = raw_rows[0]
        data_rows = raw_rows[1:]
    else:
        return []

    headers = [_escape_md_cell(c.get("text", "")) for c in header_cells]
    if not any(headers) and not data_rows:
        return []

    header_line = "| " + " | ".join(headers) + " |"
    sep_line = "| " + " | ".join(["---"] * max(1, len(headers))) + " |"
    prefix_lines = []
    if section_heading:
        prefix_lines.append(f"### {section_heading}")
    prefix_lines.extend([header_line, sep_line])
    prefix = "\n".join(prefix_lines)

    header_bbox = _union_bboxes([c.get("bbox") for c in header_cells])

    if not data_rows:
        return [
            ChunkDraft(
                page_num=page_num,
                chunk_index=0,
                section_heading=section_heading,
                block_type="table",
                content=prefix,
                bbox=block.get("bbox") or header_bbox,
            )
        ]

    chunks: List[ChunkDraft] = []
    current_lines: List[str] = [prefix]
    current_bboxes: List[Optional[Dict[str, float]]] = [header_bbox]
    current_len = len(prefix)

    for row in data_rows:
        cells = [_escape_md_cell(c.get("text", "")) for c in row]
        if not any(cells):
            continue
        row_line = "| " + " | ".join(cells) + " |"
        row_bbox = _union_bboxes([c.get("bbox") for c in row])

        if len(current_lines) > 1 and current_len + len(row_line) + 1 > max_chars:
            chunks.append(
                ChunkDraft(
                    page_num=page_num,
                    chunk_index=0,
                    section_heading=section_heading,
                    block_type="table",
                    content="\n".join(current_lines),
                    bbox=_union_bboxes(current_bboxes) or block.get("bbox"),
                )
            )
            current_lines = [prefix, row_line]
            current_bboxes = [header_bbox, row_bbox]
            current_len = len(prefix) + len(row_line) + 1
        else:
            current_lines.append(row_line)
            current_bboxes.append(row_bbox)
            current_len += len(row_line) + 1

    if len(current_lines) > 1:
        chunks.append(
            ChunkDraft(
                page_num=page_num,
                chunk_index=0,
                section_heading=section_heading,
                block_type="table",
                content="\n".join(current_lines),
                bbox=_union_bboxes(current_bboxes) or block.get("bbox"),
            )
        )

    return chunks


def chunk_parsed_pages(
    pages: List[ParsedPageData],
    *,
    max_chunk_chars: int = 1600,
) -> List[ChunkDraft]:
    """Convert parsed pages into citation-ready text and table chunks."""
    all_chunks: List[ChunkDraft] = []
    current_heading: Optional[str] = None
    chunk_counter = 0
    repeated_headers = _detect_repeated_headers(pages)

    for page in pages:
        current_heading = None
        blocks = page.blocks or []
        if not blocks:
            raw_text = (page.markdown or page.text or "").strip()
            if raw_text:
                for part in _split_plain_text(raw_text, max_chunk_chars):
                    all_chunks.append(
                        ChunkDraft(
                            page_num=page.page_num,
                            chunk_index=chunk_counter,
                            section_heading=current_heading,
                            block_type="text",
                            content=part,
                            bbox=None,
                        )
                    )
                    chunk_counter += 1
            continue

        text_buf: List[str] = []
        bbox_buf: List[Optional[Dict[str, float]]] = []
        buf_len = 0
        has_body_content = False

        def flush_text() -> None:
            nonlocal text_buf, bbox_buf, buf_len, chunk_counter, has_body_content
            if not text_buf or not has_body_content:
                text_buf = []
                bbox_buf = []
                buf_len = 0
                has_body_content = False
                return
            body = "\n\n".join(text_buf).strip()
            if body:
                if current_heading and not body.startswith("#"):
                    body = f"### {current_heading}\n\n{body}"
                all_chunks.append(
                    ChunkDraft(
                        page_num=page.page_num,
                        chunk_index=chunk_counter,
                        section_heading=current_heading,
                        block_type="text",
                        content=body,
                        bbox=_union_bboxes(bbox_buf),
                    )
                )
                chunk_counter += 1
            text_buf = []
            bbox_buf = []
            buf_len = 0
            has_body_content = False

        for block in blocks:
            kind = block.get("kind", "")
            bbox = block.get("bbox")

            if kind == "heading":
                heading_text = _clean(block.get("text"))
                if not heading_text or heading_text.lower() in repeated_headers:
                    continue
                flush_text()
                current_heading = heading_text
                text_buf.append(f"## {heading_text}")
                bbox_buf.append(bbox)
                buf_len += len(heading_text) + 4
            elif kind in ("table", "merged_table"):
                flush_text()
                table_chunks = _render_table_chunks(
                    block,
                    page_num=page.page_num,
                    section_heading=current_heading,
                    max_chars=max_chunk_chars,
                )
                for tc in table_chunks:
                    tc.chunk_index = chunk_counter
                    all_chunks.append(tc)
                    chunk_counter += 1
            elif kind in ("paragraph", "list_item"):
                txt = _clean(block.get("text"))
                if not txt or txt.lower() in repeated_headers:
                    continue
                if kind == "list_item":
                    txt = f"- {txt}"
                if text_buf and has_body_content and buf_len + len(txt) + 2 > max_chunk_chars:
                    flush_text()
                text_buf.append(txt)
                bbox_buf.append(bbox)
                buf_len += len(txt) + 2
                has_body_content = True
            elif kind in ("code", "grid_fallback"):
                lines = block.get("lines") or []
                txt = "\n".join(lines).strip()
                if not txt:
                    continue
                if text_buf and has_body_content and buf_len + len(txt) + 2 > max_chunk_chars:
                    flush_text()
                text_buf.append(txt)
                bbox_buf.append(bbox)
                buf_len += len(txt) + 2
                has_body_content = True

        flush_text()

    return all_chunks


def _split_plain_text(text: str, max_chars: int) -> List[str]:
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    chunks: List[str] = []
    buf: List[str] = []
    size = 0
    for para in paragraphs:
        if buf and size + len(para) + 2 > max_chars:
            chunks.append("\n\n".join(buf))
            buf = [para]
            size = len(para)
        else:
            buf.append(para)
            size += len(para) + 2
    if buf:
        chunks.append("\n\n".join(buf))
    return chunks

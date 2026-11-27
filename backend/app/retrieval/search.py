"""Hybrid SQLite FTS5 + Vector RRF retrieval and Admin Verified Q&A matching."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import Chunk, Document, DocumentPage, VerifiedQA
from app.retrieval.embeddings import cosine_similarity, embed_query_sync, unpack_vector

_STOPWORDS = {
    "a", "about", "all", "an", "and", "are", "article", "articles", "as", "at",
    "be", "between", "by", "can", "could", "detail", "details", "do", "doc",
    "docs", "document", "documents", "does", "explain", "file", "files", "find",
    "for", "from", "get", "give", "how", "i", "if", "in", "info", "information",
    "is", "it", "know", "me", "my", "need", "of", "on", "or", "our", "overview",
    "page", "pages", "pdf", "pdfs", "please", "read", "report", "say", "says",
    "should", "show", "summarize", "summary", "tell", "that", "the", "their",
    "this", "to", "us", "want", "we", "what", "when", "where", "which", "who",
    "will", "with", "would", "you", "your",
}

# Domain synonym expansions so natural employee wording matches formal policy/SBC terminology
_SYNONYMS: Dict[str, List[str]] = {
    "physiotherapy": ["physical", "therapy", "rehabilitation", "habilitative"],
    "physio": ["physical", "therapy", "rehabilitation"],
    "pt": ["physical", "therapy", "rehabilitation"],
    "chiro": ["chiropractic", "spinal", "manipulation"],
    "chiropractor": ["chiropractic", "spinal", "manipulation"],
    "er": ["emergency", "room"],
    "pcp": ["primary", "care", "physician"],
    "obgyn": ["maternity", "prenatal", "gynecological"],
    "pregnancy": ["maternity", "prenatal", "delivery"],
    "baby": ["maternity", "prenatal", "delivery"],
    "rx": ["prescription", "drug", "formulary"],
    "medicine": ["prescription", "drug", "medication"],
    "medication": ["prescription", "drug", "formulary"],
    "mri": ["imaging", "radiology", "diagnostic"],
    "ct": ["imaging", "radiology", "diagnostic"],
    "xray": ["imaging", "radiology", "diagnostic"],
    "therapist": ["mental", "health", "behavioral", "counseling"],
    "counseling": ["mental", "health", "behavioral"],
    "psychiatrist": ["mental", "health", "behavioral"],
    "glasses": ["vision", "eyewear", "frames", "lenses"],
    "contacts": ["vision", "contact", "lenses"],
    "eye": ["vision", "exam", "optometrist"],
    "tooth": ["dental", "preventive", "basic", "major"],
    "teeth": ["dental", "cleaning", "preventive"],
    "braces": ["orthodontia", "orthodontic", "dental"],
    "oop": ["out", "pocket", "limit", "maximum"],
}


def _expand_query_tokens(tokens: List[str]) -> List[str]:
    expanded: List[str] = list(tokens)
    seen = set(tokens)
    for t in tokens:
        for syn in _SYNONYMS.get(t, []):
            if syn not in seen:
                seen.add(syn)
                expanded.append(syn)
    return expanded


@dataclass
class RetrievedChunk:
    chunk_id: int
    document_id: int
    filename: str
    page_num: int
    page_width: float
    page_height: float
    section_heading: Optional[str]
    block_type: str
    content: str
    bbox: Optional[Dict[str, float]]
    score: float
    vector_sim: float = 0.0
    lexical_hit: bool = False


def assess_retrieval_confidence(chunks: List[RetrievedChunk]) -> str:
    """Classify retrieval confidence as 'high', 'medium', or 'low'."""
    if not chunks:
        return "low"
    top = chunks[0]
    any_lex = any(c.lexical_hit for c in chunks[:3])
    max_vec = max((c.vector_sim for c in chunks[:3]), default=0.0)
    if (top.lexical_hit and max_vec >= 0.55) or max_vec >= 0.68 or (top.lexical_hit and top.score >= 0.02):
        return "high"
    if any_lex or max_vec >= 0.50:
        return "medium"
    return "low"


@dataclass
class VerifiedQAMatch:
    qa_id: int
    question: str
    answer: str
    source_document_id: Optional[int]
    source_filename: Optional[str]
    source_page_num: Optional[int]
    score: float


def _tokenize(q: str) -> List[str]:
    tokens = re.findall(r"[A-Za-z0-9]+", q.lower())
    filtered = [t for t in tokens if len(t) > 1 and t not in _STOPWORDS]
    return filtered or [t for t in tokens if t]


def _jaccard_tokens(a: str, b: str) -> float:
    sa = set(_tokenize(a))
    sb = set(_tokenize(b))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def search_verified_qa(
    db: Session,
    workspace_id: int,
    query: str,
    query_vec: Optional[Sequence[float]] = None,
) -> Optional[VerifiedQAMatch]:
    """Check if an admin-verified Q&A override strongly matches the employee's question."""
    qas = (
        db.query(VerifiedQA)
        .filter(VerifiedQA.workspace_id == workspace_id)
        .all()
    )
    if not qas:
        return None

    best_match: Optional[VerifiedQAMatch] = None
    best_score = 0.0
    norm_q = re.sub(r"\s+", " ", query.strip().lower())

    for qa in qas:
        norm_qa = re.sub(r"\s+", " ", qa.question.strip().lower())
        if norm_q == norm_qa:
            score = 1.0
        else:
            lex_score = _jaccard_tokens(query, qa.question)
            vec_score = 0.0
            if query_vec and qa.embedding_blob and qa.embedding_dim == len(query_vec):
                vec_score = cosine_similarity(query_vec, unpack_vector(qa.embedding_blob))
            score = max(lex_score, vec_score)

        if score > best_score:
            best_score = score
            src_doc = db.get(Document, qa.source_document_id) if qa.source_document_id else None
            if src_doc and not src_doc.is_active:
                src_doc = None
            best_match = VerifiedQAMatch(
                qa_id=qa.id,
                question=qa.question,
                answer=qa.answer,
                source_document_id=src_doc.id if src_doc else None,
                source_filename=src_doc.filename if src_doc else None,
                source_page_num=qa.source_page_num,
                score=round(score, 4),
            )

    if best_match and best_match.score >= settings.verified_qa_threshold:
        return best_match
    return None


def _fts5_search_chunk_ids(
    db: Session,
    workspace_id: int,
    query: str,
    limit: int = 30,
) -> List[int]:
    raw_tokens = _tokenize(query)
    if not raw_tokens:
        return []
    tokens = _expand_query_tokens(raw_tokens)

    is_sqlite = db.bind is not None and db.bind.dialect.name == "sqlite"
    if not is_sqlite:
        # Portable LIKE fallback for PostgreSQL/non-SQLite
        rows = (
            db.query(Chunk.id, Chunk.content)
            .join(Document, Document.id == Chunk.document_id)
            .filter(
                Chunk.workspace_id == workspace_id,
                Document.is_active.is_(True),
                Document.status == "indexed",
            )
            .all()
        )
        scored = []
        for cid, content in rows:
            lower = content.lower()
            hits = sum(1 for t in tokens if t in lower)
            if hits:
                scored.append((hits, cid))
        scored.sort(reverse=True)
        return [cid for _, cid in scored[:limit]]

    # Try strict AND first, then relax to OR so multi-word natural questions always find matches
    escaped = [f'"{t}"' for t in tokens[:12]]
    queries = [" AND ".join(escaped)] if len(escaped) <= 4 else []
    queries.append(" OR ".join(escaped))

    seen: set[int] = set()
    ordered_ids: List[int] = []
    for fts_expr in queries:
        sql = text(
            """
            SELECT c.id
            FROM chunks_fts
            JOIN chunks c ON c.id = chunks_fts.rowid
            JOIN documents d ON d.id = c.document_id
            WHERE chunks_fts MATCH :expr
              AND c.workspace_id = :ws_id
              AND d.is_active = 1
              AND d.status = 'indexed'
            ORDER BY bm25(chunks_fts) ASC
            LIMIT :lim
            """
        )
        try:
            rows = db.execute(
                sql, {"expr": fts_expr, "ws_id": workspace_id, "lim": limit}
            ).fetchall()
        except Exception:
            rows = []
        for (cid,) in rows:
            if cid not in seen:
                seen.add(cid)
                ordered_ids.append(int(cid))
        if len(ordered_ids) >= limit:
            break

    return ordered_ids[:limit]


def _vector_search_chunk_scores(
    db: Session,
    workspace_id: int,
    query_vec: Sequence[float],
    limit: int = 30,
) -> List[tuple[int, float]]:
    dim = len(query_vec)
    rows = (
        db.query(Chunk.id, Chunk.embedding_blob)
        .join(Document, Document.id == Chunk.document_id)
        .filter(
            Chunk.workspace_id == workspace_id,
            Chunk.embedding_dim == dim,
            Chunk.embedding_blob.isnot(None),
            Document.is_active.is_(True),
            Document.status == "indexed",
        )
        .all()
    )
    if not rows:
        return []
    scored = []
    for cid, blob in rows:
        if not blob:
            continue
        sim = cosine_similarity(query_vec, unpack_vector(blob))
        if sim >= 0.42:
            scored.append((sim, int(cid)))
    scored.sort(reverse=True)
    return [(cid, sim) for sim, cid in scored[:limit]]


def hybrid_search(
    db: Session,
    workspace_id: int,
    query: str,
    *,
    top_k: Optional[int] = None,
    tags: Optional[List[str]] = None,
    document_ids: Optional[List[int]] = None,
    query_vec: Optional[Sequence[float]] = None,
    extra_queries: Optional[List[str]] = None,
) -> List[RetrievedChunk]:
    """Run multi-query hybrid FTS5 + embedding search with Reciprocal Rank Fusion."""
    k = top_k or settings.retrieval_top_k
    cand_limit = max(25, k * 4)

    all_queries = [query] + [q for q in (extra_queries or []) if q.strip()]
    rrf_k = 60.0
    scores: Dict[int, float] = {}
    lexical_hits: set[int] = set()
    best_vec_sim: Dict[int, float] = {}

    # 1. Lexical FTS5 across original + LLM-expanded queries
    for q_idx, q_text in enumerate(all_queries):
        weight = 1.0 if q_idx == 0 else 0.50
        fts_ids = _fts5_search_chunk_ids(db, workspace_id, q_text, limit=cand_limit)
        for rank, cid in enumerate(fts_ids):
            lexical_hits.add(cid)
            scores[cid] = scores.get(cid, 0.0) + weight / (rrf_k + rank + 1)

    # 2. Vector similarity across original (+ synonym/expanded phrasing)
    raw_tokens = _tokenize(query)
    extra_syns = [t for t in _expand_query_tokens(raw_tokens) if t not in set(raw_tokens)]
    embed_queries: List[str] = []
    if extra_syns:
        embed_queries.append(f"{query} ({' '.join(extra_syns)})")
    else:
        embed_queries.append(query)
    if extra_queries:
        embed_queries.append(" ; ".join(extra_queries[:3]))

    for eq_idx, eq_text in enumerate(embed_queries):
        if eq_idx == 0 and not extra_syns and query_vec is not None:
            vec = query_vec
        else:
            vec = embed_query_sync(eq_text)
        if not vec:
            continue
        weight = 1.0 if eq_idx == 0 else 0.55
        vec_scored = _vector_search_chunk_scores(db, workspace_id, vec, limit=cand_limit)
        for rank, (cid, sim) in enumerate(vec_scored):
            best_vec_sim[cid] = max(best_vec_sim.get(cid, 0.0), sim)
            scores[cid] = scores.get(cid, 0.0) + weight / (rrf_k + rank + 1)

    if not scores:
        return []

    candidate_ids = sorted(scores.keys(), key=lambda c: scores[c], reverse=True)
    rows = (
        db.query(Chunk, Document, DocumentPage)
        .join(Document, Document.id == Chunk.document_id)
        .outerjoin(
            DocumentPage,
            (DocumentPage.document_id == Chunk.document_id)
            & (DocumentPage.page_num == Chunk.page_num),
        )
        .filter(Chunk.id.in_(candidate_ids))
        .all()
    )
    row_map = {chunk.id: (chunk, doc, page) for chunk, doc, page in rows}

    tag_filter = {t.lower() for t in (tags or []) if t.strip()}
    doc_id_filter = set(document_ids or [])

    q_lower = query.lower()
    asks_exclusions = any(
        kw in q_lower for kw in ("not covered", "exclud", "exclusion", "limitation", "non-covered")
    )
    q_tokens = set(_tokenize(query))
    orig_terms = {t for t in q_tokens if len(t) >= 3}
    syn_terms = {t for t in _expand_query_tokens(list(orig_terms)) if len(t) >= 3}

    # First pass: determine which documents directly match at least one original query term or synonym.
    # If specific documents match the user's actual keywords, unrelated documents pulled in only by
    # loose vector similarity or LLM query expansion are suppressed.
    matched_doc_ids: set[int] = set()
    chunk_orig_hits: Dict[int, int] = {}
    if orig_terms:
        for cid in candidate_ids:
            entry = row_map.get(cid)
            if not entry:
                continue
            chunk, doc, _ = entry
            if not doc.is_active or doc.status != "indexed":
                continue
            if doc_id_filter and doc.id not in doc_id_filter:
                continue
            if tag_filter:
                doc_tags = {str(t).lower() for t in (doc.tags_json or [])}
                if not (doc_tags & tag_filter):
                    continue
            haystack = f"{doc.filename} {chunk.content or ''}".lower()
            orig_hit_count = sum(1 for t in orig_terms if t in haystack)
            chunk_orig_hits[cid] = orig_hit_count
            if orig_hit_count > 0 or any(t in haystack for t in syn_terms):
                matched_doc_ids.add(doc.id)

    # Re-score candidates so structured benefit tables & matching documents rank above
    # generic exclusion lists when the user asks what IS covered.
    reranked: List[tuple[float, int, RetrievedChunk]] = []
    for cid in candidate_ids:
        entry = row_map.get(cid)
        if not entry:
            continue
        chunk, doc, page = entry
        if not doc.is_active or doc.status != "indexed":
            continue
        if doc_id_filter and doc.id not in doc_id_filter:
            continue
        if tag_filter:
            doc_tags = {str(t).lower() for t in (doc.tags_json or [])}
            if not (doc_tags & tag_filter):
                continue
        if matched_doc_ids and doc.id not in matched_doc_ids:
            continue

        score = scores[cid]
        content_lower = (chunk.content or "").lower()
        fname_lower = doc.filename.lower()

        # Boost chunks that directly contain the user's original query terms
        orig_hits = chunk_orig_hits.get(cid, 0)
        if orig_terms and orig_hits > 0:
            score *= 1.0 + 0.65 * (orig_hits / len(orig_terms))

        # Boost structured benefit tables
        if chunk.block_type == "table":
            score *= 1.35

        # Boost when query mentions specific plan category matching filename (dental / vision / hdhp / ppo)
        specific_plan_terms = {"dental", "vision", "hdhp", "medical"}
        query_plan_terms = q_tokens & specific_plan_terms
        if query_plan_terms:
            if any(pt in fname_lower for pt in query_plan_terms):
                score *= 1.85
            elif "medical" in query_plan_terms and "dental" not in fname_lower and "vision" not in fname_lower:
                score *= 1.35
            else:
                score *= 0.45
        elif any(t in fname_lower for t in q_tokens if len(t) >= 4):
            score *= 1.25

        # Slight boost for chunks containing numeric cost figures ($ or %) when asking about costs/deductibles
        if any(kw in q_lower for kw in ("deductible", "copay", "limit", "cost", "pay", "maximum", "how much")):
            if "$" in chunk.content or "%" in chunk.content:
                score *= 1.25
            if chunk.page_num == 1 and chunk.block_type == "table":
                score *= 1.45

        # For summary/overview questions, favor opening pages (pages 1-2) of matching documents
        if any(kw in q_lower for kw in ("summarize", "summary", "overview", "what is", "about", "what should")):
            if chunk.page_num <= 2:
                score *= 1.35

        # Demote "generally not covered / exclusions" chunks unless user specifically asked for exclusions
        is_exclusion_chunk = (
            "generally not covered" in content_lower
            or "services and supplies that are not covered" in content_lower
            or "exclusions" in (chunk.section_heading or "").lower()
            or content_lower.count("not covered") >= 2
        )
        if is_exclusion_chunk and not asks_exclusions:
            score *= 0.45

        reranked.append(
            (
                score,
                orig_hits,
                RetrievedChunk(
                    chunk_id=chunk.id,
                    document_id=doc.id,
                    filename=doc.filename,
                    page_num=chunk.page_num,
                    page_width=float(page.width) if page else 612.0,
                    page_height=float(page.height) if page else 792.0,
                    section_heading=chunk.section_heading,
                    block_type=chunk.block_type,
                    content=chunk.content,
                    bbox=chunk.bbox_json,
                    score=round(score, 5),
                    vector_sim=round(best_vec_sim.get(cid, 0.0), 4),
                    lexical_hit=cid in lexical_hits,
                ),
            )
        )

    reranked.sort(key=lambda triple: triple[0], reverse=True)
    if not reranked:
        return []

    top_score = reranked[0][0]
    top_doc_id = reranked[0][2].document_id
    selected: List[RetrievedChunk] = []
    for score, orig_hits, item in reranked:
        # Suppress weak cross-document tail chunks that have zero direct query term matches
        if (
            selected
            and item.document_id != top_doc_id
            and orig_hits == 0
            and score < top_score * 0.45
        ):
            continue
        selected.append(item)
        if len(selected) >= k:
            break
    return selected

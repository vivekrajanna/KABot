"""Pluggable LLM providers: Ollama (local $0), Gemini, OpenAI-compatible, and Zero-LLM Extractive."""

from __future__ import annotations

import json
import logging
from typing import AsyncIterator, Dict, List, Optional, Tuple

import httpx

from app.config import settings
from app.retrieval.embeddings import sanitize_error_text
from app.retrieval.search import RetrievedChunk

logger = logging.getLogger("ka-bot.llm")

DEFAULT_SYSTEM_PROMPT = """You are KA Assistant, an accurate, helpful knowledge assistant answering questions strictly from the provided Knowledge Article excerpts (which may be business articles, HR policies, insurance/SBC plan summaries, technical docs, or SOPs).

Rules:
1. Start with a concise, direct **Summary** (1–2 sentences) answering the user's exact question in plain English.
2. Adapt your structure to the actual document type in the excerpts—ONLY use a comparison table (such as In-Network vs. Out-of-Network) if those exact columns appear in the retrieved excerpts. NEVER invent columns, categories, or unrelated topics (for example, never mention insurance terms when summarizing a business article).
3. Cite every factual claim inline using bracketed source numbers like [1] or [1][2] matching the provided excerpts.
4. Preserve exact numbers, dollar amounts, percentages, dates, and conditions accurately—read table columns carefully without swapping values.
5. ONLY discuss information directly relevant to the current question. Ignore any unrelated topics or previous questions that are not about the current subject.
6. NEVER claim something is "not covered" or "false" unless an excerpt explicitly states so. If the excerpts do not contain the answer, say clearly that it was not found in the uploaded documents."""


def resolve_llm_provider() -> str:
    pref = settings.llm_provider.lower().strip()
    if pref != "auto":
        return pref
    if settings.ollama_url:
        return "ollama"
    if settings.gemini_api_key:
        return "gemini"
    if settings.openai_api_key:
        return "openai"
    return "none"


async def expand_search_queries(question: str) -> List[str]:
    """Generate 2-3 formal document/policy search phrases for any domain using the active LLM."""
    if not settings.enable_query_expansion:
        return []
    provider = resolve_llm_provider()
    if provider == "none":
        return []

    messages = [
        {
            "role": "system",
            "content": (
                "You generate 2 to 3 concise alternative search phrases for a knowledge base search engine. "
                "Stay strictly on the exact topic, named entity, or document mentioned in the question—NEVER "
                "introduce unrelated domains (such as HR policies, employment forms, or insurance) unless "
                "the question is actually about them. Return ONLY 2 to 3 short search phrases, one per line, "
                "with no numbering, no bullets, and no explanation."
            ),
        },
        {"role": "user", "content": f"Question: {question}"},
    ]
    try:
        if provider == "ollama":
            raw = await _complete_ollama(messages, timeout=12.0)
        elif provider == "openai":
            raw = await _complete_openai(messages, timeout=12.0)
        elif provider == "gemini":
            raw = await _complete_gemini(messages, timeout=12.0)
        else:
            return []
        phrases: List[str] = []
        for line in raw.splitlines():
            cleaned = line.strip().lstrip("-*•0123456789.) ").strip("\"'")
            if cleaned and 2 <= len(cleaned) <= 100 and cleaned.lower() != question.strip().lower():
                phrases.append(cleaned)
            if len(phrases) >= 3:
                break
        return phrases
    except Exception as exc:
        logger.debug("Query expansion skipped (%s): %s", provider, sanitize_error_text(exc))
        return []


def _is_exclusion_text(text: str) -> bool:
    low = text.lower()
    return (
        "generally not covered" in low
        or "services and supplies that are not covered" in low
        or "excluded services" in low
    )


def build_extractive_answer(query: str, chunks: List[RetrievedChunk]) -> str:
    """Zero-LLM document-agnostic structured summary built directly from retrieved KA chunks."""
    if not chunks:
        return (
            "I could not find relevant information for that question in the uploaded "
            "Knowledge Articles. Please try different keywords or check with an administrator."
        )

    tables: List[tuple[int, RetrievedChunk]] = []
    details: List[tuple[int, RetrievedChunk]] = []
    exclusions: List[tuple[int, RetrievedChunk]] = []

    for idx, ch in enumerate(chunks[:6], start=1):
        if _is_exclusion_text(ch.content):
            exclusions.append((idx, ch))
        elif ch.block_type == "table":
            tables.append((idx, ch))
        else:
            details.append((idx, ch))

    source_names = sorted({ch.filename for ch in chunks[:6]})
    lines: List[str] = [
        "## Knowledge Base Excerpts",
        f"Relevant sections from **{', '.join(source_names)}** for **\"{query}\"**:",
        "",
    ]

    if tables:
        lines.append("### Structured Tables")
        for idx, ch in tables[:3]:
            label = f"{ch.section_heading} — " if ch.section_heading else ""
            lines.append(f"**{label}{ch.filename} (Page {ch.page_num})** [{idx}]")
            body = ch.content.strip()
            if body.startswith("### "):
                body = "\n".join(body.splitlines()[1:]).strip()
            lines.append(body[:1100] + ("..." if len(body) > 1100 else ""))
            lines.append("")

    if details:
        lines.append("### Relevant Details")
        for idx, ch in details[:3]:
            label = f"{ch.section_heading} — " if ch.section_heading else ""
            lines.append(f"**{label}{ch.filename} (Page {ch.page_num})** [{idx}]")
            body = ch.content.strip()
            if body.startswith("### ") or body.startswith("## "):
                body = "\n".join(body.splitlines()[1:]).strip()
            lines.append(body[:800] + ("..." if len(body) > 800 else ""))
            lines.append("")

    if exclusions:
        lines.append("### Notable Limitations & Exclusions")
        for idx, ch in exclusions[:2]:
            lines.append(f"**{ch.filename} (Page {ch.page_num})** [{idx}]")
            body = ch.content.strip()
            if body.startswith("### ") or body.startswith("## "):
                body = "\n".join(body.splitlines()[1:]).strip()
            lines.append(body[:600] + ("..." if len(body) > 600 else ""))
            lines.append("")

    lines.append(
        "*Tip: Connect a local **Ollama** model (`OLLAMA_URL`) or Gemini/OpenAI key in `.env` for synthesized conversational answers.*"
    )
    return "\n".join(lines).strip()


def build_grounded_messages(
    query: str,
    chunks: List[RetrievedChunk],
    *,
    history: Optional[List[Dict[str, str]]] = None,
    system_prompt_override: Optional[str] = None,
) -> List[Dict[str, str]]:
    system_prompt = (system_prompt_override or "").strip() or DEFAULT_SYSTEM_PROMPT
    context_blocks = []
    for idx, ch in enumerate(chunks, start=1):
        header = f"[{idx}] Source: {ch.filename} | Page {ch.page_num}"
        if ch.section_heading:
            header += f" | Section: {ch.section_heading}"
        context_blocks.append(f"{header}\n{ch.content}")
    context_text = "\n\n---\n\n".join(context_blocks)

    messages: List[Dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for msg in (history or [])[-6:]:
        if msg.get("role") in ("user", "assistant") and msg.get("content"):
            messages.append({"role": msg["role"], "content": msg["content"][:1500]})

    user_prompt = (
        f"Knowledge Article Excerpts:\n\n{context_text}\n\n"
        f"Question: {query}"
    )
    messages.append({"role": "user", "content": user_prompt})
    return messages


async def generate_answer(
    query: str,
    chunks: List[RetrievedChunk],
    *,
    history: Optional[List[Dict[str, str]]] = None,
    system_prompt_override: Optional[str] = None,
) -> Tuple[str, str]:
    """Generate a complete grounded answer. Falls back cleanly to Zero-LLM extractive mode."""
    if not chunks:
        return (
            "I could not find relevant information for that question in the uploaded "
            "Knowledge Articles.",
            "none",
        )

    provider = resolve_llm_provider()
    if provider == "none":
        return build_extractive_answer(query, chunks), "extractive"

    messages = build_grounded_messages(
        query, chunks, history=history, system_prompt_override=system_prompt_override
    )
    try:
        if provider == "ollama":
            text = await _complete_ollama(messages)
            return text, f"ollama:{settings.ollama_model}"
        if provider == "openai":
            text = await _complete_openai(messages)
            return text, f"openai:{settings.openai_model}"
        if provider == "gemini":
            text = await _complete_gemini(messages)
            return text, f"gemini:{settings.gemini_model}"
    except Exception as exc:
        logger.warning(
            "LLM provider %s failed (%s); falling back to extractive mode.",
            provider,
            sanitize_error_text(exc),
        )

    return build_extractive_answer(query, chunks), "extractive-fallback"


async def stream_answer(
    query: str,
    chunks: List[RetrievedChunk],
    *,
    history: Optional[List[Dict[str, str]]] = None,
    system_prompt_override: Optional[str] = None,
) -> Tuple[List[str], AsyncIterator[str]]:
    """Return (mutable [provider_label], async_token_iterator) for SSE streaming."""
    if not chunks:
        async def _empty() -> AsyncIterator[str]:
            yield (
                "I could not find relevant information for that question in the uploaded "
                "Knowledge Articles."
            )
        return ["none"], _empty()

    provider = resolve_llm_provider()
    if provider == "none":
        text = build_extractive_answer(query, chunks)
        async def _extractive() -> AsyncIterator[str]:
            yield text
        return ["extractive"], _extractive()

    messages = build_grounded_messages(
        query, chunks, history=history, system_prompt_override=system_prompt_override
    )

    if provider == "ollama":
        label = [f"ollama:{settings.ollama_model}"]
        return label, _stream_with_fallback(_stream_ollama(messages), query, chunks, label)
    if provider == "openai":
        label = [f"openai:{settings.openai_model}"]
        return label, _stream_with_fallback(_stream_openai(messages), query, chunks, label)
    if provider == "gemini":
        label = [f"gemini:{settings.gemini_model}"]
        return label, _stream_with_fallback(_stream_gemini(messages), query, chunks, label)

    text = build_extractive_answer(query, chunks)
    async def _default() -> AsyncIterator[str]:
        yield text
    return ["extractive"], _default()


async def _stream_with_fallback(
    gen: AsyncIterator[str],
    query: str,
    chunks: List[RetrievedChunk],
    provider_label: List[str],
) -> AsyncIterator[str]:
    emitted = False
    try:
        async for token in gen:
            if token:
                emitted = True
                yield token
    except Exception as exc:
        logger.warning("Streaming LLM failed (%s); falling back.", sanitize_error_text(exc))
        if not emitted:
            provider_label[0] = "extractive-fallback"
            yield build_extractive_answer(query, chunks)
        else:
            provider_label[0] = f"{provider_label[0]}-interrupted"
            yield "\n\n*(Response stream interrupted—please check cited sources below.)*"


async def _complete_ollama(messages: List[Dict[str, str]], timeout: float = 120.0) -> str:
    base = (settings.ollama_url or "").rstrip("/")
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            f"{base}/api/chat",
            json={"model": settings.ollama_model, "messages": messages, "stream": False},
        )
        resp.raise_for_status()
        return resp.json().get("message", {}).get("content", "").strip()


async def _stream_ollama(messages: List[Dict[str, str]]) -> AsyncIterator[str]:
    base = (settings.ollama_url or "").rstrip("/")
    async with httpx.AsyncClient(timeout=120.0) as client:
        async with client.stream(
            "POST",
            f"{base}/api/chat",
            json={"model": settings.ollama_model, "messages": messages, "stream": True},
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                data = json.loads(line)
                token = data.get("message", {}).get("content", "")
                if token:
                    yield token


async def _complete_openai(messages: List[Dict[str, str]], timeout: float = 120.0) -> str:
    base = settings.openai_base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            json={"model": settings.openai_model, "messages": messages, "temperature": 0.1},
        )
        resp.raise_for_status()
        choices = resp.json().get("choices") or []
        if not choices:
            raise ValueError("Empty choices returned from OpenAI-compatible provider")
        return (choices[0].get("message", {}).get("content") or "").strip()


async def _stream_openai(messages: List[Dict[str, str]]) -> AsyncIterator[str]:
    base = settings.openai_base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=120.0) as client:
        async with client.stream(
            "POST",
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            json={
                "model": settings.openai_model,
                "messages": messages,
                "temperature": 0.1,
                "stream": True,
            },
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    if payload == "[DONE]":
                        break
                    continue
                data = json.loads(payload)
                choices = data.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta", {}).get("content", "")
                if delta:
                    yield delta


def _to_gemini_payload(messages: List[Dict[str, str]]) -> dict:
    system_parts = []
    contents = []
    for m in messages:
        if m["role"] == "system":
            system_parts.append({"text": m["content"]})
        else:
            role = "model" if m["role"] == "assistant" else "user"
            contents.append({"role": role, "parts": [{"text": m["content"]}]})
    body: dict = {
        "contents": contents,
        "generationConfig": {"temperature": 0.1},
    }
    if system_parts:
        body["systemInstruction"] = {"parts": system_parts}
    return body


async def _complete_gemini(messages: List[Dict[str, str]], timeout: float = 120.0) -> str:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_model}:generateContent"
    )
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(
            url,
            headers={"x-goog-api-key": settings.gemini_api_key or ""},
            json=_to_gemini_payload(messages),
        )
        resp.raise_for_status()
        data = resp.json()
        candidates = data.get("candidates") or []
        if not candidates:
            raise ValueError("No candidates returned from Gemini API")
        parts = candidates[0].get("content", {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts).strip()
        if not text:
            raise ValueError("Empty text content returned from Gemini API")
        return text


async def _stream_gemini(messages: List[Dict[str, str]]) -> AsyncIterator[str]:
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{settings.gemini_model}:streamGenerateContent?alt=sse"
    )
    async with httpx.AsyncClient(timeout=120.0) as client:
        async with client.stream(
            "POST",
            url,
            headers={"x-goog-api-key": settings.gemini_api_key or ""},
            json=_to_gemini_payload(messages),
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload:
                    continue
                data = json.loads(payload)
                for cand in data.get("candidates") or []:
                    for part in cand.get("content", {}).get("parts") or []:
                        txt = part.get("text", "")
                        if txt:
                            yield txt

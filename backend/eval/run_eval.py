#!/usr/bin/env python3
"""Golden Evaluation Runner for KA Bot.

Measures objective accuracy before shipping a new LLM, prompt, or set of PDFs:
  - Retrieval Recall@K (did expected PDF + page appear in citations?)
  - Fact Accuracy (did the answer include every required fact/number?)
  - Hallucination / Noise Guard (did it avoid forbidden/irrelevant terms?)
  - Abstention Accuracy (did it abstain cleanly on out-of-scope questions?)

Usage:
  python backend/eval/run_eval.py --base-url http://localhost:8100 --cases backend/eval/sample_sbc_eval.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import httpx


def evaluate_case(base_url: str, bot_key: str, case: Dict[str, Any]) -> Dict[str, Any]:
    question = case["question"]
    resp = httpx.post(
        f"{base_url.rstrip('/')}/api/v1/chat?bot_key={bot_key}",
        json={"question": question, "channel": "api"},
        timeout=120.0,
    )
    resp.raise_for_status()
    data = resp.json()

    answer = data.get("answer", "")
    answer_low = answer.lower()
    citations = data.get("citations", [])
    confidence = data.get("confidence", "unknown")
    provider = data.get("provider_used", "")
    latency_ms = data.get("latency_ms", 0)

    expect_abstain = bool(case.get("expect_abstain", False))

    # 1. Abstention check (for out-of-scope traps like "pet insurance")
    if expect_abstain:
        abstained = (
            provider == "abstained-low-confidence"
            or confidence == "low"
            or any(
                phrase in answer_low
                for phrase in (
                    "could not find",
                    "not mentioned",
                    "not found",
                    "not listed",
                    "no information",
                    "does not mention",
                    "do not mention",
                    "do not include",
                    "do not cover",
                    "not covered in the uploaded",
                    "not covered in the provided",
                )
            )
        )
        return {
            "id": case.get("id", question[:32]),
            "question": question,
            "type": "abstention",
            "passed": abstained,
            "retrieval_ok": None,
            "facts_ok": abstained,
            "noise_ok": True,
            "confidence": confidence,
            "latency_ms": latency_ms,
            "provider": provider,
            "details": "Abstained cleanly" if abstained else f"Unexpectedly answered: {answer[:140]}",
        }

    # 2. Retrieval check (expected filename substring + optional expected page)
    expected_pdf = (case.get("expected_pdf") or "").lower()
    expected_pages = case.get("expected_pages") or []
    retrieval_ok = True
    if expected_pdf:
        matched_cits = [c for c in citations if expected_pdf in (c.get("filename") or "").lower()]
        if not matched_cits:
            retrieval_ok = False
        elif expected_pages:
            retrieval_ok = any(c.get("page_num") in expected_pages for c in matched_cits)

    # 3. Fact accuracy (must_contain_all & must_contain_any groups)
    missing_facts: List[str] = []
    for req in case.get("must_contain", []):
        if isinstance(req, list):
            if not any(opt.lower() in answer_low for opt in req):
                missing_facts.append(" OR ".join(req))
        else:
            if str(req).lower() not in answer_low:
                missing_facts.append(str(req))
    facts_ok = len(missing_facts) == 0

    # 4. Forbidden / irrelevant term check
    hit_forbidden = [
        bad for bad in case.get("must_not_contain", []) if str(bad).lower() in answer_low
    ]
    noise_ok = len(hit_forbidden) == 0

    passed = retrieval_ok and facts_ok and noise_ok
    notes = []
    if not retrieval_ok:
        got = [(c.get("filename"), c.get("page_num")) for c in citations[:3]]
        notes.append(f"missed citation (got {got})")
    if missing_facts:
        notes.append(f"missing facts: {missing_facts}")
    if hit_forbidden:
        notes.append(f"forbidden terms: {hit_forbidden}")

    return {
        "id": case.get("id", question[:32]),
        "question": question,
        "type": "qa",
        "passed": passed,
        "retrieval_ok": retrieval_ok,
        "facts_ok": facts_ok,
        "noise_ok": noise_ok,
        "confidence": confidence,
        "latency_ms": latency_ms,
        "provider": provider,
        "details": "OK" if passed else "; ".join(notes),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a Golden Evaluation suite against KA Bot.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8100", help="KA Bot base URL")
    parser.add_argument("--bot-key", default=None, help="Workspace embed_key (auto-fetched if omitted)")
    parser.add_argument("--cases", type=Path, required=True, help="Path to JSON evaluation cases file")
    parser.add_argument("--out", type=Path, default=None, help="Optional path to save JSON report")
    args = parser.parse_args()

    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    bot_key = args.bot_key
    if not bot_key:
        ws_resp = httpx.get(f"{args.base_url.rstrip('/')}/api/v1/workspaces/public", timeout=10.0)
        ws_resp.raise_for_status()
        bot_key = ws_resp.json()["embed_key"]

    results = [evaluate_case(args.base_url, bot_key, c) for c in cases]

    qa_cases = [r for r in results if r["type"] == "qa"]
    abs_cases = [r for r in results if r["type"] == "abstention"]

    total_pass = sum(1 for r in results if r["passed"])
    ret_pass = sum(1 for r in qa_cases if r["retrieval_ok"])
    fact_pass = sum(1 for r in qa_cases if r["facts_ok"])
    abs_pass = sum(1 for r in abs_cases if r["passed"])
    avg_ms = int(sum(r["latency_ms"] for r in results) / max(1, len(results)))

    print(f"\n=== KA Bot Golden Evaluation ({args.base_url}) ===")
    print(f"Overall Pass:       {total_pass}/{len(results)} ({round(total_pass/max(1,len(results))*100, 1)}%)")
    if qa_cases:
        print(f"Retrieval Recall@K: {ret_pass}/{len(qa_cases)} ({round(ret_pass/len(qa_cases)*100, 1)}%)")
        print(f"Fact Accuracy:      {fact_pass}/{len(qa_cases)} ({round(fact_pass/len(qa_cases)*100, 1)}%)")
    if abs_cases:
        print(f"Abstention Guard:   {abs_pass}/{len(abs_cases)} ({round(abs_pass/len(abs_cases)*100, 1)}%)")
    print(f"Avg Latency:        {avg_ms} ms\n")

    print("| Case | Status | Conf | Latency | Details |")
    print("|---|---|---|---|---|")
    for r in results:
        status = "PASS" if r["passed"] else "FAIL"
        print(f"| {r['id']} | {status} | {r['confidence']} | {r['latency_ms']}ms | {r['details']} |")

    if args.out:
        args.out.write_text(json.dumps(results, indent=2), encoding="utf-8")
        print(f"\nSaved JSON report to {args.out}")

    return 0 if total_pass == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

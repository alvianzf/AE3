"""Recall regression check: does general_lookup still surface the right
document for a question whose answer plainly lives in one specific,
real library source?

Not a production code path, and not a pytest suite — it needs a real
Postgres with real embeddings (chunk_embeddings), which local dev's
broken pgvector install doesn't have (see specs/README.md's test-suite
notes); run it against a real environment instead (production, via the
disposable-script pattern this session already uses over SSH, or a
staging DB if one exists).

Found live, 2026-11-30, researching RAG recall gaps: every fix to this
point (dual-embedding search, per-document capping, fulltext hybrid
search, contextual chunk embeddings) was verified by hand, one question
at a time, against production. Nothing catches a future change quietly
reintroducing a recall gap. This is that catch: a small, durable set of
(question, expected document) pairs, each grounded in a real title from
the live library's catalogue (store.catalogue()) at the time this was
written — if a case here ever starts failing, either a real regression
landed, or the library's content genuinely changed enough that the case
itself needs updating (check which before assuming the code is wrong).

Usage:
    PYTHONPATH=. python scripts/recall_eval.py [--min-grade 1] [--top-k 10]

Exits 1 if any case fails (none of the top_k results' document_title
contains the expected substring, case-insensitive).
"""
from __future__ import annotations

import argparse
import sys

from app.patient.context import PatientContext
from app.retrieval import general_lookup

# Each case names a real document from the live library (by a distinctive
# substring of its title, as store.catalogue() returns it) and a question
# whose answer plainly lives in that document, judging only from its
# title — not from read chunk content, so a case here is a check on
# retrieval, not a claim about what's inside the document beyond its
# title's own subject.
CASES: list[tuple[str, str]] = [
    ("How do I interpret cortisol patterns on a DUTCH test?", "HPA Axis"),
    ("What does the DUTCH Dozen tell me about androgen levels?", "Androgen"),
    ("How are GI-MAP stool test results used in clinical practice?", "GI-MAP"),
    ("What's a functional-medicine approach to reading routine blood chemistry?", "Blood Chemistry"),
    ("How should I think about nervous system regulation and window of tolerance with a client?",
     "Window of Tolerance"),
    ("What are non-hormonal options for addressing low libido in menopause?",
     "Non-Hormonal Approaches to Sexual Health"),
    ("What's the underlying pathophysiology behind common abnormal lab values?",
     "Pathophysiology"),
    ("What should I know about estrogen and progesterone metabolism and breast cancer risk?",
     "Breast Cancer Risk"),
    ("How do I use DNA Gut testing alongside GI-MAP in practice?", "Everything Starts in the Gut"),
    ("Is there a case study connecting PCOS to HPA axis dysfunction?", "PCOS to HPA Dysfunction"),
    ("How do I interpret Mira hormone monitor charts like LH and PdG?", "Mira Interpretation Guide"),
    ("What's the evidence on hormone replacement therapy and neuroinflammation?",
     "Neuroinflammation"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-grade", type=int, default=1)
    parser.add_argument("--top-k", type=int, default=10)
    args = parser.parse_args()

    patient = PatientContext(client_id="", name="General inquiry (no client)", dob=None, country=None)
    failures = []
    for question, expected_substring in CASES:
        traversal = general_lookup.lookup(question, patient, min_grade=args.min_grade, top_k=args.top_k)
        titles = [c["document_title"] for c in traversal.accumulated]
        found = any(expected_substring.lower() in t.lower() for t in titles)
        status = "PASS" if found else "FAIL"
        print(f"[{status}] {question!r} -> expected '{expected_substring}'")
        if not found:
            failures.append((question, expected_substring, titles))

    print(f"\n{len(CASES) - len(failures)}/{len(CASES)} passed")
    if failures:
        print("\nFailures (document never surfaced in top results):")
        for question, expected_substring, titles in failures:
            print(f"  - {question!r} (expected '{expected_substring}')")
            print(f"    got: {titles}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

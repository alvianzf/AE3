"""General lookup: the pgvector-backed fast RAG path — one Postgres
vector query, no graph traversal, no Neo4j round-trip at all. Sits
alongside app/retrieval/traversal.py's "deep research" path, not in
place of it; a practitioner picks per-question which they want
(app/main.py's MeConsult.retrieval_mode). See
app/retrieval/pgvector_store.py's module docstring for how chunks get
there (mirrored at ingest time, not looked up from Neo4j).
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor

from ..clients.llm_client import NO_THINKING, Role, get_client
from ..config import get_config
from ..patient.context import PatientContext
from . import ppr
from .fusion import PREFILTER_KEEP, cross_encoder_scores, rrf_fuse
from .pgvector_store import is_source_listing_query, search, search_fulltext, search_titles
from .seed_search import form_search_query
from .traversal import TraversalResult

cfg = get_config()

_ZERO_USAGE = {"input_tokens": 0, "output_tokens": 0}

RERANK_SCHEMA = {
    "type": "object",
    "properties": {
        "relevant_indices": {
            "type": "array",
            "items": {"type": "integer"},
            "description": (
                "0-based [N] integer indices of the candidate passages that "
                "genuinely help answer the question for this patient. Empty list if none do."
            ),
        },
    },
    "required": ["relevant_indices"],
    "additionalProperties": False,
}

RERANK_SYSTEM = (
    "You judge whether a retrieved passage actually helps answer a clinical "
    "question, for this specific patient.\n\n"
    "These passages were found by similarity search (embedding distance and/or "
    "keyword match), which can surface a passage that merely shares vocabulary "
    "with the question while being about something else entirely. Mark a "
    "passage relevant only if it would genuinely help answer the question for "
    "this patient — including a passage that matters *because of* this "
    "patient's specific conditions/medications/labs, even if the question "
    "never named them.\n\n"
    "Passages are numbered [0], [1], ... Return `relevant_indices` containing "
    "ONLY the integer indices of the relevant passages (empty list if none)."
)


def rerank(question: str, patient: PatientContext, candidates: list[dict]
          ) -> tuple[list[dict], dict]:
    """One batched Role.ANSWER_ENGINE chat_json call judging every
    candidate chunk's actual relevance to the question at once —
    using compact 0-based integer indices instead of echoing UUIDs
    (same fix as traversal.py's llm_judge_relevance())."""
    if not candidates:
        return [], dict(_ZERO_USAGE)
    candidates_text = "\n".join(
        f"[{i}] [from {c['document_title']}] {c['text'][:400]}" for i, c in enumerate(candidates)
    )
    prompt = (
        f"Client context:\n{patient.as_retrieval_text()}\n\n"
        f"Question: {question}\n\n"
        f"Candidate passages to judge:\n{candidates_text}"
    )
    try:
        result, usage = get_client(Role.ANSWER_ENGINE).chat_json(
            RERANK_SYSTEM, prompt, RERANK_SCHEMA, max_tokens=2_048, extra_body=NO_THINKING)
    except Exception as exc:
        logging.warning("rerank failed, treating all candidates as not relevant: %s", exc)
        return [], dict(_ZERO_USAGE)
    relevant_set = {
        idx for idx in (result.get("relevant_indices") or [])
        if isinstance(idx, int) and 0 <= idx < len(candidates)
    }
    return [c for i, c in enumerate(candidates) if i in relevant_set], usage


DECOMPOSE_SCHEMA = {
    "type": "object",
    "properties": {
        "sub_queries": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 3,
            "description": "1-3 standalone search queries. Return exactly "
                          "one (the question itself) when it's already a "
                          "single topic — most questions are.",
        },
    },
    "required": ["sub_queries"],
    "additionalProperties": False,
}

DECOMPOSE_SYSTEM = (
    "You decide whether a practitioner's question is actually asking about "
    "more than one distinct topic at once, and if so, split it into "
    "separate standalone search queries.\n\n"
    "Most questions are already a single topic — return exactly one "
    "sub-query (the question itself) for those. Do not split a question "
    "just because it's long or has multiple clauses that are all part of "
    "the same inquiry. Only split when it genuinely asks about two or more "
    "separable things (e.g. \"what does this client's cortisol pattern "
    "suggest, and is their current magnesium dose appropriate\" is two "
    "different topics, not one). Each sub-query must stand alone — "
    "understandable without the others."
)


def decompose_query(question: str, patient: PatientContext, recent_turns: str = "") -> tuple[list[str], dict]:
    """Splits a genuinely compound question into 1-3 standalone sub-queries
    (or returns [question] when atomic), resolving follow-up pronouns against
    optional compact `recent_turns` when provided. Falls back to [question]
    on any failure."""
    recent_block = (
        f"\n\nRecent conversation context (use to resolve follow-up references into standalone sub-queries):\n{recent_turns}"
        if recent_turns else ""
    )
    prompt = f"Client context:\n{patient.as_retrieval_text()}{recent_block}\n\nQuestion: {question}"
    try:
        result, usage = get_client(Role.ANSWER_ENGINE).chat_json(
            DECOMPOSE_SYSTEM, prompt, DECOMPOSE_SCHEMA, max_tokens=2_048, extra_body=NO_THINKING)
        sub_queries = [q.strip() for q in result.get("sub_queries") or [] if q.strip()]
        return sub_queries or [question], usage
    except Exception as exc:
        logging.warning("query decomposition failed, searching the question unsplit: %s", exc)
        return [question], dict(_ZERO_USAGE)


def _search_one(sub_question: str, patient: PatientContext, min_grade: int, top_k: int,
                accessible_private_ids: set[str] | None, folder: str, topic: str
                ) -> tuple[list[dict], dict]:
    """One sub-query's worth of search — form a search phrase, embed both
    it and the raw sub-question, run the three-way vector+fulltext
    search, merge/dedup. Exactly `lookup()`'s own pre-decomposition body,
    pulled out so decompose_query()'s 1-3 sub-queries can each run this
    independently and have their results merged before rerank/cap."""
    search_query, query_usage = form_search_query(sub_question, patient)
    patient_text = patient.as_retrieval_text()
    query_text = f"{patient_text}\n\nQuestion: {search_query}" if patient_text else search_query
    # Keep raw_text unconditioned by patient labs/history so dense patient
    # context never dilutes exact question terms (e.g. '16-OH-E1', '2-OH-E1').
    raw_text = sub_question
    query_embedding, raw_embedding = get_client(Role.EMBEDDER).embed([query_text, raw_text])
    ft_query = f"{sub_question} {search_query}".strip()
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows_future = pool.submit(
            search, query_embedding, top_k=top_k, min_grade=min_grade,
            accessible_private_ids=accessible_private_ids, folder=folder, topic=topic)
        raw_rows_future = pool.submit(
            search, raw_embedding, top_k=top_k, min_grade=min_grade,
            accessible_private_ids=accessible_private_ids, folder=folder, topic=topic)
        fulltext_rows_future = pool.submit(
            search_fulltext, ft_query, top_k=top_k, min_grade=min_grade,
            accessible_private_ids=accessible_private_ids, folder=folder, topic=topic)
        rows = rows_future.result()
        raw_rows = raw_rows_future.result()
        fulltext_rows = fulltext_rows_future.result()
    seen_ids: set[str] = set()
    merged_rows = []
    for r in (*rows, *raw_rows, *fulltext_rows):
        if r["id"] in seen_ids:
            continue
        seen_ids.add(r["id"])
        merged_rows.append(r)
    # 1-shot Neo4j PPR expansion (Entity->Entity, SAME_AS synonyms, NEXT_CHUNK,
    # CITES weights) — best-effort so unit tests or Neo4j blips never block
    # fast pgvector lookup.
    ppr_rows: list[dict] = []
    if merged_rows:
        try:
            ppr_rows = ppr.rank_ppr_candidates(
                [r["id"] for r in merged_rows[:10]],
                visited_ids=seen_ids,
                accessible_private_ids=accessible_private_ids,
                folder=folder,
                topic=topic,
                top_k=10,
            )
            for r in ppr_rows:
                if r["id"] in seen_ids:
                    continue
                seen_ids.add(r["id"])
                merged_rows.append({**r, "score": r.get("ppr_score", 0.0)})
        except Exception:
            ppr_rows = []
    # Pure RRF pre-filter inside each sub-query keeps _search_one() free of
    # contended CPU cross-encoder calls when 2-3 sub-queries run in parallel;
    # cross_encoder_scores() runs once in lookup() on the merged pool.
    if len(merged_rows) > PREFILTER_KEEP:
        fused = rrf_fuse(
            [r["id"] for r in rows],
            [r["id"] for r in raw_rows],
            [r["id"] for r in fulltext_rows],
            [r["id"] for r in ppr_rows],
        )
        by_id = {r["id"]: r for r in merged_rows}
        merged_rows = [by_id[i] for i in sorted(fused, key=fused.get, reverse=True)[:PREFILTER_KEEP]]
    candidates = [
        {
            "id": r["id"], "text": r["text"], "document_title": r["document_title"],
            "document_id": r["document_id"], "grade": r["grade"], "score": r["score"],
            "page_start": r["page_start"], "page_end": r["page_end"],
        }
        for r in merged_rows
    ]
    return candidates, query_usage


_LIBRARY_WIDE_RE = re.compile(
    r"\b(?:everything|all\b[^.?!\n]{0,40}\b(?:in|across|from)\s+(?:the\s+)?(?:entire\s+|whole\s+)?library"
    r"|across\s+(?:the\s+)?(?:entire\s+|whole\s+)?library|across\s+all\s+sources)\b",
    re.IGNORECASE,
)


def _is_library_wide_query(question: str) -> bool:
    return bool(_LIBRARY_WIDE_RE.search(question or ""))


def _needs_decomposition(question: str, recent_turns: str) -> bool:
    if recent_turns or _is_library_wide_query(question):
        return True
    q = question.strip()
    if len(q) >= 120 or ";" in q or q.count("?") > 1:
        return True
    lowered = f" {q.lower()} "
    return " and " in lowered or " also " in lowered


def lookup(question: str, patient: PatientContext, min_grade: int,
          top_k: int | None = None,
          accessible_private_ids: set[str] | None = None,
          folder: str = "", topic: str = "",
          recent_turns: str = "") -> TraversalResult:
    """One Postgres vector query, no graph traversal/hop-judging at all —
    that part of the speed tradeoff against deep_research stays.

    Found live, 2026-11-27: a short/vague question ("data for athletes")
    embedded directly returned ten chunks from completely unrelated
    documents (a pathophysiology textbook, a women's health title) — not
    merely "less thorough" than deep research, but actively useless,
    because a 3-4 word query has little to lock onto in embedding space
    on its own. Deep research's seed stage already pays for exactly one
    cheap Role.ANSWER_ENGINE call (seed_search.form_search_query()) to
    turn a vague question into a real search phrase before embedding it
    — general_lookup now pays that same single cheap call too, rather
    than skipping query formation entirely. Still meaningfully faster
    than deep_research (no multi-hop traversal, no per-hop judging calls,
    which is where deep_research actually spends most of its time), just
    no longer embeds a bare 3-word question and calls that "search."

    Returns a TraversalResult (depth_reached=0, stopped_reason=
    "general_lookup", empty path_log) so every downstream consumer —
    app/reasoning/reasoner.py's answer(), and app/main.py's consult
    stream/result construction — handles this mode with no branching of
    their own; they already only care about `.accumulated`/`.usage`,
    not which retrieval strategy produced them. Records are plain dicts
    shaped like a Neo4j Chunk record (`text`/`document_title`/`grade`/
    `page_start`/`page_end`), so `store.is_chunk()` and `_locator()` see
    a normal chunk — they're duck-typed on the dict shape, not the source.
    """
    k = top_k or cfg.traversal_seed_top_k
    # Found live, 2026-11-30: a compound question searched as one
    # embedding dilutes both topics into a vector that matches neither
    # well. decompose_query() splits it into 1-3 standalone sub-queries
    # (1 — the question unsplit — for the common, already-atomic case,
    # which is the only extra cost then: one decompose call with no
    # extra search fanout). Each sub-query runs the exact same
    # form-query + dual-embed + three-way-search pipeline independently
    # (_search_one(), concurrently across sub-queries — cheap, since
    # each one's own three searches are already parallelized inside it)
    # and all of their candidates are merged/deduped before rerank/cap,
    # same as merging the three searches within one sub-query already
    # works.
    if _needs_decomposition(question, recent_turns):
        sub_queries, decompose_usage = (
            decompose_query(question, patient, recent_turns=recent_turns)
            if recent_turns else decompose_query(question, patient)
        )
    else:
        sub_queries, decompose_usage = [question], dict(_ZERO_USAGE)
    listing_query = is_source_listing_query(question)
    library_wide = _is_library_wide_query(question)
    search_k = max(k, 25) if (listing_query or library_wide) else k
    with ThreadPoolExecutor(max_workers=max(2, len(sub_queries) + 1)) as pool:
        title_future = pool.submit(
            search_titles,
            question,
            max_docs=25 if listing_query else 8,
            chunks_per_doc=1 if listing_query else 2,
            accessible_private_ids=accessible_private_ids,
            folder=folder, topic=topic,
        )
        futures = [
            pool.submit(_search_one, sq, patient, min_grade, search_k,
                       accessible_private_ids, folder, topic)
            for sq in sub_queries
        ]
        results = [f.result() for f in futures]
        try:
            title_rows = title_future.result()
        except Exception:
            title_rows = []
    seen_ids: set[str] = set()
    accumulated = []
    title_candidates = []
    for r in title_rows:
        if r["id"] in seen_ids:
            continue
        seen_ids.add(r["id"])
        item = {
            "id": r["id"], "text": r["text"], "document_title": r["document_title"],
            "document_id": r["document_id"], "grade": r["grade"], "score": r["score"],
            "page_start": r["page_start"], "page_end": r["page_end"],
        }
        title_candidates.append(item)
        accumulated.append(item)
    query_usage = dict(decompose_usage)
    for candidates, usage in results:
        query_usage["input_tokens"] += usage["input_tokens"]
        query_usage["output_tokens"] += usage["output_tokens"]
        for c in candidates:
            if c["id"] in seen_ids:
                continue
            seen_ids.add(c["id"])
            accumulated.append(c)
    # Single uncontended cross-encoder pass on the merged pool (capped at 40)
    # before the LLM judge, instead of 2-3 concurrent ONNX calls in _search_one.
    if not listing_query and len(accumulated) > PREFILTER_KEEP:
        pool_slice = accumulated[:40]
        ce_scores = cross_encoder_scores(question, [c["text"] for c in pool_slice])
        accumulated = [
            c for c, _ in sorted(zip(pool_slice, ce_scores), key=lambda cs: cs[1], reverse=True)
        ][:PREFILTER_KEEP]
    # Reranked before the per-document cap — not after — so a document's
    # cap-worth of chunks is spent on ones actually judged relevant, not
    # just the ones that happened to rank highest on raw similarity.
    # Falls back to the unfiltered pool if reranking would drop
    # everything (rerank()'s own docstring has the full reasoning).
    #
    # Skipped entirely when there's at most one candidate — not a vague
    # "pool is small enough" guess (a vague question returning few,
    # low-quality matches is exactly where a bad match matters most, so
    # that would undermine the whole point of reranking), but a
    # provably-safe no-op: with <=1 candidate, the fallback-if-empty
    # rule just above means the verdict can never change the outcome
    # either way — relevant keeps it, irrelevant falls back to keeping
    # it too, since dropping the only candidate would empty everything.
    if len(accumulated) > 1:
        reranked, rerank_usage = rerank(question, patient, accumulated)
        if reranked:
            if listing_query and title_candidates:
                reranked_ids = {c["id"] for c in reranked}
                pinned = [c for c in title_candidates if c["id"] not in reranked_ids]
                accumulated = [*pinned, *reranked]
            else:
                accumulated = reranked
    else:
        rerank_usage = {"input_tokens": 0, "output_tokens": 0}
    query_usage = {
        "input_tokens": query_usage["input_tokens"] + rerank_usage["input_tokens"],
        "output_tokens": query_usage["output_tokens"] + rerank_usage["output_tokens"],
    }
    # Found live, 2026-11-30: unlike deep_research (which caps chunks per
    # document via main.py's _cap_chunks_per_document, applied to its
    # final accumulated context), general_lookup had no such cap at all —
    # a single well-matching document could take most of the top_k
    # budget, crowding out the cross-document coverage a real answer
    # often needs (a real benchmark run returned 5 of 15 chunks from one
    # document). Capped here, at the source, so every caller of lookup()
    # (consult, turbo's verification search, Ask the Library) benefits
    # without each call site needing its own cap.
    #
    # Capped on `merged_rows`' own order — the similarity rank pgvector
    # already returned, preserved through the merge above — not on grade.
    # Found live, 2026-11-30 (this cap's own first version): capping after
    # a grade-sort drops a document's *least-trusted* chunks first, which
    # is NOT the same thing as its least-relevant ones — grade is a static
    # per-document trust score, unrelated to which of that document's
    # chunks actually answer this question. Capping by relevance order
    # instead (same fix seed_search.seed()'s own per-document cap already
    # got right) keeps each document's best-matching chunks, never trading
    # a more relevant passage away for an equally-trusted but off-topic one.
    per_doc_count: dict[str, int] = {}
    capped = []
    max_total = max(k, 30) if listing_query else (max(k, 28) if library_wide else k)
    per_doc_cap = min(2, cfg.traversal_max_chunks_per_document_final) if library_wide else cfg.traversal_max_chunks_per_document_final
    for c in accumulated:
        doc_id = c["document_id"]
        if per_doc_count.get(doc_id, 0) >= per_doc_cap:
            continue
        per_doc_count[doc_id] = per_doc_count.get(doc_id, 0) + 1
        capped.append(c)
        if len(capped) >= max_total:
            break
    # Grade no longer filters these results (pgvector_store.search()) —
    # it orders them instead, so a higher-trust source lists (and gets
    # cited) ahead of a lower-trust one for the same question, same
    # reasoning as GraphTraversalRetriever's own sort. Sorted for
    # presentation only, after the relevance-order cap above — never
    # before it.
    capped.sort(key=lambda c: c["grade"], reverse=True)
    accumulated = capped
    return TraversalResult(
        accumulated=accumulated, path_log=[], depth_reached=0,
        stopped_reason="general_lookup", usage=query_usage,
    )

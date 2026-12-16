"""Seed search: question + patient context -> a search query -> seed chunks
+ seed entities for GraphTraversalRetriever to expand from.

Patient context shapes this from the start (the clinical-safety
requirement this whole design is built around) — the search query the
Answer Engine forms is conditioned on the patient's active conditions/
medications/labs, not just the raw question text, so a drug-interaction
question actually goes looking for interactions with what this patient is
already taking.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from ..clients.llm_client import NO_THINKING, Role, get_client
from ..config import get_config
from ..graph import store
from ..patient.context import PatientContext
from .fusion import PREFILTER_KEEP, cross_encoder_scores, rrf_fuse
from .pgvector_store import (
    is_source_listing_query,
    search as pg_search,
    search_fulltext as pg_search_fulltext,
    search_titles,
)

cfg = get_config()

SEARCH_QUERY_SCHEMA = {
    "type": "object",
    "properties": {
        "search_query": {
            "type": "string",
            "description": "A search query text that would find passages "
                           "relevant to the question, given this patient's "
                           "specific conditions/medications/labs.",
        },
    },
    "required": ["search_query"],
    "additionalProperties": False,
}

SEARCH_QUERY_SYSTEM = (
    "You form a search query for a functional medicine clinical knowledge base, "
    "given a practitioner's question and the specific patient it's about.\n\n"
    "Ground the query in this patient's actual conditions, medications, and "
    "labs, not just the question's words — a question about a new supplement "
    "for a patient already on a specific medication should search for that "
    "medication's interactions too, not just the supplement in isolation. "
    "This is what lets the search surface a contraindication the question "
    "itself never mentions.\n\n"
    "When a practitioner asks broadly for 'data', 'levels', 'numbers', or "
    "'ranges' for a group (e.g. 'data on athlete', 'thyroid levels'), expand "
    "the search query to target functional medicine biomarker levels, lab "
    "reference ranges, and optimal clinical thresholds (such as ferritin, "
    "iron, vitamin D, cortisol, testosterone, creatine kinase, TSH, and "
    "performance/recovery markers) for that population."
)


@dataclass
class SeedResult:
    search_query: str
    seed_chunk_ids: list[str]
    seed_entity_ids: list[str]
    seed_records: dict[str, dict]  # id -> the record store.py returned for it
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    seeds_judged: bool = False
    visited_ids: set[str] = field(default_factory=set)
    pre_path_log: list = field(default_factory=list)


def form_search_query(question: str, patient: PatientContext, recent_turns: str = "") -> tuple[str, dict]:
    """Falls back to the raw question text on any failure rather than crashing
    the whole seed search. Optional `recent_turns` supplies compact prior-turn
    context so follow-up questions ('what about the dose?', 'what else?')
    resolve into standalone search queries without pasting the entire
    multi-turn transcript onto `question` everywhere downstream."""
    recent_block = (
        f"\n\nRecent conversation context (use only to resolve pronouns/follow-ups in the question):\n{recent_turns}"
        if recent_turns else ""
    )
    prompt = f"Client context:\n{patient.as_retrieval_text()}{recent_block}\n\nQuestion: {question}"
    try:
        result, usage = get_client(Role.ANSWER_ENGINE).chat_json(
            SEARCH_QUERY_SYSTEM, prompt, SEARCH_QUERY_SCHEMA, max_tokens=2_048, extra_body=NO_THINKING)
        return result["search_query"], usage
    except Exception as exc:
        logging.warning("search query formation failed, searching the raw question: %s", exc)
        return question, {"input_tokens": 0, "output_tokens": 0}


def seed(question: str, patient: PatientContext, min_grade: int,
        top_k: int | None = None, weights: dict[str, int] | None = None,
        accessible_private_ids: set[str] | None = None,
        folder: str = "", topic: str = "",
        max_chunks_per_document: int | None = None,
        raw_embedding: list[float] | None = None,
        recent_turns: str = "") -> SeedResult:
    """`min_grade`/`weights` no longer exclude a candidate from seeding —
    grade (and a practitioner's own per-document override,
    vault.get_source_weights()) is a trust signal the Reasoner weighs
    when sources conflict (REASONER_SYSTEM), not a gate on which sources
    are even allowed to reach it. `min_grade` stays as a parameter only
    because every call site still passes one.

    `folder`/`topic` is a practitioner-chosen library scope
    (store.in_scope()) — a real hard filter, unrelated to trust: a
    source outside the chosen folder/tag never becomes a seed, so it
    can't reach the answer by any traversal path either.

    `max_chunks_per_document` (app/retrieval/traversal.py's two_stage_discover
    passes cfg.seed_max_chunks_per_document; every other caller leaves it
    unset) caps how many of this call's own chunks can come from one
    document — found live: an uncapped top_k routinely collapsed onto
    1-2 documents that happened to score highest, well before traversal
    ever got a chance to reach anything else. Applied in the order
    vector/fulltext search already ranked results, so it drops a
    document's *weakest* matches first, never its strongest."""
    top_k = top_k or cfg.traversal_seed_top_k
    weights = weights or {}
    accessible_private_ids = accessible_private_ids or set()
    search_query, usage = (
        form_search_query(question, patient, recent_turns=recent_turns)
        if recent_turns else form_search_query(question, patient)
    )

    # Reuse `raw_embedding` when the caller already embedded `question` for
    # patient-document / clinical-pattern lookup; otherwise embed both in one
    # batched call. Run the three independent Neo4j seed queries concurrently.
    if raw_embedding is not None:
        [query_embedding] = get_client(Role.EMBEDDER).embed([search_query])
    else:
        query_embedding, raw_embedding = get_client(Role.EMBEDDER).embed([search_query, question])
    listing_query = is_source_listing_query(question)
    def _pg_vec(emb):
        try:
            hits = pg_search(
                emb, top_k=top_k, min_grade=min_grade,
                accessible_private_ids=accessible_private_ids, folder=folder, topic=topic,
            )
            if hits:
                return hits
        except Exception:
            pass
        return store.seed_chunks_by_vector(emb, top_k)

    def _pg_ft(q):
        try:
            hits = pg_search_fulltext(
                q, top_k=top_k, min_grade=min_grade,
                accessible_private_ids=accessible_private_ids, folder=folder, topic=topic,
            )
            if hits:
                return hits
        except Exception:
            pass
        return store.seed_chunks_by_fulltext(q, top_k)

    with ThreadPoolExecutor(max_workers=4) as pool:
        vf = pool.submit(_pg_vec, query_embedding)
        rvf = pool.submit(_pg_vec, raw_embedding)
        ftf = pool.submit(_pg_ft, search_query)
        tf = pool.submit(
            search_titles, question,
            max_docs=25 if listing_query else 8,
            chunks_per_doc=1 if listing_query else 2,
            accessible_private_ids=accessible_private_ids,
            folder=folder, topic=topic,
        )
        vector_hits = vf.result()
        raw_vector_hits = rvf.result()
        fulltext_hits = ftf.result()
        try:
            title_hits = tf.result()
        except Exception:
            title_hits = []

    records: dict[str, dict] = {}
    for hit in (*title_hits, *vector_hits, *raw_vector_hits, *fulltext_hits):
        records.setdefault(hit["id"], hit)
    chunk_ids = [
        cid for cid, r in records.items()
        if (not r.get("is_private") or r.get("document_id") in accessible_private_ids)
        and store.in_scope(r, folder, topic)
    ]
    # Cross-encoder + RRF pre-filter (fusion.py) — same as
    # general_lookup.py's _search_one(), run here too so deep_research's
    # seed stage hands GraphTraversalRetriever a smaller, better-ranked
    # starting frontier. Before the per-document cap below, so that cap
    # drops each document's weakest matches by real fused relevance
    # rather than raw vector/fulltext merge order.
    if len(chunk_ids) > PREFILTER_KEEP:
        candidate_set = set(chunk_ids)
        v_ids = [h["id"] for h in vector_hits if h["id"] in candidate_set]
        rv_ids = [h["id"] for h in raw_vector_hits if h["id"] in candidate_set]
        ft_ids = [h["id"] for h in fulltext_hits if h["id"] in candidate_set]
        t_ids = [h["id"] for h in title_hits if h["id"] in candidate_set]
        # Pre-trim via cheap RRF to at most 40 candidates before running the
        # CPU cross-encoder so ~65-90 merged chunks don't stall ONNX /rerank.
        if len(chunk_ids) > 40:
            pre_fused = rrf_fuse(t_ids, v_ids, rv_ids, ft_ids)
            chunk_ids = sorted(pre_fused, key=pre_fused.get, reverse=True)[:40]
            candidate_set = set(chunk_ids)
            v_ids = [i for i in v_ids if i in candidate_set]
            rv_ids = [i for i in rv_ids if i in candidate_set]
            ft_ids = [i for i in ft_ids if i in candidate_set]
        ce_scores = cross_encoder_scores(question, [records[cid]["text"] for cid in chunk_ids])
        ce_ranked_ids = [
            cid for cid, _ in sorted(zip(chunk_ids, ce_scores), key=lambda cs: cs[1], reverse=True)
        ]
        fused = rrf_fuse(v_ids, rv_ids, ft_ids, ce_ranked_ids)
        chunk_ids = sorted(fused, key=fused.get, reverse=True)[:PREFILTER_KEEP]
    if max_chunks_per_document is not None:
        per_doc_count: dict[str, int] = {}
        capped_ids = []
        for cid in chunk_ids:
            doc_id = records[cid].get("document_id")
            if per_doc_count.get(doc_id, 0) >= max_chunks_per_document:
                continue
            per_doc_count[doc_id] = per_doc_count.get(doc_id, 0) + 1
            capped_ids.append(cid)
        chunk_ids = capped_ids
    chunk_ids.sort(key=lambda cid: weights.get(records[cid].get("document_id"), records[cid].get("grade", 0)),
                   reverse=True)
    records = {cid: records[cid] for cid in chunk_ids}

    return SeedResult(
        search_query=search_query,
        seed_chunk_ids=chunk_ids,
        seed_entity_ids=[],
        seed_records=records,
        usage=usage,
    )

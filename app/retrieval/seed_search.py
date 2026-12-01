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
from dataclasses import dataclass, field

from ..clients.llm_client import NO_THINKING, Role, get_client
from ..config import get_config
from ..graph import store
from ..patient.context import PatientContext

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
    "You form a search query for a clinical knowledge base, given a "
    "practitioner's question and the specific patient it's about.\n\n"
    "Ground the query in this patient's actual conditions, medications, and "
    "labs, not just the question's words — a question about a new supplement "
    "for a patient already on a specific medication should search for that "
    "medication's interactions too, not just the supplement in isolation. "
    "This is what lets the search surface a contraindication the question "
    "itself never mentions."
)


@dataclass
class SeedResult:
    search_query: str
    seed_chunk_ids: list[str]
    seed_entity_ids: list[str]
    seed_records: dict[str, dict]  # id -> the record store.py returned for it
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})


def form_search_query(question: str, patient: PatientContext) -> tuple[str, dict]:
    """Falls back to the raw question text on any failure (a timeout on a
    slow draw from Nebius's shared endpoint, same risk decompose_query's
    docstring already covers) rather than crashing the whole seed search —
    losing the patient-conditioned query is strictly better than no seed
    search at all."""
    prompt = f"Client context:\n{patient.as_query_text()}\n\nQuestion: {question}"
    try:
        result, usage = get_client(Role.ANSWER_ENGINE).chat_json(
            SEARCH_QUERY_SYSTEM, prompt, SEARCH_QUERY_SCHEMA, max_tokens=100_000, extra_body=NO_THINKING)
        return result["search_query"], usage
    except Exception as exc:
        logging.warning("search query formation failed, searching the raw question: %s", exc)
        return question, {"input_tokens": 0, "output_tokens": 0}


def seed(question: str, patient: PatientContext, min_grade: int,
        top_k: int | None = None, weights: dict[str, int] | None = None,
        accessible_private_ids: set[str] | None = None,
        folder: str = "", topic: str = "",
        max_chunks_per_document: int | None = None) -> SeedResult:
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
    search_query, usage = form_search_query(question, patient)

    # Found live, 2026-11-30: real answers going missing despite the
    # source genuinely being in the library, traced to this searching
    # only one phrasing — the LLM-formed search_query. A single paraphrase
    # can drift from how the source material actually words things, with
    # no retry if it misses. Embedding the practitioner's own raw question
    # too (one extra string in the same batched Embedder call, no new LLM
    # reasoning call) searches a second angle instead of trusting one
    # phrasing to find everything, the way a careful search would retry
    # with different wording before concluding nothing exists.
    query_embedding, raw_embedding = get_client(Role.EMBEDDER).embed([search_query, question])
    vector_hits = store.seed_chunks_by_vector(query_embedding, top_k)
    raw_vector_hits = store.seed_chunks_by_vector(raw_embedding, top_k)
    fulltext_hits = store.seed_chunks_by_fulltext(search_query, top_k)

    records: dict[str, dict] = {}
    for hit in (*vector_hits, *raw_vector_hits, *fulltext_hits):
        records.setdefault(hit["id"], hit)
    # A private chunk (specs/v6.9/01) this practitioner has no grant for
    # never becomes a seed in the first place — a real access-control
    # gate, unlike grade/weight above.
    chunk_ids = [
        cid for cid, r in records.items()
        if (not r.get("is_private") or r.get("document_id") in accessible_private_ids)
        and store.in_scope(r, folder, topic)
    ]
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
    # Grade/weight still orders the seeds — a higher-trust source lists
    # (and gets cited) ahead of a lower-trust one reaching the same
    # question, same reasoning as GraphTraversalRetriever's own sort of
    # the final accumulated context.
    chunk_ids.sort(key=lambda cid: weights.get(records[cid].get("document_id"), records[cid].get("grade", 0)),
                   reverse=True)
    records = {cid: records[cid] for cid in chunk_ids}

    for entity in store.entities_mentioned_by_chunks(chunk_ids):
        records.setdefault(entity["id"], entity)

    entity_ids = [rid for rid, r in records.items() if not store.is_chunk(r)]
    return SeedResult(
        search_query=search_query,
        seed_chunk_ids=chunk_ids,
        seed_entity_ids=entity_ids,
        seed_records=records,
        usage=usage,
    )

"""GraphTraversalRetriever: iterative graph traversal with LLM-judged
relevance pruning, starting from vector-search seed chunks/entities.

Each hop: fetch unvisited neighbors of the current frontier (one Cypher
query, store.fetch_hop_neighbors), batch them into one relevance-judgment
call against the *original question + patient context + what's
accumulated so far* (not just the immediate parent — a candidate can be
relevant because of something found three hops back), then relevant
candidates become next hop's frontier and irrelevant ones die there.

Stops when the frontier goes empty (every live branch got pruned or ran
out of new neighbors) — the primary, intended termination. max_depth is a
circuit breaker against runaway cost/depth, not the primary stopping
logic (config.py's traversal_max_depth, default 5).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable

from ..clients.llm_client import NO_THINKING, Role, get_client
from ..config import get_config
from ..graph import store
from ..patient.context import PatientContext
from . import seed_search
from .seed_search import SeedResult

cfg = get_config()

RELEVANCE_SCHEMA = {
    "type": "object",
    "properties": {
        "judgments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "The candidate's id, verbatim."},
                    "relevant": {"type": "boolean"},
                },
                "required": ["id", "relevant"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["judgments"],
    "additionalProperties": False,
}

RELEVANCE_SYSTEM = (
    "You judge whether newly-discovered graph nodes are still relevant to a "
    "clinical question, for this specific patient, given what's already been "
    "gathered.\n\n"
    "A node is relevant if it would help answer the question for this patient — "
    "including a node that matters *because of* this patient's specific "
    "conditions/medications/labs, even if it wouldn't matter for a different "
    "patient (a drug-interaction question needs you to say 'relevant' to a node "
    "about an interaction with something this patient is already taking, even "
    "if the question itself never named that medication).\n\n"
    "Judge every candidate independently and return one judgment per candidate "
    "id, in the same ids you were given."
)


def _candidate_label(c: dict) -> str:
    if store.is_chunk(c):
        doc = c.get("document_title", "unknown source")
        return f"[chunk from {doc}] {c['text'][:400]}"
    return f"[entity: {store.node_type(c)}] {c.get('name', c['id'])}"


def _display_label(c: dict) -> str:
    """Short, UI-facing title for a candidate — unlike _candidate_label
    (verbose, built for the judge prompt), this is what a practitioner
    reads live while a hop is running, so just the document title or
    entity name, no excerpt text."""
    if store.is_chunk(c):
        return c.get("document_title", "unknown source")
    return c.get("name", c["id"])


_ZERO_USAGE = {"input_tokens": 0, "output_tokens": 0}


def llm_judge_relevance(question: str, patient: PatientContext,
                        accumulated: list[dict], candidates: list[dict]
                        ) -> tuple[list[dict], dict]:
    """Default judge_fn: one batched Role.ANSWER_ENGINE call per hop.

    Returns (judgments, usage). `judgments` is aligned to `candidates`
    (same order, same length) — GraphTraversalRetriever.retrieve()
    depends on that alignment, not on matching the returned `id` back up
    (a model dropping/reordering an id would otherwise silently desync
    accumulated state from what was actually judged). `usage` is real
    per-hop token spend — every hop makes a real Nebius call, and that
    cost needs to reach the practitioner-facing total, not just the
    single final Reasoner call.
    """
    if not candidates:
        return [], dict(_ZERO_USAGE)
    accumulated_text = "\n".join(
        f"- {_candidate_label(a)}" for a in accumulated[-30:]  # bounded, not the whole history verbatim
    ) or "(nothing gathered yet)"
    candidates_text = "\n".join(
        f"{c['id']}: {_candidate_label(c)}" for c in candidates
    )
    prompt = (
        f"Client context:\n{patient.as_query_text()}\n\n"
        f"Question: {question}\n\n"
        f"Already gathered (for context, not to be re-judged):\n{accumulated_text}\n\n"
        f"New candidates to judge:\n{candidates_text}"
    )
    try:
        result, usage = get_client(Role.ANSWER_ENGINE).chat_json(
            RELEVANCE_SYSTEM, prompt, RELEVANCE_SCHEMA, max_tokens=100_000, extra_body=NO_THINKING)
    except Exception as exc:
        # Same "not relevant, no reason given" default the per-candidate
        # fallback below already uses, extended to a total call failure
        # (e.g. a timeout on a slow draw from Nebius's shared endpoint) —
        # found live, 2026-12-02: that failure mode had no try/except at
        # all, so it crashed the whole traversal instead of just this hop.
        logging.warning("hop relevance judging failed, treating this hop's candidates as not relevant: %s", exc)
        return [{"relevant": False, "reason": f"judging failed: {exc}"} for _ in candidates], dict(_ZERO_USAGE)
    by_id = {j["id"]: j for j in result["judgments"]}
    # A model that drops an id from its response is treated as "not
    # relevant, no reason given" rather than crashing the hop — a partial
    # judgment failure shouldn't take down the whole traversal, but it's
    # logged in the returned reason so it's visible in the path log, not
    # silently indistinguishable from a real negative judgment.
    judgments = [
        by_id.get(c["id"], {"relevant": False, "reason": "no judgment returned by model"})
        for c in candidates
    ]
    return judgments, usage


@dataclass
class HopLogEntry:
    hop: int
    candidate_id: str
    candidate_label: str
    relevant: bool
    reason: str


@dataclass
class HopStart:
    """Yielded right after a hop's candidate set is fetched, before the
    (often 60-100s+) judge_fn call that decides which of them are kept —
    the only point in a hop where there's something concrete to report
    other than a duration ("hop 3/5 — checking 14 sources…" instead of
    silence until the whole hop finishes)."""
    hop: int
    max_depth: int
    checking_labels: list[str]


@dataclass
class HopProgress:
    hop: int
    max_depth: int
    candidates: int
    relevant: int
    accumulated: int
    # Short display titles of the sources this hop actually kept (not the
    # full candidate set — that's often most of them judged irrelevant and
    # not worth a practitioner reading live) — lets the UI show real
    # activity ("kept: Thyroid Function Guide, DUTCH Test Guide") instead
    # of just a count during a hop that can take 60-100s+.
    kept_labels: list[str]


@dataclass
class TraversalResult:
    accumulated: list[dict]
    path_log: list[HopLogEntry]
    depth_reached: int
    stopped_reason: str  # "frontier_empty" | "max_depth_reached" | "no_new_candidates"
    usage: dict = field(default_factory=lambda: dict(_ZERO_USAGE))


JudgeFn = Callable[[str, PatientContext, list[dict], list[dict]], tuple[list[dict], dict]]


class GraphTraversalRetriever:
    def __init__(self, min_grade: int | None = None, max_depth: int | None = None,
                max_candidates_per_hop: int | None = None,
                judge_fn: JudgeFn | None = None,
                weights: dict[str, int] | None = None,
                accessible_private_ids: set[str] | None = None,
                folder: str = "", topic: str = ""):
        self.min_grade = cfg.min_grade if min_grade is None else min_grade
        self.max_depth = cfg.traversal_max_depth if max_depth is None else max_depth
        self.max_candidates_per_hop = (
            cfg.traversal_max_candidates_per_hop if max_candidates_per_hop is None
            else max_candidates_per_hop
        )
        # A practitioner's own per-document grade override (never the
        # shared admin grade) — threaded through to every hop's
        # store.fetch_hop_neighbors() call so a down-weighted source
        # can't re-enter via a later hop just because that hop only
        # checked the shared grade.
        self.weights = weights or {}
        # Which private documents (specs/v6.9/01) this practitioner has an
        # explicit grant for — threaded through the same way `weights` is,
        # for the same reason: a hop that only checked the seed's own
        # filtering could otherwise pull a private Chunk back in two hops
        # deep.
        self.accessible_private_ids = accessible_private_ids or set()
        # A practitioner-chosen library scope (store.in_scope()) —
        # threaded through to every hop's store.fetch_hop_neighbors()
        # call the same way `weights` is, so a source outside the
        # chosen folder/tag can't re-enter via a later hop just because
        # that hop only checked the seed's own filtering.
        self.folder = folder
        self.topic = topic
        # Injectable so the stopping/pruning logic can be verified with a
        # deterministic fake judge_fn, independent of any real LLM call —
        # see tests/test_traversal.py.
        self.judge_fn = judge_fn or llm_judge_relevance

    def retrieve(self, question: str, patient: PatientContext,
                seed_result: SeedResult) -> TraversalResult:
        """Runs every hop to completion, returns only the final result.
        For per-hop progress (an SSE stream that shouldn't sit silent for
        the whole traversal), use retrieve_streaming() instead — same
        loop, same stopping logic, this is a thin wrapper over it."""
        for event, payload in self.retrieve_streaming(question, patient, seed_result):
            if event == "done":
                return payload
        raise AssertionError("retrieve_streaming() ended without a 'done' event")

    def retrieve_streaming(self, question: str, patient: PatientContext,
                           seed_result: SeedResult):
        """Same traversal as retrieve(), yielding ("hop_start", HopStart)
        right before each hop's judge_fn call, ("hop", HopProgress) after
        it completes, and finally ("done", TraversalResult) once.

        Found live: a broad question can legitimately run all 5 hops,
        each a full LLM round-trip — 80-100+ seconds is real, not a hang,
        but retrieve()'s single blocking call gave an SSE consumer nothing
        to forward for that whole span, so the UI just says "running..."
        indistinguishably from actually being stuck. This lets a caller
        report real progress ("hop 3 of 5, judged 18 candidates") instead.
        """
        frontier = list(dict.fromkeys([*seed_result.seed_chunk_ids, *seed_result.seed_entity_ids]))
        visited: set[str] = set(frontier)
        path_log: list[HopLogEntry] = []
        total_usage = dict(_ZERO_USAGE)

        # Found live, 2026-11-30 (same gap general_lookup.rerank() was
        # added for): seed chunks/entities come straight from
        # seed_search.seed() — vector + keyword similarity, the same
        # surface-similarity mechanism that can surface something that
        # merely shares vocabulary with the question. Every later hop's
        # NEW candidates get judged by judge_fn before joining the
        # frontier/accumulated — the seeds themselves never did, despite
        # being what every hop then expands from: a bad seed doesn't
        # just pollute the answer, it burns whole hops exploring from an
        # irrelevant starting point. Judged here exactly like a hop-0
        # candidate set (nothing gathered yet, so `accumulated` passed
        # to judge_fn is empty) — same judge_fn, no new machinery.
        seed_candidates = [seed_result.seed_records[fid] for fid in frontier]
        seed_judgments, seed_usage = self.judge_fn(question, patient, [], seed_candidates)
        total_usage["input_tokens"] += seed_usage.get("input_tokens", 0)
        total_usage["output_tokens"] += seed_usage.get("output_tokens", 0)
        relevant_seed_ids = [
            cand["id"] for cand, verdict in zip(seed_candidates, seed_judgments)
            if verdict.get("relevant")
        ]
        for cand, verdict in zip(seed_candidates, seed_judgments):
            path_log.append(HopLogEntry(
                hop=0, candidate_id=cand["id"], candidate_label=_candidate_label(cand),
                relevant=bool(verdict.get("relevant")), reason=verdict.get("reason", ""),
            ))
        # A single-shot judgment with no recovery hop (same reasoning as
        # general_lookup.rerank()'s fallback) — if it would start the
        # whole traversal with zero seeds, fall back to the unfiltered
        # seed set rather than trusting one unrecoverable verdict to
        # produce an empty answer outright.
        if relevant_seed_ids:
            frontier = relevant_seed_ids
        visited = set(frontier)
        accumulated: dict[str, dict] = {fid: seed_result.seed_records[fid] for fid in frontier}

        depth = 0
        stopped_reason = "frontier_empty"
        while frontier:
            if depth >= self.max_depth:
                stopped_reason = "max_depth_reached"
                break

            candidates = store.fetch_hop_neighbors(
                frontier, visited, self.min_grade, self.max_candidates_per_hop,
                weights=self.weights, accessible_private_ids=self.accessible_private_ids,
                folder=self.folder, topic=self.topic)
            if not candidates:
                stopped_reason = "no_new_candidates"
                break

            depth += 1
            yield "hop_start", HopStart(
                hop=depth, max_depth=self.max_depth,
                checking_labels=[_display_label(c) for c in candidates],
            )
            judgments, hop_usage = self.judge_fn(
                question, patient, list(accumulated.values()), candidates)
            total_usage["input_tokens"] += hop_usage.get("input_tokens", 0)
            total_usage["output_tokens"] += hop_usage.get("output_tokens", 0)
            next_frontier: list[str] = []
            relevant_count = 0
            kept_labels: list[str] = []
            for cand, verdict in zip(candidates, judgments):
                cid = cand["id"]
                visited.add(cid)
                relevant = bool(verdict.get("relevant"))
                path_log.append(HopLogEntry(
                    hop=depth, candidate_id=cid, candidate_label=_candidate_label(cand),
                    relevant=relevant, reason=verdict.get("reason", ""),
                ))
                if relevant:
                    accumulated[cid] = cand
                    next_frontier.append(cid)
                    relevant_count += 1
                    kept_labels.append(_display_label(cand))
            yield "hop", HopProgress(
                hop=depth, max_depth=self.max_depth, candidates=len(candidates),
                relevant=relevant_count, accumulated=len(accumulated),
                kept_labels=kept_labels,
            )
            frontier = next_frontier
            if not frontier:
                stopped_reason = "frontier_empty"

        # Grade/weight no longer excludes a candidate from reaching here
        # (store.fetch_hop_neighbors' own docstring explains why) — this
        # is where that trust signal actually does something instead:
        # sorting the accumulated context so a higher-graded source lists
        # (and gets cited) ahead of a lower-graded one, the ordering the
        # Reasoner is told to use when two sources disagree
        # (REASONER_SYSTEM's conflict rule). Entities have no grade of
        # their own and sort last, same relative position they'd have had
        # under the old grade-exclusion scheme (never ranked by grade at
        # all, just allowed through).
        def _trust(node: dict) -> int:
            grade = node.get("grade")
            if grade is None:
                return -1
            return self.weights.get(node.get("document_id"), grade)
        ordered = sorted(accumulated.values(), key=_trust, reverse=True)

        yield "done", TraversalResult(
            accumulated=ordered, path_log=path_log,
            depth_reached=depth, stopped_reason=stopped_reason, usage=total_usage,
        )


def two_stage_discover(
    question: str, patient: PatientContext, min_grade: int,
    weights: dict[str, int] | None = None,
    accessible_private_ids: set[str] | None = None,
    folder: str = "", topic: str = "",
    judge_fn: JudgeFn | None = None,
) -> SeedResult:
    """Stage 1 of two-stage retrieval: breadth-first discovery, before any
    of GraphTraversalRetriever's existing per-hop pruning (stage 2,
    unchanged) ever runs. Fixes low cross-document recall found live in
    the old single-stage design — seeding had no document cap, and the
    old default of judging relevance immediately every hop, capped at 5
    raw candidates total per hop, compounded into narrowing onto 1-2
    documents well before traversal was done.

    1. A deliberately wider, document-capped seed
       (cfg.traversal_seed_top_k_broad / cfg.seed_max_chunks_per_document)
       — unconditionally trusted as the starting frontier, same as the
       single-stage design already trusts its own (narrower) seed.
    2. One structural, *un-judged* 1-hop fetch from that frontier
       (cfg.traversal_stage1_hop_limit) — no LLM call yet, pure graph
       lookup, deliberately wide.
    3. One batched relevance judgment over that 1-hop pool (reusing the
       same judge stage 2 uses) to decide which of it is actually worth
       carrying forward — then document-capped again, so this step buys
       *document coverage* in the stage 2 starting frontier, not just
       more chunks from whichever document the 1-hop happened to favor.

    Returns a SeedResult shaped exactly like seed_search.seed()'s own, so
    the existing GraphTraversalRetriever.retrieve_streaming() can consume
    it completely unchanged as stage 2's starting point — this function
    only replaces *how the frontier gets picked*, not what consumes it.
    """
    weights = weights or {}
    accessible_private_ids = accessible_private_ids or set()
    judge_fn = judge_fn or llm_judge_relevance
    total_usage = dict(_ZERO_USAGE)

    broad_seed = seed_search.seed(
        question, patient, min_grade, top_k=cfg.traversal_seed_top_k_broad,
        weights=weights, accessible_private_ids=accessible_private_ids,
        folder=folder, topic=topic, max_chunks_per_document=cfg.seed_max_chunks_per_document,
    )
    total_usage["input_tokens"] += broad_seed.usage.get("input_tokens", 0)
    total_usage["output_tokens"] += broad_seed.usage.get("output_tokens", 0)

    frontier_ids = list(dict.fromkeys([*broad_seed.seed_chunk_ids, *broad_seed.seed_entity_ids]))
    visited_ids = set(frontier_ids)
    raw_neighbors = store.fetch_hop_neighbors(
        frontier_ids, visited_ids, min_grade, cfg.traversal_stage1_hop_limit,
        weights=weights, accessible_private_ids=accessible_private_ids,
        folder=folder, topic=topic,
    )

    seed_values = list(broad_seed.seed_records.values())
    judgments, judge_usage = judge_fn(question, patient, seed_values, raw_neighbors)
    total_usage["input_tokens"] += judge_usage.get("input_tokens", 0)
    total_usage["output_tokens"] += judge_usage.get("output_tokens", 0)

    relevant_neighbors = [
        cand for cand, verdict in zip(raw_neighbors, judgments) if verdict.get("relevant")
    ]
    # Same per-document cap as the broad seed itself, same reasoning:
    # judged-relevant is necessary but not sufficient for diversity — a
    # single richly-connected document could otherwise supply most of
    # the "relevant" 1-hop pool on its own.
    per_doc_count: dict[str, int] = {}
    diverse_neighbors = []
    for cand in relevant_neighbors:
        if "Entity" in cand.get("labels", []):
            diverse_neighbors.append(cand)
            continue
        doc_id = cand.get("document_id")
        if per_doc_count.get(doc_id, 0) >= cfg.seed_max_chunks_per_document:
            continue
        per_doc_count[doc_id] = per_doc_count.get(doc_id, 0) + 1
        diverse_neighbors.append(cand)

    records = dict(broad_seed.seed_records)
    for cand in diverse_neighbors:
        records.setdefault(cand["id"], cand)
    chunk_ids = [rid for rid, r in records.items() if store.is_chunk(r)]
    entity_ids = [rid for rid, r in records.items() if not store.is_chunk(r)]

    return SeedResult(
        search_query=broad_seed.search_query,
        seed_chunk_ids=chunk_ids,
        seed_entity_ids=entity_ids,
        seed_records=records,
        usage=total_usage,
    )

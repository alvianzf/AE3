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
from . import ppr, seed_search
from .seed_search import SeedResult

cfg = get_config()

RELEVANCE_SCHEMA = {
    "type": "object",
    "properties": {
        "relevant_indices": {
            "type": "array",
            "items": {"type": "integer"},
            "description": (
                "0-based [N] integer indices of the candidates that genuinely "
                "help answer the question for this patient. Empty list if none are relevant."
            ),
        },
    },
    "required": ["relevant_indices"],
    "additionalProperties": False,
}

RELEVANCE_SYSTEM = (
    "You judge whether newly-discovered passages/nodes are relevant to a "
    "clinical question, for this specific patient, given what's already been "
    "gathered.\n\n"
    "A candidate is relevant if it would help answer the question for this patient — "
    "including one that matters *because of* this patient's specific "
    "conditions/medications/labs, even if it wouldn't matter for a different "
    "patient (a drug-interaction question needs you to include a passage "
    "about an interaction with something this patient is already taking, even "
    "if the question itself never named that medication).\n\n"
    "Candidates are numbered [0], [1], ... Return `relevant_indices` containing "
    "ONLY the integer indices of the relevant candidates (empty list if none)."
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

    Found live, 2026-12-02: asking the model to echo every candidate's full
    UUID string in `{id, relevant}` objects generated ~1,500+ output tokens
    for 38-40 candidates (23-31s -> hitting the 20s timeout) AND caused
    29/29 candidates to drop when the 30B model mangled UUID characters.
    Numbering candidates [0]..[N-1] and returning only `relevant_indices`
    shrinks output to ~10-20 tokens (<1s) and makes ID mismatches impossible.
    """
    if not candidates:
        return [], dict(_ZERO_USAGE)
    accumulated_text = "\n".join(
        f"- {_candidate_label(a)}" for a in accumulated[-20:]
    ) or "(nothing gathered yet)"
    candidates_text = "\n".join(
        f"[{i}] {_candidate_label(c)}" for i, c in enumerate(candidates)
    )
    prompt = (
        f"Client context:\n{patient.as_retrieval_text()}\n\n"
        f"Question: {question}\n\n"
        f"Already gathered (for context, not to be re-judged):\n{accumulated_text}\n\n"
        f"New candidates to judge:\n{candidates_text}"
    )
    try:
        result, usage = get_client(Role.ANSWER_ENGINE).chat_json(
            RELEVANCE_SYSTEM, prompt, RELEVANCE_SCHEMA, max_tokens=2_048, extra_body=NO_THINKING)
    except Exception as exc:
        logging.warning("hop relevance judging failed, treating this hop's candidates as not relevant: %s", exc)
        return [{"id": c["id"], "relevant": False, "reason": f"judging failed: {exc}"} for c in candidates], dict(_ZERO_USAGE)
    relevant_set = {
        idx for idx in (result.get("relevant_indices") or [])
        if isinstance(idx, int) and 0 <= idx < len(candidates)
    }
    judgments = [
        {"id": c["id"], "relevant": i in relevant_set, "reason": ""}
        for i, c in enumerate(candidates)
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
        visited: set[str] = set(seed_result.visited_ids or frontier)
        path_log: list[HopLogEntry] = list(seed_result.pre_path_log)
        total_usage = dict(_ZERO_USAGE)

        # Single-stage callers pass raw, unjudged seeds (`seeds_judged=False`),
        # so hop 0 judges them before expanding. Two-stage callers
        # (`two_stage_discover()`, `seeds_judged=True`) already judged the
        # combined seed + 1-hop discovery pool in Stage 1 — skipping the
        # duplicate Hop-0 call avoids re-judging the exact same frontier.
        if not seed_result.seeds_judged and frontier:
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
            if relevant_seed_ids:
                frontier = relevant_seed_ids
            visited.update(frontier)
        accumulated: dict[str, dict] = {fid: seed_result.seed_records[fid] for fid in frontier}

        depth = 0
        stopped_reason = "frontier_empty"
        while frontier:
            if depth >= self.max_depth:
                stopped_reason = "max_depth_reached"
                break

            candidates = []
            try:
                candidates = ppr.rank_ppr_candidates(
                    frontier, visited,
                    accessible_private_ids=self.accessible_private_ids,
                    folder=self.folder, topic=self.topic,
                    top_k=self.max_candidates_per_hop,
                    weights=self.weights,
                )
            except Exception:
                candidates = []
            if not candidates:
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
    raw_embedding: list[float] | None = None,
    recent_turns: str = "",
) -> SeedResult:
    """Stage 1 of two-stage retrieval: breadth-first discovery + one unified
    relevance judgment over both the initial broad seed chunks and their
    1-hop entity-bridged neighbor chunks.

    Found live, 2026-12-02: Stage 1 previously judged the 1-hop neighbor pool
    and then handed the combined seed+neighbor set to `retrieve_streaming()`,
    which immediately re-judged the ENTIRE set a second time at Hop 0. Now
    judges the combined unique candidate pool once here, records the hop-0
    `pre_path_log` and full `visited_ids` (so pruned Stage 1 candidates aren't
    re-fetched on Hop 1), and sets `seeds_judged=True`.
    """
    weights = weights or {}
    accessible_private_ids = accessible_private_ids or set()
    judge_fn = judge_fn or llm_judge_relevance
    total_usage = dict(_ZERO_USAGE)

    broad_seed = seed_search.seed(
        question, patient, min_grade, top_k=cfg.traversal_seed_top_k_broad,
        weights=weights, accessible_private_ids=accessible_private_ids,
        folder=folder, topic=topic, max_chunks_per_document=cfg.seed_max_chunks_per_document,
        raw_embedding=raw_embedding, recent_turns=recent_turns,
    )
    total_usage["input_tokens"] += broad_seed.usage.get("input_tokens", 0)
    total_usage["output_tokens"] += broad_seed.usage.get("output_tokens", 0)

    frontier_ids = list(broad_seed.seed_chunk_ids)
    visited_ids = set(frontier_ids)
    raw_neighbors = []
    try:
        raw_neighbors = ppr.rank_ppr_candidates(
            frontier_ids, visited_ids,
            accessible_private_ids=accessible_private_ids,
            folder=folder, topic=topic,
            top_k=cfg.traversal_stage1_hop_limit,
            weights=weights,
        )
    except Exception:
        raw_neighbors = []
    if not raw_neighbors:
        raw_neighbors = store.fetch_hop_neighbors(
            frontier_ids, visited_ids, min_grade, cfg.traversal_stage1_hop_limit,
            weights=weights, accessible_private_ids=accessible_private_ids,
            folder=folder, topic=topic,
        )

    combined_by_id: dict[str, dict] = {}
    for cid in broad_seed.seed_chunk_ids:
        rec = broad_seed.seed_records.get(cid)
        if rec and store.is_chunk(rec):
            combined_by_id[cid] = rec
    for cand in raw_neighbors:
        if store.is_chunk(cand):
            combined_by_id.setdefault(cand["id"], cand)
        visited_ids.add(cand["id"])

    combined_candidates = list(combined_by_id.values())
    judgments, judge_usage = judge_fn(question, patient, [], combined_candidates)
    total_usage["input_tokens"] += judge_usage.get("input_tokens", 0)
    total_usage["output_tokens"] += judge_usage.get("output_tokens", 0)

    pre_path_log = [
        HopLogEntry(
            hop=0, candidate_id=cand["id"], candidate_label=_candidate_label(cand),
            relevant=bool(verdict.get("relevant")), reason=verdict.get("reason", ""),
        )
        for cand, verdict in zip(combined_candidates, judgments)
    ]
    relevant_pool = [
        cand for cand, verdict in zip(combined_candidates, judgments) if verdict.get("relevant")
    ]
    # Single-shot fallback: if judging dropped everything (e.g. a timeout or
    # overly strict call), fall back to the broad_seed chunks rather than
    # starting Stage 2 empty.
    if not relevant_pool:
        relevant_pool = [broad_seed.seed_records[cid] for cid in broad_seed.seed_chunk_ids
                         if cid in broad_seed.seed_records]

    per_doc_count: dict[str, int] = {}
    diverse_records: dict[str, dict] = {}
    for cand in relevant_pool:
        doc_id = cand.get("document_id")
        if per_doc_count.get(doc_id, 0) >= cfg.seed_max_chunks_per_document:
            continue
        per_doc_count[doc_id] = per_doc_count.get(doc_id, 0) + 1
        diverse_records[cand["id"]] = cand

    chunk_ids = list(diverse_records.keys())
    return SeedResult(
        search_query=broad_seed.search_query,
        seed_chunk_ids=chunk_ids,
        seed_entity_ids=[],
        seed_records=diverse_records,
        usage=total_usage,
        seeds_judged=True,
        visited_ids=visited_ids,
        pre_path_log=pre_path_log,
    )

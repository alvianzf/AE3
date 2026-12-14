"""HippoRAG 2-style Personalized PageRank (PPR) over the degree-bounded
(2 <= deg(e) <= 300) Neo4j Chunk-Entity subgraph.

Replaces expensive sequential per-hop LLM judging loops with sub-50ms
stationary-distribution matrix propagation:
    pi = (1 - alpha) * s + alpha * P^T @ pi
where `s` is the query-conditioned seed distribution and `P` is the
row-normalized transition matrix with inverse-degree entity damping.
"""
from __future__ import annotations

import math
from collections import defaultdict

from ..graph import store

DEFAULT_ALPHA = 0.85
DEFAULT_ITERS = 15


def personalized_pagerank(
    edges: list[tuple[str, str, float]],
    seed_weights: dict[str, float],
    alpha: float = DEFAULT_ALPHA,
    iterations: int = DEFAULT_ITERS,
) -> dict[str, float]:
    """Run sparse power-iteration Personalized PageRank on an undirected
    weighted graph represented as `(u, v, weight)` edges."""
    if not edges or not seed_weights:
        return dict(seed_weights)

    adj: dict[str, list[tuple[str, float]]] = defaultdict(list)
    nodes: set[str] = set(seed_weights.keys())
    for u, v, w in edges:
        if w <= 0 or u == v:
            continue
        adj[u].append((v, w))
        adj[v].append((u, w))
        nodes.add(u)
        nodes.add(v)

    total_seed = sum(max(0.0, w) for w in seed_weights.values())
    if total_seed <= 0:
        return {}
    reset = {n: max(0.0, seed_weights.get(n, 0.0)) / total_seed for n in nodes}

    # Precompute row-normalized outgoing probabilities
    out_probs: dict[str, list[tuple[str, float]]] = {}
    for u, nbrs in adj.items():
        s = sum(w for _, w in nbrs)
        if s > 0:
            out_probs[u] = [(v, w / s) for v, w in nbrs]

    pi = dict(reset)
    for _ in range(iterations):
        nxt = {n: (1.0 - alpha) * reset[n] for n in nodes}
        dangling_mass = 0.0
        for u, mass in pi.items():
            if mass <= 0:
                continue
            nbrs = out_probs.get(u)
            if not nbrs:
                dangling_mass += mass
                continue
            step = alpha * mass
            for v, prob in nbrs:
                nxt[v] = nxt.get(v, 0.0) + step * prob
        if dangling_mass > 0:
            for n in nodes:
                nxt[n] += alpha * dangling_mass * reset[n]
        pi = nxt
    return pi


def rank_ppr_candidates(
    seed_ids: list[str],
    visited_ids: set[str],
    accessible_private_ids: set[str] | None = None,
    folder: str = "",
    topic: str = "",
    top_k: int = 15,
    max_degree: int = 300,
    weights: dict[str, int] | None = None,
    seed_scores: dict[str, float] | None = None,
) -> list[dict]:
    """Fetch the local degree-bounded Chunk-Entity-Entity-Chunk subgraph
    around `seed_ids`, run Personalized PageRank, and return the top-`top_k`
    unvisited neighbor chunks ordered by trust-adjusted PPR score."""
    if not seed_ids:
        return []
    accessible_private_ids = accessible_private_ids or set()
    weights = weights or {}
    subgraph = store.fetch_ppr_subgraph(
        seed_ids,
        max_degree=max_degree,
        max_chunks=max(120, top_k * 12),
        accessible_private_ids=accessible_private_ids,
        folder=folder,
        topic=topic,
    )
    edges = subgraph.get("edges") or []
    chunks = subgraph.get("chunks") or {}
    if not edges or not chunks:
        return []

    # Relevance-weighted / rank-decayed seed prior so top seeds anchor PPR mass
    if seed_scores:
        seed_weights = {
            sid: max(0.05, float(seed_scores.get(sid, 1.0 / math.log2(idx + 2.0))))
            for idx, sid in enumerate(seed_ids)
        }
    else:
        seed_weights = {
            sid: 1.0 / math.log2(idx + 2.0)
            for idx, sid in enumerate(seed_ids)
        }
    scores = personalized_pagerank(edges, seed_weights)

    ranked: list[tuple[float, dict]] = []
    for cid, chunk in chunks.items():
        if cid in visited_ids:
            continue
        if chunk.get("grade") is None:
            continue
        if chunk.get("is_private") and chunk.get("document_id") not in accessible_private_ids:
            continue
        if not store.in_scope(chunk, folder, topic):
            continue
        sc = scores.get(cid, 0.0)
        if sc > 0:
            doc_id = chunk.get("document_id")
            trust = max(1, min(10, int(weights.get(doc_id, chunk.get("grade") or 5))))
            weighted_sc = sc * (0.7 + 0.06 * trust)
            ranked.append((weighted_sc, {**chunk, "ppr_score": weighted_sc}))

    ranked.sort(key=lambda x: x[0], reverse=True)
    return [c for _, c in ranked[:top_k]]

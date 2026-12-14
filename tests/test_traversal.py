"""Traversal-loop logic, verified independent of any real LLM call: the
relevance judgment is mocked (a plain Python function passed as
judge_fn), and app.graph.store.fetch_hop_neighbors is mocked (no Neo4j
needed) — only GraphTraversalRetriever's own stopping/pruning logic is
under test here.

Run: python -m unittest tests.test_traversal -v
(stdlib unittest, not pytest — no new test dependency for one test file,
per this repo's "every dependency is permanent code" convention.)
"""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("NEBIUS_API_KEY", "test")

from app.patient.context import PatientContext
from app.retrieval.seed_search import SeedResult
from app.retrieval.traversal import (
    GraphTraversalRetriever,
    llm_judge_relevance,
    two_stage_discover,
)


def _patient() -> PatientContext:
    return PatientContext(
        client_id="c1", name="Test Patient", dob="1990-01-01", country="US",
        conditions=["hypothyroidism"], medications=["levothyroxine"],
    )


def _seed(*ids: str) -> SeedResult:
    return SeedResult(
        search_query="q",
        seed_chunk_ids=list(ids),
        seed_entity_ids=[],
        seed_records={i: {"id": i, "text": f"seed {i}", "document_title": "doc"} for i in ids},
    )


def _candidate(cid: str) -> dict:
    return {"id": cid, "labels": ["Chunk"], "text": f"text {cid}",
            "document_title": "doc", "grade": 8, "via": "MENTIONS"}


_ZERO_USAGE = {"input_tokens": 0, "output_tokens": 0}


def _all_relevant(question, patient, accumulated, candidates):
    return [{"id": c["id"], "relevant": True, "reason": "matches"} for c in candidates], dict(_ZERO_USAGE)


def _all_irrelevant(question, patient, accumulated, candidates):
    return [{"id": c["id"], "relevant": False, "reason": "off-topic"} for c in candidates], dict(_ZERO_USAGE)


class TraversalStoppingTests(unittest.TestCase):
    def test_stops_when_frontier_empties(self):
        """Primary stopping condition: every branch gets pruned, no depth
        cap involved (max_depth is generous here on purpose)."""
        with patch("app.retrieval.traversal.store.fetch_hop_neighbors") as fetch:
            fetch.return_value = [_candidate("a"), _candidate("b")]
            retriever = GraphTraversalRetriever(
                max_depth=10, judge_fn=_all_irrelevant)
            result = retriever.retrieve("question", _patient(), _seed("seed1"))

        self.assertEqual(result.stopped_reason, "frontier_empty")
        self.assertEqual(result.depth_reached, 1)
        # The seed survives even though judge_fn marks it irrelevant too
        # (it's the only seed) — a single irrelevant judgment with no
        # recovery hop must not start the whole traversal with zero
        # seeds, so the fallback (see retrieve_streaming()) keeps it.
        # Neither hop-1 candidate gets that same fallback — a pruned hop
        # candidate is expected to actually die, not be rescued.
        self.assertEqual({r["id"] for r in result.accumulated}, {"seed1"})
        fetch.assert_called_once()

    def test_stops_at_max_depth_even_with_live_frontier(self):
        """Circuit breaker: every hop finds relevant candidates forever,
        so only the depth cap can end this traversal."""
        with patch("app.retrieval.traversal.store.fetch_hop_neighbors") as fetch:
            fetch.side_effect = lambda frontier, visited, min_grade, limit, weights=None, **kwargs: [
                _candidate(f"{'.'.join(sorted(frontier))}-child")
            ]
            retriever = GraphTraversalRetriever(max_depth=3, judge_fn=_all_relevant)
            result = retriever.retrieve("question", _patient(), _seed("seed1"))

        self.assertEqual(result.stopped_reason, "max_depth_reached")
        self.assertEqual(result.depth_reached, 3)
        self.assertEqual(fetch.call_count, 3)

    def test_stops_when_no_new_candidates(self):
        """A live frontier whose neighbors are all already visited (or
        simply has none) — distinct from frontier_empty, which happens
        after a hop that *did* return candidates but none were relevant."""
        with patch("app.retrieval.traversal.store.fetch_hop_neighbors") as fetch:
            fetch.return_value = []
            retriever = GraphTraversalRetriever(max_depth=10, judge_fn=_all_relevant)
            result = retriever.retrieve("question", _patient(), _seed("seed1"))

        self.assertEqual(result.stopped_reason, "no_new_candidates")
        self.assertEqual(result.depth_reached, 0)
        fetch.assert_called_once()

    def test_visited_set_dedups_across_hops(self):
        """A node judged on hop 1 must never be offered as a candidate
        again — fetch_hop_neighbors is trusted to honor the `visited` set
        it's passed, so this test asserts the retriever actually *grows*
        that set correctly hop over hop (including the irrelevant one,
        "b": visited-dedup applies regardless of the judgment, since
        pruning is about the next frontier, not about revisitability)."""
        calls: list[set[str]] = []

        def fetch(frontier, visited, min_grade, limit, weights=None, **kwargs):
            calls.append(set(visited))
            if len(calls) == 1:
                return [_candidate("a"), _candidate("b")]
            if len(calls) == 2:
                return [_candidate("c")]
            return []

        with patch("app.retrieval.traversal.store.fetch_hop_neighbors", side_effect=fetch):
            # "b" is judged irrelevant on hop 1 (dies there); "a" and "c"
            # stay relevant, carrying the frontier to a 3rd hop where
            # fetch_hop_neighbors legitimately has nothing left to offer.
            def judge(question, patient, accumulated, candidates):
                return [{"id": c["id"], "relevant": c["id"] != "b", "reason": ""}
                        for c in candidates], dict(_ZERO_USAGE)

            retriever = GraphTraversalRetriever(max_depth=10, judge_fn=judge)
            result = retriever.retrieve("question", _patient(), _seed("seed1"))

        self.assertEqual(calls[0], {"seed1"})
        self.assertEqual(calls[1], {"seed1", "a", "b"})
        self.assertEqual(calls[2], {"seed1", "a", "b", "c"})
        self.assertEqual(result.stopped_reason, "no_new_candidates")
        self.assertEqual({r["id"] for r in result.accumulated}, {"seed1", "a", "c"})

    def test_path_log_records_every_judged_candidate(self):
        """Medical-safety requirement from the spec: every expansion and
        every prune must be traceable, not just the survivors — the
        seed stage's own judgment (hop=0) included, now that seeds get
        judged too."""
        with patch("app.retrieval.traversal.store.fetch_hop_neighbors") as fetch:
            fetch.side_effect = [[_candidate("a"), _candidate("b")], []]
            retriever = GraphTraversalRetriever(max_depth=10, judge_fn=_all_irrelevant)
            result = retriever.retrieve("question", _patient(), _seed("seed1"))

        self.assertEqual(len(result.path_log), 3)
        self.assertEqual({e.candidate_id for e in result.path_log}, {"seed1", "a", "b"})
        self.assertTrue(all(not e.relevant for e in result.path_log))
        self.assertTrue(all(e.reason for e in result.path_log))
        self.assertEqual(next(e.hop for e in result.path_log if e.candidate_id == "seed1"), 0)

    def test_seed_judged_irrelevant_is_dropped_when_another_seed_survives(self):
        """Found live, 2026-11-30: seed chunks/entities used to enter
        accumulated/the frontier completely unjudged — the same surface-
        similarity blind spot general_lookup.rerank() was added to fix.
        Judged here exactly like a hop-0 candidate set."""
        with patch("app.retrieval.traversal.store.fetch_hop_neighbors") as fetch:
            fetch.return_value = []

            def judge(question, patient, accumulated, candidates):
                return [{"id": c["id"], "relevant": c["id"] != "irrelevant_seed", "reason": ""}
                        for c in candidates], dict(_ZERO_USAGE)

            retriever = GraphTraversalRetriever(max_depth=10, judge_fn=judge)
            result = retriever.retrieve(
                "question", _patient(), _seed("good_seed", "irrelevant_seed"))

        self.assertEqual({r["id"] for r in result.accumulated}, {"good_seed"})

    def test_all_seeds_irrelevant_falls_back_to_unfiltered_seed_set(self):
        """A single-shot seed judgment with no recovery hop must not
        start the whole traversal with zero seeds."""
        with patch("app.retrieval.traversal.store.fetch_hop_neighbors") as fetch:
            fetch.return_value = []
            retriever = GraphTraversalRetriever(max_depth=10, judge_fn=_all_irrelevant)
            result = retriever.retrieve("question", _patient(), _seed("seed1", "seed2"))

        self.assertEqual({r["id"] for r in result.accumulated}, {"seed1", "seed2"})

    def test_two_stage_discover_skips_duplicate_hop0_rejudgment(self):
        """Found live, 2026-12-02: two_stage_discover() judged Stage 1
        candidates and then retrieve_streaming() immediately re-judged the
        entire frontier at Hop 0. With `seeds_judged=True`, Stage 2 starts
        directly at Hop 1 while preserving Stage 1's hop=0 path_log."""
        judge_calls = []

        def tracking_judge(question, patient, accumulated, candidates):
            judge_calls.append([c["id"] for c in candidates])
            return [{"id": c["id"], "relevant": True, "reason": ""} for c in candidates], dict(_ZERO_USAGE)

        with patch("app.retrieval.traversal.seed_search.seed", return_value=_seed("s1")), \
                patch("app.retrieval.traversal.store.fetch_hop_neighbors") as fetch:
            fetch.side_effect = [
                [_candidate("n1")],  # Stage 1 1-hop neighbor
                [],                  # Stage 2 Hop 1 has no further neighbors
            ]
            seed_res = two_stage_discover("question", _patient(), min_grade=7, judge_fn=tracking_judge)
            self.assertTrue(seed_res.seeds_judged)
            retriever = GraphTraversalRetriever(max_depth=2, judge_fn=tracking_judge)
            result = retriever.retrieve("question", _patient(), seed_res)

        # Exactly ONE judge call total (the combined Stage 1 pool), NOT a second Hop-0 call!
        self.assertEqual(len(judge_calls), 1)
        self.assertEqual(judge_calls[0], ["s1", "n1"])
        self.assertEqual({r["id"] for r in result.accumulated}, {"s1", "n1"})
        self.assertEqual({e.candidate_id for e in result.path_log}, {"s1", "n1"})

    def test_llm_judge_relevance_uses_integer_indices_not_uuid_echo(self):
        """Found live, 2026-12-02: echoing 30-40 UUIDs in JSON caused both
        timeout blowups and 29/29 mangled-ID drops. Integer indices align
        back to candidates deterministically."""
        cands = [_candidate("uuid-aaa:0"), _candidate("uuid-bbb:1"), _candidate("uuid-ccc:2")]
        with patch("app.retrieval.traversal.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"relevant_indices": [0, 2, 99]},
                {"input_tokens": 12, "output_tokens": 4},
            )
            judgments, usage = llm_judge_relevance("question", _patient(), [], cands)

        self.assertEqual(
            [(j["id"], j["relevant"]) for j in judgments],
            [("uuid-aaa:0", True), ("uuid-bbb:1", False), ("uuid-ccc:2", True)],
        )
        self.assertEqual(usage, {"input_tokens": 12, "output_tokens": 4})

    def test_personalized_pagerank_ranks_multi_path_entity_bridge_highest(self):
        from app.retrieval.ppr import personalized_pagerank
        # Seed s1 connects via e1 (high weight) and e2 (high weight) to c_strong,
        # while c_weak only connects via a single lower-weight edge.
        edges = [
            ("s1", "e1", 0.7), ("e1", "c_strong", 0.7),
            ("s1", "e2", 0.7), ("e2", "c_strong", 0.7),
            ("s1", "e3", 0.2), ("e3", "c_weak", 0.2),
        ]
        scores = personalized_pagerank(edges, {"s1": 1.0})
        self.assertGreater(scores["c_strong"], scores["c_weak"])

    def test_rank_ppr_candidates_filters_visited_and_private_scope(self):
        from app.retrieval.ppr import rank_ppr_candidates
        subgraph = {
            "edges": [("s1", "e1", 0.8), ("e1", "c1", 0.8), ("e1", "c_priv", 0.9)],
            "chunks": {
                "c1": {
                    "id": "c1", "text": "public passage", "document_id": "d1",
                    "document_title": "Public Book", "grade": 8, "is_private": False,
                    "folder_path": "", "topics": [],
                },
                "c_priv": {
                    "id": "c_priv", "text": "private passage", "document_id": "d_priv",
                    "document_title": "Private Book", "grade": 9, "is_private": True,
                    "folder_path": "", "topics": [],
                },
            },
        }
        with patch("app.retrieval.ppr.store.fetch_ppr_subgraph", return_value=subgraph), \
             patch("app.retrieval.ppr.store.in_scope", return_value=True):
            ranked = rank_ppr_candidates(["s1"], visited_ids={"s1"}, accessible_private_ids=set())
        self.assertEqual([c["id"] for c in ranked], ["c1"])

    def test_rank_ppr_candidates_applies_source_trust_weights(self):
        from app.retrieval.ppr import rank_ppr_candidates
        subgraph = {
            "edges": [("s1", "e1", 0.8), ("e1", "c_low", 0.8), ("e1", "c_high", 0.8)],
            "chunks": {
                "c_low": {
                    "id": "c_low", "text": "low trust", "document_id": "d_low",
                    "document_title": "Low", "grade": 2, "is_private": False,
                    "folder_path": "", "topics": [],
                },
                "c_high": {
                    "id": "c_high", "text": "high trust", "document_id": "d_high",
                    "document_title": "High", "grade": 2, "is_private": False,
                    "folder_path": "", "topics": [],
                },
            },
        }
        with patch("app.retrieval.ppr.store.fetch_ppr_subgraph", return_value=subgraph), \
             patch("app.retrieval.ppr.store.in_scope", return_value=True):
            ranked = rank_ppr_candidates(
                ["s1"], visited_ids={"s1"}, weights={"d_high": 10, "d_low": 1}
            )
        self.assertEqual([c["id"] for c in ranked], ["c_high", "c_low"])

    def test_link_entity_synonyms_creates_same_as_for_high_similarity(self):
        from unittest.mock import MagicMock
        from app.graph import store

        mock_sess = MagicMock()
        mock_sess.run.return_value.data.return_value = [
            {"id": "e1", "name": "magnesium glycinate", "type": "Nutrient"},
            {"id": "e2", "name": "magnesium bisglycinate", "type": "Nutrient"},
            {"id": "e3", "name": "ferritin", "type": "Biomarker"},
        ]
        ctx = MagicMock()
        ctx.__enter__.return_value = mock_sess
        ctx.__exit__.return_value = False

        def fake_embed(texts):
            mapping = {
                "magnesium glycinate": [1.0, 0.0],
                "magnesium bisglycinate": [0.98, 0.199],  # dot = 0.98 >= 0.92
                "ferritin": [0.0, 1.0],
            }
            return [mapping[t] for t in texts]

        with patch("app.graph.store.session", return_value=ctx):
            linked = store.link_entity_synonyms(["magnesium glycinate"], threshold=0.92, embed_fn=fake_embed)
        self.assertEqual(linked, 1)


if __name__ == "__main__":
    unittest.main()

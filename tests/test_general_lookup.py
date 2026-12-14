import unittest
from unittest.mock import patch

from app.patient.context import PatientContext
from app.retrieval import general_lookup


def _patient() -> PatientContext:
    return PatientContext(client_id="c1", name="Test Client", dob=None, country=None)


def _passthrough_rerank(question, patient, candidates):
    """Stand-in for general_lookup.rerank() in tests that aren't about
    reranking itself — keeps every candidate, costs nothing, so the
    cap/sort/merge behavior under test is unaffected by it."""
    return candidates, {"input_tokens": 0, "output_tokens": 0}


def _no_decompose(question, patient):
    """Stand-in for general_lookup.decompose_query() in tests that
    aren't about decomposition itself — behaves exactly like the
    pre-decomposition code (one sub-query: the question, unsplit), so
    every search-call-count/merge/cap assertion in the existing tests
    still holds unchanged."""
    return [question], {"input_tokens": 0, "output_tokens": 0}


class GeneralLookupTests(unittest.TestCase):
    """Found live, 2026-11-27: embedding a short/vague question directly
    (the original design) returned chunks from completely unrelated
    documents — not just "less thorough" than deep_research, but useless.
    general_lookup now forms a real search query first (the same cheap
    call deep_research's seed stage already pays for), same as
    seed_search.seed() already does."""

    def test_forms_a_search_query_before_embedding(self):
        with patch("app.retrieval.general_lookup.decompose_query", side_effect=_no_decompose), \
            patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("athletic performance sports medicine data",
                               {"input_tokens": 10, "output_tokens": 5})) as mocked_form_query, \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", return_value=[]) as mocked_search, \
            patch("app.retrieval.general_lookup.search_fulltext", return_value=[]), \
            patch("app.retrieval.general_lookup.rerank", side_effect=_passthrough_rerank):
            # Two embeddings now (formed query + raw question), batched in
            # one embed() call — see lookup()'s "Found live, 2026-11-30" note.
            mocked_get_client.return_value.embed.return_value = [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]

            result = general_lookup.lookup("data for athletes", _patient(), min_grade=1)

        mocked_form_query.assert_called_once()
        called_question = mocked_form_query.call_args[0][0]
        self.assertEqual(called_question, "data for athletes")
        # The formed query AND the raw question both get embedded, in one batch.
        embed_inputs = mocked_get_client.return_value.embed.call_args[0][0]
        self.assertIn("athletic performance sports medicine data", embed_inputs[0])
        self.assertIn("data for athletes", embed_inputs[1])
        self.assertEqual(result.usage, {"input_tokens": 10, "output_tokens": 5})
        # Searched once per embedding (formed query + raw question).
        self.assertEqual(mocked_search.call_count, 2)

    def test_fulltext_search_can_find_what_vector_search_misses(self):
        """Found live, 2026-11-30: general_lookup was pure embedding
        similarity — an exact term (a drug name, a lab code, an acronym)
        an embedding doesn't lock onto precisely could be missed
        entirely. Keyword search on the formed query, alongside the two
        vector searches, same merge-by-id as the raw-question search."""
        vector_rows = [
            {"id": "a", "text": "a", "document_title": "D1", "document_id": "d1",
             "grade": 5, "score": 0.5, "page_start": 1, "page_end": 1},
        ]
        fulltext_only_row = [
            {"id": "c", "text": "exact term match", "document_title": "D3",
             "document_id": "d3", "grade": 6, "score": 0.8, "page_start": 1, "page_end": 1},
        ]
        with patch("app.retrieval.general_lookup.decompose_query", side_effect=_no_decompose), \
            patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("q", {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", return_value=vector_rows), \
            patch("app.retrieval.general_lookup.search_fulltext",
                 return_value=fulltext_only_row) as mocked_fulltext, \
            patch("app.retrieval.general_lookup.rerank", side_effect=_passthrough_rerank):
            mocked_get_client.return_value.embed.return_value = [[0.1], [0.2]]

            result = general_lookup.lookup("a and b", _patient(), min_grade=1)

        mocked_fulltext.assert_called_once()
        self.assertEqual({c["id"] for c in result.accumulated}, {"a", "c"})

    def test_accumulated_results_sorted_by_grade_descending(self):
        rows = [
            {"id": "a", "text": "low", "document_title": "D1", "document_id": "d1",
             "grade": 3, "score": 0.5, "page_start": 1, "page_end": 1},
            {"id": "b", "text": "high", "document_title": "D2", "document_id": "d2",
             "grade": 9, "score": 0.5, "page_start": 1, "page_end": 1},
        ]
        with patch("app.retrieval.general_lookup.decompose_query", side_effect=_no_decompose), \
            patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("q", {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", return_value=rows), \
            patch("app.retrieval.general_lookup.search_fulltext", return_value=[]), \
            patch("app.retrieval.general_lookup.rerank", side_effect=_passthrough_rerank):
            mocked_get_client.return_value.embed.return_value = [[0.1], [0.2]]

            result = general_lookup.lookup("a and b", _patient(), min_grade=1)

        self.assertEqual([c["grade"] for c in result.accumulated], [9, 3])

    def test_raw_question_results_merged_and_deduped(self):
        """The second (raw-question) search can surface rows the formed-
        query search missed, and duplicates (same id from both searches)
        must not appear twice."""
        query_rows = [
            {"id": "a", "text": "a", "document_title": "D1", "document_id": "d1",
             "grade": 5, "score": 0.5, "page_start": 1, "page_end": 1},
        ]
        raw_rows = [
            {"id": "a", "text": "a", "document_title": "D1", "document_id": "d1",
             "grade": 5, "score": 0.5, "page_start": 1, "page_end": 1},
            {"id": "b", "text": "b", "document_title": "D2", "document_id": "d2",
             "grade": 7, "score": 0.5, "page_start": 1, "page_end": 1},
        ]
        with patch("app.retrieval.general_lookup.decompose_query", side_effect=_no_decompose), \
            patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("q", {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", side_effect=[query_rows, raw_rows]), \
            patch("app.retrieval.general_lookup.search_fulltext", return_value=[]), \
            patch("app.retrieval.general_lookup.rerank", side_effect=_passthrough_rerank):
            mocked_get_client.return_value.embed.return_value = [[0.1], [0.2]]

            result = general_lookup.lookup("a and b", _patient(), min_grade=1)

        self.assertEqual({c["id"] for c in result.accumulated}, {"a", "b"})
        self.assertEqual(len(result.accumulated), 2)


    def test_caps_chunks_per_document_so_one_source_cant_crowd_out_others(self):
        """Found live, 2026-11-30: a real benchmark run returned 5 of 15
        chunks from a single document — general_lookup had no per-document
        cap at all, unlike deep_research. Now capped at
        cfg.traversal_max_chunks_per_document_final (4 by default)."""
        many_from_one_doc = [
            {"id": f"d1:{i}", "text": f"t{i}", "document_title": "D1", "document_id": "d1",
             "grade": 9 - i, "score": 1.0 - i * 0.1, "page_start": 1, "page_end": 1}
            for i in range(6)
        ]
        few_from_other = [
            {"id": "d2:0", "text": "t", "document_title": "D2", "document_id": "d2",
             "grade": 5, "score": 0.9, "page_start": 1, "page_end": 1},
        ]
        with patch("app.retrieval.general_lookup.decompose_query", side_effect=_no_decompose), \
            patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("q", {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", side_effect=[many_from_one_doc, few_from_other]), \
            patch("app.retrieval.general_lookup.search_fulltext", return_value=[]), \
            patch("app.retrieval.general_lookup.rerank", side_effect=_passthrough_rerank):
            mocked_get_client.return_value.embed.return_value = [[0.1], [0.2]]

            result = general_lookup.lookup("a and b", _patient(), min_grade=1)

        d1_count = sum(1 for c in result.accumulated if c["document_id"] == "d1")
        d2_count = sum(1 for c in result.accumulated if c["document_id"] == "d2")
        self.assertEqual(d1_count, 4)  # capped, not all 6
        self.assertEqual(d2_count, 1)  # untouched, under the cap
        # Capping keeps the highest-trust chunks (already grade-sorted),
        # not an arbitrary subset.
        kept_grades = [c["grade"] for c in result.accumulated if c["document_id"] == "d1"]
        self.assertEqual(kept_grades, [9, 8, 7, 6])

    def test_cap_keeps_most_relevant_chunks_not_just_highest_grade(self):
        """Found live, 2026-11-30 (this cap's own first version): the cap
        used to sort by grade BEFORE capping, which drops a document's
        least-TRUSTED chunks, not its least-RELEVANT ones — those are
        different things, since grade is a static per-document trust
        score with no idea which chunk actually answers this question.
        Here the chunk most relevant to the query (highest `score`) has
        the LOWEST grade in its document — the cap must still keep it."""
        rows = [
            {"id": "d1:most-relevant-low-grade", "text": "t", "document_title": "D1",
             "document_id": "d1", "grade": 1, "score": 0.99, "page_start": 1, "page_end": 1},
            {"id": "d1:2", "text": "t", "document_title": "D1", "document_id": "d1",
             "grade": 8, "score": 0.5, "page_start": 1, "page_end": 1},
            {"id": "d1:3", "text": "t", "document_title": "D1", "document_id": "d1",
             "grade": 7, "score": 0.4, "page_start": 1, "page_end": 1},
            {"id": "d1:4", "text": "t", "document_title": "D1", "document_id": "d1",
             "grade": 6, "score": 0.3, "page_start": 1, "page_end": 1},
            {"id": "d1:least-relevant-high-grade", "text": "t", "document_title": "D1",
             "document_id": "d1", "grade": 9, "score": 0.1, "page_start": 1, "page_end": 1},
        ]
        with patch("app.retrieval.general_lookup.decompose_query", side_effect=_no_decompose), \
            patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("q", {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", side_effect=[rows, []]), \
            patch("app.retrieval.general_lookup.search_fulltext", return_value=[]), \
            patch("app.retrieval.general_lookup.rerank", side_effect=_passthrough_rerank):
            mocked_get_client.return_value.embed.return_value = [[0.1], [0.2]]

            result = general_lookup.lookup("a and b", _patient(), min_grade=1)

        kept_ids = {c["id"] for c in result.accumulated}
        self.assertIn("d1:most-relevant-low-grade", kept_ids)
        self.assertNotIn("d1:least-relevant-high-grade", kept_ids)


class RerankTests(unittest.TestCase):
    """Found live, 2026-11-30: cosine similarity and fulltext rank both
    measure surface similarity, not whether a passage actually answers
    the question for this patient — a passage can share vocabulary with
    the question while being about something else. rerank() judges that
    directly, mirroring traversal.py's llm_judge_relevance()."""

    def _candidates(self):
        return [
            {"id": "a", "text": "relevant one", "document_title": "D1", "document_id": "d1",
             "grade": 5, "score": 0.9, "page_start": 1, "page_end": 1},
            {"id": "b", "text": "irrelevant one", "document_title": "D2", "document_id": "d2",
             "grade": 5, "score": 0.8, "page_start": 1, "page_end": 1},
        ]

    def test_drops_candidates_judged_not_relevant(self):
        with patch("app.retrieval.general_lookup.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"relevant_indices": [0]},
                {"input_tokens": 1, "output_tokens": 1},
            )
            kept, usage = general_lookup.rerank("q", _patient(), self._candidates())

        self.assertEqual([c["id"] for c in kept], ["a"])
        self.assertEqual(usage, {"input_tokens": 1, "output_tokens": 1})

    def test_out_of_range_or_omitted_index_defaults_to_not_relevant(self):
        """Indices omitted from `relevant_indices` are dropped, and any
        out-of-bounds index the model invents is ignored safely."""
        with patch("app.retrieval.general_lookup.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"relevant_indices": [0, 99, -1]},
                {"input_tokens": 1, "output_tokens": 1},
            )
            kept, _ = general_lookup.rerank("q", _patient(), self._candidates())

        self.assertEqual([c["id"] for c in kept], ["a"])

    def test_empty_candidates_short_circuits_with_no_llm_call(self):
        with patch("app.retrieval.general_lookup.get_client") as mocked_get_client:
            kept, usage = general_lookup.rerank("q", _patient(), [])

        mocked_get_client.return_value.chat_json.assert_not_called()
        self.assertEqual(kept, [])
        self.assertEqual(usage, {"input_tokens": 0, "output_tokens": 0})

    def test_lookup_falls_back_to_unfiltered_pool_if_rerank_drops_everything(self):
        """A single-shot judgment call with no recovery hop (unlike
        traversal.py's iterative pruning) must not silently empty the
        whole result if it wrongly (or due to a parsing quirk) marks
        every candidate irrelevant."""
        rows = [
            {"id": "a", "text": "t", "document_title": "D1", "document_id": "d1",
             "grade": 5, "score": 0.9, "page_start": 1, "page_end": 1},
        ]
        with patch("app.retrieval.general_lookup.decompose_query", side_effect=_no_decompose), \
            patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("q", {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", side_effect=[rows, []]), \
            patch("app.retrieval.general_lookup.search_fulltext", return_value=[]), \
            patch("app.retrieval.general_lookup.rerank", return_value=(
                [], {"input_tokens": 0, "output_tokens": 0})):
            mocked_get_client.return_value.embed.return_value = [[0.1], [0.2]]

            result = general_lookup.lookup("a and b", _patient(), min_grade=1)

        self.assertEqual({c["id"] for c in result.accumulated}, {"a"})


class DecomposeQueryTests(unittest.TestCase):
    """Found live, 2026-11-30: a compound question ("what does X suggest,
    and is Y appropriate") searched as one embedding dilutes both topics
    into a vector that matches neither well. decompose_query() splits a
    genuinely compound question into standalone sub-queries; the common,
    already-atomic case returns just [question] with no search fanout."""

    def test_atomic_question_returns_itself_unsplit(self):
        with patch("app.retrieval.general_lookup.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"sub_queries": ["what does elevated cortisol suggest"]},
                {"input_tokens": 3, "output_tokens": 2},
            )
            sub_queries, usage = general_lookup.decompose_query(
                "what does elevated cortisol suggest", _patient())

        self.assertEqual(sub_queries, ["what does elevated cortisol suggest"])
        self.assertEqual(usage, {"input_tokens": 3, "output_tokens": 2})

    def test_compound_question_splits_into_multiple_sub_queries(self):
        with patch("app.retrieval.general_lookup.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"sub_queries": ["cortisol pattern interpretation", "magnesium dose appropriateness"]},
                {"input_tokens": 5, "output_tokens": 4},
            )
            sub_queries, _ = general_lookup.decompose_query(
                "what does this cortisol pattern suggest, and is the magnesium dose right",
                _patient())

        self.assertEqual(sub_queries,
                        ["cortisol pattern interpretation", "magnesium dose appropriateness"])

    def test_llm_failure_falls_back_to_the_question_unsplit(self):
        """Same degrade-gracefully pattern as rerank()'s and
        generate_chunk_context()'s own fallbacks — one bad call must not
        fail the whole lookup."""
        with patch("app.retrieval.general_lookup.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.side_effect = RuntimeError("timeout")
            sub_queries, usage = general_lookup.decompose_query("q", _patient())

        self.assertEqual(sub_queries, ["q"])
        self.assertEqual(usage, {"input_tokens": 0, "output_tokens": 0})

    def test_empty_sub_queries_list_falls_back_to_the_question_unsplit(self):
        with patch("app.retrieval.general_lookup.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"sub_queries": []}, {"input_tokens": 1, "output_tokens": 1},
            )
            sub_queries, _ = general_lookup.decompose_query("q", _patient())

        self.assertEqual(sub_queries, ["q"])


class LookupDecompositionTests(unittest.TestCase):
    """lookup()'s own wiring: each sub-query runs the full search
    pipeline independently and results get merged/deduped before
    rerank/cap, same as the three-searches-within-one-query merge."""

    def test_two_sub_queries_merge_results_and_combine_usage(self):
        def fake_search_one(sub_question, patient, min_grade, top_k,
                           accessible_private_ids, folder, topic):
            rows = {
                "topic a": [{"id": "a", "text": "t", "document_title": "D1",
                           "document_id": "d1", "grade": 5, "score": 0.9,
                           "page_start": 1, "page_end": 1}],
                "topic b": [{"id": "b", "text": "t", "document_title": "D2",
                           "document_id": "d2", "grade": 5, "score": 0.9,
                           "page_start": 1, "page_end": 1}],
            }[sub_question]
            return rows, {"input_tokens": 7, "output_tokens": 3}

        with patch("app.retrieval.general_lookup.decompose_query",
                  return_value=(["topic a", "topic b"], {"input_tokens": 10, "output_tokens": 5})), \
            patch("app.retrieval.general_lookup._search_one", side_effect=fake_search_one), \
            patch("app.retrieval.general_lookup.rerank", side_effect=_passthrough_rerank):
            result = general_lookup.lookup("topic a and topic b", _patient(), min_grade=1)

        self.assertEqual({c["id"] for c in result.accumulated}, {"a", "b"})
        # decompose's own usage (10/5) plus both sub-queries' search usage (7/3 each).
        self.assertEqual(result.usage, {"input_tokens": 24, "output_tokens": 11})

    def test_duplicate_chunk_across_sub_queries_counted_once(self):
        shared_row = [{"id": "shared", "text": "t", "document_title": "D1",
                      "document_id": "d1", "grade": 5, "score": 0.9,
                      "page_start": 1, "page_end": 1}]

        def fake_search_one(sub_question, patient, min_grade, top_k,
                           accessible_private_ids, folder, topic):
            return shared_row, {"input_tokens": 0, "output_tokens": 0}

        with patch("app.retrieval.general_lookup.decompose_query",
                  return_value=(["a", "b"], {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup._search_one", side_effect=fake_search_one), \
            patch("app.retrieval.general_lookup.rerank", side_effect=_passthrough_rerank):
            result = general_lookup.lookup("a and b", _patient(), min_grade=1)

        self.assertEqual(len(result.accumulated), 1)

    def test_score_title_match_handles_initial_and_typos(self):
        from app.retrieval.pgvector_store import _score_title_match, _or_prefix_tsquery
        from app.graph.store import _fuzzy_lucene_query
        self.assertGreater(
            _score_title_match(["sara", "g"], "The Hormone Cure — Sara Gottfried, MD"),
            0.0,
        )
        self.assertGreater(
            _score_title_match(["sara", "gotfrid"], "Women, Food, and Hormones – Sara Gottfried, MD"),
            0.0,
        )
        self.assertGreater(
            _score_title_match(["sra", "gottfried"], "The Hormone Cure — Sara Gottfried, MD"),
            0.0,
        )
        self.assertGreater(
            _score_title_match(["sara", "unknown"], "The Hormone Cure — Sara Gottfried, MD"),
            0.0,
        )
        self.assertEqual(
            _score_title_match(["sara", "g"], "Period Repair Manual - Lara Briden"),
            0.0,
        )
        self.assertEqual(_or_prefix_tsquery("progesterone cortisol"), "progesterone:* | cortisol:*")
        self.assertIn("progesterone~1", _fuzzy_lucene_query("progesterone TSH"))
        self.assertIn("tsh*", _fuzzy_lucene_query("progesterone TSH"))
        self.assertNotIn("AND", _fuzzy_lucene_query("progesterone AND vitex OR NOT"))

    def test_raw_embedding_is_not_diluted_by_patient_context(self):
        patient = PatientContext(
            client_id="c1", name="Jane", dob="1988-01-01", country="US",
            conditions=["Fatigue", "Luteal phase defect"],
            recent_labs=[{"content": "Ferritin 18 ng/mL, TSH 3.8 mIU/L", "date": "2026-11-15"}],
        )
        embedded_inputs = []

        def fake_embed(texts):
            embedded_inputs.extend(texts)
            return [[0.1] for _ in texts]

        with patch("app.retrieval.general_lookup.decompose_query", side_effect=_no_decompose), \
             patch("app.retrieval.general_lookup.form_search_query",
                   return_value=("estrogen hydroxylation", {"input_tokens": 0, "output_tokens": 0})), \
             patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
             patch("app.retrieval.general_lookup.search", return_value=[]), \
             patch("app.retrieval.general_lookup.search_fulltext", return_value=[]), \
             patch("app.retrieval.general_lookup.rerank", return_value=([], {"input_tokens": 0, "output_tokens": 0})):
            mocked_get_client.return_value.embed.side_effect = fake_embed
            general_lookup.lookup("How do I interpret elevated 16-OH-E1 with low 2-OH-E1?", patient, min_grade=1)

        self.assertEqual(len(embedded_inputs), 2)
        self.assertIn("Ferritin 18", embedded_inputs[0])
        self.assertEqual(embedded_inputs[1], "How do I interpret elevated 16-OH-E1 with low 2-OH-E1?")

    def test_source_listing_query_detection_and_token_extraction(self):
        from app.retrieval.pgvector_store import _extract_title_tokens, _score_title_match, is_source_listing_query
        positive_queries = [
            "Find all sources from Sara Gottfried",
            "List all books by Sara G",
            "Do we have anything by Dr. Sara Gottfried?",
            "What did Sara Gottfried write?",
            "Sara Gottfried's books",
            "Sources on PCOS",
            "What guidelines cover hypothyroidism?",
            "Show me everything from Lara Briden",
            "List all sources in the library",
            "Who wrote The Hormone Cure?",
        ]
        for q in positive_queries:
            self.assertTrue(is_source_listing_query(q), f"Expected source-listing query: {q!r}")

        negative_queries = [
            "What does Sara Gottfried say about progesterone?",
            "How to interpret low free T3?",
            "Should this patient take magnesium glycinate?",
            "1) How do functional ranges interpret ferritin? 2) Cite the specific knowledge base sources supporting each recommendation.",
        ]
        for q in negative_queries:
            self.assertFalse(is_source_listing_query(q), f"Did not expect source-listing query: {q!r}")

        # Possessives, honorifics, and stopwords should not break author/title matching
        self.assertEqual(_extract_title_tokens("Dr. Sara Gottfried's books"), ["sara", "gottfried"])
        self.assertEqual(_extract_title_tokens("List all sources in the library"), [])
        self.assertGreater(
            _score_title_match(_extract_title_tokens("Dr. Sara Gottfried's books"), "The Hormone Cure — Sara Gottfried, MD"),
            0.0,
        )

    def test_source_listing_pins_title_matches_past_rerank(self):
        title_chunk = {
            "id": "t1", "text": "About the author Sara Gottfried MD...",
            "document_title": "The Hormone Cure — Sara Gottfried, MD", "document_id": "d_sara",
            "grade": 8, "score": 1.0, "page_start": 1, "page_end": 2,
        }
        other_chunk = {
            "id": "v1", "text": "Unrelated chunk",
            "document_title": "Other Book", "document_id": "d_other",
            "grade": 9, "score": 0.8, "page_start": 5, "page_end": 6,
        }
        with patch("app.retrieval.general_lookup.decompose_query", side_effect=_no_decompose), \
            patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("sara gottfried", {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", return_value=[]), \
            patch("app.retrieval.general_lookup.search_fulltext", return_value=[]), \
            patch("app.retrieval.general_lookup.search_titles", return_value=[title_chunk]), \
            patch("app.retrieval.general_lookup.rerank", return_value=(
                [other_chunk], {"input_tokens": 0, "output_tokens": 0})):
            mocked_get_client.return_value.embed.return_value = [[0.1], [0.2]]

            result = general_lookup.lookup("Find all sources from Sara Gottfried", _patient(), min_grade=1)

        doc_ids = {c["document_id"] for c in result.accumulated}
        self.assertIn("d_sara", doc_ids)


if __name__ == "__main__":
    unittest.main()

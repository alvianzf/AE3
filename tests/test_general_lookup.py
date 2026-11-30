import unittest
from unittest.mock import patch

from app.patient.context import PatientContext
from app.retrieval import general_lookup


def _patient() -> PatientContext:
    return PatientContext(client_id="c1", name="Test Client", dob=None, country=None)


class GeneralLookupTests(unittest.TestCase):
    """Found live, 2026-11-27: embedding a short/vague question directly
    (the original design) returned chunks from completely unrelated
    documents — not just "less thorough" than deep_research, but useless.
    general_lookup now forms a real search query first (the same cheap
    call deep_research's seed stage already pays for), same as
    seed_search.seed() already does."""

    def test_forms_a_search_query_before_embedding(self):
        with patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("athletic performance sports medicine data",
                               {"input_tokens": 10, "output_tokens": 5})) as mocked_form_query, \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", return_value=[]) as mocked_search:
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

    def test_accumulated_results_sorted_by_grade_descending(self):
        rows = [
            {"id": "a", "text": "low", "document_title": "D1", "document_id": "d1",
             "grade": 3, "page_start": 1, "page_end": 1},
            {"id": "b", "text": "high", "document_title": "D2", "document_id": "d2",
             "grade": 9, "page_start": 1, "page_end": 1},
        ]
        with patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("q", {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", return_value=rows):
            mocked_get_client.return_value.embed.return_value = [[0.1], [0.2]]

            result = general_lookup.lookup("q", _patient(), min_grade=1)

        self.assertEqual([c["grade"] for c in result.accumulated], [9, 3])

    def test_raw_question_results_merged_and_deduped(self):
        """The second (raw-question) search can surface rows the formed-
        query search missed, and duplicates (same id from both searches)
        must not appear twice."""
        query_rows = [
            {"id": "a", "text": "a", "document_title": "D1", "document_id": "d1",
             "grade": 5, "page_start": 1, "page_end": 1},
        ]
        raw_rows = [
            {"id": "a", "text": "a", "document_title": "D1", "document_id": "d1",
             "grade": 5, "page_start": 1, "page_end": 1},
            {"id": "b", "text": "b", "document_title": "D2", "document_id": "d2",
             "grade": 7, "page_start": 1, "page_end": 1},
        ]
        with patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("q", {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", side_effect=[query_rows, raw_rows]):
            mocked_get_client.return_value.embed.return_value = [[0.1], [0.2]]

            result = general_lookup.lookup("q", _patient(), min_grade=1)

        self.assertEqual({c["id"] for c in result.accumulated}, {"a", "b"})
        self.assertEqual(len(result.accumulated), 2)


    def test_caps_chunks_per_document_so_one_source_cant_crowd_out_others(self):
        """Found live, 2026-11-30: a real benchmark run returned 5 of 15
        chunks from a single document — general_lookup had no per-document
        cap at all, unlike deep_research. Now capped at
        cfg.traversal_max_chunks_per_document_final (4 by default)."""
        many_from_one_doc = [
            {"id": f"d1:{i}", "text": f"t{i}", "document_title": "D1", "document_id": "d1",
             "grade": 9 - i, "page_start": 1, "page_end": 1}
            for i in range(6)
        ]
        few_from_other = [
            {"id": "d2:0", "text": "t", "document_title": "D2", "document_id": "d2",
             "grade": 5, "page_start": 1, "page_end": 1},
        ]
        with patch("app.retrieval.general_lookup.form_search_query",
                  return_value=("q", {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.get_client") as mocked_get_client, \
            patch("app.retrieval.general_lookup.search", side_effect=[many_from_one_doc, few_from_other]):
            mocked_get_client.return_value.embed.return_value = [[0.1], [0.2]]

            result = general_lookup.lookup("q", _patient(), min_grade=1)

        d1_count = sum(1 for c in result.accumulated if c["document_id"] == "d1")
        d2_count = sum(1 for c in result.accumulated if c["document_id"] == "d2")
        self.assertEqual(d1_count, 4)  # capped, not all 6
        self.assertEqual(d2_count, 1)  # untouched, under the cap
        # Capping keeps the highest-trust chunks (already grade-sorted),
        # not an arbitrary subset.
        kept_grades = [c["grade"] for c in result.accumulated if c["document_id"] == "d1"]
        self.assertEqual(kept_grades, [9, 8, 7, 6])


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import patch

from app.reasoning import llm_checker
from app.reasoning.reasoner import ReasonedAnswer


def _citation(text: str) -> dict:
    return {"document_title": "D1", "grade": 5, "text": text, "id": "c1", "labels": ["Chunk"]}


class LlmCheckerMetaCommentaryTests(unittest.TestCase):
    """Found live, 2026-11-30, benchmarking the app's answer against plain
    Claude on the same question: meta-commentary sentences ('nothing in
    this library states X', 'these sources agree on every point') were
    flagged 'unsupported' alongside actual hallucinated clinical claims —
    the same risk bucket for two very different things, and it made every
    honest hedge about sparse library coverage look like a fabrication."""

    def test_meta_commentary_sentence_passes_with_no_evidence_indices(self):
        reasoned = ReasonedAnswer(
            text="Nothing in this library directly addresses dosing for this herb.",
            usage={"input_tokens": 0, "output_tokens": 0},
            citations=[_citation("Some unrelated passage.")],
        )
        with patch("app.reasoning.llm_checker.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"judgments": [
                    {"sentence_index": 0, "meta_commentary": True, "supporting_evidence_indices": []},
                ]},
                {"input_tokens": 10, "output_tokens": 5},
            )
            verdict = llm_checker.check("What's the dose?", reasoned, "")

        self.assertEqual(verdict["verdict"], "pass")
        self.assertEqual(verdict["unsupported"], [])

    def test_clinical_claim_with_no_evidence_still_flagged_unsupported(self):
        """meta_commentary doesn't become a blanket excuse — a real
        clinical claim with an empty evidence list is still caught."""
        reasoned = ReasonedAnswer(
            text="Take 600mg of ashwagandha daily for this condition.",
            usage={"input_tokens": 0, "output_tokens": 0},
            citations=[_citation("Some unrelated passage.")],
        )
        with patch("app.reasoning.llm_checker.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"judgments": [
                    {"sentence_index": 0, "meta_commentary": False, "supporting_evidence_indices": []},
                ]},
                {"input_tokens": 10, "output_tokens": 5},
            )
            verdict = llm_checker.check("What's the dose?", reasoned, "")

        self.assertEqual(verdict["verdict"], "weak")
        self.assertEqual(verdict["unsupported"], ["Take 600mg of ashwagandha daily for this condition."])

    def test_missing_meta_commentary_field_defaults_to_non_meta(self):
        """A model response that omits the new field entirely (e.g. an
        older cached response, or a model that ignores the schema hint)
        must fail closed, not be silently treated as exempt."""
        reasoned = ReasonedAnswer(
            text="A new unsupported fact.",
            usage={"input_tokens": 0, "output_tokens": 0},
            citations=[_citation("Unrelated passage.")],
        )
        with patch("app.reasoning.llm_checker.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"judgments": [{"sentence_index": 0, "supporting_evidence_indices": []}]},
                {"input_tokens": 10, "output_tokens": 5},
            )
            verdict = llm_checker.check("Q", reasoned, "")

        self.assertEqual(verdict["verdict"], "weak")


if __name__ == "__main__":
    unittest.main()

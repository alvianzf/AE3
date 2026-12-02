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


class SurgicalReviseAndRetryTests(unittest.TestCase):
    def test_revise_unsupported_fast_uses_checker_role_with_no_thinking(self):
        from app.clients.llm_client import NO_THINKING, Role
        from app.patient.context import PatientContext
        from app.reasoning import reasoner
        from app.retrieval.traversal import TraversalResult

        patient = PatientContext(client_id="c1", name="Test", dob=None, country=None)
        trav = TraversalResult(
            accumulated=[_citation("Ferritin is 18 ng/mL.")],
            path_log=[], depth_reached=0, stopped_reason="general_lookup",
        )
        with patch("app.reasoning.reasoner.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_text.return_value = (
                "Ferritin is 18 ng/mL [1].",
                {"input_tokens": 20, "output_tokens": 8},
            )
            revised = reasoner.revise_unsupported_fast(
                "Ferritin is 18 ng/mL [1]. Invented claim.",
                patient, trav, ["Invented claim."],
            )

        mocked_get_client.assert_called_once_with(Role.CHECKER)
        call_kwargs = mocked_get_client.return_value.chat_text.call_args.kwargs
        self.assertEqual(call_kwargs.get("extra_body"), NO_THINKING)
        self.assertEqual(revised.text, "Ferritin is 18 ng/mL [1].")

    def test_chat_json_disables_sdk_retry_for_its_own_call_only(self):
        """Found live, 2026-12-02: SDK default max_retries=2 multiplied
        chat_json()'s own 2-attempt loop into 6x the per-call timeout.
        Fixed once at the client level (max_retries=0 in the constructor),
        which also silently disabled the SDK's retry for chat_text/
        chat_text_stream — neither has a retry loop of its own, and the
        Reasoner's one-shot streaming answer depends on the SDK's retry
        to survive a transient blip. Found live again, same day: a
        Consult request failed outright with "The AI service is
        temporarily unavailable" where it previously would have silently
        retried and succeeded. Fix: scope max_retries=0 to chat_json()'s
        own call only, leave the client-level default alone."""
        from app.clients.anthropic_client import AnthropicLLMClient
        from app.clients.llm_client import LLMClient, Role

        schema = {"type": "object", "properties": {}, "additionalProperties": False, "required": []}

        with patch("app.clients.llm_client.OpenAI") as mock_openai, \
                patch("app.clients.llm_client.LLMClient._check_budget"):
            client = LLMClient(Role.ANSWER_ENGINE)
            self.assertNotIn("max_retries", mock_openai.call_args.kwargs)
            try:
                client.chat_json("sys", "prompt", schema)
            except Exception:
                pass  # the mocked response isn't real JSON — only with_options' call matters here
            with_options_kwargs = mock_openai.return_value.with_options.call_args.kwargs
            self.assertEqual(with_options_kwargs.get("max_retries"), 0)

        with patch("app.clients.anthropic_client.Anthropic") as mock_anthropic:
            anthropic_client = AnthropicLLMClient(Role.ANSWER_ENGINE, "claude-haiku-4-5-20251001")
            self.assertNotIn("max_retries", mock_anthropic.call_args.kwargs)
            try:
                anthropic_client.chat_json("sys", "prompt", schema)
            except Exception:
                pass
            with_options_kwargs = mock_anthropic.return_value.with_options.call_args.kwargs
            self.assertEqual(with_options_kwargs.get("max_retries"), 0)

    def test_checker_filters_to_only_cited_chunks_when_citations_present(self):
        reasoned = ReasonedAnswer(
            text="Ferritin is 18 ng/mL [2].",
            usage={"input_tokens": 0, "output_tokens": 0},
            citations=[
                _citation("UNCITED CHUNK 1"),
                _citation("CITED CHUNK 2"),
                _citation("UNCITED CHUNK 3"),
            ],
        )
        with patch("app.reasoning.llm_checker.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"judgments": [{"sentence_index": 0, "meta_commentary": False, "supporting_evidence_indices": [0]}]},
                {"input_tokens": 5, "output_tokens": 2},
            )
            verdict = llm_checker.check("Ferritin?", reasoned, "")

        prompt_sent = mocked_get_client.return_value.chat_json.call_args[0][1]
        self.assertIn("CITED CHUNK 2", prompt_sent)
        self.assertNotIn("UNCITED CHUNK 1", prompt_sent)
        self.assertNotIn("UNCITED CHUNK 3", prompt_sent)
        self.assertEqual(verdict["verdict"], "pass")

    def test_sentences_skips_markdown_table_separators(self):
        text = (
            "| Marker | Value | Reference |\n"
            "| --- | :---: | ---: |\n"
            "| Ferritin | 18 | 30-150 |\n"
        )
        sents = llm_checker._sentences(text)
        self.assertEqual(len(sents), 2)
        self.assertNotIn("---", sents[1])

    def test_checker_preserves_patient_context_beyond_12k(self):
        long_patient = ("x" * 13_000) + "\nFerritin 18 ng/mL (ref 30-150)"
        reasoned = ReasonedAnswer(
            text="Ferritin is 18 ng/mL.",
            usage={"input_tokens": 0, "output_tokens": 0},
            citations=[],
        )
        with patch("app.reasoning.llm_checker.get_client") as mocked_get_client:
            mocked_get_client.return_value.chat_json.return_value = (
                {"judgments": [{"sentence_index": 0, "meta_commentary": False, "supporting_evidence_indices": [0]}]},
                {"input_tokens": 5, "output_tokens": 2},
            )
            llm_checker.check("Ferritin?", reasoned, long_patient)
        prompt_sent = mocked_get_client.return_value.chat_json.call_args[0][1]
        self.assertIn("Ferritin 18 ng/mL (ref 30-150)", prompt_sent)


if __name__ == "__main__":
    unittest.main()

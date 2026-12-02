import unittest
from unittest.mock import MagicMock, patch

from app.reasoning import reasoner, turbo
from app.retrieval.traversal import TraversalResult


def _traversal(accumulated=None) -> TraversalResult:
    return TraversalResult(
        accumulated=accumulated or [], path_log=[], depth_reached=0,
        stopped_reason="general_lookup", usage={"input_tokens": 0, "output_tokens": 0},
    )


class ReasonerThinkingEnabledTests(unittest.TestCase):
    """Found live, 2026-11-30, researching why answers sometimes read as
    reciting evidence rather than reasoning about it: every Role.REASONER
    free-text call passed extra_body=_NO_THINKING, inherited from a
    Kimi-K3-era cost decision (specs, 2026-09-14). On the "anthropic"
    provider, app/clients/anthropic_client.py already ignores extra_body
    for Role.REASONER and leaves thinking at its adaptive default — but
    passing the Nebius-shaped disable dict here still blocks it from ever
    being honored if Nebius's REASONER_MODEL is ever pointed at a
    thinking-capable checkpoint. Every Role.REASONER free-text call (the
    ones that actually synthesize an answer, not a format-bound
    structured-output call) must not pass it, on either provider."""

    def _assert_no_thinking_disable(self, mocked_client, method_name: str):
        call = getattr(mocked_client, method_name).call_args
        self.assertNotIn("extra_body", call.kwargs)

    def test_answer_passes_no_extra_body(self):
        fake_client = MagicMock()
        fake_client.chat_text.return_value = ("text", {"input_tokens": 1, "output_tokens": 1})
        with patch("app.reasoning.reasoner.get_client", return_value=fake_client):
            reasoner.answer("q", _patient(), _traversal())
        self._assert_no_thinking_disable(fake_client, "chat_text")

    def test_answer_streaming_passes_no_extra_body(self):
        fake_client = MagicMock()
        fake_client.chat_text_stream.return_value = iter([
            ("delta", "hi"), ("done", {"input_tokens": 1, "output_tokens": 1}),
        ])
        with patch("app.reasoning.reasoner.get_client", return_value=fake_client):
            list(reasoner.answer_streaming("q", _patient(), _traversal()))
        self._assert_no_thinking_disable(fake_client, "chat_text_stream")

    def test_answer_streaming_disables_thinking_when_requested(self):
        fake_client = MagicMock()
        fake_client.chat_text_stream.return_value = iter([
            ("delta", "hi"), ("done", {"input_tokens": 1, "output_tokens": 1}),
        ])
        with patch("app.reasoning.reasoner.get_client", return_value=fake_client):
            list(reasoner.answer_streaming("q", _patient(), _traversal(), allow_thinking=False))
        call = getattr(fake_client, "chat_text_stream").call_args
        self.assertIn("extra_body", call.kwargs)
        self.assertEqual(call.kwargs["extra_body"].get("reasoning_effort"), "minimal")

    def test_library_answer_streaming_passes_no_extra_body(self):
        fake_client = MagicMock()
        fake_client.chat_text_stream.return_value = iter([
            ("delta", "hi"), ("done", {"input_tokens": 1, "output_tokens": 1}),
        ])
        with patch("app.reasoning.reasoner.get_client", return_value=fake_client):
            list(reasoner.library_answer_streaming("q", _traversal()))
        self._assert_no_thinking_disable(fake_client, "chat_text_stream")

    def test_generate_session_document_minimizes_thinking(self):
        fake_client = MagicMock()
        fake_client.chat_text.return_value = ("text", {"input_tokens": 1, "output_tokens": 1})
        with patch("app.reasoning.reasoner.get_client", return_value=fake_client):
            reasoner.generate_session_document("clinician_note", turns=[])
        call = getattr(fake_client, "chat_text").call_args
        self.assertIn("extra_body", call.kwargs)
        self.assertEqual(call.kwargs["extra_body"].get("reasoning_effort"), "minimal")

    def test_turbo_draft_streaming_passes_no_extra_body(self):
        fake_client = MagicMock()
        fake_client.chat_text_stream.return_value = iter([
            ("delta", "hi"), ("done", {"input_tokens": 1, "output_tokens": 1}),
        ])
        with patch("app.reasoning.turbo.get_client", return_value=fake_client):
            list(turbo.draft_answer_streaming("q", _patient(), titles=[]))
        self._assert_no_thinking_disable(fake_client, "chat_text_stream")


def _patient():
    from app.patient.context import PatientContext
    return PatientContext(client_id="c1", name="Test Client", dob=None, country=None)


if __name__ == "__main__":
    unittest.main()

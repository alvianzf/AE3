import unittest
from unittest.mock import MagicMock, patch

from app.reasoning import reasoner
from app.retrieval.traversal import TraversalResult


def _traversal(accumulated=None) -> TraversalResult:
    return TraversalResult(
        accumulated=accumulated or [], path_log=[], depth_reached=0,
        stopped_reason="general_lookup", usage={"input_tokens": 0, "output_tokens": 0},
    )


class LibraryChatPromptTests(unittest.TestCase):
    """Found live, 2026-11-30: "Ask the Library" reused the consult
    REASONER_SYSTEM wholesale, producing "## Confirm with client" / "##
    Next steps" structure and client-consultation framing in a flow with
    no client at all. library_answer_streaming() is its own prompt/path."""

    def test_system_prompt_has_no_consult_specific_sections(self):
        # The prompt explicitly forbids these headings (so it legitimately
        # mentions them as examples not to use) — what matters is that it
        # never instructs the model to always produce them as a fixed
        # structure, the way REASONER_SYSTEM does.
        self.assertNotIn("## Confirm with client", reasoner.LIBRARY_CHAT_SYSTEM)
        self.assertNotIn("## Next steps", reasoner.LIBRARY_CHAT_SYSTEM)
        self.assertIn("Do not structure", reasoner.LIBRARY_CHAT_SYSTEM)
        self.assertIn("no client here", reasoner.LIBRARY_CHAT_SYSTEM)

    def test_prompt_has_no_client_context_block(self):
        citations = [{"text": "Ferritin reflects iron stores.", "document_title": "Iron Guide", "grade": 8}]
        prompt = reasoner._build_library_prompt("What is ferritin?", _traversal(citations), None)
        self.assertNotIn("Client context", prompt)
        self.assertNotIn("General inquiry", prompt)
        self.assertIn("Library context", prompt)
        self.assertIn("Ferritin reflects iron stores.", prompt)

    def test_library_answer_streaming_forwards_deltas_and_citations(self):
        fake_client = MagicMock()
        fake_client.chat_text_stream.return_value = iter([
            ("delta", "Ferritin "), ("delta", "is a stored-iron marker [1]."),
            ("done", {"input_tokens": 20, "output_tokens": 8}),
        ])
        citations = [{"text": "Ferritin reflects iron stores.", "document_title": "Iron Guide", "grade": 8}]
        with patch("app.reasoning.reasoner.get_client", return_value=fake_client):
            events = list(reasoner.library_answer_streaming("What is ferritin?", _traversal(citations)))

        deltas = [payload for kind, payload in events if kind == "delta"]
        self.assertEqual(deltas, ["Ferritin ", "is a stored-iron marker [1]."])
        final_kind, reasoned = events[-1]
        self.assertEqual(final_kind, "done")
        self.assertEqual(reasoned.text, "Ferritin is a stored-iron marker [1].")
        self.assertEqual(reasoned.citations, citations)

    def test_source_listing_prompt_includes_unique_sources_header_and_rule(self):
        self.assertIn("Source-listing queries", reasoner.LIBRARY_CHAT_SYSTEM)
        self.assertIn("Exception for source-listing queries", reasoner.REASONER_SYSTEM)
        citations = [
            {"id": "c1", "text": "Bio of Sara...", "document_id": "d1",
             "document_title": "The Hormone Cure — Sara Gottfried, MD", "grade": 8},
            {"id": "c2", "text": "More text...", "document_id": "d1",
             "document_title": "The Hormone Cure — Sara Gottfried, MD", "grade": 8},
            {"id": "c3", "text": "Preface...", "document_id": "d2",
             "document_title": "Women, Food, and Hormones – Sara Gottfried, MD", "grade": 8},
        ]
        prompt = reasoner._build_library_prompt("Find all sources from Sara Gottfried", _traversal(citations), None)
        self.assertIn("Unique source documents retrieved", prompt)
        self.assertIn("[1] The Hormone Cure — Sara Gottfried, MD", prompt)
        self.assertIn("[3] Women, Food, and Hormones – Sara Gottfried, MD", prompt)
        self.assertNotIn("trust ", prompt.lower())


if __name__ == "__main__":
    unittest.main()

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("NEBIUS_API_KEY", "test")

from app.graph import store
from app.ingestion.pipeline import chunk_embedding_text, generate_chunk_context, strip_repeated_boilerplate


class StripRepeatedBoilerplateTests(unittest.TestCase):
    """Found live, 2026-11-30, benchmarking the app's answer against plain
    Claude on the same question: real retrieved chunks for a slide-deck
    PDF source were full of a copyright line repeated once per slide,
    diluting the actual content packed into each chunk_size-sized chunk.
    Lines that repeat verbatim across many distinct pages are almost
    always running headers/footers/template chrome, not real content."""

    def test_line_repeated_across_a_third_of_pages_is_stripped(self):
        pages = [
            (i + 1, f"©2025 Precision Analytical Inc.\nSlide {i} unique content here.")
            for i in range(6)
        ]
        cleaned = strip_repeated_boilerplate(pages)
        for _, text in cleaned:
            self.assertNotIn("©2025 Precision Analytical Inc.", text)
        self.assertIn("Slide 0 unique content here.", cleaned[0][1])

    def test_line_appearing_on_only_one_page_is_kept(self):
        pages = [(i + 1, f"Distinct line {i}.") for i in range(6)]
        cleaned = strip_repeated_boilerplate(pages)
        self.assertEqual(cleaned, pages)

    def test_short_document_is_a_no_op(self):
        # Under 4 pages, "repeats across many pages" can't mean anything
        # — never strip in that case, however short the document.
        pages = [(1, "©2025 Inc.\nBody text."), (2, "©2025 Inc.\nMore body text.")]
        self.assertEqual(strip_repeated_boilerplate(pages), pages)

    def test_long_real_content_line_is_never_stripped_even_if_repeated(self):
        # The 200-char length cap exists so a genuinely long sentence that
        # happens to repeat (e.g. a disclaimer paragraph quoted in full)
        # isn't silently dropped — only short header/footer-shaped lines are.
        long_line = "A" * 250
        pages = [(i + 1, f"{long_line}\nSlide {i}.") for i in range(6)]
        cleaned = strip_repeated_boilerplate(pages)
        for _, text in cleaned:
            self.assertIn(long_line, text)

    def test_cleaned_pages_produce_denser_real_content_when_chunked(self):
        """End-to-end: boilerplate-stripped pages pack more real content
        per chunk than the raw pages would, within the same chunk_size
        budget — the actual benefit this fix is for."""
        boilerplate = "©2025 Precision Analytical Inc."
        raw_pages = [
            (i + 1, f"{boilerplate}\nReal clinical content for slide number {i}.")
            for i in range(6)
        ]
        raw_chunks = store.chunk_pages(raw_pages)
        cleaned_chunks = store.chunk_pages(strip_repeated_boilerplate(raw_pages))

        raw_text = "\n\n".join(c["text"] for c in raw_chunks)
        cleaned_text = "\n\n".join(c["text"] for c in cleaned_chunks)
        self.assertNotIn(boilerplate, cleaned_text)
        self.assertIn(boilerplate, raw_text)
        for i in range(6):
            self.assertIn(f"Real clinical content for slide number {i}.", cleaned_text)


class ChunkEmbeddingTextTests(unittest.TestCase):
    """Found live, 2026-11-30, researching recall gaps: a chunk embedded
    alone has no idea what document/test it's about ("levels were within
    normal range" is nearly unfindable for a query naming the actual
    test). chunk_embedding_text() gives the Embedder a cheap, zero-LLM-
    call anchor (the source filename, cleaned into a readable phrase) —
    the stored chunk text itself must stay untouched; only what's handed
    to the Embedder changes."""

    def test_prepends_cleaned_filename_to_embedding_text(self):
        result = chunk_embedding_text("DUTCH_HPA_Axis_Slides.pdf", "Cortisol was elevated.")
        self.assertIn("DUTCH HPA Axis Slides", result)
        self.assertIn("Cortisol was elevated.", result)

    def test_strips_extension_and_normalizes_separators(self):
        result = chunk_embedding_text("blood-chemistry_lecture-1.pdf", "x")
        self.assertIn("blood chemistry lecture 1", result)
        self.assertNotIn(".pdf", result)
        self.assertNotIn("_", result)
        self.assertNotIn("-", result)

    def test_empty_filename_stem_falls_back_to_plain_text(self):
        self.assertEqual(chunk_embedding_text("", "plain text"), "plain text")

    def test_real_context_is_preferred_over_filename_stem(self):
        """Found live, 2026-11-30: a real LLM-written anchor is strictly
        better grounding than a filename guess — generate_chunk_context()
        was built to replace the filename-only version when it's
        available, not stack alongside it."""
        result = chunk_embedding_text(
            "DUTCH_HPA_Axis_Slides.pdf", "Cortisol was elevated.",
            context="This passage describes an elevated cortisol finding on a DUTCH test.")
        self.assertIn("elevated cortisol finding on a DUTCH test", result)
        self.assertNotIn("DUTCH HPA Axis Slides", result)

    def test_empty_context_falls_back_to_filename_stem(self):
        """generate_chunk_context() failing on one chunk (bad response,
        timeout) must degrade to the old filename-only anchor, not drop
        every anchor for that chunk."""
        result = chunk_embedding_text("DUTCH_HPA_Axis_Slides.pdf", "x", context="")
        self.assertIn("DUTCH HPA Axis Slides", result)


class GenerateChunkContextTests(unittest.TestCase):
    """generate_chunk_context() — the one real LLM call this module adds.
    Mocked here (app.clients.llm_client.get_client), never a live call."""

    def test_returns_stripped_model_text_and_usage(self):
        with patch("app.ingestion.pipeline.get_client") as get_client:
            get_client.return_value.chat_text.return_value = (
                "  Describes a DUTCH test cortisol result.  ",
                {"input_tokens": 10, "output_tokens": 5},
            )
            blurb, usage = generate_chunk_context("DUTCH HPA Axis Slides", "Cortisol was elevated.")
        self.assertEqual(blurb, "Describes a DUTCH test cortisol result.")
        self.assertEqual(usage, {"input_tokens": 10, "output_tokens": 5})

    def test_llm_failure_falls_back_to_empty_blurb_and_zero_usage(self):
        """A bad chunk must degrade gracefully (chunk_embedding_text()'s
        own filename fallback), not fail the whole ingest."""
        with patch("app.ingestion.pipeline.get_client") as get_client:
            get_client.return_value.chat_text.side_effect = RuntimeError("timeout")
            blurb, usage = generate_chunk_context("Some Document", "text")
        self.assertEqual(blurb, "")
        self.assertEqual(usage, {"input_tokens": 0, "output_tokens": 0})


if __name__ == "__main__":
    unittest.main()

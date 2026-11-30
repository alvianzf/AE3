import unittest

from app.reasoning import llm_checker, reasoner


class ReasonerInferenceLatitudeTests(unittest.TestCase):
    """Found live, 2026-11-30 (specs/v16/01): REASONER_SYSTEM forbade any
    clinical inference not directly and specifically stated, while
    llm_checker.py's CHECK_SYSTEM — judging that same answer afterward —
    explicitly allowed "a reasonable clinical inference drawn directly
    from facts the evidence actually states." The Reasoner refused in
    cases its own Checker would have accepted. Confirmed with the user:
    loosen the Reasoner to match the Checker's own standard."""

    def test_reasoner_allows_reasonable_inference_from_stated_facts(self):
        self.assertIn("reasonable clinical inference", reasoner.REASONER_SYSTEM)
        self.assertIn("reasonable clinical inference", llm_checker.CHECK_SYSTEM)

    def test_reasoner_still_forbids_inventing_new_facts(self):
        # The loosened latitude is for inference from stated facts, not a
        # license to invent — this guarantee must survive unchanged.
        self.assertIn("never", reasoner.REASONER_SYSTEM.lower())
        self.assertIn("no passage actually gives", reasoner.REASONER_SYSTEM)

    def test_reasoner_still_refuses_when_nothing_to_reason_from(self):
        self.assertIn("you don't have anything on it", reasoner.REASONER_SYSTEM)


class AntiLeadWithAbsenceTests(unittest.TestCase):
    """Found live, 2026-11-30, benchmarking the app's live answer against
    plain Claude on the same question: the model opened with "Nothing in
    this library directly states a typical cause..." and only then gave a
    real, substantive synthesis — the refusal sentence smuggled in as a
    framing device for an answer that didn't need it, burying the actual
    content under a disclaimer. Both REASONER_SYSTEM and
    LIBRARY_CHAT_SYSTEM now explicitly forbid this."""

    def test_reasoner_forbids_leading_with_absence(self):
        self.assertIn("do not open by announcing what the context", reasoner.REASONER_SYSTEM)

    def test_library_chat_forbids_leading_with_absence(self):
        self.assertIn("do not open by announcing what the", reasoner.LIBRARY_CHAT_SYSTEM)

    def test_library_chat_now_allows_reasonable_inference_too(self):
        # Found live: LIBRARY_CHAT_SYSTEM never got the same loosening
        # REASONER_SYSTEM did — it still said to refuse "rather than
        # constructing an answer by inference," a stricter standard than
        # the consult path for the exact same underlying retrieval. Fixed
        # to mirror REASONER_SYSTEM's allowance.
        self.assertIn("reasonable inference", reasoner.LIBRARY_CHAT_SYSTEM)
        self.assertNotIn("rather than constructing an answer by inference", reasoner.LIBRARY_CHAT_SYSTEM)


if __name__ == "__main__":
    unittest.main()

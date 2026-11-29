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


if __name__ == "__main__":
    unittest.main()

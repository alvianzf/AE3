"""Functional-medicine practitioner RAG evaluation & regression harness.

Encodes the core question archetypes functional medicine practitioners ask in
Consult and Ask the Library, along with the retrieval, prompt-routing, and
output-quality contracts each category requires.
"""
import unittest
from unittest.mock import patch

from app.patient.context import PatientContext
from app.reasoning import reasoner
from app.retrieval import general_lookup
from app.retrieval.pgvector_store import (
    _extract_title_tokens,
    _score_title_match,
    is_source_listing_query,
)
from app.retrieval.traversal import TraversalResult


PRACTITIONER_EVAL_CASES = [
    {
        "category": "source_discovery",
        "question": "Find all sources from Sara Gottfried",
        "expect_listing": True,
        "expected_output": "Every matching source title with inline [n] citation, never an author bio or trust score.",
    },
    {
        "category": "source_discovery_fuzzy",
        "question": "Do we have anything by Dr. Sara Gotfrid?",
        "expect_listing": True,
        "expected_output": "Fuzzy title/author match surfaces both Sara Gottfried titles despite honorific and typo.",
    },
    {
        "category": "lab_biomarker_interpretation",
        "question": "How do I interpret elevated 16-OH-E1 with low 2-OH-E1 on a DUTCH test?",
        "expect_listing": False,
        "expected_output": "Estrogen metabolism pathway interpretation, Phase I/II mechanisms, confirmatory markers, actionable levers [n].",
    },
    {
        "category": "differential_root_cause",
        "question": "What are the functional root causes of luteal phase defect and low progesterone?",
        "expect_listing": False,
        "expected_output": "Root-cause breakdown (HPA axis/cortisol, anovulation, thyroid, insulin resistance) cited inline [n].",
    },
    {
        "category": "protocol_dosing_safety",
        "question": "What is the dosing for vitex vs bioidentical progesterone, and any contraindications with SSRIs?",
        "expect_listing": False,
        "expected_output": "Evidence-based dosing/timing, contraindications/interactions, and trust-weighted source synthesis [n].",
    },
    {
        "category": "patient_consult_synthesis",
        "question": "Given ferritin 18 ng/mL, TSH 3.9, and heavy menstrual bleeding, what should I prioritize first?",
        "expect_listing": False,
        "expected_output": "Connects client biomarkers to library evidence [n], separates known vs confirm-with-client, concrete next steps.",
    },
]


class PractitionerRagEvalTests(unittest.TestCase):
    def test_all_eval_cases_route_correctly(self):
        for case in PRACTITIONER_EVAL_CASES:
            self.assertEqual(
                is_source_listing_query(case["question"]),
                case["expect_listing"],
                f"Routing mismatch for {case['category']}: {case['question']!r}",
            )

    def test_system_prompts_enforce_practitioner_utility_and_listing_rules(self):
        for sys_prompt in (reasoner.REASONER_SYSTEM, reasoner.LIBRARY_CHAT_SYSTEM):
            self.assertIn("source-listing queries", sys_prompt.lower())
            self.assertIn("contraindications", sys_prompt.lower())
            self.assertIn("dosing", sys_prompt.lower())
            self.assertIn("[n]", sys_prompt)

    def test_multi_token_author_match_ranks_above_single_token_false_positive(self):
        tokens = _extract_title_tokens("Find all sources from Sara Gottfried")
        self.assertEqual(tokens, ["sara", "gottfried"])
        sara_book = _score_title_match(tokens, "Women, Food, and Hormones – Sara Gottfried, MD")
        sara_patient_case = _score_title_match(
            tokens,
            "Supporting Fertility & Intergenerational Health: An Integrated Case Study (Sara, Age 34)",
        )
        self.assertGreaterEqual(sara_book, 1.4)
        self.assertLess(sara_patient_case, 1.4)

    def test_consult_prompt_includes_patient_biomarkers_and_clinical_structure(self):
        patient = PatientContext(
            client_id="c1",
            name="Jane Doe",
            dob="1988-04-12",
            country="US",
            recent_labs=[{"content": "Ferritin 18 ng/mL (low), TSH 3.9 mIU/L", "date": "2026-11-01"}],
        )
        traversal = TraversalResult(
            accumulated=[
                {
                    "id": "k1",
                    "text": "Optimal ferritin for menstruating women is 50-100 ng/mL; iron deficiency impairs TPO.",
                    "document_id": "d1",
                    "document_title": "Functional Thyroid & Iron Manual",
                    "grade": 9,
                    "page_start": 42,
                    "page_end": 43,
                }
            ],
            path_log=[],
            depth_reached=0,
            stopped_reason="general_lookup",
            usage={"input_tokens": 0, "output_tokens": 0},
        )
        prompt = reasoner._build_answer_prompt(
            "Given ferritin 18 ng/mL, TSH 3.9, and heavy menstrual bleeding, what should I prioritize first?",
            patient,
            traversal,
            unsupported=None,
            pattern_context=None,
        )
        self.assertIn("Ferritin 18 ng/mL", prompt)
        self.assertIn("Functional Thyroid & Iron Manual", prompt)
        self.assertNotIn("trust 9/10", prompt)

    def test_source_discovery_preserves_all_books_and_builds_index_header(self):
        books = [
            {
                "id": "b1_c1", "text": "About Sara Gottfried...",
                "document_id": "b1", "document_title": "The Hormone Cure — Sara Gottfried, MD",
                "grade": 8, "score": 1.0, "page_start": 1, "page_end": 2,
            },
            {
                "id": "b2_c1", "text": "About Women, Food, and Hormones...",
                "document_id": "b2", "document_title": "Women, Food, and Hormones – Sara Gottfried, MD",
                "grade": 8, "score": 1.0, "page_start": 1, "page_end": 2,
            },
        ]
        with patch("app.retrieval.general_lookup.decompose_query",
                   return_value=(["Sara Gottfried"], {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup._search_one",
                  return_value=([], {"input_tokens": 0, "output_tokens": 0})), \
            patch("app.retrieval.general_lookup.search_titles", return_value=books), \
            patch("app.retrieval.general_lookup.rerank",
                  return_value=([books[0]], {"input_tokens": 0, "output_tokens": 0})):
            res = general_lookup.lookup(
                "Find all sources from Sara Gottfried",
                PatientContext(client_id="", name="", dob="", country=""),
                min_grade=1,
            )

        self.assertEqual({c["document_id"] for c in res.accumulated}, {"b1", "b2"})
        prompt = reasoner._build_library_prompt("Find all sources from Sara Gottfried", res, None)
        self.assertIn("The Hormone Cure — Sara Gottfried, MD", prompt)
        self.assertIn("Women, Food, and Hormones – Sara Gottfried, MD", prompt)


if __name__ == "__main__":
    unittest.main()

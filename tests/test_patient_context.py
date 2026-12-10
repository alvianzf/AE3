import unittest
from unittest.mock import patch

from app.main import _looks_like_lab_result
from app.patient.context import (
    PatientContext,
    get_patient_context,
    load_relevant_documents,
)


class PatientContextTests(unittest.TestCase):
    def test_get_patient_context_includes_all_labs_questionnaire_and_clinical_state(self):
        entries = [
            {"kind": "lab", "content": f"Marker {i}: {i} mg/dL", "created_at": "2026-12-01T10:00:00Z"}
            for i in range(15)
        ]
        client = {
            "id": "c1",
            "name": "Jane Doe",
            "dob": "1985-01-01",
            "country": "US",
            "entries": entries,
        }
        lab_state = [
            {
                "display_label": "WBC",
                "value": "4.29",
                "unit": "10^9/l",
                "reference_range": "3.80-10.70",
                "flag": "normal",
                "trend": "single",
            }
        ]
        long_answer = "A" * 15000
        with patch("app.patient.context.vault.get_client", return_value=client), \
             patch("app.patient.context.vault.get_questionnaire_response", return_value={"answers": {"History": long_answer}}), \
             patch("app.patient.context.vault.list_uploaded_files", return_value=[
                 {"id": "f1", "original_name": "cbc.pdf", "extraction_status": "done"}
             ]), \
             patch("app.patient.context.vault.get_clinical_state", return_value=lab_state):
            ctx = get_patient_context("p1", "c1")

        self.assertIsNotNone(ctx)
        self.assertEqual(len(ctx.recent_labs), 15)
        self.assertEqual(len(ctx.lab_state), 1)
        text = ctx.as_query_text()
        self.assertIn("Marker 0: 0 mg/dL", text)
        self.assertIn("Marker 14: 14 mg/dL", text)
        self.assertIn(long_answer, text)
        self.assertIn("Current lab markers: WBC: 4.29 10^9/l (ref 3.80-10.70) [normal]", text)

    def test_load_relevant_documents_includes_all_files_in_full_regardless_of_size(self):
        ctx = PatientContext(
            client_id="c1",
            name="Jane Doe",
            dob=None,
            country=None,
            uploaded_document_names=["lab.pdf", "genetics.pdf", "cbc.pdf"],
        )
        lab_text = "LAB PANEL\nTSH 3.9 mIU/L\nFerritin 12 ng/mL"
        big_text = "G" * 80000
        cbc_text = "WBC 4.29 10^9/l\nRBC 4.02 10^12/l"
        files = [
            {
                "id": "f_lab",
                "original_name": "lab.pdf",
                "extraction_status": "done",
                "category": "lab",
                "extracted_text": lab_text,
            },
            {
                "id": "f_big",
                "original_name": "genetics.pdf",
                "extraction_status": "done",
                "category": "document",
                "extracted_text": big_text,
            },
            {
                "id": "f_cbc",
                "original_name": "cbc.pdf",
                "extraction_status": "done",
                "category": "lab",
                "extracted_text": cbc_text,
            },
        ]
        with patch("app.patient.context.vault.list_uploaded_files", return_value=files), \
             patch("app.patient.context.vault.search_client_documents") as m_search:
            load_relevant_documents(ctx, "p1", "review everything", query_embedding=None)

        m_search.assert_not_called()
        self.assertEqual([d["name"] for d in ctx.uploaded_documents], ["lab.pdf", "genetics.pdf", "cbc.pdf"])
        self.assertEqual(ctx.uploaded_documents[0]["text"], lab_text)
        self.assertEqual(ctx.uploaded_documents[1]["text"], big_text)
        self.assertEqual(ctx.uploaded_documents[2]["text"], cbc_text)
        rendered = ctx.as_query_text()
        self.assertIn(lab_text, rendered)
        self.assertIn(big_text, rendered)
        self.assertIn(cbc_text, rendered)

    def test_looks_like_lab_result_detects_cbc_panel(self):
        cbc = (
            "SURNAME HORNITSCHEK NAME Miroslava TEST DATE 21.05.2026\n"
            "Complete Blood Count (CBC)\n"
            "Test name Result Unit Normal Range\n"
            "WBC 4.29 10^9/l 3.80-10.70\n"
        )
        self.assertTrue(_looks_like_lab_result(cbc))


if __name__ == "__main__":
    unittest.main()

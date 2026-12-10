import asyncio
import io
import unittest
from unittest.mock import MagicMock, patch

from fastapi import BackgroundTasks, UploadFile

from app.main import _classify_consult_upload, _looks_like_lab_result, me_consult_upload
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

    def test_load_relevant_documents_dedupes_and_includes_full_text_within_budget(self):
        ctx = PatientContext(
            client_id="c1",
            name="Jane Doe",
            dob=None,
            country=None,
            uploaded_document_names=["lab.pdf", "cbc.pdf"],
        )
        lab_text = "LAB PANEL\nTSH 3.9 mIU/L\nFerritin 12 ng/mL"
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
                "id": "f_lab_dup",
                "original_name": "lab.pdf",
                "extraction_status": "done",
                "category": "lab",
                "extracted_text": lab_text,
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
        self.assertEqual([d["name"] for d in ctx.uploaded_documents], ["lab.pdf", "cbc.pdf"])
        self.assertEqual(ctx.uploaded_documents[0]["text"], lab_text)
        self.assertEqual(ctx.uploaded_documents[1]["text"], cbc_text)
        rendered = ctx.as_query_text()
        self.assertIn(lab_text, rendered)
        self.assertIn(cbc_text, rendered)

    def test_load_relevant_documents_over_budget_prioritizes_labs_and_summarizes_rest(self):
        ctx = PatientContext(
            client_id="c1",
            name="Jane Doe",
            dob=None,
            country=None,
            uploaded_document_names=["lab.pdf", "genetics.pdf"],
        )
        lab_text = "LAB PANEL\nTSH 3.9 mIU/L"
        big_text = "G" * 70000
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
                "ai_summary": "Genetics methylation summary.",
                "extracted_text": big_text,
            },
        ]
        hits = [{"file_id": "f_big", "file_name": "genetics.pdf", "text": "COMT Val158Met"}]
        with patch("app.patient.context.vault.list_uploaded_files", return_value=files), \
             patch("app.patient.context.vault.search_client_documents", return_value=hits):
            load_relevant_documents(ctx, "p1", "review everything", query_embedding=[0.1, 0.2])

        self.assertEqual([d["name"] for d in ctx.uploaded_documents], ["lab.pdf", "genetics.pdf"])
        self.assertEqual(ctx.uploaded_documents[0]["text"], lab_text)
        self.assertEqual(ctx.uploaded_documents[1]["text"], "COMT Val158Met")

    def test_looks_like_lab_result_detects_cbc_panel(self):
        cbc = (
            "SURNAME HORNITSCHEK NAME Miroslava TEST DATE 21.05.2026\n"
            "Complete Blood Count (CBC)\n"
            "Test name Result Unit Normal Range\n"
            "WBC 4.29 10^9/l 3.80-10.70\n"
        )
        self.assertTrue(_looks_like_lab_result(cbc))

    def test_classify_consult_upload_uses_llm_and_falls_back_to_lab_heuristic(self):
        mock_llm = MagicMock()
        mock_llm.chat_json.return_value = ({"target": "library", "reason": "Review article"}, {})
        with patch("app.main.get_llm_client", return_value=mock_llm):
            target, reason = _classify_consult_upload("paper.txt", "Gut microbiome review paper")
        self.assertEqual(target, "library")
        self.assertEqual(reason, "Review article")

        mock_llm.chat_json.side_effect = RuntimeError("LLM unavailable")
        with patch("app.main.get_llm_client", return_value=mock_llm):
            target2, _ = _classify_consult_upload(
                "labs.txt",
                "Lab Report\nWBC 4.29 10^9/l\nNormal Range 3.80-10.70",
                client_name="Jane Doe",
            )
        self.assertEqual(target2, "client")

    def test_me_consult_upload_routes_client_vs_library(self):
        session = {"id": "p1", "email": "prac@example.com", "role": "practitioner"}
        bg = BackgroundTasks()

        # 1. Client data route
        lab_file = UploadFile(filename="labs.txt", file=io.BytesIO(b"WBC 4.29 10^9/l Normal Range 3.80-10.70"))
        with patch("app.main.vault.get_client", return_value={"id": "c1", "name": "Jane Doe"}), \
             patch("app.main._classify_consult_upload", return_value=("client", "Lab panel")), \
             patch("app.main._save_uploaded_file", return_value={"id": "f1", "original_name": "labs.txt"}) as m_save:
            res_client = asyncio.run(me_consult_upload(lab_file, bg, client_id="c1", session=session))
        self.assertEqual(res_client["target"], "client")
        self.assertEqual(res_client["file"]["id"], "f1")
        m_save.assert_called_once()

        # 2. Library route
        paper_file = UploadFile(filename="thyroid_review.txt", file=io.BytesIO(b"Thyroid physiology textbook chapter."))
        with patch("app.main.vault.get_client", return_value={"id": "c1", "name": "Jane Doe"}), \
             patch("app.main._classify_consult_upload", return_value=("library", "Reference paper")), \
             patch("app.main.core_store.create_staged_source", return_value={"id": "s1"}) as m_stage, \
             patch("app.main.originals.save") as m_orig, \
             patch("app.main._caller_identity", return_value="practitioner:p1"), \
             patch("app.main._promote_staged_async", return_value={"id": "j1", "status": "queued"}) as m_prom:
            res_lib = asyncio.run(me_consult_upload(paper_file, bg, client_id="c1", session=session))
        self.assertEqual(res_lib["target"], "library")
        self.assertEqual(res_lib["job"]["id"], "j1")
        m_stage.assert_called_once()
        m_orig.assert_called_once()
        m_prom.assert_called_once()


if __name__ == "__main__":
    unittest.main()

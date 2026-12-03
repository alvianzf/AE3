import unittest
from unittest.mock import MagicMock, patch

from app.ingestion import ocr


class HybridOcrTests(unittest.TestCase):
    def test_ocr_system_covers_handwriting_and_charts(self):
        self.assertIn("handwritten", ocr.OCR_SYSTEM.lower())
        self.assertIn("charts", ocr.OCR_SYSTEM.lower())
        self.assertIn("dials", ocr.OCR_SYSTEM.lower())

    def test_prefer_local_uses_free_local_ocr_when_sufficient(self):
        long_local = "Serum estradiol 45 pg/mL, progesterone 12 ng/mL, cortisol awakening response normal across morning samples."
        with patch("app.ingestion.ocr._local_ocr_image", return_value=long_local) as m_local, \
             patch("app.ingestion.ocr._vision_ocr_image") as m_vision:
            out = ocr.ocr_image(b"fake-png", "image/png", prefer_local=True)

        self.assertEqual(out, long_local)
        m_local.assert_called_once()
        m_vision.assert_not_called()

    def test_prefer_local_escalates_to_vision_when_local_missing_or_sparse(self):
        with patch("app.ingestion.ocr._local_ocr_image", return_value="82"), \
             patch("app.ingestion.ocr._vision_ocr_image", return_value="Biomarker: 16-OH-E1 4.2 ng/mg") as m_vision:
            out = ocr.ocr_image(b"fake-png", "image/png", prefer_local=True)

        self.assertEqual(out, "Biomarker: 16-OH-E1 4.2 ng/mg")
        m_vision.assert_called_once()

    def test_sparse_or_visual_pages_skips_rich_pages_and_ocrs_watermarked_pages(self):
        rich_page = MagicMock()
        rich_page.get_images.return_value = []
        sparse_page = MagicMock()
        sparse_page.get_images.return_value = [("img1",)]
        sparse_page.get_pixmap.return_value.tobytes.return_value = b"png-bytes"

        fake_doc = MagicMock()
        fake_doc.__iter__.return_value = iter([rich_page, sparse_page])

        existing = [
            (1, "Rich text layer " * 40),
            (2, "Copyright watermark 82 chars"),
        ]
        with patch("fitz.open", return_value=fake_doc), \
             patch("app.ingestion.ocr.ocr_image", return_value="DUTCH 2-OH-E1: 6.1 ng/mg (in range)") as m_ocr:
            result = ocr.ocr_sparse_or_visual_pages(b"%PDF-fake", existing)

        self.assertEqual(result[0], existing[0])
        self.assertIn("Copyright watermark 82 chars", result[1][1])
        self.assertIn("DUTCH 2-OH-E1: 6.1 ng/mg", result[1][1])
        # Page with embedded images must route with prefer_local=False (Vision VLM)
        m_ocr.assert_called_once_with(b"png-bytes", "image/png", prefer_local=False)

    def test_merge_question_with_images_decodes_and_appends_ocr(self):
        import base64
        from app.main import _merge_question_with_images
        data_url = "data:image/png;base64," + base64.b64encode(b"pngdata").decode("ascii")
        with patch("app.ingestion.ocr.ocr_image", return_value="Cortisol 18 ng/mg, 16-OH-E1 elevated") as m_ocr:
            merged = _merge_question_with_images("Interpret this lab", [data_url])
        self.assertIn("Interpret this lab", merged)
        self.assertIn("Cortisol 18 ng/mg, 16-OH-E1 elevated", merged)
        m_ocr.assert_called_once_with(b"pngdata", "image/png", prefer_local=False)


if __name__ == "__main__":
    unittest.main()

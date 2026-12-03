"""Hybrid two-tier OCR for scanned PDFs, handwritten notes, and chart/graph-heavy
clinical documents (e.g. DUTCH hormone dials and reference-range sliders).

Tier 1 (free local CPU): `rapidocr_onnxruntime` or `pytesseract` when installed,
    used for sparse printed-text pages without embedded diagrams/charts.
Tier 2 (Vision-Language Model): Anthropic Claude Vision (when `ANTHROPIC_API_KEY`
    is configured) or open-weight `Qwen/Qwen2.5-VL-72B-Instruct` via Nebius
    OpenAI-compatible endpoint (when `NEBIUS_API_KEY` is configured), used for
    handwriting, charts, dials, gauges, and complex layouts.
"""
from __future__ import annotations

import base64
import io
import logging

from ..clients.anthropic_client import AnthropicLLMClient
from ..clients.llm_client import Role, _ANTHROPIC_MODELS
from ..config import get_config

cfg = get_config()

OCR_SYSTEM = (
    "You transcribe scanned, handwritten, or chart-heavy documents for a clinical "
    "knowledge library. Carefully extract:\n"
    "1. All printed AND handwritten text verbatim, preserving headings, labels, "
    "and table structure.\n"
    "2. Any charts, hormone dials, gauges, reference-range sliders, or diagrams — "
    "convert each visual into structured text lines (e.g. 'Biomarker: value [unit], "
    "reference range, gauge/arrow position').\n"
    "Output only the extracted content with no preamble or commentary. "
    "If the image genuinely has no readable text or data visuals, output exactly: "
    "[no readable text]"
)

_VISION_VLM_MODEL = "Qwen/Qwen2.5-VL-72B-Instruct"
_client: AnthropicLLMClient | None = None
_rapid_ocr_engine = None


def _get_client() -> AnthropicLLMClient:
    global _client
    if _client is None:
        if not cfg.anthropic_api_key:
            raise ValueError(
                "Anthropic Vision requires ANTHROPIC_API_KEY."
            )
        _client = AnthropicLLMClient(Role.READER, _ANTHROPIC_MODELS[Role.READER])
    return _client


def _local_ocr_image(raw: bytes) -> str | None:
    """Tier 1: free local CPU OCR via RapidOCR or Tesseract if installed."""
    global _rapid_ocr_engine
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore
        if _rapid_ocr_engine is None:
            _rapid_ocr_engine = RapidOCR()
        result, _ = _rapid_ocr_engine(raw)
        if result:
            lines = [item[1] for item in result if len(item) >= 2 and item[1]]
            text = "\n".join(lines).strip()
            if text:
                return text
    except ImportError:
        pass
    except Exception as exc:
        logging.debug("RapidOCR failed, falling back: %s", exc)

    try:
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
        img = Image.open(io.BytesIO(raw))
        text = (pytesseract.image_to_string(img) or "").strip()
        if text:
            return text
    except ImportError:
        pass
    except Exception as exc:
        logging.debug("Tesseract OCR failed, falling back: %s", exc)

    return None


def _vision_ocr_image(raw: bytes, media_type: str) -> str:
    """Tier 2: Vision-Language Model OCR (Anthropic Claude Vision or Nebius Qwen2.5-VL)."""
    b64 = base64.b64encode(raw).decode("ascii")
    if cfg.anthropic_api_key:
        text, _usage = _get_client().chat_vision(OCR_SYSTEM, media_type, b64)
        text = text.strip()
        return "" if text == "[no readable text]" else text

    if cfg.nebius_api_key:
        from openai import OpenAI
        client = OpenAI(api_key=cfg.nebius_api_key, base_url=cfg.nebius_base_url)
        resp = client.chat.completions.create(
            model=_VISION_VLM_MODEL,
            messages=[
                {"role": "system", "content": OCR_SYSTEM},
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{b64}"}},
                    ],
                },
            ],
            max_tokens=4096,
            temperature=0.0,
        )
        text = (resp.choices[0].message.content or "").strip()
        return "" if text == "[no readable text]" else text

    raise ValueError(
        "Vision OCR requires ANTHROPIC_API_KEY, NEBIUS_API_KEY, or a local OCR "
        "package (rapidocr-onnxruntime / pytesseract)."
    )


def ocr_image(raw: bytes, media_type: str, prefer_local: bool = False) -> str:
    """Transcribe an image via Hybrid Tier 1 (local CPU OCR) + Tier 2 (Vision VLM).
    When `prefer_local=True`, tries free local OCR first and escalates to Vision
    only if local OCR is unavailable or yields sparse (<80 chars) output."""
    if prefer_local:
        local_text = _local_ocr_image(raw)
        if local_text and len(local_text) >= 80:
            return local_text
        try:
            return _vision_ocr_image(raw, media_type)
        except Exception:
            return local_text or ""
    try:
        return _vision_ocr_image(raw, media_type)
    except Exception:
        local_text = _local_ocr_image(raw)
        if local_text is not None:
            return local_text
        raise


def ocr_scanned_pdf(raw: bytes) -> list[tuple[int, str]]:
    """Rasterize every page of a scanned PDF and OCR it via Hybrid OCR."""
    import fitz  # PyMuPDF

    doc = fitz.open(stream=raw, filetype="pdf")
    try:
        return [
            (i + 1, ocr_image(page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0)).tobytes("png"), "image/png"))
            for i, page in enumerate(doc)
        ]
    finally:
        doc.close()


def ocr_sparse_or_visual_pages(
    raw: bytes,
    existing_pages: list[tuple[int, str]],
    min_text_chars: int = 100,
    min_text_with_images: int = 400,
) -> list[tuple[int, str]]:
    """Hybrid per-page PDF OCR: keeps rich text-layer pages untouched at zero cost,
    while running OCR/Vision on pages that are scanned/watermarked (<100 chars)
    or chart/diagram-heavy (embedded images with <400 chars)."""
    import fitz  # PyMuPDF

    doc = fitz.open(stream=raw, filetype="pdf")
    out: list[tuple[int, str]] = []
    try:
        for i, page in enumerate(doc):
            page_no = i + 1
            base_text = existing_pages[i][1] if i < len(existing_pages) else ""
            stripped = base_text.strip()
            has_images = len(page.get_images()) > 0
            needs_ocr = len(stripped) < min_text_chars or (has_images and len(stripped) < min_text_with_images)
            if not needs_ocr:
                out.append((page_no, base_text))
                continue

            png_bytes = page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0)).tobytes("png")
            # Visual/chart pages need Vision VLM; pure sparse text can try local OCR first
            ocr_text = ocr_image(png_bytes, "image/png", prefer_local=not has_images)
            if ocr_text and stripped and ocr_text not in stripped:
                merged = f"{stripped}\n\n{ocr_text}"
            else:
                merged = ocr_text or base_text
            out.append((page_no, merged))
        return out
    finally:
        doc.close()

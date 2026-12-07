"""Hybrid two-tier OCR for scanned PDFs, handwritten notes, and chart/graph-heavy
clinical documents (e.g. DUTCH hormone dials and reference-range sliders).

Tier 1 (free local CPU): `rapidocr_onnxruntime` or `pytesseract` when installed,
    used for sparse printed-text pages without embedded diagrams/charts.
Tier 2 (Vision-Language Model): Anthropic Claude Vision (when `ANTHROPIC_API_KEY`
    is configured) or open-weight `nvidia/Nemotron-3.5-Super-VL` via Nebius
    OpenAI-compatible endpoint (when `NEBIUS_API_KEY` is configured), used for
    handwriting, charts, dials, gauges, and complex layouts.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import io
import logging
import threading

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

_VISION_VLM_MODEL = "nvidia/Nemotron-3.5-Super-VL"
_OCR_MAX_WORKERS = 6
_OCR_TIMEOUT_SECONDS = 60.0
_client: AnthropicLLMClient | None = None
_nebius_client = None
_rapid_ocr_engine = None
_anthropic_exhausted = False
_state_lock = threading.Lock()


def _get_client() -> AnthropicLLMClient:
    global _client
    with _state_lock:
        if _client is None:
            if not cfg.anthropic_api_key:
                raise ValueError(
                    "Anthropic Vision requires ANTHROPIC_API_KEY."
                )
            _client = AnthropicLLMClient(Role.READER, _ANTHROPIC_MODELS[Role.READER])
        return _client


def _get_nebius_client():
    global _nebius_client
    with _state_lock:
        if _nebius_client is None:
            from openai import OpenAI
            _nebius_client = OpenAI(
                api_key=cfg.nebius_api_key,
                base_url=cfg.nebius_base_url,
                timeout=_OCR_TIMEOUT_SECONDS,
            )
        return _nebius_client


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
    global _anthropic_exhausted
    b64 = base64.b64encode(raw).decode("ascii")
    if cfg.anthropic_api_key and not _anthropic_exhausted:
        try:
            text, _usage = _get_client().chat_vision(OCR_SYSTEM, media_type, b64)
            text = text.strip()
            return "" if text == "[no readable text]" else text
        except Exception as exc:
            if not cfg.nebius_api_key:
                raise
            if "credit balance" in str(exc).lower() or "400" in str(exc):
                _anthropic_exhausted = True
            logging.warning("Anthropic Vision OCR failed (%s); falling back to Nebius %s", exc, _VISION_VLM_MODEL)

    if cfg.nebius_api_key:
        client = _get_nebius_client()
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
        try:
            u = getattr(resp, "usage", None)
            in_tok = int(getattr(u, "prompt_tokens", 0) or 0)
            out_tok = int(getattr(u, "completion_tokens", 0) or 0)
            if in_tok or out_tok:
                from .. import nebius_budget, token_tracker
                nebius_budget.record_cost(_VISION_VLM_MODEL, in_tok, out_tok)
                token_tracker.record_tokens("ocr", in_tok, out_tok, model=_VISION_VLM_MODEL)
        except Exception as exc:
            logging.debug("Failed to record Nebius OCR usage: %s", exc)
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


def _run_ocr_jobs(jobs: list[tuple[bytes, bool]]) -> list[str]:
    """Run (png_bytes, prefer_local) OCR jobs with bounded parallelism, preserving order."""
    if not jobs:
        return []
    if len(jobs) == 1:
        png_bytes, prefer_local = jobs[0]
        return [ocr_image(png_bytes, "image/png", prefer_local=prefer_local)]
    workers = min(_OCR_MAX_WORKERS, len(jobs))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(ocr_image, png_bytes, "image/png", prefer_local=prefer_local)
            for png_bytes, prefer_local in jobs
        ]
        return [f.result() for f in futures]


def ocr_scanned_pdf(raw: bytes) -> list[tuple[int, str]]:
    """Rasterize every page of a scanned PDF and OCR it via Hybrid OCR."""
    import fitz  # PyMuPDF

    doc = fitz.open(stream=raw, filetype="pdf")
    try:
        # Rasterize on the main thread (PyMuPDF docs aren't thread-safe),
        # then fan out the network/OCR calls across a bounded pool.
        jobs = [
            (page.get_pixmap(matrix=fitz.Matrix(2.0, 2.0)).tobytes("png"), False)
            for page in doc
        ]
    finally:
        doc.close()
    texts = _run_ocr_jobs(jobs)
    return [(i + 1, text) for i, text in enumerate(texts)]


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
    out: list[tuple[int, str] | None] = []
    pending_indices: list[int] = []
    pending_meta: list[tuple[int, str, str]] = []
    pending_jobs: list[tuple[bytes, bool]] = []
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
            pending_indices.append(len(out))
            pending_meta.append((page_no, base_text, stripped))
            pending_jobs.append((png_bytes, not has_images))
            out.append(None)
    finally:
        doc.close()

    for idx, (page_no, base_text, stripped), ocr_text in zip(
        pending_indices, pending_meta, _run_ocr_jobs(pending_jobs)
    ):
        if ocr_text and stripped and ocr_text not in stripped:
            merged = f"{stripped}\n\n{ocr_text}"
        else:
            merged = ocr_text or base_text
        out[idx] = (page_no, merged)

    return [item for item in out if item is not None]

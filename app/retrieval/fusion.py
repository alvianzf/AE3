"""Cheap, deterministic candidate fusion that runs before the LLM judge in
both general_lookup.lookup() and deep_research's seed stage
(seed_search.seed()).

Built from a live benchmark against this app's recall_eval.py cases,
2026-12-02: a local cross-encoder scores each merged candidate against
the question directly (~1.3s on this VPS's CPU for ~80 candidates),
catching relevance signal the vector/fulltext searches can each miss on
their own — it trims the merged pool before it ever reaches the LLM
judge, it never makes the final keep-or-drop call itself. Reciprocal
rank fusion (RRF, Cormack et al. 2009) then combines the vector,
fulltext, and cross-encoder rankings into one score to decide what
survives the trim — pure arithmetic, no added latency.

Same "local model via transformers, lazy singleton" pattern as
app/clients/local_embedder.py — cross-encoder/ms-marco-MiniLM-L-6-v2 is
~22M params, the same size class as local_embedder's all-MiniLM-L6-v2,
and stays resident in the one gunicorn worker process once loaded (see
DEPLOY.md's MemoryMax history — a resident model of this size is a small
fraction of the 6G headroom raised there, not a repeat of that incident,
but worth knowing it's the same shape of cost).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import urllib.request

_MODEL_NAME = "cross-encoder/ms-marco-MiniLM-L-6-v2"

# How many candidates the fusion step keeps before handing off to the LLM
# judge — the number the live benchmark validated (roughly 80 candidates
# trimmed to about 25 with no recall loss on recall_eval.py's cases).
PREFILTER_KEEP = 25

_log = logging.getLogger(__name__)
_load_lock = threading.Lock()
_tokenizer = None
_model = None
_torch = None


def _load():
    global _tokenizer, _model, _torch
    if _model is None:
        with _load_lock:
            if _model is None:
                import torch
                from transformers import AutoModelForSequenceClassification, AutoTokenizer

                _torch = torch
                _tokenizer = AutoTokenizer.from_pretrained(_MODEL_NAME)
                _model = AutoModelForSequenceClassification.from_pretrained(_MODEL_NAME)
                _model.eval()
    return _tokenizer, _model, _torch


def _remote_rerank(query: str, passages: list[str], service_url: str) -> list[float] | None:
    try:
        req = urllib.request.Request(
            f"{service_url.rstrip('/')}/rerank",
            data=json.dumps({"query": query, "passages": passages}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        scores = data.get("scores")
        if isinstance(scores, list) and len(scores) == len(passages):
            return [float(s) for s in scores]
    except Exception as exc:
        _log.debug("ONNX rerank service unavailable (%s); falling back to local torch", exc)
    return None


def cross_encoder_scores(query: str, passages: list[str]) -> list[float]:
    """One relevance logit per passage (higher = more relevant), batched
    — uses the Rust ONNX sidecar when `ONNX_SERVICE_URL` is configured,
    keeping `torch` out of the Python process's RAM."""
    if not passages:
        return []
    # MiniLM-L-6-v2 truncates at 512 tokens; trimming long chunks to 1,200 chars
    # avoids tokenizing/padding thousands of unused tail characters on CPU.
    trimmed = [p[:1200] for p in passages]
    onnx_url = os.environ.get("ONNX_SERVICE_URL", "").strip()
    if onnx_url:
        remote = _remote_rerank(query, trimmed, onnx_url)
        if remote is not None:
            return remote

    tokenizer, model, torch = _load()
    _BATCH = 16
    out: list[float] = []
    for i in range(0, len(trimmed), _BATCH):
        batch = trimmed[i:i + _BATCH]
        encoded = tokenizer([query] * len(batch), batch, padding=True, truncation=True,
                            max_length=512, return_tensors="pt")
        with torch.no_grad():
            logits = model(**encoded).logits.squeeze(-1)
        out.extend(logits.reshape(-1).tolist())
    return out


def rrf_fuse(*rank_lists: list[str], k: int = 60) -> dict[str, float]:
    """Reciprocal rank fusion (Cormack, Clarke & Buettcher 2009):
    score(id) = sum, over every ranked list containing it, of
    1/(k + rank) (rank 0-based). k=60 is the constant from the original
    paper — it damps how much a #1 spot in one list can dominate the
    fused score. An id missing from a list simply contributes nothing
    from that list, not a penalty, so it never needs to appear in all of
    them."""
    scores: dict[str, float] = {}
    for ranks in rank_lists:
        for rank, item_id in enumerate(ranks):
            scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank + 1)
    return scores

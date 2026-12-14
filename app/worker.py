"""Dedicated background worker service (`clinic-worker.service`).

Runs ingestion (`ingestion_queue`) and reference-link crawling (`link_crawler`)
in an isolated OS process with its own `MemoryMax` cgroup, keeping the live
web/Consult API (`clinic.service`) fast and immune to PDF/OCR/Chromium OOM spikes.
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from pydantic import BaseModel

# Mark this process as the worker before importing main's helpers so
# _promote_staged_async runs locally instead of forwarding back to itself.
os.environ.setdefault("CLINIC_ROLE", "worker")

from . import core_store, main  # noqa: E402
from .graph import schema as graph_schema  # noqa: E402
from .ingestion import link_crawler  # noqa: E402
from .ingestion import queue as ingestion_queue  # noqa: E402
from .retrieval import pgvector_store  # noqa: E402


@asynccontextmanager
async def lifespan(_app: FastAPI):
    graph_schema.ensure_schema()
    core_store.ensure_schema()
    pgvector_store.ensure_schema()
    core_store.fail_orphaned_ingestion_jobs()
    ingestion_queue.start_workers()
    link_crawler.register_processor(main._process_crawled_reference)
    link_crawler.start_workers()
    logging.info("clinic-worker ready")
    yield


app = FastAPI(title="Clinic Worker", lifespan=lifespan)


class EnqueueIngestIn(BaseModel):
    staged_id: str
    kind: str = "article"
    origin: str = ""
    owner: str | None = None
    replaces: str = ""
    personal: bool = False
    uploaded_by: str = ""
    crawl_refs: bool = True
    parent_document_id: str | None = None


class CancelIngestIn(BaseModel):
    job_ids: list[str]


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "role": "worker"}


@app.post("/internal/enqueue-ingest")
def internal_enqueue_ingest(body: EnqueueIngestIn) -> dict:
    return main._promote_staged_async(
        body.staged_id,
        kind=body.kind,
        origin=body.origin,
        owner=body.owner,
        replaces=body.replaces,
        personal=body.personal,
        uploaded_by=body.uploaded_by,
        crawl_refs=body.crawl_refs,
        parent_document_id=body.parent_document_id,
    )


@app.post("/internal/cancel-ingest")
def internal_cancel_ingest(body: CancelIngestIn) -> dict:
    main._cancelled_job_ids.update(body.job_ids)
    return {"cancelled": len(body.job_ids)}

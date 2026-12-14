# Functional Health Collab

### A clinical knowledge & GraphRAG platform practitioners can actually trust — grounded strictly in your curated library.

**Live:** [functionalhealthcollab.com](https://functionalhealthcollab.com)

Functional Health Collab is a full-stack clinical knowledge library, practitioner workspace, and GraphRAG assistant built with **FastAPI**, **SvelteKit**, **PostgreSQL + pgvector**, and **Neo4j**. It answers practitioner questions using **only** the sources your team uploads, grades, and approves — with inline passage citations and automated claim verification before a practitioner sees an answer.

---

## What is inside the project

### Architecture & Stack
- **Backend (`app/`)**: Python / FastAPI (`app/main.py`) with session auth (`app/auth.py`), Stripe billing (`app/billing.py`), Nebius budget & token tracking (`app/nebius_budget.py`, `app/token_tracker.py`), and multi-provider LLM clients (`app/clients/`).
- **Databases**:
  - **PostgreSQL + `pgvector`** (`app/db.py`, `app/core_store.py`, `app/retrieval/pgvector_store.py`): Core application state, staged sources, ingestion job queue, full-text + vector chunk search, and per-practitioner isolated vault schemas (`app/vault.py`).
  - **Neo4j** (`app/graph/store.py`): Document → Chunk → Entity knowledge graph for multi-hop graph traversal and Personalized PageRank.
- **Frontend (`web/`)**: SvelteKit application with separate route groups for:
  - `(admin)` — Library management, staging/ingestion queue, source grading, and system settings
  - `(practitioner)` — Patient charts, collapsible-sidebar Consult workspace (client history, full-record & lab-report grounded chat, auto-routed document uploads to Client Record or Personal Library, and side-by-side Drafts/Client Record), KB-grounded functional biomarker flagging, PDF client reports with consultation summary & medical disclaimer, and library Q&A
  - `(public)` & `intake/` — Public site, practitioner directory, and no-login multi-language (`EN`/`NL`/`FR`) client intake questionnaires with seeded default initial intake forms

- **Ingestion & Hybrid OCR Pipeline (`app/ingestion/`, `app/worker.py`, `cmd/crawler/`)**:
  - **Isolated Worker (`app/worker.py`)**: Background ingestion (`ingestion_queue`) and reference-link crawling run in a dedicated `clinic-worker` service so heavy PDF/OCR/Chromium jobs never block or OOM the web API.
  - **Reference-Link Crawler (`app/ingestion/link_crawler.py`, `cmd/crawler/`)**: Extracts reference URLs from ingested KB documents and crawls them depth-1 in the background via a lightweight Go HTTP/HTML-stripping service (`clinic-crawler`, streaming `.pdf` and `.txt` to disk with Playwright fallback), archiving them in `originals/`, indexing them into the KB, and linking `(:Document)-[:CITES]->(:Document)` provenance in Neo4j so crawled references trace back to the citing source/expert and inherit per-practitioner weights.
  - **Hybrid Two-Tier Parallel OCR (`ocr.py`)**: Rich text-layer PDFs pass through at zero OCR cost; scanned, watermarked, or chart/diagram-heavy pages are rasterized on the main thread and OCR'd concurrently (`ThreadPoolExecutor`, 6 workers) via Tier 1 local CPU OCR (`rapidocr_onnxruntime` / `pytesseract`) or Tier 2 Vision VLM (Anthropic Claude Vision with automatic credit-exhaustion fallback to Nebius `nvidia/Nemotron-3.5-Super-VL`).
  - **Source Card & Graph Extraction (`pipeline.py`)**:
    - `read_source()` samples start, middle, and end of long documents to generate title, summary, topics, `doc_type`, and reliability grade (`1–10`), with post-processing to prevent clinical tag leakage onto marketing/admin documents.
    - Chunks are embedded, mirrored to `pgvector`, and processed in parallel for Neo4j entity/relationship extraction.

### Retrieval & Verification Pipeline (`app/retrieval/`, `app/reasoning/`, `rust/onnx-svc/`)
- **Multi-mode Retrieval**:
  - **General lookup (`general_lookup.py`)**: `pgvector` semantic + Postgres full-text search, Reciprocal Rank Fusion (`fusion.py`), and cross-encoder reranking via the Rust ONNX sidecar (`rust/onnx-svc/`, avoiding per-worker PyTorch RAM overhead).
  - **Deep research (`traversal.py`, `ppr.py`)**: Seed search + HippoRAG 2 Personalized PageRank over `Chunk <-> Entity <-> Chunk` subgraphs + LLM-judged graph traversal.
  - **Agentic retrieval (`agentic.py`)**: Iterative multi-step search and synthesis.
- **Grounded Reasoning & Verification (`reasoner.py`, `llm_checker.py`, `citation_gate.py`)**:
  - Answers cite specific sources and passages inline, filtered in real time by the practitioner's reliability-grade threshold.
  - Every draft passes through automated verification (`HHEM` classifier / LLM checker and citation gate) to flag unsupported claims.

---

## End-to-end flow

```mermaid
flowchart LR
    subgraph ingest["Ingestion (once per source)"]
        direction LR
        U["Upload / scrape\n(+ parallel Hybrid Vision OCR)"] --> R["Reader\ntitles, grades, tags"] --> C["Chunk + contextualize"] --> E["Embedder\n(pgvector + Neo4j)"] & G["Graph-builder\nentities + relationships"]
    end
    E --> DB[("PostgreSQL + pgvector\n& Neo4j Graph")]
    G --> DB

    subgraph answer["Every practitioner question"]
        direction LR
        Q["Question +\ngrade threshold"] --> S["Retrieval\n(pgvector / PPR / traversal)"] --> W["Reasoner\nwrites cited answer"] --> H["Checker + Citation Gate\nverifies claims"] --> A["Answer + inline citations\n+ unsupported-claim flags"]
    end
    DB --> S
```

---

## Six purpose-picked AI roles

Each role is independently configurable via environment variables (`app/config.py`):

| Role | Job |
|---|---|
| **Reader** | Summarizes, tags, classifies (`doc_type`), and suggests a reliability grade (`1–10`) for new sources |
| **Graph-builder** | Extracts clinical entities and relationships per chunk into Neo4j |
| **Embedder** | Generates dense embeddings for `pgvector` and Neo4j chunk recall |
| **Answer Engine (Retrieval)** | Decomposes queries, reranks candidates, and judges graph traversal hops |
| **Reasoner** | Synthesizes grounded, inline-cited clinical answers and consult summaries |
| **Checker** | Independently verifies draft claims against cited passages (`HHEM` classifier / LLM checker) |

---

## Repository layout

```text
app/            FastAPI backend, worker entrypoint, ingestion, retrieval, reasoning, Postgres/Neo4j stores
cmd/crawler/    Go reference-link crawler & streaming PDF/HTML fetcher microservice
rust/onnx-svc/  Rust ONNX Runtime sidecar for cross-encoder reranking & local embeddings
web/            SvelteKit frontend (admin, practitioner, public, intake)
tests/          Unit and integration test suites
scripts/        Migration, evaluation, and VPS operational scripts
specs/          Living domain specifications and CHANGELOG.md
DEPLOY.md       Production deployment, systemd, Nginx, and database runbook
```

For full technical architecture, API endpoints, data models, and deployment instructions, see [`specs/`](specs/README.md) and [`DEPLOY.md`](DEPLOY.md).

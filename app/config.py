"""Environment-driven configuration for the Functional Health Collab platform PoC."""
import os
from functools import lru_cache

from dotenv import load_dotenv

load_dotenv()


class Config:
    # "production" enforces the fail-closed checks in get_config() below.
    # Any other value (default) keeps the dev-friendly fallbacks.
    env = os.getenv("ENV", "development")

    # Neo4j — the knowledge library
    neo4j_uri = os.getenv("NEO4J_URI", "bolt://localhost:7687")
    neo4j_user = os.getenv("NEO4J_USER", "neo4j")
    neo4j_password = os.getenv("NEO4J_PASSWORD", "graphrag-poc")
    neo4j_database = os.getenv("NEO4J_DATABASE", "neo4j")

    # Filesystem — uploaded files, kept byte-for-byte alongside the chunks
    originals_path = os.getenv("ORIGINALS_PATH", "data/originals")

    # Postgres — replaces the old per-file SQLite stores (specs/v6). The
    # core store lives in the `public` schema; each Pro practitioner's
    # vault gets its own schema (vault_<id>), created on Pro activation —
    # same physical database, isolation preserved via schema instead of
    # a separate file. See app/db.py.
    postgres_host = os.getenv("POSTGRES_HOST", "127.0.0.1")
    postgres_port = int(os.getenv("POSTGRES_PORT", "5433"))
    postgres_user = os.getenv("POSTGRES_USER", "postgres")
    postgres_password = os.getenv("POSTGRES_PASSWORD", "")
    postgres_database = os.getenv("POSTGRES_DATABASE", "clinic")
    postgres_pool_max = int(os.getenv("POSTGRES_POOL_MAX", "20"))
    # Pre-migration SQLite paths — no longer read by core_store.py/vault.py
    # themselves, kept only as scripts/migrate_sqlite_to_postgres.py's
    # source-data locations.
    core_db_path = os.getenv("CORE_DB_PATH", "data/core.db")
    vaults_path = os.getenv("VAULTS_PATH", "data/vaults")
    # A Pro practitioner's uploaded client files, id-not-filename, one
    # directory per practitioner underneath this.
    vault_files_path = os.getenv("VAULT_FILES_PATH", "data/vault-files")
    # Practitioner profile photos — public, served directly (unlike the
    # private originals/vault-files stores above).
    photos_path = os.getenv("PHOTOS_PATH", "data/photos")
    # Staging area for chunked uploads (app/uploads.py) — a large file is
    # written here piece by piece as its chunks arrive, so the process
    # never holds more than one chunk in memory at once. Swept for
    # abandoned uploads older than a day.
    upload_staging_path = os.getenv("UPLOAD_STAGING_PATH", "data/upload-staging")
    # 200 MB: the largest source document or client file this app accepts.
    # Enforced at chunked-upload init, before any bytes are received.
    max_upload_bytes = int(os.getenv("MAX_UPLOAD_BYTES", str(200 * 1024 * 1024)))

    # Nebius token factory — OpenAI-compatible (specs/v4.2). One shared
    # server-side key for every practitioner; the earlier per-practitioner
    # BYO-Anthropic-key model is retired, not renamed.
    nebius_api_key = os.getenv("NEBIUS_API_KEY", "")
    nebius_base_url = os.getenv("NEBIUS_BASE_URL", "https://api.tokenfactory.nebius.com/v1/")

    # Anthropic — alternate provider for the five chat-model roles (not
    # Embedder, which Anthropic has no equivalent for), toggled at runtime
    # via the superadmin llm_provider setting (app/clients/llm_client.py),
    # not an env-var switch, so it doesn't need a redeploy to flip.
    anthropic_api_key = os.getenv("ANTHROPIC_API_KEY", "")

    # The AI team — six roles now, not four (specs/v4.2/01). Defaults below
    # are real Nebius catalog IDs, confirmed 2026-09-11 against a live
    # `models.list()` call — the originally specced bare labels
    # (Qwen3.6-27B, MedGemma-27B, Qwen3-8B) don't exist in the catalog.
    reader_model = os.getenv("READER_MODEL", "Qwen/Qwen3-30B-A3B-Instruct-2507")
    graph_builder_model = os.getenv("GRAPH_BUILDER_MODEL", "Qwen/Qwen3-235B-A22B-Instruct-2507")
    embedder_model = os.getenv("EMBEDDER_MODEL", "Qwen/Qwen3-Embedding-8B")
    retrieval_model = os.getenv("RETRIEVAL_MODEL", "Qwen/Qwen3-30B-A3B-Instruct-2507")
    # Kimi-K3 (with thinking disabled, app/reasoning/reasoner.py) was tried
    # and reverted 2026-09-14 — even with thinking off, it was consistently
    # slower than Qwen3-235B on identical prompts (paired live trials: 5-23s
    # slower every time, no exceptions). Kimi-K3 is also, for now, the only
    # model Nebius's EU-west2 region serves at all; REASONER_BASE_URL is the
    # lever to move the Reasoner there again once real EU coverage exists
    # for the other roles too (a dedicated endpoint is being set up).
    reasoner_model = os.getenv("REASONER_MODEL", "Qwen/Qwen3-235B-A22B-Instruct-2507")

    # Per-role base_url/api_key overrides (app/clients/llm_client.py). Every
    # role defaults to the shared Nebius endpoint above — set a role's own
    # <ROLE>_BASE_URL/<ROLE>_API_KEY only when that specific role actually
    # needs to move to a different provider/deployment. Never hardcode a
    # base_url in business logic; this is the one place it's read from.
    reader_base_url = os.getenv("READER_BASE_URL", nebius_base_url)
    reader_api_key = os.getenv("READER_API_KEY", nebius_api_key)
    graph_builder_base_url = os.getenv("GRAPH_BUILDER_BASE_URL", nebius_base_url)
    graph_builder_api_key = os.getenv("GRAPH_BUILDER_API_KEY", nebius_api_key)
    embedder_base_url = os.getenv("EMBEDDER_BASE_URL", nebius_base_url)
    embedder_api_key = os.getenv("EMBEDDER_API_KEY", nebius_api_key)
    retrieval_base_url = os.getenv("RETRIEVAL_BASE_URL", nebius_base_url)
    retrieval_api_key = os.getenv("RETRIEVAL_API_KEY", nebius_api_key)
    reasoner_base_url = os.getenv("REASONER_BASE_URL", nebius_base_url)
    reasoner_api_key = os.getenv("REASONER_API_KEY", nebius_api_key)
    # LLM-as-judge Checker (app/reasoning/llm_checker.py, specs/v6.3/02) —
    # the active anti-hallucination path. A local HHEM classifier
    # (app/reasoning/checker.py) was tried first and removed: 28-77s/call
    # on this VPS's CPU, and a smaller local classifier (MiniCheck) was
    # *worse* (185s), pointing at CPU-only inference itself as the
    # bottleneck, not model choice — this offloads scoring to Nebius
    # instead. Defaults to the same model already proven fast and
    # reliable for batched strict-JSON judgments (traversal.py's
    # relevance judge uses it too).
    checker_llm_model = os.getenv("CHECKER_LLM_MODEL", "deepseek-ai/DeepSeek-V4.1-Flash-1017")
    checker_llm_base_url = os.getenv("CHECKER_LLM_BASE_URL", nebius_base_url)
    checker_llm_api_key = os.getenv("CHECKER_LLM_API_KEY", nebius_api_key)
    # Qwen3-Embedding-8B's real output dimension is unconfirmed here
    # (specs/v4.2/01) — must match whatever the model actually returns or
    # the Neo4j vector index creation below fails outright, loudly, not
    # silently: confirm this value before deploying.
    embedding_dimensions = int(os.getenv("EMBEDDING_DIMENSIONS", "4096"))
    # Emergency-only: routes Role.EMBEDDER to a CPU-local model instead of
    # Nebius (app/clients/llm_client.py, app/clients/local_embedder.py).
    # Off by default — turning it on requires EMBEDDING_DIMENSIONS to
    # match local_embedder.DIMENSIONS and the vector index/stored chunk
    # embeddings to already be rebuilt at that dimension, or seed search
    # breaks differently instead of being fixed.
    embedder_force_local = os.getenv("EMBEDDER_FORCE_LOCAL", "false").lower() == "true"

    # Ingestion — passages are the citable unit
    chunk_size = int(os.getenv("CHUNK_SIZE", "1200"))
    chunk_overlap = int(os.getenv("CHUNK_OVERLAP", "150"))

    # Signs the session cookie (app/auth.py). Set a random value per deployment.
    session_secret = os.getenv("SESSION_SECRET", "dev-only-not-secret")
    # Off for local http development, on behind TLS.
    cookie_secure = os.getenv("COOKIE_SECURE", "false").lower() == "true"

    # The first admin account, created on boot if the admins table is empty
    # and both are set. Unset in production once an admin exists — it's a
    # one-time bootstrap, not a standing credential to leave configured.
    admin_bootstrap_email = os.getenv("ADMIN_BOOTSTRAP_EMAIL", "")
    admin_bootstrap_password = os.getenv("ADMIN_BOOTSTRAP_PASSWORD", "")

    # Stripe — practitioner Pro plan billing (specs/v2/09-payments.md)
    stripe_secret_key = os.getenv("STRIPE_SECRET_KEY", "")
    stripe_webhook_secret = os.getenv("STRIPE_WEBHOOK_SECRET", "")
    stripe_price_id_pro = os.getenv("STRIPE_PRICE_ID_PRO", "")

    # Wearable OAuth connect — v2 seeds fixture data after connecting, it does
    # not pull live vendor data (specs/v2/06-client-portal.md).
    oura_client_id = os.getenv("OURA_CLIENT_ID", "")
    oura_client_secret = os.getenv("OURA_CLIENT_SECRET", "")
    whoop_client_id = os.getenv("WHOOP_CLIENT_ID", "")
    whoop_client_secret = os.getenv("WHOOP_CLIENT_SECRET", "")
    garmin_client_id = os.getenv("GARMIN_CLIENT_ID", "")
    garmin_client_secret = os.getenv("GARMIN_CLIENT_SECRET", "")
    # Base URL this app is served at, needed to build OAuth redirect_uris.
    public_base_url = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000")

    # Retrieval — the grade threshold below which a Document (or, in a
    # traversal hop, its Chunk) is invisible to the graph-traversal
    # retriever (app/retrieval/), same threshold a practitioner's own
    # per-source weight can override upward or downward (app/vault.py's
    # source_weights, threaded through as `weights` in retrieval/).
    min_grade = int(os.getenv("MIN_GRADE", "7"))

    # Graph-traversal retrieval (app/retrieval/). A circuit breaker against
    # runaway cost/depth, not the primary stopping logic — the primary
    # stop is the frontier actually going empty (every branch pruned).
    traversal_max_depth = int(os.getenv("TRAVERSAL_MAX_DEPTH", "5"))
    # Candidates fetched per hop, before LLM judgment — bounds one hop's
    # Cypher result size and the batch size of the per-hop relevance call.
    traversal_max_candidates_per_hop = int(os.getenv("TRAVERSAL_MAX_CANDIDATES_PER_HOP", "5"))
    # Seed chunks pulled by the initial vector (+ full-text) search, before
    # traversal ever starts expanding.
    traversal_seed_top_k = int(os.getenv("TRAVERSAL_SEED_TOP_K", "10"))

    # Two-stage retrieval (app/retrieval/traversal.py's two_stage_discover):
    # Stage 1 casts a deliberately wider net than ordinary seeding/hopping
    # ever did, specifically to fix low cross-document recall (found live:
    # the old single-stage design's 5-candidates-per-hop limit, judged
    # immediately every hop, compounded into narrowing onto 1-2 documents
    # well before the traversal was done). Starting conservative (top_k 20,
    # not the 40 first considered) — measure before raising further.
    traversal_seed_top_k_broad = int(os.getenv("TRAVERSAL_SEED_TOP_K_BROAD", "20"))
    # Caps how many of the broad seed's chunks can come from any one
    # document, so the top_k budget above buys document *coverage*, not
    # more depth on whichever one document happens to score highest.
    seed_max_chunks_per_document = int(os.getenv("SEED_MAX_CHUNKS_PER_DOCUMENT", "2"))
    # Stage 1's single structural 1-hop fetch — deliberately un-judged (no
    # LLM call per candidate here), so this can be much wider than the
    # per-hop limit stage 2 still uses; the one diversity-ranking call
    # afterward is what actually prunes this pool.
    traversal_stage1_hop_limit = int(os.getenv("TRAVERSAL_STAGE1_HOP_LIMIT", "40"))
    # Stage 2 (app/retrieval/traversal.py's existing GraphTraversalRetriever,
    # unchanged) now starts from the diverse frontier stage 1 already
    # found, so it only needs to go a little deeper, not the full 5 hops
    # the old single-stage design budgeted for discovery *and* depth.
    traversal_stage2_max_depth = int(os.getenv("TRAVERSAL_STAGE2_MAX_DEPTH", "2"))
    # Applied once, after stage 2 finishes, to the final accumulated
    # context — caps how many chunks from any single document reach the
    # Reasoner, so one large or richly-connected document still can't
    # crowd out the cross-document coverage the two stages above exist to
    # produce.
    traversal_max_chunks_per_document_final = int(
        os.getenv("TRAVERSAL_MAX_CHUNKS_PER_DOCUMENT_FINAL", "4"))

    # Ingestion queue (app/ingestion/queue.py) — how many staged-promotion
    # jobs run their actual Reader/embed/graph-extraction work at once.
    # Default 1 (fully serialized): found live, 2026-11-03, a single large
    # PDF's own ingest footprint was already enough to OOM-kill the app at
    # the time's 4G ceiling (DEPLOY.md) — nothing capped how many could run
    # concurrently before this, so N simultaneous ingests multiplied that
    # risk by N with no backpressure at all.
    ingestion_concurrency = int(os.getenv("INGESTION_CONCURRENCY", "1"))


@lru_cache
def get_config() -> Config:
    cfg = Config()
    if cfg.env == "production":
        if cfg.session_secret in ("", "dev-only-not-secret"):
            raise RuntimeError(
                "SESSION_SECRET must be set to a real value when ENV=production"
            )
        if cfg.neo4j_password in ("", "graphrag-poc"):
            raise RuntimeError(
                "NEO4J_PASSWORD must be set to a real value when ENV=production"
            )
        if not cfg.nebius_api_key:
            raise RuntimeError(
                "NEBIUS_API_KEY must be set to a real value when ENV=production"
            )
    return cfg

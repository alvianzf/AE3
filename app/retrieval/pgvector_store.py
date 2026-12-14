"""pgvector-backed chunk store for the "general lookup" fast RAG path —
one Postgres vector-similarity query, no graph traversal, no Neo4j
round-trip at all. This exists *alongside* app/retrieval/traversal.py's
graph-traversal path ("deep research"), not in place of it — a
practitioner picks per-question which they want (app/main.py's
MeConsult.retrieval_mode).

Chunks are duplicated here at ingest time (app/main.py's _ingest_pages,
right after the existing Neo4j write), not looked up from Neo4j on
query — the whole point of this path is staying out of Neo4j entirely,
so document_title/grade/page span are copied in alongside the text and
embedding rather than joined at query time.
"""
from __future__ import annotations

from ..config import get_config
from ..db import core_connection

cfg = get_config()


def _vec_literal(embedding: list[float]) -> str:
    # psycopg2 has no built-in adapter for pgvector's `vector` type (that
    # needs the separate `pgvector` package's register_vector()) — a
    # plain bound string parameter cast with ::vector in the SQL text
    # avoids that extra dependency for what's otherwise one line.
    return "[" + ",".join(str(x) for x in embedding) + "]"


def ensure_schema() -> None:
    """Create the pgvector extension + table. Idempotent — safe on boot,
    same pattern as core_store.ensure_schema()/graph.schema.ensure_schema()."""
    with core_connection() as conn:
        conn.executescript("CREATE EXTENSION IF NOT EXISTS vector")
        # cfg.embedding_dimensions must match the Embedder's real output
        # size, same constraint app/graph/schema.py's Neo4j vector index
        # has — a mismatch fails loudly here too, not silently.
        conn.executescript(f"""
            CREATE TABLE IF NOT EXISTS chunk_embeddings (
                chunk_id TEXT PRIMARY KEY,
                document_id TEXT NOT NULL,
                document_title TEXT NOT NULL,
                grade INTEGER NOT NULL,
                text TEXT NOT NULL,
                page_start INTEGER,
                page_end INTEGER,
                embedding vector({cfg.embedding_dimensions}) NOT NULL
            )
        """)
        # CREATE TABLE IF NOT EXISTS above is a no-op for a table that
        # already existed before is_private was added (specs/v6.9/01) —
        # found live, same gap core_store.py's practitioners table hit
        # for can_upload_library: apply it explicitly too, or this column
        # silently never exists on a database that predates it and every
        # set_private() call 500s with UndefinedColumn.
        conn.executescript(
            "ALTER TABLE chunk_embeddings ADD COLUMN IF NOT EXISTS "
            "is_private BOOLEAN NOT NULL DEFAULT FALSE"
        )
        # Same migration pattern, for the library scope (folder/tag) hard
        # filter general_lookup() now honors too, mirroring the Neo4j
        # Document.folder_path/topics this table otherwise has no copy
        # of (see search()'s and save_chunk_embeddings()'s docstrings).
        conn.executescript(
            "ALTER TABLE chunk_embeddings ADD COLUMN IF NOT EXISTS "
            "folder_path TEXT NOT NULL DEFAULT ''"
        )
        conn.executescript(
            "ALTER TABLE chunk_embeddings ADD COLUMN IF NOT EXISTS "
            "topics TEXT[] NOT NULL DEFAULT '{}'"
        )
        # Found live, 2026-11-30: general_lookup had no keyword/fulltext
        # search at all — pure embedding similarity, unlike deep_research's
        # seed_search.seed(), which already pairs vector search with
        # Neo4j's fulltext index. An exact term an embedding doesn't lock
        # onto precisely (a drug name, a lab code, an acronym like "DUTCH"
        # or "ACTH") can be missed entirely with vector-only search.
        # GENERATED/STORED (not computed per query) + GIN index, same
        # reasoning as the vector column having no ANN index yet: cheap
        # enough at this corpus size, and the generated column means a
        # keyword search doesn't re-tokenize all 16k+ rows' text on every
        # query the way a plain to_tsvector(text) in the WHERE clause would.
        conn.executescript(
            "ALTER TABLE chunk_embeddings ADD COLUMN IF NOT EXISTS "
            "text_fts tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED"
        )
        conn.executescript(
            "CREATE INDEX IF NOT EXISTS chunk_embeddings_text_fts_idx "
            "ON chunk_embeddings USING GIN (text_fts)"
        )


def save_chunk_embeddings(document_id: str, document_title: str, grade: int,
                          chunks: list[dict], folder_path: str = "",
                          topics: list[str] | None = None) -> None:
    """`chunks` is [{"id", "text", "embedding", "page_start", "page_end"}, ...]
    — the same passage dicts the Neo4j write already uses. Called right
    alongside that write (not instead of it) so both stores stay in sync;
    upserts so a regrade/re-ingest updates rather than duplicates.

    `folder_path`/`topics` are copied in the same way grade is — this
    table has no live join back to Neo4j's Document, so a folder/tag
    scope chosen for this path (search() below) needs its own copy here,
    kept in sync by this call and by update_metadata() below."""
    if not chunks:
        return
    topics = topics or []
    with core_connection() as conn:
        for c in chunks:
            if c.get("embedding") is None:
                continue
            # Some PDF text extraction carries embedded NUL bytes, which a
            # Postgres text literal rejects outright (found live, the
            # pgvector backfill's very first document) — strip them.
            text = (c["text"] or "").replace("\x00", "")
            conn.execute(
                """
                INSERT INTO chunk_embeddings
                    (chunk_id, document_id, document_title, grade, text, page_start, page_end,
                     embedding, folder_path, topics)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::vector, %s, %s)
                ON CONFLICT (chunk_id) DO UPDATE SET
                    document_title = EXCLUDED.document_title,
                    grade = EXCLUDED.grade,
                    text = EXCLUDED.text,
                    page_start = EXCLUDED.page_start,
                    page_end = EXCLUDED.page_end,
                    embedding = EXCLUDED.embedding,
                    folder_path = EXCLUDED.folder_path,
                    topics = EXCLUDED.topics
                """,
                (c["id"], document_id, document_title, grade, text,
                 c.get("page_start"), c.get("page_end"), _vec_literal(c["embedding"]),
                 folder_path, topics),
            )


def update_metadata(document_id: str, folder_path: str, topics: list[str]) -> None:
    """Mirrors store.set_folder()/set_topics() on the Neo4j side — called
    from the same admin PATCH endpoints so this table's copy of
    folder_path/topics (save_chunk_embeddings' docstring) doesn't drift
    out of sync with the source of truth after a re-placement/re-tag."""
    with core_connection() as conn:
        conn.execute(
            "UPDATE chunk_embeddings SET folder_path = %s, topics = %s WHERE document_id = %s",
            (folder_path, topics, document_id),
        )


def delete_document(document_id: str) -> None:
    """Mirrors store.delete_document() on the Neo4j side — called from
    the same place so a removed source disappears from both retrieval
    paths, not just one."""
    with core_connection() as conn:
        conn.execute("DELETE FROM chunk_embeddings WHERE document_id = %s", (document_id,))


def set_private(document_ids: list[str], is_private: bool) -> None:
    """Mirrors store.set_private()/set_folder_private() on the Neo4j
    side (specs/v6.9/01) — this table has no folder_path of its own, so
    a "privatize this folder" bulk action passes the document ids Neo4j
    already resolved rather than this store re-deriving the match."""
    if not document_ids:
        return
    with core_connection() as conn:
        conn.execute(
            "UPDATE chunk_embeddings SET is_private = %s WHERE document_id = ANY(%s)",
            (is_private, document_ids),
        )


def search(query_embedding: list[float], top_k: int, min_grade: int,
          accessible_private_ids: set[str] | None = None,
          folder: str = "", topic: str = "") -> list[dict]:
    """Exact nearest-neighbor search (cosine distance) — no ANN index.
    The library is small enough today that a sequential scan over
    chunk_embeddings is fast on its own; an ivfflat/hnsw index is the
    obvious next step if the corpus grows large enough for this to
    start costing real time, not added preemptively. Checked live,
    2026-11-30, after a full-library re-ingest: ~16K rows, ~40-45ms warm
    sequential-scan latency — still fine. Worth re-checking again next
    time the library grows substantially, not just assuming "small" is
    still true.

    `min_grade` no longer excludes a chunk from this search — grade is a
    trust signal the Reasoner weighs when sources conflict
    (REASONER_SYSTEM), not a gate on which chunks are even eligible to
    be found; kept as a parameter only because every call site still
    passes one. `grade` is still selected on each row (below) so the
    caller can sort/present by it — general_lookup.py does, same
    reasoning as GraphTraversalRetriever's own sort of its accumulated
    context.

    `accessible_private_ids` gates a private document out of this fast
    path the same way the deep-research path's seed search and every
    traversal hop already are (specs/v6.9/01) — a real access-control
    filter, unrelated to trust.

    `folder`/`topic` is the same hard library-scope filter the
    deep-research path enforces via store.in_scope() — this path has no
    traversal hops to re-check it at, so it only needs applying here,
    at the one query this path makes."""
    accessible_private_ids = accessible_private_ids or set()
    filters = ["(NOT is_private OR document_id = ANY(%s))"]
    params: list = [list(accessible_private_ids)]
    if folder:
        # starts_with(), not LIKE — a folder name containing '_' or '%'
        # (both valid in the Neo4j-side folder_path string) would
        # otherwise be interpreted as a LIKE wildcard instead of a
        # literal prefix.
        filters.append("(folder_path = %s OR starts_with(folder_path, %s))")
        params += [folder, f"{folder}/"]
    if topic:
        filters.append("%s = ANY(topics)")
        params.append(topic)
    where = " AND ".join(filters)
    with core_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT chunk_id AS id, document_id, document_title, grade, text,
                   page_start, page_end,
                   1 - (embedding <=> %s::vector) AS score
            FROM chunk_embeddings
            WHERE {where}
            ORDER BY embedding <=> %s::vector
            LIMIT %s
            """,
            [_vec_literal(query_embedding), *params, _vec_literal(query_embedding), top_k],
        ).fetchall()
        return [dict(r) for r in rows]


def _or_prefix_tsquery(query: str) -> str:
    """Build a permissive Postgres tsquery string ('tok1:* | tok2:*') from
    alphanumeric tokens so partial words or missed terms still surface rows."""
    import re
    tokens = [t for t in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(t) >= 3]
    if not tokens:
        return ""
    return " | ".join(f"{t}:*" for t in tokens[:10])


def search_fulltext(query: str, top_k: int, min_grade: int,
                    accessible_private_ids: set[str] | None = None,
                    folder: str = "", topic: str = "") -> list[dict]:
    """Keyword search alongside search()'s vector similarity — same
    row shape and the same access/scope filters, ranked on Postgres
    full-text (`ts_rank` against `text_fts`, English stemming). Starts
    with strict `plainto_tsquery` (all terms) and falls back to an OR
    prefix `to_tsquery` when strict matching returns fewer than `top_k // 2`
    rows (e.g. typos, missed terms, or partial names)."""
    accessible_private_ids = accessible_private_ids or set()
    base_filters = ["(NOT is_private OR document_id = ANY(%s))"]
    base_params: list = [list(accessible_private_ids)]
    if folder:
        base_filters.append("(folder_path = %s OR starts_with(folder_path, %s))")
        base_params += [folder, f"{folder}/"]
    if topic:
        base_filters.append("%s = ANY(topics)")
        base_params.append(topic)

    strict_where = " AND ".join([*base_filters, "text_fts @@ plainto_tsquery('english', %s)"])
    with core_connection() as conn:
        rows = conn.execute(
            f"""
            SELECT chunk_id AS id, document_id, document_title, grade, text,
                   page_start, page_end,
                   ts_rank(text_fts, plainto_tsquery('english', %s)) AS score
            FROM chunk_embeddings
            WHERE {strict_where}
            ORDER BY score DESC
            LIMIT %s
            """,
            [query, *base_params, query, top_k],
        ).fetchall()
        results = [dict(r) for r in rows]

        if len(results) < max(3, top_k // 2):
            or_q = _or_prefix_tsquery(query)
            if or_q:
                seen_ids = {r["id"] for r in results}
                fuzzy_where = " AND ".join([*base_filters, "text_fts @@ to_tsquery('english', %s)"])
                extra_rows = conn.execute(
                    f"""
                    SELECT chunk_id AS id, document_id, document_title, grade, text,
                           page_start, page_end,
                           ts_rank(text_fts, to_tsquery('english', %s)) AS score
                    FROM chunk_embeddings
                    WHERE {fuzzy_where}
                    ORDER BY score DESC
                    LIMIT %s
                    """,
                    [or_q, *base_params, or_q, top_k],
                ).fetchall()
                for r in extra_rows:
                    d = dict(r)
                    if d["id"] not in seen_ids:
                        seen_ids.add(d["id"])
                        results.append(d)
                        if len(results) >= top_k:
                            break
        return results


_TITLE_STOPWORDS = frozenset({
    "find", "all", "sources", "source", "from", "by", "about", "the", "a", "an",
    "of", "in", "on", "for", "me", "show", "list", "give", "get", "what", "are",
    "is", "which", "books", "book", "papers", "paper", "articles", "article",
    "documents", "document", "docs", "doc", "studies", "study", "guidelines",
    "guideline", "references", "reference", "author", "authors", "written",
    "write", "wrote", "published", "publish", "works", "work", "with", "and",
    "or", "do", "have", "has", "any", "we", "you", "there", "here", "library",
    "everything", "anything", "cover", "covering", "covers", "s",
    "dr", "mr", "ms", "mrs", "prof", "md", "phd",
})


def _extract_title_tokens(query: str) -> list[str]:
    import re
    raw_tokens = re.findall(r"[a-z0-9]+", (query or "").lower())
    return [t for t in raw_tokens if t not in _TITLE_STOPWORDS]


def _score_title_match(q_tokens: list[str], title: str) -> float:
    import re
    from difflib import SequenceMatcher
    t_words = re.findall(r"[a-z0-9]+", (title or "").lower())
    if not t_words or not q_tokens:
        return 0.0
    score = 0.0
    strong_hits = 0
    exact_or_prefix_hits = 0
    hits = 0
    for qt in q_tokens:
        if qt in t_words:
            score += 1.0
            hits += 1
            if len(qt) >= 3:
                strong_hits += 1
                exact_or_prefix_hits += 1
        elif any(tw.startswith(qt) for tw in t_words):
            score += 0.85
            hits += 1
            if len(qt) >= 3:
                strong_hits += 1
                exact_or_prefix_hits += 1
        elif any(qt.startswith(tw) and len(tw) >= 3 for tw in t_words):
            score += 0.75
            hits += 1
            if len(qt) >= 3:
                strong_hits += 1
                exact_or_prefix_hits += 1
        elif len(qt) >= 3:
            min_ratio = 0.80 if len(qt) <= 4 else 0.74
            best = max((SequenceMatcher(None, qt, tw).ratio() for tw in t_words if len(tw) >= 3), default=0.0)
            if best >= min_ratio:
                score += best * 0.8
                hits += 1
                strong_hits += 1
    if strong_hits == 0:
        return 0.0
    if hits == len(q_tokens) or hits >= 2 or (len(q_tokens) == 2 and exact_or_prefix_hits >= 1):
        return score
    return score if len(q_tokens) == 1 else 0.0


_SOURCE_LIST_RE = None


def is_source_listing_query(query: str) -> bool:
    """True when the user is asking to find/list sources, books, papers, or
    documents (e.g. 'Find all sources from Sara Gottfried', 'Do we have
    anything by Sara G?', 'What did Sara Gottfried write?', 'Books on PCOS')
    rather than asking a clinical question about their content."""
    import re
    global _SOURCE_LIST_RE
    if _SOURCE_LIST_RE is None:
        _SOURCE_LIST_RE = re.compile(
            r"(?:"
            r"\b(?:find|list|show|give|get|what|which|all|any|have|do)\b[^.?!\n]{0,60}\b"
            r"(?:sources?|books?|papers?|articles?|documents?|docs?|studies?|guidelines?|references?|works?|authors?)\b"
            r"|^\s*(?:sources?|books?|papers?|articles?|documents?|docs?|studies?|guidelines?|references?|works?)\b"
            r"|'s\s+(?:sources?|books?|papers?|articles?|documents?|docs?|studies?|guidelines?|references?|works?)\b"
            r"|\b(?:what|which)\s+(?:did|has|have)\b.*\b(?:write|written|publish|published)\b"
            r"|\bwho\s+wrote\b"
            r"|\b(?:everything|anything)\s+(?:by|from|on|about)\b"
            r"|\bdo\s+(?:we|you)\s+have\b"
            r")",
            re.IGNORECASE,
        )
    return bool(_SOURCE_LIST_RE.search(query or ""))


def search_titles(query: str, max_docs: int = 8, chunks_per_doc: int = 2,
                  accessible_private_ids: set[str] | None = None,
                  folder: str = "", topic: str = "") -> list[dict]:
    """Fuzzy title/author/topic lookup so queries like 'find all sources from
    Sara G', 'Dr. Sara Gottfried's books', or 'list all sources in the library'
    match the right documents even when abbreviated or slightly misspelled."""
    q_tokens = _extract_title_tokens(query)
    listing_query = is_source_listing_query(query)
    if not q_tokens:
        if not listing_query:
            return []
    elif not any(len(t) >= 3 for t in q_tokens):
        return []
    accessible_private_ids = accessible_private_ids or set()
    filters = ["(NOT is_private OR document_id = ANY(%s))"]
    params: list = [list(accessible_private_ids)]
    if folder:
        filters.append("(folder_path = %s OR starts_with(folder_path, %s))")
        params += [folder, f"{folder}/"]
    if topic:
        filters.append("%s = ANY(topics)")
        params.append(topic)
    where = " AND ".join(filters)

    author_by_doc: dict[str, str] = {}
    if q_tokens:
        try:
            from ..graph import store as _graph_store
            with _graph_store.session() as s:
                for rec in s.run(
                    "MATCH (doc:Document) RETURN doc.id AS id, "
                    "coalesce(doc.author, '') AS author, "
                    "coalesce(doc.origin, '') AS origin, "
                    "coalesce(doc.kind, '') AS kind, "
                    "coalesce(doc.topics, []) AS topics"
                ):
                    topics_str = " ".join(rec["topics"] or [])
                    extra = f"{rec['author']} {rec['origin']} {rec['kind']} {topics_str}".strip()
                    if extra:
                        author_by_doc[rec["id"]] = extra
        except Exception:
            pass

    with core_connection() as conn:
        doc_rows = conn.execute(
            f"SELECT DISTINCT document_id, document_title, grade, topics FROM chunk_embeddings WHERE {where}",
            params,
        ).fetchall()
        scored = []
        multi_hit_scored = []
        for r in doc_rows:
            if not q_tokens:
                scored.append((float(r["grade"] or 0), r["document_id"]))
                continue
            pg_topics = " ".join(r["topics"] or [])
            searchable = f"{r['document_title']} {pg_topics} {author_by_doc.get(r['document_id'], '')}".strip()
            s = _score_title_match(q_tokens, searchable)
            if s > 0:
                scored.append((s, r["document_id"]))
                if len(q_tokens) >= 2 and s >= 1.4:
                    multi_hit_scored.append((s, r["document_id"]))
        if multi_hit_scored:
            scored = multi_hit_scored
        if not scored:
            return []
        scored.sort(key=lambda x: x[0], reverse=True)
        matched_ids = [doc_id for _, doc_id in scored[:max_docs]]
        rows = conn.execute(
            """
            SELECT chunk_id AS id, document_id, document_title, grade, text,
                   page_start, page_end, 1.0 AS score
            FROM (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY document_id ORDER BY page_start NULLS LAST, chunk_id) AS rn
                FROM chunk_embeddings
                WHERE document_id = ANY(%s)
            ) sub
            WHERE rn <= %s
            ORDER BY document_id, rn
            """,
            (matched_ids, chunks_per_doc),
        ).fetchall()
        return [dict(r) for r in rows]


def count() -> int:
    with core_connection() as conn:
        row = conn.execute("SELECT count(*) AS n FROM chunk_embeddings").fetchone()
        return row["n"]

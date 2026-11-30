"""General lookup: the pgvector-backed fast RAG path — one Postgres
vector query, no graph traversal, no Neo4j round-trip at all. Sits
alongside app/retrieval/traversal.py's "deep research" path, not in
place of it; a practitioner picks per-question which they want
(app/main.py's MeConsult.retrieval_mode). See
app/retrieval/pgvector_store.py's module docstring for how chunks get
there (mirrored at ingest time, not looked up from Neo4j).
"""
from __future__ import annotations

from ..clients.llm_client import Role, get_client
from ..config import get_config
from ..patient.context import PatientContext
from .pgvector_store import search, search_fulltext
from .seed_search import form_search_query
from .traversal import TraversalResult

cfg = get_config()


def lookup(question: str, patient: PatientContext, min_grade: int,
          top_k: int | None = None,
          accessible_private_ids: set[str] | None = None,
          folder: str = "", topic: str = "") -> TraversalResult:
    """One Postgres vector query, no graph traversal/hop-judging at all —
    that part of the speed tradeoff against deep_research stays.

    Found live, 2026-11-27: a short/vague question ("data for athletes")
    embedded directly returned ten chunks from completely unrelated
    documents (a pathophysiology textbook, a women's health title) — not
    merely "less thorough" than deep research, but actively useless,
    because a 3-4 word query has little to lock onto in embedding space
    on its own. Deep research's seed stage already pays for exactly one
    cheap Role.ANSWER_ENGINE call (seed_search.form_search_query()) to
    turn a vague question into a real search phrase before embedding it
    — general_lookup now pays that same single cheap call too, rather
    than skipping query formation entirely. Still meaningfully faster
    than deep_research (no multi-hop traversal, no per-hop judging calls,
    which is where deep_research actually spends most of its time), just
    no longer embeds a bare 3-word question and calls that "search."

    Returns a TraversalResult (depth_reached=0, stopped_reason=
    "general_lookup", empty path_log) so every downstream consumer —
    app/reasoning/reasoner.py's answer(), and app/main.py's consult
    stream/result construction — handles this mode with no branching of
    their own; they already only care about `.accumulated`/`.usage`,
    not which retrieval strategy produced them. Records are plain dicts
    shaped like a Neo4j Chunk record (`text`/`document_title`/`grade`/
    `page_start`/`page_end`), so `store.is_chunk()` and `_locator()` see
    a normal chunk — they're duck-typed on the dict shape, not the source.
    """
    search_query, query_usage = form_search_query(question, patient)
    query_text = f"{patient.as_query_text()}\n\nQuestion: {search_query}"
    # Found live, 2026-11-30: real answers going missing despite the
    # source genuinely being in the library, traced to this searching only
    # one phrasing — the LLM-formed search_query. Also embedding the
    # practitioner's raw question (one extra string in the same batched
    # Embedder call, no new LLM reasoning call) searches a second angle
    # instead of trusting one paraphrase to find everything, the same fix
    # applied to seed_search.seed() for the deep_research path.
    raw_text = f"{patient.as_query_text()}\n\nQuestion: {question}"
    query_embedding, raw_embedding = get_client(Role.EMBEDDER).embed([query_text, raw_text])
    k = top_k or cfg.traversal_seed_top_k
    rows = search(query_embedding, top_k=k, min_grade=min_grade,
                 accessible_private_ids=accessible_private_ids, folder=folder, topic=topic)
    raw_rows = search(raw_embedding, top_k=k, min_grade=min_grade,
                      accessible_private_ids=accessible_private_ids, folder=folder, topic=topic)
    # Found live, 2026-11-30: this path was pure embedding similarity —
    # an exact term a semantic embedding doesn't lock onto precisely (a
    # drug name, a lab code, an acronym) could be missed entirely.
    # Keyword search on the formed query (same text seed_search.seed()'s
    # own fulltext hit uses) alongside the two vector searches above,
    # merged the same way — this is the fast path's version of the
    # vector+fulltext hybrid seed_search.seed() already does for
    # deep_research.
    fulltext_rows = search_fulltext(search_query, top_k=k, min_grade=min_grade,
                                    accessible_private_ids=accessible_private_ids,
                                    folder=folder, topic=topic)
    seen_ids: set[str] = set()
    merged_rows = []
    for r in (*rows, *raw_rows, *fulltext_rows):
        if r["id"] in seen_ids:
            continue
        seen_ids.add(r["id"])
        merged_rows.append(r)
    # `score` (cosine similarity to the query, from pgvector_store.search())
    # carried through rather than dropped — the cap below uses it to keep
    # each document's most *relevant* chunks, and a future rerank step can
    # read it without another round-trip to Postgres.
    accumulated = [
        {
            "id": r["id"], "text": r["text"], "document_title": r["document_title"],
            "document_id": r["document_id"], "grade": r["grade"], "score": r["score"],
            "page_start": r["page_start"], "page_end": r["page_end"],
        }
        for r in merged_rows
    ]
    # Found live, 2026-11-30: unlike deep_research (which caps chunks per
    # document via main.py's _cap_chunks_per_document, applied to its
    # final accumulated context), general_lookup had no such cap at all —
    # a single well-matching document could take most of the top_k
    # budget, crowding out the cross-document coverage a real answer
    # often needs (a real benchmark run returned 5 of 15 chunks from one
    # document). Capped here, at the source, so every caller of lookup()
    # (consult, turbo's verification search, Ask the Library) benefits
    # without each call site needing its own cap.
    #
    # Capped on `merged_rows`' own order — the similarity rank pgvector
    # already returned, preserved through the merge above — not on grade.
    # Found live, 2026-11-30 (this cap's own first version): capping after
    # a grade-sort drops a document's *least-trusted* chunks first, which
    # is NOT the same thing as its least-relevant ones — grade is a static
    # per-document trust score, unrelated to which of that document's
    # chunks actually answer this question. Capping by relevance order
    # instead (same fix seed_search.seed()'s own per-document cap already
    # got right) keeps each document's best-matching chunks, never trading
    # a more relevant passage away for an equally-trusted but off-topic one.
    per_doc_count: dict[str, int] = {}
    capped = []
    for c in accumulated:
        doc_id = c["document_id"]
        if per_doc_count.get(doc_id, 0) >= cfg.traversal_max_chunks_per_document_final:
            continue
        per_doc_count[doc_id] = per_doc_count.get(doc_id, 0) + 1
        capped.append(c)
    # Grade no longer filters these results (pgvector_store.search()) —
    # it orders them instead, so a higher-trust source lists (and gets
    # cited) ahead of a lower-trust one for the same question, same
    # reasoning as GraphTraversalRetriever's own sort. Sorted for
    # presentation only, after the relevance-order cap above — never
    # before it.
    capped.sort(key=lambda c: c["grade"], reverse=True)
    accumulated = capped
    return TraversalResult(
        accumulated=accumulated, path_log=[], depth_reached=0,
        stopped_reason="general_lookup", usage=query_usage,
    )

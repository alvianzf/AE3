"""The knowledge graph: Document/Chunk/Entity, replacing the old
Source/Chunk/Topic/Concept schema (app/knowledge.py, retired).

    (:Document {id, title, source_card_summary, topics: [...], grade,
                ingested_at, content_hash, body, ...})
      -[:HAS_CHUNK]->(:Chunk {id, text, embedding, chunk_index})
    (:Chunk)-[:NEXT_CHUNK]->(:Chunk)          reading-order, within a doc
    (:Chunk)-[:MENTIONS]->(:Entity {id, name, type})
    (:Entity)-[:TREATS|CAUSES|...]->(:Entity)  typed clinical relationships,
                                                 extracted by the KG-builder
                                                 role — see upsert_relationship

`grade` (the reliability threshold) is carried forward from the old Source
schema onto Document — the product's existing trust mechanic (MIN_GRADE,
the grade slider) is a stated safety requirement, not something this
rewrite drops.

Topics are a Document property array, not separate :Topic nodes (per the
schema this module implements) — facets()/coverage() below aggregate over
that array with UNWIND instead of traversing a TAGGED edge.

Entity resolution is basic, on purpose (see upsert_entity's docstring) —
flagged as a real TODO, not silently over-engineered on this first pass.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .. import originals
from ..config import get_config
from .driver import session

cfg = get_config()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --- Name canonicalisation ------------------------------------------------
# Ported unchanged from the old knowledge.py's canon()/canon_all() — the
# alias table already covers common clinical abbreviations, and this is
# also the entity-resolution key (see upsert_entity below): two mentions
# that canonicalise to the same string become one Entity node via MERGE.

ALIASES = {
    # elements and analytes
    "fe": "iron", "ferrous": "iron", "ferric": "iron", "iron stores": "iron",
    "serum iron": "iron", "elemental iron": "iron",
    "ferritin level": "ferritin", "serum ferritin": "ferritin",
    "25(oh)d": "vitamin d", "25-oh-d": "vitamin d", "25 hydroxyvitamin d": "vitamin d",
    "25-hydroxyvitamin d": "vitamin d", "calcidiol": "vitamin d",
    "cholecalciferol": "vitamin d", "vitamin d3": "vitamin d", "vit d": "vitamin d",
    "b12": "vitamin b12", "cobalamin": "vitamin b12",
    "mg": "magnesium", "zn": "zinc", "i2": "iodine",
    "hb": "haemoglobin", "hgb": "haemoglobin", "hemoglobin": "haemoglobin",
    "crp": "c-reactive protein",
    # thyroid — "autoimmune thyroid disease" is the broader category, NOT
    # a synonym for Hashimoto's specifically: keeping it a distinct target
    # (not collapsed into "hashimoto thyroiditis") matters, since a
    # passage discussing autoimmune thyroid disease generally (e.g.
    # Graves') would otherwise mislink as being about Hashimoto's.
    "ht": "hashimoto thyroiditis", "hashimoto": "hashimoto thyroiditis",
    "hashimoto's": "hashimoto thyroiditis",
    "hashimoto's thyroiditis": "hashimoto thyroiditis",
    "hashimoto disease": "hashimoto thyroiditis",
    "autoimmune thyroiditis": "autoimmune thyroid disease",
    "aitd": "autoimmune thyroid disease",
    "tsh": "thyroid stimulating hormone", "ft4": "free t4", "t4": "thyroxine",
    "levothyroxine sodium": "levothyroxine", "l-thyroxine": "levothyroxine",
    "tpo antibodies": "thyroid peroxidase antibodies", "anti-tpo": "thyroid peroxidase antibodies",
    # reproductive and metabolic
    "hrt": "hormone replacement therapy", "mht": "hormone replacement therapy",
    "e2": "oestradiol", "estradiol": "oestradiol", "estrogen": "oestrogen",
    "oestrogens": "oestrogen", "progestogen": "progesterone",
    "pcos": "polycystic ovary syndrome", "homa-ir": "insulin resistance",
    "ir": "insulin resistance", "t2dm": "type 2 diabetes",
    "amh": "anti-mullerian hormone", "fsh": "follicle stimulating hormone",
    "bmi": "body mass index", "vte": "venous thromboembolism",
    "dvt": "venous thromboembolism",
    # misc
    "gi": "gastrointestinal", "coeliac": "coeliac disease", "celiac": "coeliac disease",
    "celiac disease": "coeliac disease",
    "tiredness": "fatigue", "exhaustion": "fatigue",
    "hair loss": "hair thinning", "hair shedding": "hair thinning",
    "malabsorption syndrome": "malabsorption",
}
_TARGETS = frozenset(ALIASES.values())
_KEEP_S = ("is", "ss", "us", "es", "sis", "itis", "osis", "asis")


def canon(name: str) -> str:
    n = " ".join(str(name).lower().split()).strip(" .,:;()[]").replace("’", "'")
    if n in _TARGETS:
        return n
    if n in ALIASES:
        return ALIASES[n]
    for variant in (n.replace("'s", ""), n[:-1] if n.endswith("s") else n):
        variant = variant.strip()
        if variant in ALIASES:
            return ALIASES[variant]
        if variant in _TARGETS:
            return variant
    if len(n) > 4 and n.endswith("s") and not n.endswith(_KEEP_S):
        n = n[:-1]
    return n


def canon_all(names) -> list[str]:
    seen, out = set(), []
    for raw in names or []:
        c = canon(raw)
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


# --- Duplicate detection ---------------------------------------------------

def content_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()


def find_by_hash(digest: str) -> dict | None:
    with session() as s:
        rec = s.run(
            "MATCH (doc:Document {content_hash: $h}) RETURN doc.id AS id", h=digest,
        ).single()
    return get_document(rec["id"]) if rec else None


# --- Chunking ---------------------------------------------------------------

def chunk_pages(pages: list[tuple[int | None, str]]) -> list[dict]:
    """Split into passages, carrying the page each one came from.

    Unchanged from the old knowledge.py — chunk_size/chunk_overlap are
    configurable (config.py), the algorithm isn't schema-specific.
    """
    paras: list[tuple[int | None, str]] = []
    for page_no, text in pages:
        for para in text.split("\n\n"):
            para = para.strip()
            if para:
                paras.append((page_no, para))

    passages: list[dict] = []
    buf, buf_pages = "", []

    def flush():
        if buf:
            seen = [p for p in buf_pages if p is not None]
            passages.append({
                "text": buf,
                "page_start": min(seen) if seen else None,
                "page_end": max(seen) if seen else None,
            })

    for page_no, para in paras:
        while len(para) > cfg.chunk_size * 2:
            flush()
            buf, buf_pages = para[: cfg.chunk_size], [page_no]
            flush()
            buf, buf_pages = "", []
            para = para[cfg.chunk_size - cfg.chunk_overlap:]
        if buf and len(buf) + len(para) + 2 > cfg.chunk_size:
            flush()
            tail = buf[-cfg.chunk_overlap:] if cfg.chunk_overlap else ""
            buf = f"{tail}\n\n{para}" if tail else para
            buf_pages = ([buf_pages[-1]] if tail and buf_pages else []) + [page_no]
        else:
            buf = f"{buf}\n\n{para}" if buf else para
            buf_pages.append(page_no)
    flush()
    return passages


# --- Ingestion --------------------------------------------------------------

def ingest_document(
    *, title: str, filename: str, kind: str, origin: str, grade: int,
    source_card_summary: str, topics: list[str], passages: list[dict],
    digest: str, body: str, author: str = "", published: str = "",
    reference: str = "", page_count: int = 0,
    entities_per_passage: list[list[dict]] | None = None,
    relationships: list[dict] | None = None,
    original: tuple[bytes | Path, str, str] | None = None,
    folder_path: str = "",
    owner_practitioner_id: str | None = None,
    is_private: bool = False,
    doc_type: str = "",
    uploaded_by: str = "",
) -> dict:
    """Write a read-and-graded document plus its chunks, entities, and
    typed relationships. Idempotent: content_hash is a uniqueness
    constraint, so re-ingesting the same body raises
    neo4j.exceptions.ConstraintError (caller — ingestion/pipeline.py —
    checks find_by_hash() first for a clean error instead of relying on
    the constraint alone).

    `entities_per_passage[i]` is the list of {name, type} dicts the
    KG-builder role extracted for passages[i]; `relationships` is
    [{head, rel_type, tail}, ...] across the whole document (entities can
    relate across passage boundaries, e.g. a drug mentioned in one
    passage and a condition it treats mentioned in another).
    """
    document_id = str(uuid.uuid4())
    total = len(passages)
    entities_per_passage = entities_per_passage or [[] for _ in passages]
    rows = [
        {"id": f"{document_id}:{i}", "text": p["text"], "chunk_index": i,
         "page_start": p["page_start"], "page_end": p["page_end"],
         "embedding": p.get("embedding")}
        for i, p in enumerate(passages)
    ]
    entity_rows = [
        {"chunk_index": i, "name": canon(e["name"]), "type": e.get("type") or "Unknown"}
        for i, ents in enumerate(entities_per_passage) for e in ents if e.get("name")
    ]

    with session() as s:
        s.run(
            """
            CREATE (doc:Document {id: $id, title: $title, filename: $filename,
                                  kind: $kind, origin: $origin, grade: $grade,
                                  source_card_summary: $summary, ingested_at: $now,
                                  content_hash: $digest, body: $body, topics: $topics,
                                  author: $author, published: $published,
                                  reference: $reference, page_count: $page_count,
                                  char_count: $char_count, passage_count: $total,
                                  folder_path: $folder_path, is_private: $is_private,
                                  owner_practitioner_id: $owner_practitioner_id,
                                  doc_type: $doc_type, uploaded_by: $uploaded_by})
            FOREACH (row IN $rows |
              CREATE (c:Chunk {id: row.id, text: row.text, chunk_index: row.chunk_index,
                               page_start: row.page_start, page_end: row.page_end,
                               embedding: row.embedding})
              CREATE (doc)-[:HAS_CHUNK]->(c))
            """,
            id=document_id, title=title, filename=filename, kind=kind, origin=origin,
            grade=grade, summary=source_card_summary, now=_now(), digest=digest,
            body=body, topics=topics, author=author, published=published,
            reference=reference, page_count=page_count, char_count=len(body),
            total=total, rows=rows, folder_path=normalize_folder_path(folder_path),
            is_private=is_private, owner_practitioner_id=owner_practitioner_id,
            doc_type=doc_type if doc_type in DOC_TYPES else "", uploaded_by=uploaded_by,
        )
        _link_chunks_in_order(s, document_id)
        if entity_rows:
            s.run(
                """
                UNWIND $rows AS row
                MATCH (doc:Document {id: $id})-[:HAS_CHUNK]->(c:Chunk {chunk_index: row.chunk_index})
                MERGE (e:Entity {name: row.name})
                  ON CREATE SET e.id = randomUUID(), e.type = row.type
                MERGE (c)-[:MENTIONS]->(e)
                """,
                id=document_id, rows=entity_rows,
            )
        _upsert_relationships(relationships or [], s)

        if original:
            content, name, media_type = original
            if isinstance(content, Path):
                size = content.stat().st_size
                saved = originals.save_from_path(document_id, content, name)
            else:
                size = len(content)
                saved = originals.save(document_id, content, name)
            if saved:
                s.run(
                    "MATCH (doc:Document {id: $id}) SET doc.original_name = $name, "
                    "doc.original_media_type = $media_type, doc.original_bytes = $size",
                    id=document_id, name=name, media_type=media_type, size=size,
                )
    pages = f", {page_count} page{'s' if page_count != 1 else ''}" if page_count else ""
    log("admin", "ingest",
        f"{title} — {total} passage{'s' if total != 1 else ''}{pages}, grade {grade}")
    return get_document(document_id)


def rechunk_document(document_id: str, passages: list[dict],
                     entities_per_passage: list[list[dict]] | None = None,
                     relationships: list[dict] | None = None) -> dict:
    """Replace a document's Chunk subgraph in place — same document_id,
    title, grade, folder_path, privacy and owner untouched — for
    re-running chunking/embedding on an existing source (e.g. to pick up
    a chunking or embedding fix) without the churn of ingest_document()'s
    delete-and-recreate-with-a-new-id (see scripts/reingest_library.py),
    which would orphan every past citation of the old id.

    Deliberately narrow: only Chunk nodes (and the entity MENTIONS edges
    that die with them) are replaced. `doc.body`/`content_hash`/
    `char_count` (the full extracted text, used for admin search and
    duplicate detection) are left untouched — updating them is a
    separate concern from fixing chunk-level recall, and touching
    content_hash risks colliding with the uniqueness constraint it
    backs. `doc.passage_count` IS updated — it directly describes the
    chunk list this function just replaced, so leaving it stale would be
    a visible bug in the admin UI.

    Entities are MERGEd, never deleted — they can be (and often are)
    shared across documents, so dropping a Chunk here must never drop an
    Entity other documents still point to."""
    entities_per_passage = entities_per_passage or [[] for _ in passages]
    rows = [
        {"id": f"{document_id}:{i}", "text": p["text"], "chunk_index": i,
         "page_start": p["page_start"], "page_end": p["page_end"],
         "embedding": p.get("embedding")}
        for i, p in enumerate(passages)
    ]
    entity_rows = [
        {"chunk_index": i, "name": canon(e["name"]), "type": e.get("type") or "Unknown"}
        for i, ents in enumerate(entities_per_passage) for e in ents if e.get("name")
    ]

    with session() as s:
        s.run(
            """
            MATCH (doc:Document {id: $id})-[:HAS_CHUNK]->(c:Chunk)
            DETACH DELETE c
            """,
            id=document_id,
        )
        s.run(
            """
            MATCH (doc:Document {id: $id})
            SET doc.passage_count = $total
            FOREACH (row IN $rows |
              CREATE (c:Chunk {id: row.id, text: row.text, chunk_index: row.chunk_index,
                               page_start: row.page_start, page_end: row.page_end,
                               embedding: row.embedding})
              CREATE (doc)-[:HAS_CHUNK]->(c))
            """,
            id=document_id, total=len(passages), rows=rows,
        )
        _link_chunks_in_order(s, document_id)
        if entity_rows:
            s.run(
                """
                UNWIND $rows AS row
                MATCH (doc:Document {id: $id})-[:HAS_CHUNK]->(c:Chunk {chunk_index: row.chunk_index})
                MERGE (e:Entity {name: row.name})
                  ON CREATE SET e.id = randomUUID(), e.type = row.type
                MERGE (c)-[:MENTIONS]->(e)
                """,
                id=document_id, rows=entity_rows,
            )
        _upsert_relationships(relationships or [], s)
    log("admin", "rechunk", f"{len(passages)} passage(s)")
    return get_document(document_id)


def link_document(document_id: str, entities_per_passage: list[list[dict]],
                  relationships: list[dict] | None = None) -> int:
    """Attach entities/relationships to an already-ingested document —
    for documents ingested before graph-building ran, or where it failed
    (see unlinked_documents() above and app/main.py's /api/relink).
    Returns edges written."""
    entity_rows = [
        {"chunk_index": i, "name": canon(e["name"]), "type": e.get("type") or "Unknown"}
        for i, ents in enumerate(entities_per_passage) for e in ents if e.get("name")
    ]
    relationships = relationships or []
    if not entity_rows and not relationships:
        return 0
    with session() as s:
        if entity_rows:
            s.run(
                """
                UNWIND $rows AS row
                MATCH (doc:Document {id: $id})-[:HAS_CHUNK]->(c:Chunk {chunk_index: row.chunk_index})
                MERGE (e:Entity {name: row.name})
                  ON CREATE SET e.id = randomUUID(), e.type = row.type
                MERGE (c)-[:MENTIONS]->(e)
                """,
                id=document_id, rows=entity_rows,
            )
        _upsert_relationships(relationships, s)
    return len(entity_rows) + len(relationships)


def _link_chunks_in_order(s, document_id: str) -> None:
    s.run(
        """
        MATCH (doc:Document {id: $id})-[:HAS_CHUNK]->(c:Chunk)
        WITH c ORDER BY c.chunk_index
        WITH collect(c) AS cs
        UNWIND range(0, size(cs) - 2) AS i
          WITH cs[i] AS a, cs[i + 1] AS b
          MERGE (a)-[:NEXT_CHUNK]->(b)
        """,
        id=document_id,
    )


# --- Entity/relationship upsert (also used by ingestion/pipeline.py directly) -

_REL_TYPE_RE = re.compile(r"[^A-Z0-9_]")


def sanitize_relationship_type(raw: str) -> str:
    """Cypher relationship types can't be query-parameterized, so a
    KG-builder-extracted type string is sanitized to a safe identifier
    (uppercase, [A-Z0-9_] only) before being interpolated into a query —
    not restricted to a fixed taxonomy (the spec explicitly says not to
    force one), just made safe to use as an identifier. Falls back to
    RELATED_TO if sanitization leaves nothing usable."""
    cleaned = _REL_TYPE_RE.sub("_", raw.strip().upper().replace(" ", "_")).strip("_")
    if not cleaned:
        return "RELATED_TO"
    if cleaned[0].isdigit():
        # An unquoted Cypher relationship type can't start with a digit
        # ("5-HT2A agonist" sanitizes to "5_HT2A_AGONIST", still invalid)
        # — a query with one raises a syntax error deep inside
        # upsert_relationship(), aborting the whole ingest_document()
        # session and losing every chunk/entity already written for that
        # document, not just the one bad relationship.
        cleaned = f"REL_{cleaned}"
    return cleaned


def upsert_entity(name: str, entity_type: str, s=None) -> str:
    """Resolve-or-create an Entity by normalized name.

    Basic resolution only, as specced: same normalized name = same node,
    regardless of context. TODO (flagged, not silently ignored): this
    will incorrectly merge genuinely distinct entities that happen to
    normalize identically in different contexts (e.g. an abbreviation
    that means different things in different specialties), and won't
    catch two real synonyms that don't share a normalized string and
    aren't in the ALIASES table above. A smarter pass — embedding-based
    entity linking, or a human review queue for low-confidence merges —
    is real follow-up work, not done here.
    """
    key = canon(name)
    close = s is None
    s = s or session()
    try:
        rec = s.run(
            "MERGE (e:Entity {name: $name}) "
            "ON CREATE SET e.id = randomUUID(), e.type = $type "
            "RETURN e.id AS id",
            name=key, type=entity_type or "Unknown",
        ).single()
        return rec["id"]
    finally:
        if close:
            s.close()


def upsert_relationship(head_name: str, rel_type: str, tail_name: str, s=None) -> None:
    rel = sanitize_relationship_type(rel_type)
    close = s is None
    s = s or session()
    try:
        s.run(
            f"""
            MERGE (h:Entity {{name: $head}})
              ON CREATE SET h.id = randomUUID(), h.type = 'Unknown'
            MERGE (t:Entity {{name: $tail}})
              ON CREATE SET t.id = randomUUID(), t.type = 'Unknown'
            MERGE (h)-[:{rel}]->(t)
            """,
            head=canon(head_name), tail=canon(tail_name),
        )
    finally:
        if close:
            s.close()


def _upsert_relationships(relationships: list[dict], s) -> None:
    """Writes every (head, rel_type, tail) triple ingest_document()/
    link_document() were extracted, grouped into one UNWIND query per
    distinct sanitized rel_type rather than one round-trip per
    relationship (upsert_relationship() called in a loop) — a document
    with dozens of extracted relationships used to pay one query per
    relationship for no reason; a relationship type still can't be
    query-parameterized (sanitize_relationship_type's docstring), so the
    type itself is still interpolated, just once per group instead of
    once per relationship."""
    by_type: dict[str, list[dict]] = {}
    for rel in relationships:
        rtype = sanitize_relationship_type(rel["rel_type"])
        by_type.setdefault(rtype, []).append(
            {"head": canon(rel["head"]), "tail": canon(rel["tail"])})
    for rtype, rows in by_type.items():
        s.run(
            f"""
            UNWIND $rows AS row
            MERGE (h:Entity {{name: row.head}})
              ON CREATE SET h.id = randomUUID(), h.type = 'Unknown'
            MERGE (t:Entity {{name: row.tail}})
              ON CREATE SET t.id = randomUUID(), t.type = 'Unknown'
            MERGE (h)-[:{rtype}]->(t)
            """,
            rows=rows,
        )


# --- Admin surface: read/manage documents -----------------------------------

# specs/v4.1's admin Library page (its layout explicitly frozen) reads
# `summary`/`created_at` straight off the API response — this schema's
# real property names are source_card_summary/ingested_at (per the graph
# schema spec), so both are aliased back to the old names here at the API
# boundary rather than touching the frontend. Both names are returned
# (the real one and the alias) so any other caller can use either.
_CARD = """
    doc.id AS id, doc.title AS title, doc.filename AS filename,
    doc.kind AS kind, doc.origin AS origin, doc.grade AS grade,
    doc.source_card_summary AS source_card_summary,
    doc.source_card_summary AS summary,
    doc.ingested_at AS ingested_at, doc.ingested_at AS created_at,
    doc.author AS author, doc.published AS published,
    doc.reference AS reference, doc.page_count AS page_count,
    doc.char_count AS char_count, doc.content_hash AS content_hash,
    doc.topics AS topics, doc.original_name AS original_name,
    doc.original_media_type AS original_media_type,
    doc.original_bytes AS original_bytes,
    coalesce(doc.folder_path, '') AS folder_path,
    coalesce(doc.is_private, false) AS is_private,
    doc.owner_practitioner_id AS owner_practitioner_id,
    coalesce(doc.doc_type, '') AS doc_type,
    coalesce(doc.uploaded_by, '') AS uploaded_by
"""

# The content-type taxonomy a document can be tagged with (specs/v6.11's
# "where do I choose if the source is an article, book, protocol..." gap
# — `kind` is the upload *method* (file/pasted_text/scraped_url), not
# this). Fixed, not free text: a fixed set is both easier to filter by
# and what the Reader can reliably classify into.
DOC_TYPES = [
    "article", "book", "presentation", "education material",
    "lecture notes", "protocol", "picture", "chart", "marketing", "administrative", "other",
]


def normalize_folder_path(path: str) -> str:
    """'/Hormones/Menopause/', '//Hormones//Menopause', and
    'Hormones/Menopause' all collapse to the same 'Hormones/Menopause' —
    specs/v6.8/01's string-prefix folder model treats a folder purely as
    a path string, so this is the one place that string gets a canonical
    shape (segments trimmed, empties dropped) rather than every caller
    re-deriving it slightly differently."""
    segments = [seg.strip() for seg in path.split("/")]
    return "/".join(seg for seg in segments if seg)


def in_scope(record: dict, folder: str = "", topic: str = "") -> bool:
    """A practitioner-chosen library/folder scope — a hard filter, same
    guarantee the grade threshold already has: enforced at seed time
    (retrieval/seed_search.py) and at every traversal hop
    (fetch_hop_neighbors below), never as a ranking preference. `folder`
    matches the folder itself or any subfolder (same STARTS WITH-on-'/'
    convention as delete_folder/rename_folder); `topic` must be one of
    the record's exact tags, same `in doc.topics` check list_documents()
    already uses. Only meaningful for a Chunk-shaped record — callers
    skip this for Entity candidates, which carry no document scope of
    their own (same reasoning the grade check already documents)."""
    if folder:
        fp = record.get("folder_path") or ""
        if fp != folder and not fp.startswith(f"{folder}/"):
            return False
    if topic and topic not in (record.get("topics") or []):
        return False
    return True


def get_document(document_id: str) -> dict | None:
    with session() as s:
        rec = s.run(
            f"""
            MATCH (doc:Document {{id: $id}})
            OPTIONAL MATCH (doc)-[:HAS_CHUNK]->(c:Chunk)
            RETURN {_CARD}, count(DISTINCT c) AS chunks
            """,
            id=document_id,
        ).single()
        return dict(rec) if rec else None


SORTS = {
    "newest": "doc.ingested_at DESC",
    "oldest": "doc.ingested_at ASC",
    "grade_desc": "doc.grade DESC, doc.title",
    "grade_asc": "doc.grade ASC, doc.title",
    "title": "toLower(doc.title)",
}


def _fuzzy_score_doc(q_tokens: list[str], doc: dict) -> float:
    from difflib import SequenceMatcher
    haystack = " ".join(
        str(doc.get(k) or "")
        for k in ("title", "summary", "origin", "author", "filename")
    )
    words = re.findall(r"[a-z0-9]+", haystack.lower())
    if not words or not q_tokens:
        return 0.0
    score = 0.0
    hits = 0
    for qt in q_tokens:
        if qt in words:
            score += 1.0
            hits += 1
        elif any(w.startswith(qt) for w in words):
            score += 0.85
            hits += 1
        elif len(qt) >= 3:
            best = max((SequenceMatcher(None, qt, w).ratio() for w in words if len(w) >= 3), default=0.0)
            if best >= 0.72:
                score += best * 0.8
                hits += 1
    if hits == 0:
        return 0.0
    if hits == len(q_tokens) or hits >= max(1, (len(q_tokens) + 1) // 2):
        return score
    return 0.0


def list_documents(search: str = "", topic: str = "", kind: str = "",
                   min_grade: int = 1, max_grade: int = 10,
                   sort: str = "newest", page: int = 1,
                   per_page: int = 10) -> dict:
    filters = ["doc.grade >= $min_grade", "doc.grade <= $max_grade"]
    params: dict = {"min_grade": min_grade, "max_grade": max_grade}
    if search.strip():
        filters.append(
            "(toLower(doc.title) CONTAINS $q OR toLower(doc.source_card_summary) CONTAINS $q "
            "OR toLower(doc.origin) CONTAINS $q OR toLower(doc.author) CONTAINS $q "
            "OR toLower(doc.filename) CONTAINS $q "
            "OR toLower(coalesce(doc.body, '')) CONTAINS $q)")
        params["q"] = search.strip().lower()
    if kind.strip():
        filters.append("doc.kind = $kind")
        params["kind"] = kind.strip()
    if topic.strip():
        filters.append("$topic IN doc.topics")
        params["topic"] = topic.strip()

    where = " AND ".join(filters)
    order = SORTS.get(sort, SORTS["newest"])
    page = max(1, page)
    per_page = max(1, min(500, per_page))
    params |= {"skip": (page - 1) * per_page, "limit": per_page}

    with session() as s:
        total = s.run(
            f"MATCH (doc:Document) WHERE {where} RETURN count(doc) AS n", **params
        ).single()["n"]
        recs = s.run(
            f"""
            MATCH (doc:Document) WHERE {where}
            WITH doc ORDER BY {order} SKIP $skip LIMIT $limit
            OPTIONAL MATCH (doc)-[:HAS_CHUNK]->(c:Chunk)
            RETURN {_CARD}, count(DISTINCT c) AS chunks
            ORDER BY {order}
            """,
            **params,
        )
        documents = [dict(r) for r in recs]

        if total == 0 and search.strip():
            q_tokens = re.findall(r"[a-z0-9]+", search.strip().lower())
            if q_tokens:
                base_filters = ["doc.grade >= $min_grade", "doc.grade <= $max_grade"]
                base_params: dict = {"min_grade": min_grade, "max_grade": max_grade}
                if kind.strip():
                    base_filters.append("doc.kind = $kind")
                    base_params["kind"] = kind.strip()
                if topic.strip():
                    base_filters.append("$topic IN doc.topics")
                    base_params["topic"] = topic.strip()
                base_where = " AND ".join(base_filters)
                all_recs = s.run(
                    f"""
                    MATCH (doc:Document) WHERE {base_where}
                    OPTIONAL MATCH (doc)-[:HAS_CHUNK]->(c:Chunk)
                    RETURN {_CARD}, count(DISTINCT c) AS chunks
                    """,
                    **base_params,
                )
                scored_docs = []
                for r in all_recs:
                    d = dict(r)
                    sc = _fuzzy_score_doc(q_tokens, d)
                    if sc > 0:
                        scored_docs.append((sc, d))
                scored_docs.sort(key=lambda x: x[0], reverse=True)
                total = len(scored_docs)
                start = (page - 1) * per_page
                documents = [d for _, d in scored_docs[start:start + per_page]]

    pages = max(1, (total + per_page - 1) // per_page)
    # "sources", not "documents" — specs/v4.1's admin Library page (layout
    # frozen) reads response.sources directly; same API-boundary-alias
    # treatment as _CARD's summary/created_at above.
    return {"sources": documents, "total": total, "page": min(page, pages),
            "pages": pages, "per_page": per_page}


def facets() -> dict:
    with session() as s:
        topics = [r["t"] for r in s.run(
            "MATCH (doc:Document) UNWIND doc.topics AS t "
            "RETURN DISTINCT t ORDER BY t")]
        kinds = [r["k"] for r in s.run(
            "MATCH (doc:Document) RETURN DISTINCT doc.kind AS k ORDER BY k")]
        # A folder is "real" two ways (specs/v6.8/01 + its empty-folder
        # addendum): a distinct Document.folder_path value in use, or an
        # explicit :Folder node created ahead of any document landing in
        # it — unioned so a caller sees one flat list either way.
        folders = [r["f"] for r in s.run(
            "MATCH (doc:Document) WHERE doc.folder_path IS NOT NULL AND doc.folder_path <> '' "
            "RETURN DISTINCT doc.folder_path AS f "
            "UNION "
            "MATCH (f:Folder) RETURN f.path AS f "
            "ORDER BY f")]
    return {"topics": topics, "kinds": kinds, "folders": folders}


def create_folder(folder_path: str) -> dict:
    """An explicitly-created folder, so it exists in the tree before any
    document is placed in it — idempotent (MERGE), creating it twice is
    a no-op, not an error."""
    path = normalize_folder_path(folder_path)
    if not path:
        raise ValueError("folder_path must not be empty")
    with session() as s:
        s.run("MERGE (f:Folder {path: $path}) ON CREATE SET f.created_at = $now",
              path=path, now=_now())
    log("admin", "create folder", path)
    return {"path": path}


def delete_folder(folder_path: str) -> list[str]:
    """Deletes the folder itself (its :Folder node, if any) and every
    document in it or a subfolder of it — the common "drag a folder to
    the trash" expectation (Finder/Nautilus both delete recursively, not
    just when empty like a bare `rmdir`). Returns the deleted document
    ids so the caller can mirror the removal into pgvector_store the
    same way a single-document delete already does."""
    path = normalize_folder_path(folder_path)
    if not path:
        raise ValueError("folder_path must not be empty — the root folder can't be deleted")
    with session() as s:
        ids = [r["id"] for r in s.run(
            "MATCH (doc:Document) WHERE doc.folder_path = $path OR doc.folder_path STARTS WITH $prefix "
            "RETURN doc.id AS id",
            path=path, prefix=f"{path}/",
        )]
        s.run(
            """
            MATCH (doc:Document) WHERE doc.id IN $ids
            OPTIONAL MATCH (doc)-[:HAS_CHUNK]->(c:Chunk)
            DETACH DELETE c, doc
            """,
            ids=ids,
        )
        s.run(
            "MATCH (f:Folder) WHERE f.path = $path OR f.path STARTS WITH $prefix DETACH DELETE f",
            path=path, prefix=f"{path}/",
        )
    for document_id in ids:
        originals.delete(document_id)
    log("admin", "delete folder", f"'{path}' ({len(ids)} document(s))")
    return ids


def document_text(document_id: str) -> dict | None:
    with session() as s:
        rec = s.run(
            f"MATCH (doc:Document {{id: $id}}) RETURN {_CARD}, doc.body AS body",
            id=document_id,
        ).single()
        if not rec:
            return None
        passages = s.run(
            """
            MATCH (doc:Document {id: $id})-[:HAS_CHUNK]->(c:Chunk)
            RETURN c.chunk_index AS chunk_index, c.text AS text,
                   c.page_start AS page_start, c.page_end AS page_end
            ORDER BY c.chunk_index
            """,
            id=document_id,
        )
        rows = [dict(p) for p in passages]

    card = dict(rec)
    if not card.get("body"):
        card["body"] = "\n\n".join(p["text"] for p in rows)
        card["body_reconstructed"] = True
    return {**card, "passages": rows}


def _label(doc: dict | None, document_id: str) -> str:
    """Human-readable stand-in for a document in an audit log entry — its
    title, the way the rest of the app (Library, the source detail page)
    always shows a document, never the raw id. Falls back to the id only
    for the edge case where the document is already gone (found live:
    the Postgres-style "MATCH found nothing" no-op)."""
    title = doc and doc.get("title")
    return f"'{title}'" if title else document_id


def set_grade(document_id: str, grade: int) -> dict | None:
    with session() as s:
        s.run("MATCH (doc:Document {id: $id}) SET doc.grade = $grade",
              id=document_id, grade=grade)
    result = get_document(document_id)
    log("admin", "regrade", f"{_label(result, document_id)} → grade {grade}")
    return result


def set_topics(document_id: str, topics: list[str]) -> dict | None:
    """An admin's edit always wins over whatever the Reader suggested at
    ingest time — same relationship folder_path already has to
    suggested_folder. Normalized the same way read_source() already
    normalizes the Reader's own topics (lowercased, trimmed, empties
    dropped) so an admin-added tag and an AI-suggested one are
    interchangeable, not two different shapes of the same thing."""
    cleaned = [t.strip().lower() for t in topics if t.strip()]
    with session() as s:
        s.run("MATCH (doc:Document {id: $id}) SET doc.topics = $topics",
              id=document_id, topics=cleaned)
    result = get_document(document_id)
    log("admin", "set topics", f"{_label(result, document_id)} → {cleaned}")
    return result


def set_folder(document_id: str, folder_path: str) -> dict | None:
    """An admin's explicit placement always wins over whatever the Reader
    suggested at ingest time (specs/v6.8/01) — same "suggestion is just
    the initial value" relationship suggested_grade already has to grade."""
    normalized = normalize_folder_path(folder_path)
    with session() as s:
        s.run("MATCH (doc:Document {id: $id}) SET doc.folder_path = $folder_path",
              id=document_id, folder_path=normalized)
    result = get_document(document_id)
    log("admin", "move to folder", f"{_label(result, document_id)} → '{normalized}'")
    return result


def rename_folder(old_path: str, new_path: str) -> int:
    """Renaming/moving a folder is rewriting the shared path prefix every
    document under it carries — one statement, not a cascade across a
    separate folder hierarchy (there isn't one; specs/v6.8/01). Matches
    the folder itself (doc.folder_path = old) and every subfolder under
    it (doc.folder_path STARTS WITH old + '/'). Returns the number of
    documents moved."""
    old = normalize_folder_path(old_path)
    new = normalize_folder_path(new_path)
    if not old:
        raise ValueError("old_path must not be empty — the root folder can't be renamed")
    if new == old or new.startswith(f"{old}/"):
        raise ValueError(f"can't move '{old}' into itself or one of its own subfolders")
    with session() as s:
        result = s.run(
            """
            MATCH (doc:Document)
            WHERE doc.folder_path = $old OR doc.folder_path STARTS WITH $old_prefix
            SET doc.folder_path = $new + substring(doc.folder_path, size($old))
            RETURN count(doc) AS n
            """,
            old=old, old_prefix=f"{old}/", new=new,
        ).single()
        # Explicitly-created folders (empty or not) move along with the
        # documents — same prefix rewrite, just on :Folder.path instead
        # of Document.folder_path.
        s.run(
            """
            MATCH (f:Folder)
            WHERE f.path = $old OR f.path STARTS WITH $old_prefix
            SET f.path = $new + substring(f.path, size($old))
            """,
            old=old, old_prefix=f"{old}/", new=new,
        )
    count = result["n"] if result else 0
    log("admin", "rename folder", f"'{old}' → '{new}' ({count} document(s))")
    return count


def set_doc_type(document_id: str, doc_type: str) -> dict | None:
    """An admin's classification always wins over whatever the Reader
    suggested at ingest time — same "suggestion is just the initial
    value" relationship grade/folder/topics already have."""
    if doc_type and doc_type not in DOC_TYPES:
        raise ValueError(f"unknown doc_type: {doc_type!r}")
    with session() as s:
        s.run("MATCH (doc:Document {id: $id}) SET doc.doc_type = $doc_type",
              id=document_id, doc_type=doc_type)
    result = get_document(document_id)
    # Logged only on a real match — found in review: the MATCH/SET above
    # is a silent no-op for a nonexistent document_id (the route then
    # correctly 404s), but log() used to fire unconditionally anyway,
    # recording "set doc_type" entries for edits that provably did
    # nothing.
    if result is not None:
        log("admin", "set doc_type", f"{_label(result, document_id)} → '{doc_type}'")
    return result


def set_uploaded_by(document_id: str, uploaded_by: str) -> dict | None:
    """An admin claiming or assigning who uploaded a document — not a
    Reader suggestion like doc_type/grade/folder/topics (there's nothing
    for the Reader to suggest here), but the same "an admin's edit is
    final" shape. Specifically for the documents v6.11's uploaded_by
    capture predates (ingested before that PR, so it's genuinely blank
    with nothing recoverable — found live, 2026-11-04: the audit log's
    'ingest' events all carry the literal string actor='admin', never
    real per-user attribution, so there's no history to backfill from)."""
    with session() as s:
        s.run("MATCH (doc:Document {id: $id}) SET doc.uploaded_by = $uploaded_by",
              id=document_id, uploaded_by=uploaded_by.strip())
    result = get_document(document_id)
    if result is not None:
        log("admin", "set uploaded_by", f"{_label(result, document_id)} → '{uploaded_by.strip()}'")
    return result


def set_private(document_id: str, is_private: bool) -> dict | None:
    """An admin's privacy call (specs/v6.9/01) — who specifically can
    still see it despite this is a separate action
    (core_store.set_document_access()), not bundled into this one."""
    with session() as s:
        s.run("MATCH (doc:Document {id: $id}) SET doc.is_private = $is_private",
              id=document_id, is_private=is_private)
    result = get_document(document_id)
    log("admin", "set private" if is_private else "set public", _label(result, document_id))
    return result


def document_ids_under_folder(folder_path: str) -> list[str]:
    """Every document in this folder or a subfolder of it — the same
    prefix match rename_folder() already uses, exposed on its own so a
    caller that needs the affected ids themselves (bulk-privatizing a
    folder also has to update the pgvector mirror, which has no
    folder_path of its own to match against — app/retrieval/
    pgvector_store.py) isn't stuck re-deriving the match differently."""
    path = normalize_folder_path(folder_path)
    with session() as s:
        recs = s.run(
            "MATCH (doc:Document) WHERE doc.folder_path = $path OR doc.folder_path STARTS WITH $prefix "
            "RETURN doc.id AS id",
            path=path, prefix=f"{path}/",
        )
        return [r["id"] for r in recs]


def set_folder_private(folder_path: str, is_private: bool) -> list[str]:
    """Bulk-privatize (or un-privatize) everything currently in a folder
    — a one-time bulk write over whatever's there right now, not a
    persisted folder-level policy (specs/v6.9/01's explicit tradeoff: a
    document added to this same folder later is public by default,
    same as any new document, and needs its own explicit action).
    Returns the affected document ids so the caller can mirror the same
    change into pgvector_store."""
    ids = document_ids_under_folder(folder_path)
    if ids:
        with session() as s:
            s.run("MATCH (doc:Document) WHERE doc.id IN $ids SET doc.is_private = $is_private",
                  ids=ids, is_private=is_private)
    log("admin", "set folder private" if is_private else "set folder public",
        f"'{normalize_folder_path(folder_path)}' ({len(ids)} document(s))")
    return ids


def delete_document(document_id: str) -> None:
    label = _label(get_document(document_id), document_id)
    with session() as s:
        s.run(
            """
            MATCH (doc:Document {id: $id})
            OPTIONAL MATCH (doc)-[:HAS_CHUNK]->(c:Chunk)
            DETACH DELETE c, doc
            """,
            id=document_id,
        )
    originals.delete(document_id)
    log("admin", "delete", label)


def catalogue(min_grade: int) -> list[dict]:
    """Every document at or above a grade threshold — used by the
    practitioner's per-source weighting page (app/main.py's
    GET /api/me/knowledge), not by retrieval (which is grade-filtered at
    the seed/hop level directly, see fetch_hop_neighbors above)."""
    with session() as s:
        recs = s.run(
            """
            MATCH (doc:Document) WHERE doc.grade >= $min_grade
            OPTIONAL MATCH (doc)-[:HAS_CHUNK]->(c:Chunk)
            RETURN doc.id AS id, doc.title AS title, doc.source_card_summary AS summary,
                   doc.grade AS grade, doc.origin AS origin, doc.kind AS kind,
                   doc.author AS author, doc.published AS published,
                   doc.topics AS topics, doc.original_name AS original_name,
                   coalesce(doc.folder_path, '') AS folder_path,
                   coalesce(doc.is_private, false) AS is_private,
                   count(DISTINCT c) AS passages
            ORDER BY doc.grade DESC, doc.title
            """,
            min_grade=min_grade,
        )
        return [dict(r) for r in recs]


def entities_for(document_id: str, limit: int = 40) -> list[dict]:
    with session() as s:
        return [dict(r) for r in s.run(
            """
            MATCH (:Document {id: $id})-[:HAS_CHUNK]->(:Chunk)-[:MENTIONS]->(e:Entity)
            RETURN e.name AS name, e.type AS type, count(*) AS uses
            ORDER BY uses DESC, name LIMIT $limit
            """, id=document_id, limit=limit)]


def neighbours_of(document_id: str, limit: int = 6) -> list[dict]:
    """Other documents connected to this one, and the entities they share."""
    with session() as s:
        recs = s.run(
            """
            MATCH (:Document {id: $id})-[:HAS_CHUNK]->(:Chunk)-[:MENTIONS]->(e:Entity)
                  <-[:MENTIONS]-(:Chunk)<-[:HAS_CHUNK]-(other:Document)
            WHERE other.id <> $id
            WITH other, collect(DISTINCT e.name) AS shared
            RETURN other.id AS id, other.title AS title, other.grade AS grade,
                   shared, size(shared) AS n
            ORDER BY n DESC, other.grade DESC LIMIT $limit
            """, id=document_id, limit=limit)
        return [dict(r) for r in recs]


def unlinked_documents() -> list[dict]:
    """Documents with no entity mentions — ingested before KG-building ran,
    or extraction failed. Mirrors the old unlinked_sources()."""
    with session() as s:
        recs = s.run(
            """
            MATCH (doc:Document)
            WHERE NOT EXISTS { (doc)-[:HAS_CHUNK]->(:Chunk)-[:MENTIONS]->(:Entity) }
            RETURN doc.id AS id, doc.title AS title
            ORDER BY doc.ingested_at
            """
        )
        return [dict(r) for r in recs]


def all_entities() -> list[dict]:
    with session() as s:
        return [dict(r) for r in s.run(
            "MATCH (e:Entity) RETURN e.name AS name, e.type AS type ORDER BY e.name")]


def merge_entities(groups: list[dict]) -> int:
    """Fold alias Entity nodes into their canonical node, moving MENTIONS
    and every typed relationship with them. `groups` is
    [{canonical, aliases: [...]}, ...]. Returns nodes absorbed.

    **Requires the APOC plugin** (apoc.merge.relationship) — unlike the
    rest of this module, arbitrary-typed relationship redirection can't
    be expressed in plain Cypher (a relationship type isn't a runtime
    value). Confirm APOC is installed on the target Neo4j instance before
    relying on this; it's an admin-only dedup tool, not on the ingestion
    or retrieval hot path, so a missing-APOC failure here is loud and
    low-stakes, not a silent data-quality issue.
    """
    merged = 0
    with session() as s:
        for g in groups:
            res = s.run(
                """
                MERGE (keep:Entity {name: $canonical})
                  ON CREATE SET keep.id = randomUUID(), keep.type = 'Unknown'
                WITH keep
                UNWIND $aliases AS alias
                MATCH (drop:Entity {name: alias})
                WHERE drop <> keep
                CALL (drop, keep) {
                  MATCH (drop)-[r]->(other) WHERE type(r) <> 'MENTIONS'
                  CALL apoc.merge.relationship(keep, type(r), {}, {}, other) YIELD rel
                  RETURN count(*) AS _out
                }
                CALL (drop, keep) {
                  MATCH (other)-[r]->(drop)
                  CALL apoc.merge.relationship(other, type(r), {}, {}, keep) YIELD rel
                  RETURN count(*) AS _in
                }
                DETACH DELETE drop
                RETURN count(*) AS n
                """,
                canonical=g["canonical"], aliases=g["aliases"],
            ).single()
            merged += res["n"] if res else 0
    return merged


def graph_stats() -> dict:
    with session() as s:
        rec = s.run(
            """
            CALL () { MATCH (e:Entity) RETURN count(e) AS entities }
            CALL () { MATCH (:Chunk)-[m:MENTIONS]->(:Entity) RETURN count(m) AS mentions }
            CALL () { MATCH (:Chunk)-[n:NEXT_CHUNK]->(:Chunk) RETURN count(n) AS order_edges }
            CALL () {
              MATCH (h:Entity)-[r]->(t:Entity) WHERE type(r) <> 'MENTIONS'
              RETURN count(r) AS typed_relationships
            }
            RETURN entities, mentions, order_edges, typed_relationships
            """
        ).single()
        return dict(rec)


def concept_graph(limit: int = 80) -> dict:
    """A bounded concept-graph view (specs/v6.13) — the knowledge graph
    this app actually builds at ingest time (typed Entity->Entity
    relationships), not the citation/retrieval graph. 7905+ entities
    exist in production; rendering all of them is neither useful nor
    performant, so this takes the top `limit` by typed-relationship
    degree (how connected a concept is to *other concepts*, not how
    often it's merely mentioned — two different things: a generic term
    can be mentioned constantly across chunks while barely relating to
    anything else) and every typed edge between two entities both in
    that set. MENTIONS edges (Chunk->Entity) are deliberately excluded
    here — this is the concept graph, not the retrieval graph — but
    each node still carries its own mention count for the frontend's
    tooltip/sizing use."""
    with session() as s:
        nodes = [dict(r) for r in s.run(
            """
            MATCH (e:Entity)
            OPTIONAL MATCH (e)-[r]-(:Entity) WHERE type(r) <> 'MENTIONS'
            WITH e, count(r) AS degree
            OPTIONAL MATCH (c:Chunk)-[:MENTIONS]->(e)
            WITH e, degree, count(c) AS mentions
            OPTIONAL MATCH (d:Document)-[:HAS_CHUNK]->(c2:Chunk)-[:MENTIONS]->(e)
            WITH e, degree, mentions, count(DISTINCT d) AS documents
            ORDER BY degree DESC, mentions DESC
            LIMIT $limit
            RETURN e.id AS id, e.name AS name, e.type AS type, degree, mentions, documents
            """,
            limit=limit,
        )]
        ids = [n["id"] for n in nodes]
        edges = [dict(r) for r in s.run(
            """
            MATCH (a:Entity)-[r]->(b:Entity)
            WHERE type(r) <> 'MENTIONS' AND a.id IN $ids AND b.id IN $ids
            RETURN a.id AS source, b.id AS target, type(r) AS rel_type
            """,
            ids=ids,
        )]
    return {"nodes": nodes, "edges": edges}


def concept_documents(entity_id: str, limit: int = 30) -> list[dict]:
    """Return all library documents mentioning a concept, ordered by mention count."""
    with session() as s:
        recs = s.run(
            """
            MATCH (d:Document)-[:HAS_CHUNK]->(c:Chunk)-[:MENTIONS]->(e:Entity {id: $id})
            WITH d, count(DISTINCT c) AS mentions
            ORDER BY mentions DESC, d.grade DESC, d.title
            LIMIT $limit
            RETURN d.id AS id,
                   d.title AS title,
                   d.grade AS grade,
                   coalesce(d.folder_path, '') AS folder_path,
                   coalesce(d.topics, []) AS topics,
                   mentions
            """,
            id=entity_id,
            limit=limit,
        )
        return [dict(r) for r in recs]


def coverage() -> list[dict]:
    # "sources", not "documents" — same API-boundary-alias reasoning as
    # list_documents()/_CARD above (admin Library page's frozen layout).
    with session() as s:
        recs = s.run(
            """
            MATCH (doc:Document) UNWIND doc.topics AS topic
            OPTIONAL MATCH (doc)-[:HAS_CHUNK]->(c:Chunk)
            RETURN topic, count(DISTINCT doc) AS sources, count(DISTINCT c) AS chunks
            ORDER BY chunks DESC, topic
            """
        )
        return [dict(r) for r in recs]


def log(actor: str, action: str, detail: str) -> None:
    with session() as s:
        s.run(
            "CREATE (:AuditEvent {id: $id, ts: $ts, actor: $actor, "
            "action: $action, detail: $detail})",
            id=str(uuid.uuid4()), ts=_now(), actor=actor, action=action, detail=detail,
        )


def audit(limit: int = 100) -> list[dict]:
    with session() as s:
        recs = s.run(
            "MATCH (a:AuditEvent) RETURN a.id AS id, a.ts AS ts, a.actor AS actor, "
            "a.action AS action, a.detail AS detail ORDER BY a.ts DESC LIMIT $limit",
            limit=limit,
        )
        return [dict(r) for r in recs]


def stats() -> dict:
    with session() as s:
        rec = s.run(
            """
            CALL () { MATCH (doc:Document) RETURN count(doc) AS documents }
            CALL () { MATCH (c:Chunk) RETURN count(c) AS chunks }
            CALL () { MATCH (e:Entity) RETURN count(e) AS entities }
            RETURN documents, chunks, entities
            """
        ).single()
        return dict(rec)


# --- Retrieval support: seed search + per-hop traversal ---------------------
# Used by retrieval/seed_search.py and retrieval/traversal.py — kept here
# rather than in retrieval/ because these are still just Cypher against
# this module's schema, same reasoning as every other function above.

_LUCENE_SPECIAL = re.compile(r'([+\-!(){}\[\]^"~*?:\\/&|])')


def _escape_lucene(text: str) -> str:
    """Neo4j's full-text index is Lucene underneath — a query string with
    unescaped Lucene operators (a clinical question containing
    parentheses, a colon, a plus sign: "TSH > 4.5 (subclinical
    hypothyroidism)") throws a query-parse error instead of searching
    for those characters literally. Escaping every special character is
    the standard fix (over trying to enumerate which combinations are
    actually unsafe)."""
    return _LUCENE_SPECIAL.sub(r"\\\1", text)


_LUCENE_RESERVED = frozenset({"and", "or", "not", "to"})


def _fuzzy_lucene_query(text: str) -> str:
    """Build a fuzzy Lucene query so typos and partial/missed names still
    match in Neo4j full-text indexes (`chunk_text_fulltext`,
    `entity_name_fulltext`). Exact terms keep full weight alongside `~1`
    fuzzy / prefix clauses; reserved Lucene boolean words (AND/OR/NOT/TO)
    are excluded so uppercase boolean keywords from LLM-formed queries
    never trigger ParseException."""
    tokens = [
        t for t in re.findall(r"[A-Za-z0-9]+", text or "")
        if t.lower() not in _LUCENE_RESERVED
    ]
    if not tokens:
        return _escape_lucene(text)
    parts: list[str] = []
    for tok in tokens[:12]:
        esc = _escape_lucene(tok.lower())
        if len(tok) >= 4:
            parts.append(f"({esc} OR {esc}~1)")
        elif len(tok) == 3:
            parts.append(f"({esc} OR {esc}*)")
        else:
            parts.append(esc)
    return " ".join(parts)


def seed_chunks_by_vector(embedding: list[float], top_k: int) -> list[dict]:
    """Nearest chunks by cosine similarity. Deliberately NOT grade-filtered
    here — a practitioner's own per-source weight override (never the
    shared admin grade) has to win when the two disagree, and that
    override isn't knowable at this layer. The caller applies the real
    (weight-aware) threshold in Python; see retrieval/seed_search.py."""
    with session() as s:
        recs = s.run(
            """
            CALL db.index.vector.queryNodes('chunk_embedding', $top_k, $embedding)
            YIELD node AS c, score
            MATCH (doc:Document)-[:HAS_CHUNK]->(c)
            RETURN c.id AS id, c.text AS text, c.chunk_index AS chunk_index,
                   c.page_start AS page_start, c.page_end AS page_end,
                   doc.id AS document_id, doc.title AS document_title,
                   doc.grade AS grade, coalesce(doc.is_private, false) AS is_private,
                   coalesce(doc.folder_path, '') AS folder_path,
                   coalesce(doc.topics, []) AS topics, score
            ORDER BY score DESC
            """,
            embedding=embedding, top_k=top_k,
        )
        return [dict(r) for r in recs]


def seed_chunks_by_fulltext(query: str, top_k: int) -> list[dict]:
    """See seed_chunks_by_vector()'s docstring — not grade-filtered here,
    same reasoning."""
    with session() as s:
        recs = s.run(
            """
            CALL db.index.fulltext.queryNodes('chunk_text_fulltext', $search_query)
            YIELD node AS c, score
            MATCH (doc:Document)-[:HAS_CHUNK]->(c)
            RETURN c.id AS id, c.text AS text, c.chunk_index AS chunk_index,
                   c.page_start AS page_start, c.page_end AS page_end,
                   doc.id AS document_id, doc.title AS document_title,
                   doc.grade AS grade, coalesce(doc.is_private, false) AS is_private,
                   coalesce(doc.folder_path, '') AS folder_path,
                   coalesce(doc.topics, []) AS topics, score
            ORDER BY score DESC LIMIT $top_k
            """,
            search_query=_fuzzy_lucene_query(query), top_k=top_k,
        )
        return [dict(r) for r in recs]


def seed_entities_by_fulltext(query: str, top_k: int) -> list[dict]:
    with session() as s:
        recs = s.run(
            """
            CALL db.index.fulltext.queryNodes('entity_name_fulltext', $search_query)
            YIELD node AS e, score
            RETURN e.id AS id, e.name AS name, e.type AS type, score
            ORDER BY score DESC LIMIT $top_k
            """,
            search_query=_fuzzy_lucene_query(query), top_k=top_k,
        )
        return [dict(r) for r in recs]


def is_chunk(node: dict) -> bool:
    """True for a Chunk record, false for an Entity record — both shapes
    come back from seed_chunks_by_vector()/seed_chunks_by_fulltext()/
    seed_entities_by_fulltext()/fetch_hop_neighbors() as plain dicts with
    no type tag, so every caller across retrieval/ and reasoning/ needs
    this same test. Centralized here (instead of four independent,
    already-diverging reimplementations) so a future change to this
    module's column aliasing only has one call site to update."""
    return node.get("text") is not None


def node_type(node: dict) -> str:
    """An Entity's clinical category (Condition, Medication, ...), or a
    fallback label if one was never set. Every query in this module that
    returns an Entity aliases the column as `type` — use this instead of
    guessing a field name per call site."""
    return node.get("type") or "unknown type"


def neighbors_by_embedding(chunk_id: str, top_k: int) -> list[dict]:
    """Nearest chunks to a given chunk's own stored embedding — the
    agentic retrieval loop's find_similar tool (app/retrieval/agentic.py)
    uses this to reach a related passage in a different document, the
    same connectivity an Entity-hop was providing, without touching the
    Entity graph at all. Excludes the chunk itself from its own results.
    Returns [] for an unknown chunk_id rather than raising — a tool call
    on a stale/mistaken id should come back empty, not crash the loop."""
    with session() as s:
        rec = s.run(
            "MATCH (c:Chunk {id: $id}) RETURN c.embedding AS embedding", id=chunk_id,
        ).single()
        if not rec or rec["embedding"] is None:
            return []
        recs = s.run(
            """
            CALL db.index.vector.queryNodes('chunk_embedding', $top_k, $embedding)
            YIELD node AS c, score
            WHERE c.id <> $chunk_id
            MATCH (doc:Document)-[:HAS_CHUNK]->(c)
            RETURN c.id AS id, c.text AS text, c.chunk_index AS chunk_index,
                   c.page_start AS page_start, c.page_end AS page_end,
                   doc.id AS document_id, doc.title AS document_title,
                   doc.grade AS grade, coalesce(doc.is_private, false) AS is_private,
                   coalesce(doc.folder_path, '') AS folder_path,
                   coalesce(doc.topics, []) AS topics, score
            ORDER BY score DESC
            """,
            embedding=rec["embedding"], top_k=top_k + 1, chunk_id=chunk_id,
        )
        return [dict(r) for r in recs][:top_k]


def entities_mentioned_by_chunks(chunk_ids: list[str], max_degree: int = 300,
                                 limit: int = 30) -> list[dict]:
    """The specific Entity nodes a set of chunks mentions — capped and sorted
    by ascending degree so rare, high-signal clinical concepts come first and
    platform-wide mega-hubs ('inflammation': 1872 edges, 'oestrogen': 1825,
    'stress': 1676 — found live, 2026-12-02) are excluded rather than flooding
    every hop with unranked noise."""
    if not chunk_ids:
        return []
    with session() as s:
        recs = s.run(
            """
            MATCH (c:Chunk)-[:MENTIONS]->(e:Entity)
            WHERE c.id IN $ids
            WITH DISTINCT e, COUNT { (e)--() } AS deg
            WHERE deg >= 2 AND deg <= $max_degree
            RETURN e.id AS id, e.name AS name, e.type AS type
            ORDER BY deg ASC
            LIMIT $limit
            """,
            ids=chunk_ids, max_degree=max_degree, limit=limit,
        )
        return [dict(r) for r in recs]


def fetch_hop_neighbors(frontier_ids: list[str], visited_ids: set[str],
                        min_grade: int, limit: int,
                        weights: dict[str, int] | None = None,
                        accessible_private_ids: set[str] | None = None,
                        folder: str = "", topic: str = "") -> list[dict]:
    """Unvisited Chunk neighbors of the current frontier — reached either
    directly (NEXT_CHUNK, or an Entity frontier node's MENTIONS) or in one
    2-step entity bridge (Chunk)-[:MENTIONS]->(Entity)<-[:MENTIONS]-(Chunk)
    prioritizing rare/specific shared entities (2 <= degree <= 300) and
    skipping mega-hubs ('inflammation', 'oestrogen', 'stress', etc.).

    Always returns real Chunk passages rather than bare Entity nodes — found
    live, 2026-12-02: returning bare Entity nodes consumed hop slots and LLM
    judge capacity on zero-text labels while forcing a second LLM round-trip
    just to reach the neighboring document's actual passage.

    `min_grade`/`weights` are trust signals for final sorting, never gates.
    `accessible_private_ids` and `folder`/`topic` (`in_scope()`) are hard
    access/scope filters re-applied at every hop."""
    if not frontier_ids:
        return []
    accessible_private_ids = accessible_private_ids or set()
    with session() as s:
        recs = s.run(
            """
            CALL () {
                UNWIND $frontier_ids AS fid
                MATCH (n:Chunk|Entity {id: fid})-[r]-(neighbor:Chunk)
                WHERE NOT neighbor.id IN $visited_ids AND neighbor.id IS NOT NULL
                RETURN neighbor, type(r) AS via
                LIMIT $limit
              UNION
                UNWIND $frontier_ids AS fid
                MATCH (n:Chunk {id: fid})-[:MENTIONS]->(e:Entity)
                WITH DISTINCT e, COUNT { (e)--() } AS deg
                WHERE deg >= 2 AND deg <= 300
                ORDER BY deg ASC
                LIMIT 20
                MATCH (e)<-[:MENTIONS]-(neighbor:Chunk)
                WHERE NOT neighbor.id IN $visited_ids AND neighbor.id IS NOT NULL
                RETURN neighbor, 'MENTIONS' AS via
                LIMIT $limit
            }
            WITH DISTINCT neighbor, collect(via)[0] AS via
            MATCH (doc:Document)-[:HAS_CHUNK]->(neighbor)
            RETURN neighbor.id AS id, labels(neighbor) AS labels, via,
                   null AS name, null AS type,
                   neighbor.text AS text, neighbor.chunk_index AS chunk_index,
                   neighbor.page_start AS page_start, neighbor.page_end AS page_end,
                   doc.id AS document_id, doc.title AS document_title, doc.grade AS grade,
                   coalesce(doc.is_private, false) AS is_private,
                   coalesce(doc.folder_path, '') AS folder_path,
                   coalesce(doc.topics, []) AS topics
            LIMIT $limit
            """,
            frontier_ids=frontier_ids, visited_ids=list(visited_ids), limit=limit,
        )
        candidates = [dict(r) for r in recs]
    return [
        c for c in candidates
        if c.get("grade") is not None
        and (not c.get("is_private") or c.get("document_id") in accessible_private_ids)
        and in_scope(c, folder, topic)
    ]


def fetch_ppr_subgraph(
    seed_ids: list[str],
    max_degree: int = 300,
    max_chunks: int = 180,
    accessible_private_ids: set[str] | None = None,
    folder: str = "",
    topic: str = "",
) -> dict:
    """Fetch a bounded local Chunk-Entity-Entity-Chunk subgraph around
    `seed_ids` with inverse-degree weights `1 / sqrt(deg(e))`, 1-hop typed
    Entity->Entity clinical bridges, and Cypher-level scope/privacy filters
    for Personalized PageRank propagation (`app/retrieval/ppr.py`)."""
    if not seed_ids:
        return {"edges": [], "chunks": {}}
    import math
    accessible = list(accessible_private_ids or set())
    folder = (folder or "").strip().strip("/")
    topic = (topic or "").strip()

    scope_where = (
        "WHERE (coalesce(doc.is_private, false) = false OR doc.id IN $accessible) "
        "AND ($folder = '' OR coalesce(doc.folder_path, '') = $folder "
        "     OR coalesce(doc.folder_path, '') STARTS WITH $folder_prefix) "
        "AND ($topic = '' OR $topic IN coalesce(doc.topics, []))"
    )
    scope_params = {
        "accessible": accessible,
        "folder": folder,
        "folder_prefix": f"{folder}/" if folder else "",
        "topic": topic,
    }

    edges: list[tuple[str, str, float]] = []
    chunks: dict[str, dict] = {}
    entity_ids: list[str] = []
    seen_entities: set[str] = set()

    with session() as s:
        # 1. Seed chunks -> degree-bounded entities -> scoped neighbor chunks
        recs = s.run(
            f"""
            UNWIND $seed_ids AS sid
            MATCH (seed:Chunk {{id: sid}})-[:MENTIONS]->(e:Entity)
            WITH seed, e, COUNT {{ (e)<-[:MENTIONS]-() }} AS deg
            WHERE deg >= 2 AND deg <= $max_degree
            ORDER BY deg ASC
            WITH seed, e, deg LIMIT 250
            MATCH (e)<-[:MENTIONS]-(nbr:Chunk)
            MATCH (doc:Document)-[:HAS_CHUNK]->(nbr)
            {scope_where}
            RETURN seed.id AS seed_id, e.id AS entity_id, deg,
                   nbr.id AS id, nbr.text AS text, nbr.chunk_index AS chunk_index,
                   nbr.page_start AS page_start, nbr.page_end AS page_end,
                   doc.id AS document_id, doc.title AS document_title, doc.grade AS grade,
                   coalesce(doc.is_private, false) AS is_private,
                   coalesce(doc.folder_path, '') AS folder_path,
                   coalesce(doc.topics, []) AS topics
            LIMIT $max_rows
            """,
            seed_ids=seed_ids, max_degree=max_degree, max_rows=max_chunks * 3,
            **scope_params,
        )
        for r in recs:
            d = dict(r)
            deg = max(2, int(d.pop("deg", 2)))
            w = 1.0 / math.sqrt(deg)
            sid = d.pop("seed_id")
            eid = d.pop("entity_id")
            edges.append((sid, eid, w))
            edges.append((eid, d["id"], w))
            chunks.setdefault(d["id"], d)
            if eid not in seen_entities:
                seen_entities.add(eid)
                entity_ids.append(eid)

        # 2. Direct NEXT_CHUNK sequence links from seed chunks
        seq_recs = s.run(
            f"""
            UNWIND $seed_ids AS sid
            MATCH (seed:Chunk {{id: sid}})-[:NEXT_CHUNK]-(nbr:Chunk)
            MATCH (doc:Document)-[:HAS_CHUNK]->(nbr)
            {scope_where}
            RETURN seed.id AS seed_id,
                   nbr.id AS id, nbr.text AS text, nbr.chunk_index AS chunk_index,
                   nbr.page_start AS page_start, nbr.page_end AS page_end,
                   doc.id AS document_id, doc.title AS document_title, doc.grade AS grade,
                   coalesce(doc.is_private, false) AS is_private,
                   coalesce(doc.folder_path, '') AS folder_path,
                   coalesce(doc.topics, []) AS topics
            LIMIT $max_seq
            """,
            seed_ids=seed_ids, max_seq=len(seed_ids) * 2,
            **scope_params,
        )
        for r in seq_recs:
            d = dict(r)
            sid = d.pop("seed_id")
            edges.append((sid, d["id"], 0.6))
            chunks.setdefault(d["id"], d)

        # 3. 1-hop typed Entity -> Entity clinical bridges
        if entity_ids:
            rel_recs = s.run(
                f"""
                UNWIND $entity_ids AS eid
                MATCH (e1:Entity {{id: eid}})-[r]-(e2:Entity)
                WHERE type(r) <> 'MENTIONS'
                WITH e1, e2, COUNT {{ (e2)<-[:MENTIONS]-() }} AS deg2
                WHERE deg2 >= 1 AND deg2 <= $max_degree
                WITH e1, e2, deg2 LIMIT 120
                MATCH (e2)<-[:MENTIONS]-(nbr:Chunk)
                MATCH (doc:Document)-[:HAS_CHUNK]->(nbr)
                {scope_where}
                RETURN e1.id AS e1_id, e2.id AS e2_id, deg2,
                       nbr.id AS id, nbr.text AS text, nbr.chunk_index AS chunk_index,
                       nbr.page_start AS page_start, nbr.page_end AS page_end,
                       doc.id AS document_id, doc.title AS document_title, doc.grade AS grade,
                       coalesce(doc.is_private, false) AS is_private,
                       coalesce(doc.folder_path, '') AS folder_path,
                       coalesce(doc.topics, []) AS topics
                LIMIT $max_rel_rows
                """,
                entity_ids=entity_ids[:60], max_degree=max_degree,
                max_rel_rows=max_chunks, **scope_params,
            )
            for r in rel_recs:
                d = dict(r)
                deg2 = max(1, int(d.pop("deg2", 1)))
                e1_id = d.pop("e1_id")
                e2_id = d.pop("e2_id")
                edges.append((e1_id, e2_id, 0.8))
                edges.append((e2_id, d["id"], 1.0 / math.sqrt(deg2)))
                chunks.setdefault(d["id"], d)

    return {"edges": edges, "chunks": chunks}


def link_citation(parent_document_id: str, child_document_id: str, url: str = "") -> bool:
    """Create a `(parent:Document)-[:CITES {url}]->(child:Document)` provenance
    edge so crawled reference documents (and their extracted concepts) trace
    back to the citing document and expert (`parent.title`, `parent.author`)."""
    if not parent_document_id or not child_document_id or parent_document_id == child_document_id:
        return False
    with session() as s:
        rec = s.run(
            """
            MATCH (p:Document {id: $parent_id})
            WITH p
            MATCH (c:Document {id: $child_id})
            MERGE (p)-[r:CITES]->(c)
            SET r.url = CASE WHEN $url <> '' THEN $url ELSE coalesce(r.url, '') END
            RETURN p.title AS parent_title, coalesce(p.author, '') AS parent_author
            """,
            parent_id=parent_document_id,
            child_id=child_document_id,
            url=url,
        ).single()
        if rec is None:
            return False
        parent_title = (rec["parent_title"] or "").strip()
        parent_author = (rec["parent_author"] or "").strip()
        if parent_title:
            label = f"{parent_title} ({parent_author})" if parent_author else parent_title
            s.run(
                """
                MATCH (c:Document {id: $child_id})
                SET c.cited_by = CASE
                    WHEN c.cited_by IS NULL THEN [$label]
                    WHEN NOT $label IN c.cited_by THEN c.cited_by + $label
                    ELSE c.cited_by
                END
                """,
                child_id=child_document_id,
                label=label,
            )
    return True


def link_entity_synonyms(
    entity_names: list[str],
    *,
    threshold: float = 0.92,
    max_existing: int = 2500,
    embed_fn=None,
) -> int:
    """Auto-link newly ingested Entity nodes to existing semantically-equivalent
    Entity nodes (`[:SAME_AS {score}]`) using the Rust ONNX embedder.

    Because `fetch_ppr_subgraph()` traverses 1-hop `Entity -[r]- Entity`
    edges (`type(r) <> 'MENTIONS'`), `[:SAME_AS]` links let PPR bridge
    synonyms (e.g. 'vitamin d3' <-> 'cholecalciferol') automatically without
    destructive node merges. Best-effort; skips when `ONNX_SERVICE_URL` is
    unset (unless `embed_fn` is provided for tests).
    """
    import os
    names = sorted({canon(n) for n in entity_names if n and n.strip()})
    if not names:
        return 0
    if embed_fn is None:
        if not os.environ.get("ONNX_SERVICE_URL", "").strip():
            return 0
        from ..clients.local_embedder import LocalEmbedderClient
        client = LocalEmbedderClient()
        embed_fn = client.embed

    with session() as s:
        existing = s.run(
            "MATCH (e:Entity) RETURN e.id AS id, e.name AS name, coalesce(e.type, 'Unknown') AS type "
            "LIMIT $lim",
            lim=max_existing,
        ).data()
    if not existing:
        return 0

    existing_by_name = {r["name"]: r for r in existing if r.get("name")}
    target_names = [n for n in names if n in existing_by_name]
    pool_names = [r["name"] for r in existing if r.get("name")]
    if not target_names or len(pool_names) < 2:
        return 0

    all_texts = list(dict.fromkeys(target_names + pool_names))
    vecs: list[list[float]] = []
    try:
        for i in range(0, len(all_texts), 64):
            vecs.extend(embed_fn(all_texts[i:i + 64]))
    except Exception:
        return 0
    vec_by_name = {t: v for t, v in zip(all_texts, vecs)}

    pairs: list[dict] = []
    for n in target_names:
        v1 = vec_by_name.get(n)
        if not v1:
            continue
        t1 = existing_by_name[n]["type"]
        id1 = existing_by_name[n]["id"]
        for m in pool_names:
            if m == n:
                continue
            t2 = existing_by_name[m]["type"]
            if t1 != "Unknown" and t2 != "Unknown" and t1 != t2:
                continue
            v2 = vec_by_name.get(m)
            if not v2:
                continue
            sim = sum(a * b for a, b in zip(v1, v2))
            if sim >= threshold:
                pairs.append({"id1": id1, "id2": existing_by_name[m]["id"], "score": round(float(sim), 4)})

    if not pairs:
        return 0
    with session() as s:
        s.run(
            """
            UNWIND $pairs AS p
            MATCH (a:Entity {id: p.id1})
            WITH a, p
            MATCH (b:Entity {id: p.id2})
            MERGE (a)-[r:SAME_AS]->(b)
            SET r.score = p.score
            """,
            pairs=pairs[:200],
        )
    return len(pairs[:200])


def expand_citation_weights(weights: dict[str, int]) -> dict[str, int]:
    """Propagate practitioner per-source weights along `(:Document)-[:CITES]->(:Document)`
    so crawled reference documents inherit the practitioner's weight for the
    citing source/expert unless the practitioner explicitly overrode the child."""
    if not weights:
        return weights
    parent_ids = list(weights.keys())
    out = dict(weights)
    try:
        with session() as s:
            rows = s.run(
                """
                UNWIND $parent_ids AS pid
                MATCH (p:Document {id: pid})-[:CITES]->(c:Document)
                RETURN p.id AS parent_id, c.id AS child_id
                """,
                parent_ids=parent_ids,
            ).data()
        for r in rows:
            pid = r["parent_id"]
            cid = r["child_id"]
            if cid not in weights:
                pw = weights.get(pid)
                if pw is not None:
                    out[cid] = max(out.get(cid, pw), pw)
    except Exception:
        return weights
    return out

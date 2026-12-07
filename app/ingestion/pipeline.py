"""Ingestion: new source in -> Document + Chunks + Entities + typed
relationships in the graph, idempotent on content_hash.

    Reader (Qwen3.6-27B)        -> source card (title/summary/topics/grade)
    chunk_pages()                -> passages (app/graph/store.py, unchanged
                                     chunking logic, schema-agnostic)
    Embedder (Qwen3-Embedding-8B) -> one embedding per chunk
    KG-builder (MedGemma-27B)    -> entities + relationships per chunk
    store.ingest_document()      -> one write, all of the above together
"""
from __future__ import annotations

import logging
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..clients.llm_client import NO_THINKING, Role, get_client
from ..graph import store
from ..retrieval import pgvector_store

READER_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string", "description": "Short descriptive title."},
        "summary": {"type": "string",
                    "description": "2-3 sentences on what this source covers."},
        "topics": {"type": "array", "items": {"type": "string"},
                   "description": "1-4 topics reflecting the primary subject matter. "
                                  "Reuse an existing library topic ONLY if it genuinely fits. "
                                  "For marketing, commercial, promotional, or administrative materials, "
                                  "assign functional domain topics (e.g. 'marketing', 'operations', 'branding') "
                                  "and NEVER apply clinical specialty or condition tags."},
        "suggested_grade": {"type": "integer",
                            "description": "Reliability 1-10. Peer-reviewed "
                                           "guidelines and clinical protocols score "
                                           "high (7-10); general clinical articles score medium (4-6); "
                                           "marketing, brochures, commercial promotions score low (1-3)."},
        "author": {"type": "string", "description": "Empty string if not stated."},
        "published": {"type": "string", "description": "Empty string if not stated."},
        "reference": {"type": "string", "description": "Empty string if none."},
        "suggested_folder": {
            "type": "string",
            "description": "A suggested folder path (e.g. 'Hormones/Menopause' or 'Marketing'), "
                           "taken from the library's existing folder list wherever "
                           "one genuinely fits. Empty string if none fits well — never "
                           "invent a folder name close to but different from an "
                           "existing one.",
        },
        "doc_type": {
            "type": "string",
            "enum": list(store.DOC_TYPES),
            "description": "What kind of source this is (e.g. 'article', 'book', 'protocol', 'marketing', 'administrative', 'education material', 'other').",
        },
    },
    "required": ["title", "summary", "topics", "suggested_grade", "author",
                 "published", "reference", "suggested_folder", "doc_type"],
    "additionalProperties": False,
}

READER_SYSTEM = (
    "You prepare sources for a knowledge library. Read the source, "
    "title it, summarise it, classify its document type, tag its topics, record what it says "
    "about its own provenance, and propose a reliability grade from 1 to 10 based on the "
    "strength of its evidence and the authority of its origin. Be honest about "
    "weak sources — the grade decides what's allowed to reach a traversal. "
    "For author/published/reference: report only what the text itself states; "
    "an empty string beats a fabricated citation.\n\n"
    "DOMAIN MINDFULNESS & CLASSIFICATION:\n"
    "- Distinguish clinical material (diagnostics, pathophysiology, clinical trials, protocols, "
    "therapies) from marketing, commercial, promotional, or operational material (brochures, "
    "clinic advertisements, promotional campaigns, service pricing, pitch decks, business overviews).\n"
    "- If a document is marketing or promotional, set doc_type to 'marketing'. "
    "If it is administrative or operational, set doc_type to 'administrative'.\n"
    "- Marketing, commercial, and promotional materials MUST be graded low (1-3) because they "
    "are commercial copy, not peer-reviewed clinical evidence.\n"
    "- TAGGING RULES: Topics are the shelves a practitioner browses by. Reuse an existing topic "
    "ONLY when it genuinely fits the actual content. NEVER tag marketing, promotional, or "
    "administrative documents with clinical condition tags or broad clinical specialty labels "
    "(such as 'integrated medicine', 'integrative medicine', 'functional medicine', 'cardiology', "
    "'oncology') just because a clinic or healthcare provider is mentioned or offering the service. "
    "For marketing or commercial materials, assign accurate functional tags such as 'marketing', "
    "'branding', 'clinic operations', or 'commercial strategy'."
)

# Catch-all clinical specialty umbrella terms that should never be tagged on marketing/administrative docs
DISALLOWED_CLINICAL_TAGS_FOR_NON_CLINICAL = {
    "integrated medicine", "integrative medicine", "functional medicine",
    "general medicine", "clinical medicine", "medicine", "internal medicine",
    "healthcare", "medical care", "health", "wellness",
}

# Generic umbrella non-entities, specialties, and marketing buzzwords that should never
# enter the clinical knowledge graph as standalone Entity nodes.
DISALLOWED_GENERIC_ENTITIES = {
    "integrated medicine", "integrative medicine", "functional medicine",
    "medicine", "healthcare", "wellness", "health", "hospital", "clinic",
    "treatment", "treatments", "therapy", "therapies", "service", "services",
    "marketing", "advertisement", "promotion", "consultation",
    "patient", "patients", "doctor", "practitioner", "physician", "staff",
    "care", "medical care", "vitality", "longevity",
}

# Extensible on purpose — MedGemma's actual output decides what's real, this
# is guidance for the extraction prompt, not an enforced enum (see
# app/graph/store.py's sanitize_relationship_type for how a novel type gets
# made safe to write, not rejected).
SUGGESTED_ENTITY_TYPES = [
    "Condition", "Medication", "Symptom", "LabFinding", "Procedure",
    "AnatomicalSite",
]
SUGGESTED_RELATIONSHIP_TYPES = [
    "TREATS", "CAUSES", "CONTRAINDICATED_WITH", "INDICATES", "INTERACTS_WITH",
]

KG_BUILDER_SCHEMA = {
    "type": "object",
    "properties": {
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Specific clinical entity name in its standard form."},
                    "type": {"type": "string",
                             "description": "A clinical category, e.g. " +
                                            ", ".join(SUGGESTED_ENTITY_TYPES) +
                                            " — use another specific clinical category if none fits."},
                },
                "required": ["name", "type"],
                "additionalProperties": False,
            },
            "description": "Only genuine biomedical and clinical entities. "
                           "Return an EMPTY array if the passage is promotional, marketing, "
                           "operational, conversational, or lacks concrete biomedical substance.",
        },
        "relationships": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "head": {"type": "string", "description": "An entity name from entities above."},
                    "rel_type": {"type": "string",
                                "description": "A relationship type, e.g. " +
                                               ", ".join(SUGGESTED_RELATIONSHIP_TYPES) +
                                               " — use another clinical relationship if none fits."},
                    "tail": {"type": "string", "description": "An entity name from entities above."},
                },
                "required": ["head", "rel_type", "tail"],
                "additionalProperties": False,
            },
            "description": "Only validated clinical/biological relationships between the extracted entities. "
                           "Empty array if none.",
        },
    },
    "required": ["entities", "relationships"],
    "additionalProperties": False,
}

KG_BUILDER_SYSTEM = (
    "You extract a clinical knowledge graph from one passage of a document.\n\n"
    "DOMAIN MINDFULNESS & PASSAGE RELEVANCE:\n"
    "- Only extract entities and relationships from passages that contain genuine clinical, "
    "biomedical, or pharmacological substance.\n"
    "- CRITICAL RULE — EMPTY RESULT FOR NON-CLINICAL CONTENT: If this passage is marketing, "
    "commercial, promotional, administrative, operational, legal, conversational, or describes "
    "clinic services, pricing, business offerings, or general wellness claims without concrete "
    "biomedical facts, you MUST return:\n"
    "  {\"entities\": [], \"relationships\": []}\n"
    "- FORBIDDEN NON-ENTITIES: Do NOT extract generic specialties, umbrella fields, clinic or "
    "business names, promotional slogans, or administrative titles as clinical entities. "
    "Never extract terms such as 'integrated medicine', 'integrative medicine', 'functional medicine', "
    "'medicine', 'healthcare', 'wellness', 'clinic', 'hospital', 'doctor', 'patient', 'treatment', "
    "or 'services' as entities.\n\n"
    "TRUE BIOMEDICAL ENTITIES ONLY:\n"
    "List the specific clinical entities this passage actually discusses — conditions (e.g. Type 2 Diabetes), "
    "medications (e.g. Metformin), symptoms, lab findings, diagnostic/therapeutic procedures, "
    "or anatomical sites. Use the passage's own terminology, not an abbreviation you'd have to expand.\n\n"
    "FACTUAL CLINICAL RELATIONSHIPS ONLY:\n"
    "Then list the relationships this passage explicitly states or clearly implies between those entities "
    "— what treats what, what causes what, what's contraindicated with what, what indicates what, "
    "what interacts with what. Only relationships the passage actually supports — do not infer from "
    "outside general knowledge. NEVER fabricate clinical relationships for marketing claims "
    "(e.g. never output relationships like 'integrated medicine TREATS wellness')."
)


def _reader_sample(text: str, budget: int = 40_000) -> str:
    """Beginning + middle + end slices, not a plain head-truncate — Reader
    writes a title/summary/grade for the *whole* document, so a source
    whose substance is concentrated past the first `budget` characters
    (an abstract-then-appendices paper, a long transcript) would
    otherwise get graded/summarized on its intro alone. Still bounded,
    unlike full chunk-and-stitch (extract_article) — that exists because
    verbatim reproduction can't skip anything; Reader's job is already a
    lossy summary, so a representative sample is honest, not a shortcut.
    40_000 matches _SAFE_INPUT_CHARS below (same conservative chars/token
    math, verified safe there) — kept as a literal default here rather
    than importing that name forward, since it's defined later in this
    module and Reader's own max_tokens=2_000 leaves even more headroom
    than extract_article's 20_000 does anyway.

    Found live: a real ~39K-token document still exceeded the dedicated
    Reader deployment's 40_960 ceiling even after max_tokens was cut to
    2_000 (input alone left ~1 token of headroom) — the input itself has
    to be bounded, not just the requested output.
    """
    if len(text) <= budget:
        return text
    third = budget // 3
    start, mid_point = text[:third], len(text) // 2
    middle = text[mid_point - third // 2: mid_point + third // 2]
    end = text[-third:]
    return (
        f"{start}\n\n[... middle of document ...]\n\n{middle}"
        f"\n\n[... end of document ...]\n\n{end}"
    )


def read_source(text: str, filename: str, kind: str, origin: str,
                known_topics: list[str] | None = None,
                known_folders: list[str] | None = None) -> dict:
    shelves = known_topics or []
    folders = known_folders or []
    prompt = (
        f"Topics already used in this library (reuse ONLY if genuinely relevant to the source's actual content):\n"
        f"{', '.join(sorted(shelves)) or '(the library is empty)'}\n\n"
        f"Folders already used in this library (reuse ONLY if genuinely relevant):\n"
        f"{', '.join(sorted(folders)) or '(no folders yet)'}\n\n"
        f"Filename: {filename}\nKind: {kind}\nStated origin: {origin}\n\n"
        f"Source text:\n---\n{_reader_sample(text)}\n---"
    )
    # max_tokens=10_000, not chat_json()'s 20_000 default: READER_SCHEMA's
    # output (a title, 2-3 sentence summary, up to 4 topics, a grade) is small,
    # and _reader_sample() caps the prompt around ~11K tokens so 10_000 leaves
    # plenty of headroom under a 40_960 total-token ceiling. At the same time,
    # 2_000 was too tight for reasoning models like zai-org/GLM-5.3-Flash that
    # ignore NO_THINKING and spend ~4K+ reasoning_tokens before emitting JSON
    # (found live: 2_000 hit finish_reason='length' with empty content='').
    card, _usage = get_client(Role.READER).chat_json(
        READER_SYSTEM, prompt, READER_SCHEMA, max_tokens=10_000, extra_body=NO_THINKING)
    card["suggested_grade"] = max(1, min(10, int(card["suggested_grade"])))
    raw_topics = [t.strip().lower() for t in card.get("topics", []) if t.strip()]
    doc_type = str(card.get("doc_type", "")).strip().lower()

    # Post-processing domain mindfulness:
    # If the document is marketing or administrative, strip generic clinical specialty tags
    # that LLMs commonly hallucinate (such as "integrated medicine" / "integrative medicine").
    combined_text = (card.get("title", "") + " " + card.get("summary", "") + " " + filename).lower()
    is_marketing = (doc_type == "marketing") or any(
        kw in combined_text
        for kw in ["marketing", "promotional", "campaign", "advertisement", "brochure", "sales pitch", "pricing plan"]
    )
    is_admin = (doc_type == "administrative")

    if is_marketing or is_admin:
        raw_topics = [
            t for t in raw_topics
            if t not in DISALLOWED_CLINICAL_TAGS_FOR_NON_CLINICAL
        ]
        if is_marketing:
            card["suggested_grade"] = min(card["suggested_grade"], 3)
            if not raw_topics or not any(t in raw_topics for t in ["marketing", "promotion", "promotional", "commercial", "business"]):
                raw_topics.insert(0, "marketing")
        elif is_admin:
            if not raw_topics or not any(t in raw_topics for t in ["administrative", "operations", "administration", "policy"]):
                raw_topics.insert(0, "administrative")

    card["topics"] = raw_topics[:4]
    for f in ("author", "published", "reference"):
        card[f] = card.get(f, "").strip()
    card["suggested_folder"] = store.normalize_folder_path(card.get("suggested_folder", ""))
    return card


EXTRACT_ARTICLE_SYSTEM = (
    "You are given the text content of a web page, already stripped of "
    "script/style tags. Extract only the main article/content text — the "
    "words a human reader came to this page to read. Discard navigation "
    "menus, headers, footers, cookie banners, ads, related-article lists, "
    "comment sections, and site chrome.\n\n"
    "Do not summarize, rephrase, shorten, or otherwise alter the content "
    "you keep. Reproduce it verbatim, word for word, exactly as it appears "
    "in the source. Your only job is deciding what is content and what is "
    "chrome — never editing the content itself."
)


# Ceiling math for one extract_article() call: the dedicated Qwen3-32B
# deployment Reader runs on caps max_model_len at 40_960 tokens, input +
# output combined, and hard-errors (openai.BadRequestError) above it —
# same trap chat_json() hit, see app/clients/llm_client.py. max_tokens is
# fixed at 20_000 (comfortably covers reproducing even a full chunk
# verbatim — this extraction never summarizes, so output is never larger
# than input), which leaves ~20_960 tokens of headroom for input + system
# prompt. Using a conservative 3 chars/token (worse than English prose's
# typical ~4, same spirit as checker.py's _MAX_EVIDENCE_CHARS headroom
# choice), 40_000 input chars is only ~13,334 tokens — plus the ~150-token
# system prompt and 20_000 max_tokens, that's ~33,500 of the 40_960
# ceiling, leaving real margin for tokenizer variance. 40_000 chars is
# also the exact size this function's single-call path already ran at
# safely in production before this fix (it used to hard-truncate to
# exactly this), so it's a doubly-verified safe chunk size, not just a
# fresh estimate.
_SAFE_INPUT_CHARS = 40_000


def _chunk_text(text: str, max_chars: int = _SAFE_INPUT_CHARS) -> list[str]:
    """Split text into pieces no larger than max_chars, for the chunk-
    and-stitch fallback below. Pure and network-free so the "should this
    input be chunked, and into how many pieces" decision is unit-testable
    without hitting the LLM.

    Prefers to break at a paragraph boundary, then a sentence boundary,
    only falling back to a hard character cut if neither exists near the
    target size — scraper.py's _strip_text() already joins block-level
    page content with '\\n', so a paragraph break is almost always a real
    content edge, not a mid-sentence cut. Deliberately no overlap between
    chunks: extract_article() reproduces kept content verbatim rather
    than summarizing across a boundary, so overlapping text would just
    get reproduced by both calls and show up twice in the stitched
    result — splitting cleanly at a real edge avoids the mid-sentence-cut
    problem overlap exists to solve, without that duplication risk.
    """
    if len(text) <= max_chars:
        return [text]
    chunks = []
    while len(text) > max_chars:
        window = text[:max_chars]
        split_at = window.rfind("\n\n")
        if split_at < max_chars // 2:
            split_at = window.rfind("\n")
        if split_at < max_chars // 2:
            split_at = window.rfind(". ")
            if split_at != -1:
                split_at += 1  # keep the period with the sentence it ends
        if split_at < max_chars // 2:
            split_at = max_chars  # nothing reasonable nearby — hard cut
        chunks.append(text[:split_at])
        text = text[split_at:]  # keep the boundary chars so chunks reconstruct exactly
    if text:
        chunks.append(text)
    return chunks


def _extract_chunk(chunk_text: str, url: str) -> str:
    """One extract_article() call over one chunk. Split out so both the
    single-call path and the multi-chunk fallback share identical prompt
    wiring — a chunked extraction must behave exactly like the unchunked
    one, just run more than once."""
    text, _usage = get_client(Role.READER).chat_text(
        EXTRACT_ARTICLE_SYSTEM,
        f"URL: {url}\n\nPage text:\n---\n{chunk_text}\n---",
        max_tokens=20_000,
        extra_body=NO_THINKING,
    )
    return text


def extract_article(stripped_text: str, url: str) -> str:
    """Plain-text output, not a JSON-schema call — the output *is* the
    document body. Role.READER — a bounded extraction task, not one that
    needs a stronger model.

    Single call for anything that fits in one (the common case, unchanged
    behavior/latency from before this fix). Only when stripped_text is
    long enough to blow the real token ceiling (see _SAFE_INPUT_CHARS
    above) does it split into sequential chunks and run one call per
    chunk in parallel — safe because this extraction is verbatim, not
    summarization: each chunk's kept content stands on its own, so there's
    no cross-chunk meaning to merge, just text to stitch back in order.
    Same ThreadPoolExecutor convention as ingest()'s extract_graph() fan-
    out below.
    """
    chunks = _chunk_text(stripped_text)
    if len(chunks) == 1:
        return _extract_chunk(chunks[0], url)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda c: _extract_chunk(c, url), chunks))
    return "".join(results)


def extract_graph(passage_text: str) -> dict:
    """One KG-builder call for one passage. Returns {entities, relationships}
    in the shape store.ingest_document() expects.
    Enforces domain mindfulness: rejects generic non-entities and drops dangling
    or fabricated relationships."""
    prompt = f"Passage:\n---\n{passage_text}\n---"
    result, _usage = get_client(Role.GRAPH_BUILDER).chat_json(
        KG_BUILDER_SYSTEM, prompt, KG_BUILDER_SCHEMA, extra_body=NO_THINKING)

    raw_entities = result.get("entities") or []
    raw_relationships = result.get("relationships") or []

    # Clean, filter, and deduplicate entities
    valid_entities = []
    seen_names = set()
    name_map = {}  # lowercased name -> canonical preserved name

    for ent in raw_entities:
        if not isinstance(ent, dict):
            continue
        raw_name = str(ent.get("name", "")).strip()
        # strip common outer punctuation marks
        clean_name = raw_name.strip(".,;:\"'()[]{}*`")
        lower_name = clean_name.lower()

        # Validation checks
        if not clean_name or len(clean_name) < 2:
            continue
        if lower_name in DISALLOWED_GENERIC_ENTITIES:
            continue
        if lower_name in seen_names:
            continue

        ent_type = str(ent.get("type", "")).strip()
        if not ent_type:
            ent_type = "Condition"

        seen_names.add(lower_name)
        name_map[lower_name] = clean_name
        valid_entities.append({"name": clean_name, "type": ent_type})

    # Filter and validate relationships
    valid_relationships = []
    seen_rels = set()

    for rel in raw_relationships:
        if not isinstance(rel, dict):
            continue
        head = str(rel.get("head", "")).strip().strip(".,;:\"'()[]{}*`")
        tail = str(rel.get("tail", "")).strip().strip(".,;:\"'()[]{}*`")
        rel_type = str(rel.get("rel_type", "")).strip()

        head_lower = head.lower()
        tail_lower = tail.lower()

        # Both endpoints must be valid surviving entities
        if head_lower not in seen_names or tail_lower not in seen_names:
            continue
        # No self-loops or empty rel types
        if head_lower == tail_lower or not rel_type:
            continue

        rel_key = (head_lower, rel_type.upper(), tail_lower)
        if rel_key in seen_rels:
            continue
        seen_rels.add(rel_key)

        valid_relationships.append({
            "head": name_map[head_lower],
            "rel_type": rel_type,
            "tail": name_map[tail_lower],
        })

    return {
        "entities": valid_entities,
        "relationships": valid_relationships,
    }


MERGE_SCHEMA = {
    "type": "object",
    "properties": {
        "groups": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "canonical": {"type": "string", "description": "The label to keep."},
                    "aliases": {"type": "array", "items": {"type": "string"},
                                "description": "Labels to fold into it."},
                },
                "required": ["canonical", "aliases"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["groups"],
    "additionalProperties": False,
}

MERGE_SYSTEM = (
    "You tidy the entity index of a clinical knowledge graph. You are given the "
    "entity names currently in use. Some are the same idea written differently, "
    "and while they stay separate the graph cannot connect the material that "
    "uses them.\n\n"
    "Group only labels that mean the SAME thing — an abbreviation and its "
    "expansion, a synonym, a spelling or plural variant, a possessive. Choose the "
    "clearest full clinical name as the canonical form.\n\n"
    "Do NOT group things that are merely related, or a specific case under a "
    "general one — merging those would make the graph claim two different "
    "clinical entities are the same thing.\n\n"
    "Return only the groups that need merging. An empty list is the right "
    "answer when nothing does."
)


def suggest_entity_merges(names: list[str]) -> list[dict]:
    """Ask which existing Entity names are the same idea. Returns merge
    groups for store.merge_entities()."""
    if len(names) < 2:
        return []
    # Role.CHECKER, not Role.GRAPH_BUILDER: unlike extract_graph() above,
    # this isn't a per-passage, ingest-time-volume call — it's one batched
    # call over the whole entity index, triggered manually from the admin
    # consolidate-maintenance action. Low volume, and getting it wrong
    # (per MERGE_SYSTEM's own warning) corrupts the graph by claiming two
    # distinct clinical entities are the same thing — exactly the
    # quality-sensitive/low-volume shape Checker's tier is costed for.
    result, _usage = get_client(Role.CHECKER).chat_json(
        MERGE_SYSTEM, "Entity names in use:\n" + "\n".join(f"- {n}" for n in sorted(names)),
        MERGE_SCHEMA, extra_body=NO_THINKING,
    )
    groups = []
    for g in result["groups"]:
        canonical = " ".join(g["canonical"].lower().split())
        aliases = [" ".join(a.lower().split()) for a in g["aliases"]]
        aliases = [a for a in aliases if a and a != canonical and a in names]
        if canonical and aliases:
            groups.append({"canonical": canonical, "aliases": aliases})
    return groups


def strip_repeated_boilerplate(pages: list[tuple[int | None, str]]) -> list[tuple[int | None, str]]:
    """Drops lines that recur verbatim across a third or more of a
    multi-page source's pages — running headers/footers, copyright
    lines, slide-template chrome — before chunking ever sees them.

    Found live, 2026-11-30, benchmarking the app's answer against plain
    Claude on the same question: the real retrieved chunks for a slide-
    deck source (a PDF export of lecture slides, not a book) were full of
    "©2025 Precision Analytical Inc." repeated once per slide, bare page
    numbers, and template chrome interleaved with the real content —
    store.chunk_pages() packs paragraphs (its unit is text between blank
    lines) up to chunk_size with no idea that a given line is boilerplate
    rather than content, so a slide's genuinely short bullet list ends up
    diluted by the same repeated copyright line appearing in almost every
    chunk from that document. That thins out how much actual clinical
    content fits in the chunk_size budget and gives the Reasoner
    fragments to describe instead of substance to synthesize from.

    Only lines that repeat across *many distinct pages* are touched — a
    line genuinely worth stating once per page in real prose essentially
    never also repeats verbatim word-for-word on a third of a document's
    other pages, so this doesn't risk cutting real content, only template
    chrome. A book-style source with few/no repeated pages is a no-op
    (the threshold is never met), so this is safe to run unconditionally
    rather than only for a detected "slide deck" filetype."""
    if len(pages) < 4:
        return pages
    page_line_sets = [set(ln.strip() for ln in text.split("\n") if ln.strip()) for _, text in pages]
    counts = Counter(line for lines in page_line_sets for line in lines)
    threshold = max(3, len(pages) // 3)
    boilerplate = {line for line, n in counts.items() if n >= threshold and len(line) < 200}
    if not boilerplate:
        return pages
    cleaned = []
    for page_no, text in pages:
        kept_lines = [ln for ln in text.split("\n") if ln.strip() not in boilerplate]
        cleaned.append((page_no, "\n".join(kept_lines)))
    return cleaned


CHUNK_CONTEXT_SYSTEM = (
    "You write one short sentence that anchors a passage pulled out of a "
    "larger document, so the passage can be found by semantic search even "
    "when it never repeats the document's own subject matter by name "
    '(e.g. "the levels were within normal range" naming no test by itself).\n\n'
    "State what this specific passage covers and how it relates to the "
    "document it's from. Describe only what the passage itself contains — "
    "never invent facts, never summarize the document as a whole, never "
    "add information the passage doesn't state. One sentence, plain prose, "
    "no preamble."
)


def generate_chunk_context(document_title: str, chunk_text: str) -> tuple[str, dict]:
    """One Role.GRAPH_BUILDER call per chunk — the full version of
    Anthropic's published "Contextual Retrieval" technique
    chunk_embedding_text()'s own docstring anticipated building: a real
    LLM-written sentence anchoring the chunk to its document, not just
    the free filename-stem prefix. Reuses Role.GRAPH_BUILDER (same role
    extract_graph() already pays once per chunk, same "many calls per
    ingest, so cost/speed matters more than on Reasoner/Checker" reasoning
    that role's own comment in llm_client.py already gives) rather than
    minting a new role for one more per-chunk call.

    Deliberately NOT Anthropic's own full version, which sends the whole
    document as context (practical there because of prompt caching this
    app has no equivalent infrastructure for) — grounds the blurb on the
    chunk's own text plus the document's title only. Cheaper and weaker
    than whole-document grounding, but still real LLM judgment anchoring
    the chunk's actual content, not just a filename guess.

    Returns (blurb, usage) — ("", zero usage) on any failure (timeout,
    malformed response), so one bad chunk degrades to the filename-only
    anchor rather than failing the whole ingest; callers fall back to
    chunk_embedding_text()'s filename-only behavior when blurb is empty."""
    prompt = f"Document: {document_title}\n\nPassage:\n---\n{chunk_text}\n---"
    try:
        text, usage = get_client(Role.GRAPH_BUILDER).chat_text(
            CHUNK_CONTEXT_SYSTEM, prompt, max_tokens=200, extra_body=NO_THINKING)
        return text.strip(), usage
    except Exception as exc:
        logging.warning("chunk context generation failed, falling back to filename-only: %s", exc)
        return "", {"input_tokens": 0, "output_tokens": 0}


def chunk_embedding_text(filename: str, chunk_text: str, context: str = "") -> str:
    """What actually gets embedded for a chunk — NOT what gets stored as
    its `text` (every call site keeps storing the plain chunk text; only
    the string handed to the Embedder changes).

    Found live, 2026-11-30, researching recall gaps: a chunk embedded
    alone has no idea what document it's from — "the levels were within
    normal range" is nearly unfindable for a query naming the actual test
    if the chunk itself never repeats that term. This is a cheap version
    of Anthropic's own published "Contextual Retrieval" technique
    (prepending context before embedding, not before display): the
    source filename, cleaned into a readable phrase, costs nothing to add
    (known before a single LLM call runs) and gives every chunk's
    embedding at least the document's own subject matter to anchor on.

    `context` — an optional, real LLM-written anchor sentence from
    generate_chunk_context(), used in place of the filename stem when
    given (strictly better grounding: the model actually read the
    chunk, a filename only guesses). Still falls back to the filename
    stem when `context` is empty — either because the caller never
    asked for one (the two client-document-upload paths in app/main.py
    stay filename-only: interactive, latency-sensitive, one client's own
    files, not the shared library — the extra per-chunk LLM call isn't
    worth it there) or generate_chunk_context() itself failed on that
    chunk. Only affects embedding — only applies to a document ingested
    (or re-ingested) after this function existed, since an embedding is
    computed once and stored, not recomputed per query."""
    anchor = context.strip() if context else " ".join(
        Path(filename).stem.replace("_", " ").replace("-", " ").split())
    return f"{anchor}\n\n{chunk_text}" if anchor else chunk_text


def ingest(*, text: str, filename: str, kind: str, origin: str,
          pages: list[tuple[int | None, str]] | None = None,
          original: tuple | None = None) -> dict:
    """Full pipeline: read -> chunk -> embed -> extract graph -> write.

    `pages` is [(page_number, text), ...] (None for unpaginated text) —
    same shape store.chunk_pages() already expects. Raises ValueError if
    this exact content has already been ingested (idempotency check,
    before any LLM calls run — no point paying for re-reading a duplicate).
    """
    digest = store.content_hash(text)
    existing = store.find_by_hash(digest)
    if existing is not None:
        raise ValueError(f"Already ingested as '{existing['title']}' ({existing['id']})")

    facets = store.facets()
    # specs/v9/01 (candidate B): read_source()'s result (`card`) is only
    # consumed in store.ingest_document() below, not in between — nothing
    # stops it from running concurrently with chunking+embedding. These
    # used to run strictly in series (reader, then chunk, then embed) for
    # no reason visible in the code; this saves the full wall-clock cost
    # of whichever side finishes first. Same calls, same results, same
    # final store.ingest_document() call — only the order changes.
    passages = store.chunk_pages(strip_repeated_boilerplate(pages) if pages else [(None, text)])
    if not passages:
        raise ValueError("Source produced no passages after chunking.")

    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        card_future = pool.submit(
            read_source, text, filename, kind, origin,
            known_topics=facets["topics"], known_folders=facets["folders"])

        # Found live, 2026-11-30: a real, per-chunk LLM-written context
        # blurb (generate_chunk_context()) anchors a chunk's embedding
        # far better than the filename-stem-only version — the full
        # version chunk_embedding_text()'s own docstring originally
        # deferred for cost. Built now; run concurrently across chunks
        # (same pattern + same cost/speed reasoning as the extract_graph
        # fan-out below — many calls per ingest, Role.GRAPH_BUILDER is
        # the cheap/fast role for exactly that reason), one failed blurb
        # degrades to the filename-only anchor rather than failing the
        # whole ingest (generate_chunk_context()'s own fallback).
        contexts: list[str] = [""] * len(passages)

        def _context(i: int, title: str, chunk_text: str) -> tuple[int, str]:
            blurb, _usage = generate_chunk_context(title, chunk_text)
            return i, blurb

        with ThreadPoolExecutor(max_workers=8) as context_pool:
            context_futures = [
                context_pool.submit(_context, i, Path(filename).stem, p["text"])
                for i, p in enumerate(passages)
            ]
            for future in context_futures:
                i, blurb = future.result()
                contexts[i] = blurb

        embeddings = get_client(Role.EMBEDDER).embed(
            [chunk_embedding_text(filename, p["text"], contexts[i]) for i, p in enumerate(passages)])
        chunk_embed_elapsed = time.monotonic() - t0

        card = card_future.result()
    reader_chunk_embed_elapsed = time.monotonic() - t0
    logging.info(
        "ingest stage timing for %s: reader+chunk+embed (parallel) took "
        "%.2fs wall-clock (chunk+embed side alone: %.2fs) — before/after "
        "comparison for specs/v9/01's 30%% target",
        filename, reader_chunk_embed_elapsed, chunk_embed_elapsed)

    for i, p in enumerate(passages):
        p["embedding"] = embeddings[i] if i < len(embeddings) else None

    # Graph-building is additive — never lose the document, or another
    # passage's already-extracted entities, over one passage's failure.
    # Caught per-passage, not around the whole loop, matching
    # app/main.py's inline copy of this same flow (_ingest_pages) — a
    # transient extraction error here used to abort the whole ingest.
    #
    # Run concurrently — each passage's extract_graph() call is fully
    # independent (no shared state, no ordering dependency), and this
    # used to run one call, wait, next call: live-timed at ~26s for 10
    # passages, ~44% of a real ingest's total time (specs/v6.1/01).
    # max_workers=8 is a plain default, not tuned against a real Nebius
    # rate limit — lower it if a large document ever triggers 429s.
    entities_per_passage: list[list[dict] | None] = [None] * len(passages)
    all_relationships: list[dict] = []

    def _extract(i: int, text: str) -> tuple[int, list[dict], list[dict]]:
        try:
            graph = extract_graph(text)
            return i, graph["entities"], graph["relationships"]
        except Exception as exc:
            logging.warning("knowledge-graph extraction failed for a passage of %s: %s",
                            filename, exc)
            return i, [], []

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_extract, i, p["text"]) for i, p in enumerate(passages)]
        for future in futures:
            i, entities, rels = future.result()
            entities_per_passage[i] = entities
            all_relationships.extend(rels)

    result = store.ingest_document(
        title=card["title"], filename=filename, kind=kind, origin=origin,
        grade=card["suggested_grade"], source_card_summary=card["summary"],
        topics=card["topics"], passages=passages, digest=digest, body=text,
        author=card["author"], published=card["published"],
        reference=card["reference"],
        page_count=max((pn or 0 for pn, _ in (pages or [])), default=0),
        entities_per_passage=entities_per_passage, relationships=all_relationships,
        original=original, folder_path=card["suggested_folder"],
    )

    # Mirror into the pgvector store for the "general lookup" fast-RAG
    # path (app/retrieval/pgvector_store.py) — same as app/main.py's
    # _run_ingest() does for the web-upload path. Found live, 2026-11-30:
    # this CLI path (app/cli.py's cmd_ingest, the only caller of this
    # function) never had this mirror at all, so any document ingested
    # this way landed in Neo4j (visible to Deep Research) but stayed
    # permanently invisible to General Lookup, which only ever queries
    # chunk_embeddings — with no error or indication anything was
    # missing. Additive, not load-bearing: the Neo4j write above already
    # succeeded and is the source of truth, so a failure here shouldn't
    # fail the whole ingest — logged, not raised.
    try:
        pgvector_store.save_chunk_embeddings(
            document_id=result["id"], document_title=result["title"],
            grade=result["grade"],
            chunks=[{"id": f"{result['id']}:{i}", **p} for i, p in enumerate(passages)],
            folder_path=result.get("folder_path", ""), topics=result.get("topics", []),
        )
    except Exception:
        logging.exception("pgvector mirror failed for %s (Neo4j write already succeeded)",
                          result["id"])

    return result

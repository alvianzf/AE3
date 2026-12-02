"""Turbo mode — a practitioner opt-in (practitioners.turbo_mode_enabled,
unlocked on the Profile page) that inverts the normal consult order.

Every other consult path retrieves evidence FIRST, then has the Reasoner
write an answer citing only what was retrieved, then has the Checker
verify every sentence against that same evidence. Turbo mode skips
retrieval before generation entirely: the model answers directly from its
own clinical knowledge, given only the practitioner's library's document
TITLES as lightweight context (what topics are covered, not their
content) — then a real RAG search runs AFTERWARD, specifically to check
whether the draft's claims have any basis in the library.

This is explicitly the risky path: the practitioner sees text that has
not yet been grounded in anything. Confirmed with the user: unsupported
claims are kept, not stripped — app/main.py's consult route does not call
_strip_unsupported for a turbo-mode answer, only attaches whatever
app/reasoning/llm_checker.py's check() (reused completely unmodified —
see that module) finds unsupported, for the frontend to disclose.
"""
from __future__ import annotations

from ..clients.llm_client import Role, get_client
from ..graph import store
from ..patient.context import PatientContext


def list_accessible_titles(practitioner_id: str, accessible_private_ids: set[str],
                           folder: str = "", topic: str = "") -> list[str]:
    """Document titles only — no content, no embeddings, no retrieval —
    so draft_answer() below knows what the library covers without ever
    reading it. Reuses store.catalogue() (metadata-only Cypher scan) with
    the exact is_private/accessible-grant filter app/main.py's
    me_knowledge() already applies, plus store.in_scope() for folder/topic
    scoping parity with every other retrieval path (seed_search.seed()
    applies the same filter for the same reason).

    Deliberately NOT grade-filtered — store.catalogue(1) gets everything.
    Found live, 2026-11-30: this used to call store.catalogue(min_grade),
    which (unlike every other retrieval path in this app) actually
    excludes a candidate below the threshold rather than just sorting by
    it — grade is a trust signal everywhere else, never a gate (see
    seed_search.seed()'s own docstring), and a bare title carries no
    content to need gating in the first place."""
    cards = store.catalogue(1)
    cards = [c for c in cards if not c.get("is_private") or c["id"] in accessible_private_ids]
    cards = [c for c in cards if store.in_scope(c, folder, topic)]
    return [c["title"] for c in cards if c.get("title")]


TURBO_DRAFT_SYSTEM = (
    "You are an experienced functional health practitioner advising a "
    "fellow practitioner during a consultation. Answer the question the "
    "way you normally would, in full — draw on everything you know, "
    "explain your reasoning, structure the answer however best suits the "
    "question (prose, headings, lists, whatever reads best). This is "
    "ordinary LLM inference: think and write naturally, not in a "
    "clipped or artificially terse style.\n\n"
    "The one real constraint: you are given a list of titles from the "
    "practitioner's own reference library below, purely so you know what "
    "topics they have material on — you have NOT read these documents "
    "and have no idea what's actually in them beyond the title. Never "
    "quote, cite, attribute a specific figure to, or claim to summarize "
    "one of these titles — that would be fabrication. You may mention "
    "that a title looks relevant so the practitioner knows to go check "
    "it themselves, but the substance of your answer comes from your own "
    "general knowledge, not from pretending to have read the list. For "
    "the same reason, never use citation markers like [1] or [2] "
    "anywhere in your answer — nothing has been retrieved for this "
    "answer, so any such marker would be fabricated by construction.\n\n"
    "Weigh the client's specific conditions, medications, and labs where "
    "they're actually relevant to the question."
)


def _build_draft_prompt(question: str, patient: PatientContext, titles: list[str],
                        pattern_context: str | None) -> str:
    titles_block = (
        "\n".join(f"- {t}" for t in titles) if titles
        else "(no titles available — answer from your own knowledge alone)"
    )
    pattern_block = f"\n\n{pattern_context}" if pattern_context else ""
    return (
        f"Client context:\n{patient.as_query_text()}\n\n"
        f"Titles in the practitioner's reference library (titles only, you have not "
        f"read these):\n{titles_block}\n\n"
        f"Practitioner's question: {question}{pattern_block}"
    )


def draft_answer_streaming(question: str, patient: PatientContext, titles: list[str],
                           pattern_context: str | None = None):
    """Same (kind, payload) streaming shape as reasoner.answer_streaming()
    — yields ("delta", text_chunk) as it's generated, then exactly one
    ("done", (text, usage)) at the end. Role.REASONER, same tier the
    normal grounded answer uses: this is the text the practitioner reads
    first, same stakes as any other answer this app produces, arguably
    higher since it's unverified — the latency win in Turbo mode comes
    from skipping retrieval, not from a cheaper model."""
    prompt = _build_draft_prompt(question, patient, titles, pattern_context)
    parts: list[str] = []
    usage = {"input_tokens": 0, "output_tokens": 0}
    # Found live, 2026-11-30 (app/reasoning/reasoner.py's _NO_THINKING
    # comment has the full story): no extra_body here — on the Anthropic
    # provider, Role.REASONER already gets adaptive thinking regardless of
    # what's passed; this draft, answering from general knowledge with no
    # retrieved evidence to lean on, is exactly the kind of call that
    # benefits from it. On Nebius this is currently a no-op (REASONER_MODEL
    # defaults to a non-thinking Instruct checkpoint) but stays correct.
    for kind, payload in get_client(Role.REASONER).chat_text_stream(
            TURBO_DRAFT_SYSTEM, prompt, max_tokens=20_000):
        if kind == "delta":
            parts.append(payload)
            yield "delta", payload
        elif kind == "thinking":
            continue
        else:
            usage = payload
    yield "done", ("".join(parts), usage)

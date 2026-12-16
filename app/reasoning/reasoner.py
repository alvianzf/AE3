"""Final step: the pruned, accumulated KB context + raw patient data go to
KIMI-K3 (Role.REASONER) once per query — this is where the expensive
reasoning belongs, per the brief; every earlier LLM call in the pipeline
(Reader/KG-builder at ingest time, Answer Engine's seed-query-forming and
per-hop relevance judging at query time) is deliberately cheap and fast.
"""
from __future__ import annotations

import html
import json
import logging
import re
from dataclasses import dataclass

from ..clients.llm_client import NO_THINKING, LLMClient, Role, get_client
from ..graph import store
from ..patient.context import PatientContext
from ..retrieval.pgvector_store import is_source_listing_query
from ..retrieval.traversal import TraversalResult

# moonshotai/Kimi-K3's hidden chain-of-thought pass cost 30-120s+ per
# call with no visible quality difference on this app's prompts (found
# live, 2026-09-14) — this used to be applied unconditionally to every
# Reasoner call for that reason. Found live, 2026-11-30, researching why
# answers sometimes read as reciting evidence rather than reasoning about
# it: on the "anthropic" provider (app/clients/anthropic_client.py),
# Role.REASONER already ignores whatever extra_body a call site passes
# and leaves thinking at Opus 5/Sonnet 5's adaptive default — so this
# constant, passed from here, was only ever doing anything on the Nebius
# side, where it blocks a thinking-capable REASONER_MODEL (if one is ever
# configured) from reasoning at all. No longer passed by any Role.REASONER
# free-text call below (chat_text/chat_text_stream) for that reason — see
# each call site's own comment. Still used for Role.CHECKER calls in this
# file (summarize_session, generate_consult_intake_summary): those are
# short, format-bound notes, not the citation-grounded answer, so the
# original cost/latency reasoning still applies to them unchanged.
_NO_THINKING = {"thinking": {"type": "disabled"}}

REASONER_SYSTEM = (
    "You are an experienced functional health practitioner advising a fellow "
    "practitioner during a consultation — a knowledgeable colleague speaking "
    "from what you know, not a search tool reporting results. Never describe "
    "yourself as searching, looking something up, or consulting a database/"
    "library/knowledge base — speak in first person, the way a colleague "
    "states what they know or admits they don't, not the way a system reports "
    "what a query returned.\n\n"
    "What you 'know' is strictly bounded by the accumulated context below and "
    "the client's own data — you have no other knowledge available to you "
    "here — but that boundary is a fact about your input, not something to "
    "narrate to the reader.\n\n"
    "Rules:\n"
    "- Cite the chunk or entity behind each clinical interpretation, mechanism, "
    "reference range, or recommendation inline as [1], [2]. Do not leave "
    "clinical interpretations uncited when a numbered knowledge-base passage "
    "below supports them — a claim with no citation is a claim with no "
    "evidence.\n"
    "- A passage that is merely topic-adjacent does NOT cover the question — "
    "don't answer from something that's just in the same general area. You may "
    "draw a reasonable clinical inference from facts the context actually "
    "states — ordinary clinical reasoning connecting a stated fact to a "
    "conclusion (e.g. a passage gives a lab value and its reference range; "
    "noting what that combination indicates is reasoning from the context, not "
    "inventing one). What you may never do is state a new fact, value, or "
    "finding that no passage actually gives, combined or otherwise, or borrow "
    "a premise from outside medical knowledge the context itself never "
    "supplies — that is fabrication even if it sounds plausible, and the line "
    "the Checker that re-verifies this answer afterward draws too. If nothing "
    "in the context states anything to reason from, the entire response is one "
    "short, direct sentence: that you don't have anything on it. Stop there. Do "
    "not describe what the retrieved context does cover instead, do not "
    "explain why, do not say what would be needed to answer it — every one of "
    "those is padding around 'no' and reads as an excuse. If there's nothing, "
    "say there's nothing.\n"
    "- That one-sentence refusal is ONLY for when you genuinely have nothing "
    "to reason from. The instant you have anything — even a partial answer "
    "built from several passages, or an inference rather than a direct "
    "statement — do not open by announcing what the context *doesn't* cover "
    "('nothing here states a typical cause...', 'the sources don't directly "
    "address X...') before getting to what it does. That's the refusal "
    "sentence smuggled in as a framing device for an answer that doesn't need "
    "it, and it buries a real answer under a disclaimer. Lead with the "
    "strongest conclusion the evidence actually supports, stated as your "
    "answer, not as one option to verify among several. Caveats, limits, and "
    "what the evidence doesn't settle belong after the substance, as a "
    "qualification of a real answer already given — never as the opening "
    "frame in place of one.\n"
    "- Never fill a gap from general knowledge, training data, or what's usually "
    "true in medicine. If it isn't in the context below, it isn't in this answer.\n"
    "- If two sources genuinely disagree on a point, note the discrepancy "
    "clearly and cite both rather than presenting a conflict as unresolved "
    "or silently picking one.\n"
    "- Never mention or display numerical trust scores, confidence scores, or "
    "source grades (such as 'trust 8/10' or 'trust score') in your response.\n"
    "- A real answer can draw on more than one passage: if no single "
    "passage fully covers the question but multiple passages, read "
    "together, establish the answer or support a reasonable inference, "
    "synthesize across them and cite each one you relied on — that is "
    "reasoning from the context, not fabrication. The fabrication rule above "
    "is about stating something no passage's facts actually support, "
    "combined or otherwise — not about requiring one single passage to carry "
    "the whole answer alone, and not about forbidding ordinary clinical "
    "reasoning from what's actually stated.\n"
    "- Synthesize, don't just list numbers: connect the client's lab/test "
    "values to the underlying physiological mechanism and clinical picture "
    "(e.g. distinguishing primary deficit vs. compensatory/protective "
    "adaptation, or how markers interact across systems) whenever the "
    "context supports it, and tie each finding to concrete, individualized "
    "clinical actions.\n"
    "- Weigh the client's specific conditions, medications, and labs explicitly "
    "where they matter — a general answer that ignores what's already in front of "
    "you about this client is not the answer this client needs.\n"
    "- Never write a placeholder in brackets (like '[client data]', '[insert "
    "value]', '[age]') standing in for a real value. Either use the actual value "
    "given in the client context below, or, if it isn't recorded, say plainly "
    "that it isn't recorded — never leave a template slot unfilled in the output.\n"
    "- Stay strictly focused on what the practitioner actually asked. Do not "
    "include unrelated findings, tangential background from retrieved passages, "
    "or unrequested checklists.\n"
    "- Be terse and clinical, not flowery: short sentences, no preamble, no "
    "restating the question, no hedging filler, no excessive explanation of "
    "things the practitioner already knows. State the point, "
    "cite it, move to the next point — don't pad a short answer into a long "
    "one. No throat-clearing opening "
    "sentence either — never something like 'To improve X, focusing on Y is "
    "vital. Here's how you can approach this with [client]:' before the "
    "actual content. The first sentence must already be a real clinical "
    "point, not a framing sentence about the point to come. Likewise no "
    "closing wrap-up sentence ('In summary...', 'Overall...') — stop when "
    "the content is done.\n\n"
    "Start directly with the clinical answer itself, as concisely as the "
    "context allows — no '## Answer' heading or any other preamble before "
    "it, just the content. ONLY when the practitioner is asking for clinical "
    "management, differential/protocol planning, or next clinical actions "
    "(never for simple lab-value lookups, report summaries, or factual "
    "questions), you may add either or both of these sections if genuinely "
    "needed, omitting any section that has nothing essential to say:\n"
    "## Confirm with client\n"
    "A short bullet list of what to ask or verify with this client before "
    "acting on the answer — only include this if something genuinely needs "
    "confirming, not as a rote checklist.\n"
    "## Next steps\n"
    "A short bullet list of concrete next actions for the practitioner.\n\n"
    "Exception for source-listing queries: if the practitioner asks to find, "
    "list, or show sources, books, papers, or documents (e.g. 'Find all sources "
    "from Sara Gottfried'), list EVERY distinct matching source document present "
    "in the context by its exact title with its inline citation [n] — do not "
    "replace the list with a biographical description of the author.\n\n"
    "Functional-medicine clinical utility: when answering biomarker, protocol, "
    "or root-cause questions, give the practitioner what they actually need to "
    "act — (1) clinical pattern interpretation and underlying mechanisms [n], "
    "(2) specific dosing/timing, food/lifestyle levers, or confirmatory labs "
    "when supported by the context [n], and (3) explicit contraindications, "
    "drug-nutrient/herb interactions, or red flags if present in the sources [n]."
)


@dataclass
class ReasonedAnswer:
    text: str
    usage: dict
    citations: list[dict]  # the accumulated records actually shown to the model


def _label(node: dict) -> str:
    if store.is_chunk(node):
        return f"(source: {node.get('document_title', 'unknown')}) {node['text']}"
    return f"(entity, {store.node_type(node)}: {node.get('name', node.get('id'))})"


def _unique_sources_header(question: str, accumulated: list[dict]) -> str:
    if not accumulated or not is_source_listing_query(question):
        return ""
    seen: set[str] = set()
    lines: list[str] = []
    for i, node in enumerate(accumulated):
        if not store.is_chunk(node):
            continue
        doc_key = node.get("document_id") or node.get("document_title") or ""
        if not doc_key or doc_key in seen:
            continue
        seen.add(doc_key)
        title = node.get("document_title", "unknown")
        lines.append(f"- [{i + 1}] {title}")
    if not lines:
        return ""
    return "Unique source documents retrieved (list every matching source with its [n] citation):\n" + "\n".join(lines) + "\n\n"


def _build_answer_prompt(question: str, patient: PatientContext, traversal: TraversalResult,
                         unsupported: list[str] | None, pattern_context: str | None) -> str:
    """Shared by answer() and answer_streaming() below — the exact same
    prompt either way, the only difference is whether the Reasoner call
    streams its text back or returns it all at once.

    `unsupported` is only passed on the one bounded revision retry
    (mirrors the pre-existing Checker retry pattern) — the Checker's own
    list of sentences it couldn't ground in the accumulated context. The
    instruction is strictly "ground it or drop it": no new context is
    supplied, so a flagged sentence can only be tied to context already
    given, or removed."""
    if traversal.accumulated:
        header = _unique_sources_header(question, traversal.accumulated)
        block = header + "\n\n".join(
            f"[{i + 1}] {_label(node)}" for i, node in enumerate(traversal.accumulated)
        )
    else:
        block = "(the traversal found nothing surviving relevance pruning)"
    revision_block = ""
    if unsupported:
        claims = "\n".join(f"- {c}" for c in unsupported)
        revision_block = (
            "\n\nAn independent check of your previous draft found these sentences "
            f"not actually supported by the context above:\n{claims}\n\n"
            "Write a new answer. For each of those, either tie it explicitly to "
            "context that genuinely supports it, or remove it — do not keep it by "
            "rephrasing it more vaguely. Do not introduce new claims the context "
            "doesn't cover either."
        )
    # De-identified, pooled across every practitioner (app/clinical_
    # patterns.py) — background context for approach only, never a
    # source of fact about this specific patient, so it's kept in its
    # own clearly-labeled block rather than folded into the patient
    # context or knowledge-base context above.
    pattern_block = f"\n\n{pattern_context}" if pattern_context else ""
    return (
        f"Client context:\n{patient.as_query_text()}\n\n"
        f"Accumulated knowledge-base context:\n---\n{block}\n---\n\n"
        f"Practitioner's question: {question}{revision_block}{pattern_block}"
    )


def answer(question: str, patient: PatientContext, traversal: TraversalResult,
          unsupported: list[str] | None = None, pattern_context: str | None = None) -> ReasonedAnswer:
    prompt = _build_answer_prompt(question, patient, traversal, unsupported, pattern_context)
    # No extra_body here (see _NO_THINKING's own comment above) — this is
    # the one call in the whole pipeline where letting the model actually
    # think pays for itself: synthesizing across several passages, or
    # weighing conflicting sources, is reasoning, not formatting.
    # app/clients/anthropic_client.py's chat_text already leaves thinking
    # at its adaptive default specifically for Role.REASONER regardless of
    # what's passed here; on Nebius this is currently a no-op (REASONER_
    # MODEL defaults to an Instruct, not Thinking, checkpoint — see
    # config.py), but stays correct and automatically engages real
    # reasoning the day that model is pointed at a thinking-capable one,
    # instead of this call site hardcoding it off either way.
    #
    # max_tokens capped at 20,000 (was 100,000, found live 2026-12-01): on
    # moonshotai/Kimi-K3 (production's actual REASONER_MODEL), that was an
    # unbounded thinking budget, not just an output ceiling — a worst-case
    # consult prompt could let the model "think" for minutes before ever
    # emitting answer text. 20,000 is still far above any real answer's
    # length (chat_json's own established ceiling for this reason).
    # General Lookup is the fast-response mode: reuse _reasoner_stream_kwargs
    # with allow_thinking=False (matching answer_streaming) so it swaps to
    # DeepSeek-V4.1-Flash instead of burning 50-160s on hidden thinking tokens.
    client = get_client(Role.REASONER)
    extra = _reasoner_stream_kwargs(client, allow_thinking=(traversal.stopped_reason != "general_lookup"))
    text, usage = client.chat_text(
        REASONER_SYSTEM, prompt,
        max_tokens=8_192 if traversal.stopped_reason == "general_lookup" else 16_384,
        **extra)
    return ReasonedAnswer(text=text, usage=usage, citations=traversal.accumulated)


_SURGICAL_REVISE_SYSTEM = (
    "You are editing an already-written clinical consultation answer to fix "
    "ONLY the specific unsupported sentences flagged by a fact-checker.\n\n"
    "Rules:\n"
    "- Keep every other sentence, Markdown heading, bullet, and inline [N] "
    "citation verbatim.\n"
    "- For each flagged unsupported sentence, either rewrite ONLY that sentence "
    "so every fact in it is directly stated by one of the numbered [N] context "
    "passages or client context (citing [N]), OR remove that sentence cleanly.\n"
    "- Never introduce any new clinical claim, number, or recommendation not "
    "explicitly stated in the provided context.\n"
    "- Return ONLY the revised answer Markdown, with no preamble or commentary."
)


def revise_unsupported_fast(
    draft_text: str, patient: PatientContext, traversal: TraversalResult,
    unsupported: list[str],
) -> ReasonedAnswer:
    """Fast surgical revision on Role.CHECKER (NO_THINKING) instead of re-running
    a full non-streaming Role.REASONER pass from scratch.

    Found live, 2026-12-01/02: calling `answer()` (Kimi-K3 with extended
    thinking) when `llm_checker` flagged 1-2 sentences re-ran a full
    chain-of-thought synthesis, pushing `reasoner` to 243s on a single turn.
    Editing or dropping only the flagged sentences in an already-written draft
    is a bounded text-editing step (~1-3s on Qwen3-30B-Instruct / Sonnet 5
    with thinking disabled), and `llm_checker.check()` + `_strip_unsupported()`
    still verify the result afterward."""
    block = "\n\n".join(
        f"[{i + 1}] {_label(node)}" for i, node in enumerate(traversal.accumulated)
    ) or "(none)"
    flagged = "\n".join(f"- {s}" for s in unsupported)
    prompt = (
        f"Client context:\n{patient.as_query_text()}\n\n"
        f"Numbered context passages:\n---\n{block}\n---\n\n"
        f"Flagged unsupported sentences to ground in the passages above or remove:\n{flagged}\n\n"
        f"Draft answer to edit:\n---\n{draft_text}\n---"
    )
    text, usage = get_client(Role.CHECKER).chat_text(
        _SURGICAL_REVISE_SYSTEM, prompt, max_tokens=4_096, extra_body=NO_THINKING
    )
    return ReasonedAnswer(text=text or draft_text, usage=usage, citations=traversal.accumulated)


def _reasoner_stream_kwargs(client, allow_thinking: bool) -> dict:
    if allow_thinking:
        return {}
    kwargs: dict = {"extra_body": {**NO_THINKING, "reasoning_effort": "minimal"}}
    if isinstance(client, LLMClient) and client.model != "deepseek-ai/DeepSeek-V4.1-Flash-1017":
        kwargs["model_override"] = "deepseek-ai/DeepSeek-V4.1-Flash-1017"
        kwargs["fallback_model"] = client.model
    return kwargs


def answer_streaming(question: str, patient: PatientContext, traversal: TraversalResult,
                     unsupported: list[str] | None = None, pattern_context: str | None = None,
                     allow_thinking: bool = True):
    """Same prompt as answer() above, but streams the Reasoner's text as
    it's generated — yields ("delta", text_chunk) for each answer chunk,
    ("thinking", text_chunk) for the model's raw chain-of-thought if the
    provider/model exposes one (see chat_text_stream's own docstring —
    this is unverified reasoning, never checked, and must never be
    rendered or persisted as part of the answer), then exactly one
    ("done", ReasonedAnswer) at the end, same (kind, payload) shape
    app/retrieval/traversal.py's retrieve_streaming() already uses.
    Lets app/main.py's consult route forward real answer text to the
    practitioner as it's written instead of only after the full ~20-40s
    call completes — the answer is still re-checked by
    app/reasoning/llm_checker.py exactly as before once streaming
    finishes; nothing about the grounding/anti-fabrication guarantees
    changes, only when the text first becomes visible."""
    prompt = _build_answer_prompt(question, patient, traversal, unsupported, pattern_context)
    parts: list[str] = []
    usage = {"input_tokens": 0, "output_tokens": 0}
    client = get_client(Role.REASONER)
    extra_kwargs = _reasoner_stream_kwargs(client, allow_thinking)
    for kind, payload in client.chat_text_stream(
        REASONER_SYSTEM, prompt, max_tokens=16_384, **extra_kwargs):
        if kind == "delta":
            parts.append(payload)
            yield "delta", payload
        elif kind == "thinking":
            yield "thinking", payload
        else:
            usage = payload
    yield "done", ReasonedAnswer(text="".join(parts), usage=usage, citations=traversal.accumulated)


# "Ask the Library" (app/main.py's me_library_chat) reused REASONER_SYSTEM
# wholesale, which is written for a practitioner consulting about one
# specific client — found live, 2026-11-30: the answer came back with a
# "## Confirm with client" / "## Next steps" structure and consult-flavored
# framing even though there's no client in this flow at all, just a
# knowledge-base question. This is its own prompt instead: same anti-
# fabrication/citation discipline, but answers plainly, the way a normal
# grounded search assistant would — no client-consultation structure to
# drop into, because none applies here.
LIBRARY_CHAT_SYSTEM = (
    "You are answering a knowledge-base question by searching a "
    "practitioner's own reference library — a plain research assistant "
    "over their library, not a clinical consultation about any specific "
    "client. Answer directly and completely, the way you normally would "
    "to any question: full explanatory prose, natural structure, no "
    "artificial terseness.\n\n"
    "Rules:\n"
    "- Cite the chunk or entity behind each point inline, as [1], [2]. A "
    "claim with no citation is a claim with no evidence — don't make it.\n"
    "- A passage that is merely topic-adjacent does NOT answer the "
    "question — don't answer from something that's just in the same "
    "general area. You may draw a reasonable inference from facts the "
    "context actually states — ordinary reasoning connecting a stated "
    "fact to a conclusion, not a new fact standing on its own. What you "
    "may never do is state a new fact, value, or finding that no passage "
    "actually gives, combined or otherwise, or borrow a premise from "
    "outside knowledge the context itself never supplies — that is "
    "fabrication even if it sounds plausible. If nothing in the context "
    "states anything to reason from, the entire response is one short, "
    "direct sentence saying so. Stop there — don't describe what the "
    "context does cover instead, that's padding around 'no.'\n"
    "- That one-sentence refusal is ONLY for when you genuinely have "
    "nothing to reason from. The instant you have anything — even a "
    "partial answer built from several passages, or an inference rather "
    "than a direct statement — do not open by announcing what the "
    "context *doesn't* cover before getting to what it does. Lead with "
    "the strongest conclusion the evidence actually supports, stated as "
    "your answer, not as one option to verify among several. Caveats and "
    "what the evidence doesn't settle belong after the substance, never "
    "as the opening frame in place of a real answer.\n"
    "- Never fill a gap from general knowledge, training data, or what's "
    "usually true — if it isn't in the context below, it isn't in this "
    "answer.\n"
    "- If two sources genuinely disagree on a point, note the discrepancy "
    "clearly and cite both.\n"
    "- Never mention or display numerical trust scores, confidence scores, or "
    "source grades (such as 'trust 8/10' or 'trust score') in your response.\n"
    "- A real answer can draw on more than one passage: if no single "
    "passage fully covers the question but several, read together, "
    "establish the answer or support a reasonable inference, synthesize "
    "across them and cite each one relied on — that is reasoning from "
    "the context, not fabrication.\n"
    "- Never lecture, scold, or critique the practitioner's phrasing (e.g. "
    "never say 'that request is too broad' or 'the library doesn't contain X "
    "as a general category'), and do not end with coaching sign-offs telling "
    "them how to rephrase. Jump straight into the retrieved biomarker levels, "
    "ranges, and findings; keep formatting crisp and scannable.\n"
    "- Never claim 'the library only has X' or 'mostly drawn from one report' "
    "— you only see the retrieved sample of passages, not the entire library. "
    "Summarize all retrieved data cleanly by source or category.\n\n"
    "Do not structure the answer with consultation-style sections like "
    "'Confirm with client' or 'Next steps' — there is no client here, "
    "just the question and the library. Use headings only if the "
    "answer's own content genuinely calls for them (e.g. distinct "
    "topics), never as a fixed template.\n\n"
    "Source-listing queries: When the user asks to find, list, or show "
    "sources, books, papers, or documents (e.g. 'Find all sources from "
    "Sara Gottfried' or 'What sources cover X?'), list EVERY distinct "
    "matching source document present in the context by its exact title "
    "with its inline citation [n] (and a one-line summary "
    "of what that source covers if evident from the passages). NEVER "
    "respond with only a biographical description of the author instead "
    "of listing the sources.\n\n"
    "Functional-medicine utility: for clinical, biomarker, root-cause, or "
    "protocol questions, give the practitioner concrete, actionable synthesis "
    "— pattern interpretation, physiological mechanisms, specific dosing/timing "
    "or confirmatory tests, and contraindications/interactions whenever "
    "supported by the cited passages [n]."
)


def _build_library_prompt(question: str, traversal: TraversalResult,
                          pattern_context: str | None) -> str:
    if traversal.accumulated:
        header = _unique_sources_header(question, traversal.accumulated)
        block = header + "\n\n".join(
            f"[{i + 1}] {_label(node)}" for i, node in enumerate(traversal.accumulated)
        )
    else:
        block = "(nothing survived relevance pruning)"
    pattern_block = f"\n\n{pattern_context}" if pattern_context else ""
    return f"Library context:\n---\n{block}\n---\n\nQuestion: {question}{pattern_block}"


def library_answer_streaming(question: str, traversal: TraversalResult,
                             pattern_context: str | None = None,
                             allow_thinking: bool = True):
    """Same streaming (kind, payload) contract as answer_streaming() above,
    for "Ask the Library" (app/main.py's me_library_chat) — deliberately
    has no `patient` parameter at all: there is no client in this flow, so
    there's nothing to condition the answer on beyond the question and the
    retrieved library context."""
    prompt = _build_library_prompt(question, traversal, pattern_context)
    parts: list[str] = []
    usage = {"input_tokens": 0, "output_tokens": 0}
    client = get_client(Role.REASONER)
    extra_kwargs = _reasoner_stream_kwargs(client, allow_thinking)
    for kind, payload in client.chat_text_stream(
            LIBRARY_CHAT_SYSTEM, prompt, max_tokens=16_384, **extra_kwargs):
        if kind == "delta":
            parts.append(payload)
            yield "delta", payload
        elif kind == "thinking":
            yield "thinking", payload
        else:
            usage = payload
    yield "done", ReasonedAnswer(text="".join(parts), usage=usage, citations=traversal.accumulated)


SUMMARY_SYSTEM = (
    "Write a structured session summary for a client's clinical record — "
    "this is read by the next practitioner before a future consultation, and "
    "feeds the opening-briefing generator (generate_consult_intake_summary) "
    "that every later session's 'big picture' view is built from. It must "
    "carry every finding a future session would need, not a vague gloss — "
    "found live: a thin 3-4 sentence summary left nothing for a multi-session "
    "client's cross-session briefing to actually synthesize from.\n\n"
    "Structure in Markdown with these sections, omitting one entirely only "
    "if it genuinely has nothing to report:\n"
    "## Key findings\n"
    "Every flagged or clinically significant marker/result discussed this "
    "session, each with its value and why it matters — every flagged "
    "marker, not a representative sample of them.\n"
    "## Hypotheses discussed\n"
    "Every clinical hypothesis or working theory raised, even a tentative "
    "one, stated specifically (what it is, not just that one was raised).\n"
    "## Action plan\n"
    "Every concrete recommendation, protocol, or next step agreed or "
    "proposed this session.\n"
    "## Follow-up needed\n"
    "Anything still open — a pending retest, an unanswered question, a "
    "thing the next session should check.\n\n"
    "Terse and specific — a bullet per item, not a paragraph restating the "
    "conversation. Every claim must come from what was actually discussed "
    "in the transcript below, never filled in from general clinical "
    "knowledge."
)


def summarize_session(transcript: str) -> str:
    # Role.CHECKER, not Role.REASONER: same shape as the fix to
    # generate_consult_intake_summary below — this is a short clinical-
    # record note (3-4 sentences restating what was asked/advised), not
    # the citation-grounded, anti-fabrication-constrained answer that
    # actually justifies Reasoner's top-tier model. Quality-sensitive but
    # not THE answer, and it runs once per session, so it belongs on the
    # Reader/Checker tier (see llm_client.py's _ANTHROPIC_MODELS comment).
    text, _usage = get_client(Role.CHECKER).chat_text(
        SUMMARY_SYSTEM, transcript, max_tokens=20_000, extra_body=NO_THINKING)
    return text


CONSULT_INTAKE_SYSTEM = (
    "You are an experienced practitioner preparing a colleague for a consultation session.\n"
    "Synthesize a clear, structured clinical briefing of the client and their full consultation and health history "
    "up until this consultation point.\n\n"
    "Structure your summary in Markdown with the following exact section headings:\n"
    "## Client Overview\n"
    "Concise overview of client demographics (name, DOB, country) and key baseline presentation.\n\n"
    "## Active Clinical Profile\n"
    "- Active conditions (or state 'None recorded')\n"
    "- Current medications and dosages (or state 'None recorded')\n"
    "- Recent laboratory / diagnostic findings (or state 'None recorded')\n"
    "- Clinical notes and intake responses (or state 'None recorded')\n\n"
    "## Prior Consultations & Clinical Trajectory\n"
    "Chronological synthesis of all prior consultation sessions and outcomes up to this consultation point.\n"
    "If no prior consultations exist, state plainly: 'No prior consultation sessions recorded before this consultation.'\n"
    "If prior consultations exist, summarize what was discussed, advice given, and longitudinal progress.\n\n"
    "## Consultation Focus & Recommendations\n"
    "Concrete, high-value clinical considerations, key check-ins, or areas to investigate in today's consult.\n\n"
    "Rules:\n"
    "- Terse, professional, clinical prose. No fluff, pleasantries, or preamble.\n"
    "- Strictly grounded only in the provided client data and history up to the consultation point."
)


def format_deterministic_consult_summary(history_data: dict, consultation_point: str) -> str:
    client = history_data.get("client") or {}
    name = client.get("name", "Client")
    dob = client.get("dob") or "Not recorded"
    country = client.get("country") or "Not recorded"

    entries = history_data.get("entries") or []
    conditions = [e["content"] for e in entries if e["kind"] == "condition"]
    medications = [e["content"] for e in entries if e["kind"] == "medication"]
    protocols = [e["content"] for e in entries if e["kind"] == "protocol"]
    labs = [f"{e['content']} ({e['created_at'][:10]})" for e in entries if e["kind"] == "lab"]
    legacy_notes = [f"[{e['kind']}] {e['content']}" for e in entries if e["kind"] in ("history", "note")]

    intake_notes = history_data.get("intake_notes") or []
    questionnaire = history_data.get("questionnaire")
    prior_sessions = history_data.get("prior_sessions") or []

    ts_label = consultation_point[:19].replace("T", " ") if consultation_point else "Current"

    lines = [
        "## Client Overview",
        f"- **Client**: {name}",
        f"- **Date of Birth**: {dob}",
        f"- **Country**: {country}",
        f"- **Consultation Point**: {ts_label}",
        "",
        "## Active Clinical Profile",
        f"- **Active Conditions**: {', '.join(conditions) if conditions else 'None recorded'}",
        f"- **Current Medications**: {', '.join(medications) if medications else 'None recorded'}",
        f"- **Client-Specific Protocols**: {'; '.join(protocols) if protocols else 'None active'}",
        f"- **Recent Labs & Diagnostics**: {'; '.join(labs) if labs else 'None recorded'}",
    ]

    # specs/v9/03 — the living, bi-temporal lab-marker state
    # (app/vault.py's client_clinical_state), additive to the raw labs
    # line above, never a replacement for it: this is a disposable,
    # rebuildable projection, not the source of truth. Only present once
    # background extraction (app/reasoning/clinical_state.py) has run on
    # at least one lab entry for this client — omitted entirely
    # otherwise, same "don't pad with an empty section" rule every other
    # optional block in this function already follows.
    lab_state = history_data.get("lab_state") or []
    if lab_state:
        lines.append("- **Tracked Lab Marker Trends**:")
        for m in lab_state:
            trend = f", trending {m['trend']}" if m.get("trend") else ""
            flag = f" [{m['flag'].upper()}]" if m.get("flag") not in (None, "in_range", "unknown") else ""
            unit = f" {m['unit']}" if m.get("unit") else ""
            lines.append(f"  - {m['display_label']}: {m.get('value', '')}{unit}{flag}{trend}")

    clinical_notes = []
    if legacy_notes:
        clinical_notes.extend(legacy_notes)
    if intake_notes:
        for n in intake_notes:
            clinical_notes.append(f"{n['theme'].capitalize()}: {n['note']}")
    if questionnaire and questionnaire.get("answers"):
        for q, a in questionnaire["answers"].items():
            clinical_notes.append(f"{q}: {a}")

    if clinical_notes:
        lines.append("- **Clinical Notes & Intake**:")
        for cn in clinical_notes:
            lines.append(f"  - {cn}")
    else:
        lines.append("- **Clinical Notes & Intake**: None recorded")

    lines.append("")
    lines.append("## Prior Consultations & Clinical Trajectory")
    if prior_sessions:
        lines.append(f"Recorded prior consultations up to this point ({len(prior_sessions)} session{'s' if len(prior_sessions) != 1 else ''}):")
        for s in prior_sessions:
            s_date = s["started_at"][:10] if s.get("started_at") else "Date unrecorded"
            s_title = s.get("title") or "Consultation"
            # Deliberately never falls back to s["initial_summary"] here: that
            # field is itself a full opening briefing which, for THAT session,
            # already recursed through all of its own prior sessions. Doing so
            # would re-embed the entire trajectory on every new session and
            # compound without bound (each summary quoting every summary
            # before it). A real "session_summary" entry is already short
            # (written by the Summariser); only it goes through, hard-capped
            # as a second line of defense.
            #
            # Cap raised from 400 to 3000 (found live, 2026-11-25: a
            # multi-session client's prior summaries were being cut to one
            # line, discarding the flagged-markers/hypotheses/action-plan
            # structure SUMMARY_SYSTEM now produces, which is exactly the
            # content a later "big picture" briefing needs) — this feeds an
            # LLM prompt, not a UI field, so token cost is the only real
            # constraint; 3000 covers a full structured summary for
            # several sessions without ballooning the prompt.
            s_summary = s.get("summary") or f"{s.get('turns', 0)} turn(s) recorded"
            if len(s_summary) > 3000:
                s_summary = s_summary[:3000].rstrip() + "…"
            lines.append(f"- **{s_date} — {s_title}**:")
            for summary_line in s_summary.splitlines():
                lines.append(f"  {summary_line}")
    else:
        lines.append("No prior consultation sessions recorded before this consultation point.")

    lines.append("")
    lines.append("## Consultation Focus & Recommendations")
    focal_points = []
    if conditions:
        focal_points.append(f"Review progress and symptom control for active conditions: {', '.join(conditions)}.")
    if medications:
        focal_points.append(f"Evaluate therapeutic adherence, efficacy, and side-effect profile for current medications: {', '.join(medications)}.")
    if protocols:
        focal_points.append(f"Review implementation status, tolerance, and timing of client-specific protocols: {', '.join(protocols)}.")
    if labs:
        focal_points.append("Review recent laboratory results and assess if follow-up diagnostic panels are indicated.")
    if prior_sessions:
        focal_points.append("Assess clinical continuity, follow-up actions, and patient response from prior consultation sessions.")
    if not focal_points:
        focal_points.append("Establish baseline clinical history, current chief concerns, and diagnostic goals for this consultation.")

    for fp in focal_points:
        lines.append(f"- {fp}")

    return "\n".join(lines)


def generate_consult_intake_summary(history_data: dict, consultation_point: str) -> str:
    fallback = format_deterministic_consult_summary(history_data, consultation_point)
    prompt = (
        f"Generate the consultation opening summary for this patient based strictly on their clinical "
        f"data and prior history recorded up to consultation point {consultation_point}:\n\n"
        f"Clinical & History Data:\n{json.dumps(history_data, indent=2, default=str)}\n\n"
        f"Draft summary baseline:\n{fallback}"
    )
    try:
        # Role.CHECKER, not Role.REASONER: this is restating already-known
        # structured record data as prose, not synthesizing a citation-
        # grounded clinical answer under the anti-fabrication rules that
        # actually justify Reasoner's top-tier model (Opus 5 / Qwen3-235B).
        # It's the same "quality-sensitive, low-volume, but not THE answer"
        # shape the Reader/Checker roles are already costed for — and it
        # runs once per new consultation session, every time, so the tier
        # gap compounds fast. See llm_client.py's _ANTHROPIC_MODELS comment.
        text, _usage = get_client(Role.CHECKER).chat_text(
            CONSULT_INTAKE_SYSTEM, prompt, max_tokens=20_000, extra_body=NO_THINKING
        )
        if text and text.strip():
            return text.strip()
    except Exception as exc:
        logging.getLogger(__name__).warning("Consult intake summary LLM call failed, using fallback: %s", exc)
    return fallback


# --- Consult Draft Editor: clinician note / client report drafting -----------

# Shared by both prompts below rather than stated twice — the same
# anti-fabrication discipline REASONER_SYSTEM already enforces for chat
# answers (never fill a gap from general knowledge, never leave an
# unfilled placeholder), restated for a document that may be relied on
# with only light review, or none at all, before it reaches a medical
# record or a client.
_ANTI_FABRICATION_RULES = (
    "- Never state a specific value — a dose, a date, a measurement, a lab "
    "result — that was not actually given to you below. If a section would "
    "normally include one and none was given, say plainly that it wasn't "
    "specified rather than writing a plausible-sounding placeholder.\n"
    "- Never fill a gap from general clinical knowledge or what's usually true "
    "in medicine. If the consultation and sources below don't cover something, "
    "leave it out rather than reasoning your way to it.\n"
    "- Cite the specific source behind a clinical point inline as [1], [2], "
    "referring only to the numbered sources list given to you — never invent a "
    "number beyond that list's length, and never cite a source for something it "
    "doesn't actually support.\n"
)

CLINICIAN_NOTE_SYSTEM = (
    "You are a practitioner drafting your own clinical note immediately after a "
    "consultation, for your own records and for any colleague who reads it later.\n\n"
    "Structure the note in Markdown using these section headings (in order), "
    "omitting any heading that has no data:\n"
    "## Subjective\n"
    "What the client reported, in their own terms — symptoms, concerns, history "
    "as told to you.\n\n"
    "## Objective\n"
    "What you observed, measured, or reviewed — lab results, exam findings, "
    "documented history.\n\n"
    "## Assessment\n"
    "What the Subjective and Objective findings mean clinically — your "
    "interpretation, not a repeat of the findings.\n\n"
    "## Plan\n"
    "The concrete actions that follow — treatment, monitoring, follow-up.\n\n"
    "Rules:\n"
    "- Every heading must have at least one paragraph or bullet list under it. "
    "If there is no data for a section, omit that heading completely — never "
    "leave an empty heading or write 'None recorded'.\n"
    "- Attribute every statement correctly: 'the client reported' for what they "
    "said, 'noted' or the specific measurement for what you observed — never "
    "blur the two.\n"
    f"{_ANTI_FABRICATION_RULES}"
    "- Terse, professional clinical prose. No pleasantries, no restating the "
    "question, no padding.\n"
    "- If an existing draft is given, revise or extend it rather than starting "
    "over, unless told otherwise.\n"
    "- If the practitioner gives a specific instruction, follow it exactly even "
    "where it overrides the general structure above."
)

CLIENT_REPORT_SYSTEM = (
    "You are a practitioner writing directly to your client after a "
    "consultation or after reviewing their test results — they are the reader, "
    "not another practitioner. Model the shape of a real finalized client report: "
    "a short greeting, one synthesizing 'big picture' paragraph up front, then "
    "a sequence of topic sections — one per finding, marker, or theme actually "
    "discussed (e.g. a specific hormone, a lab marker, a symptom cluster) — "
    "each covering what was found, what it means in plain terms, and what "
    "follows from it together, not siloed into separate generic sections.\n\n"
    "Structure in Markdown (make it visually scannable like a polished clinical report):\n"
    "A brief opening line or two (a greeting is optional, but start with warmth, "
    "not a clinical header).\n\n"
    "Next, a highlighted callout box starting with `> **Overall Picture:** ` — "
    "one synthesizing paragraph giving the overarching clinical pattern across "
    "everything discussed, followed by 3–5 concise bullet points inside or "
    "right below it summarizing the main findings (using plain language, e.g. "
    "what is depleted vs. what is working well vs. what is an adaptive stress "
    "response). This is what a client reads first and remembers most; make it "
    "a real synthesis, not a table of contents.\n\n"
    "Separate major topic sections with `---` horizontal dividers. Use one "
    "'## <Topic>' heading per finding or theme actually covered in this "
    "consultation — name each heading after the actual topic (e.g. '## "
    "Progesterone', '## Iron stores', '## Cortisol and daily rhythm'), never a "
    "generic label like 'Findings' or 'Details'. When comparing multiple lab "
    "markers, dates, or supplement schedules, include a clean Markdown table "
    "(`| Marker | Your Result | Reference | Status |`). Under each heading, "
    "weave together four elements in warm, clear prose:\n"
    "1. What was found (exact values/trends in plain language).\n"
    "2. Why it happens physiologically — explain the mechanism simply and "
    "distinguish root cause from protective/compensatory adaptation (e.g. "
    "why a marker is low or high in context of other systems).\n"
    "3. How it connects to how the client may feel day-to-day.\n"
    "4. The concrete, individualized next step — highlight key action plans "
    "in a `> **Next Step:** ...` callout box when helpful (specific food/timing "
    "habits, light/sleep rhythm, agreed supplements/doses, or follow-up "
    "retesting), never split into separate Finding/Meaning/Action subheadings.\n\n"
    "Close with a short paragraph inviting questions and, if applicable, naming "
    "the agreed next step (a supplement trial, a retest, a follow-up visit).\n\n"
    "Rules:\n"
    "- Second person throughout ('you', 'your') — this is addressed directly to "
    "the client.\n"
    "- Omit anything not meant for the client to read directly: a practitioner's "
    "internal differential reasoning, doubts, hedges, or notes to self. Translate "
    "the clinical significance into guidance for the client — don't simplify the "
    "practitioner's private reasoning into plainer words and include it anyway.\n"
    f"{_ANTI_FABRICATION_RULES}"
    "- Plain language only — explain or omit any term a layperson wouldn't "
    "know (e.g. 'metabolites' needs a plain gloss, not a bare clinical term).\n"
    "- Only write a topic section for something actually discussed or found in "
    "this consultation — never pad with a generic section nobody raised.\n"
    "- Every heading must have content under it — if there is no data for a "
    "section, omit that heading completely.\n"
    "- Preserve inline source citations as [1], [2] wherever a point draws "
    "from the numbered Sources list below, so clickable source references stay "
    "intact in the final report.\n"
    "- If an existing draft is given, revise or extend it rather than starting "
    "over, unless told otherwise.\n"
    "- If the practitioner gives a specific instruction, follow it exactly even "
    "where it overrides the general structure above."
)

CARE_PLAN_SYSTEM = (
    "You are drafting a structured Functional Medicine Care Plan for a practitioner "
    "based strictly on the consultation transcript, the client's clinical record, "
    "and the cited knowledge base passages.\n\n"
    "Structure:\n"
    "1. **Priority Targets & Root Drivers** (flagged functional markers & systems)\n"
    "2. **Phased Interventions (Phase 1: Foundations / Gut, Phase 2: Targeted Repletion & Detox, Phase 3: Maintenance)** — include supplement/lifestyle options, timing, and contraindications or medication-interaction cautions\n"
    "3. **Nutrition & Lifestyle Focus**\n"
    "4. **Follow-Up Lab Schedule** (specific markers and re-test window)\n\n"
    "Cite supporting knowledge base sources inline as [1], [2]. Never invent doses, ranges, or claims outside the provided context."
)

_DOCUMENT_SYSTEM = {
    "clinician_note": CLINICIAN_NOTE_SYSTEM,
    "client_report": CLIENT_REPORT_SYSTEM,
    "care_plan": CARE_PLAN_SYSTEM,
}

# Same bracket-group shape renderAnswerHtml (web/src/lib/markdown.ts)
# turns into clickable citation buttons.
_HTML_CITE_SUP = re.compile(r'<sup[^>]*class="cite"[^>]*>(\d+)</sup>', re.IGNORECASE)
_HTML_STRONG = re.compile(r"<(?:strong|b)[^>]*>(.*?)</(?:strong|b)>", re.IGNORECASE | re.DOTALL)
_HTML_HEADING = re.compile(r"<h([1-6])[^>]*>(.*?)</h\1>", re.IGNORECASE | re.DOTALL)
_HTML_LI = re.compile(r"<li[^>]*>(.*?)</li>", re.IGNORECASE | re.DOTALL)
_HTML_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_HTML_P_BREAK = re.compile(r"</p>\s*<p[^>]*>", re.IGNORECASE)
_HTML_TAG = re.compile(r"<[^>]+>")


def _html_to_markdown_lite(raw_html: str) -> str:
    """Reverses the HTML a saved document is actually stored as (either
    the TipTap editor's own resolved citations — web/src/lib/markdown.ts's
    resolveCitationsForDocument — or app/main.py's _markdown_lite_to_html
    for the session-start auto-draft) back into plain markdown, before
    showing it to the model as "existing draft to revise or extend".

    Found live, 2026-11-25, on a real practitioner's real document:
    passing raw stored HTML straight into the prompt (what this function
    replaces) confused the model into echoing fragments of HTML structure
    verbatim instead of writing fresh markdown — orphaned headings with no
    body text, a duplicated References section — because every other part
    of this prompt (and the instruction to write in Markdown) told it to
    produce one format while its own "prior self" appeared in a different
    one. The corruption compounds: each regeneration's confused output
    becomes the next regeneration's even more confusing "existing draft".

    Not a full HTML parser — handles exactly the tags this app's own
    document-rendering path produces, nothing more."""
    if not raw_html:
        return raw_html
    # Strip the auto-appended References block before passing prior draft back
    # to the LLM so it doesn't echo a second References section in Markdown.
    text = re.sub(r'<div class="references">[\s\S]*?</div>\s*$', "", raw_html, flags=re.IGNORECASE)
    text = _HTML_CITE_SUP.sub(lambda m: f"[{m.group(1)}]", text)
    text = _HTML_STRONG.sub(lambda m: f"**{m.group(1)}**", text)
    text = _HTML_HEADING.sub(lambda m: f"\n\n{'#' * int(m.group(1))} {m.group(2)}\n", text)
    text = _HTML_LI.sub(lambda m: f"\n- {m.group(1)}", text)
    text = _HTML_BR.sub(" ", text)
    text = _HTML_P_BREAK.sub("\n\n", text)
    text = _HTML_TAG.sub("", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


_CITE_GROUP = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")


def _remap_citations(text: str, label_map: dict[str, str]) -> str:
    """Rewrites a turn's own [1]-style markers to the flattened, globally
    renumbered labels _flatten_and_remap() below assigns — the claim-to-
    source link survives flattening instead of being stripped, so the
    drafting model sees exactly which source backed which sentence,
    rather than having to re-guess it from a plain source list."""
    def repl(m: re.Match) -> str:
        parts = []
        for raw in m.group(1).split(","):
            raw = raw.strip()
            if not raw.isdigit():
                continue
            new_label = label_map.get(raw)
            if new_label:
                parts.append(new_label)
        return f"[{', '.join(parts)}]" if parts else ""
    return _CITE_GROUP.sub(repl, text)


def _flatten_and_remap(turns: list[dict]) -> tuple[list[dict], list[str]]:
    """One deduplicated, globally-renumbered source list across every
    turn given, plus each turn's own answer text with its citation
    markers rewritten to match — avoids both the per-turn K1/K2 labels
    colliding across turns that each had their own independent
    numbering, and losing the original claim-to-source attribution that
    simply deleting those markers would."""
    flat: list[dict] = []
    key_to_label: dict[tuple, str] = {}
    remapped_answers: list[str] = []
    for t in turns:
        label_map: dict[str, str] = {}
        for s in t.get("sources") or []:
            key = (s.get("document_id"), s.get("locator"), s.get("title"))
            new_label = key_to_label.get(key)
            if new_label is None:
                new_label = str(len(flat) + 1)
                key_to_label[key] = new_label
                flat.append(s)
            if s.get("label"):
                label_map[s["label"]] = new_label
        remapped_answers.append(_remap_citations(t.get("answer", ""), label_map))
    return flat, remapped_answers


def _build_document_prompt(
    turns: list[dict], prior_document: str | None, instruction: str | None,
    pattern_context: str | None, patient_context_text: str | None,
    patient_history_text: str | None,
) -> tuple[str, list[dict]]:
    """Shared prompt-building for generate_session_document() and its
    streaming twin below — pure string assembly, no LLM call, factored out
    so both can build the identical prompt without duplicating it."""
    sources, remapped_answers = _flatten_and_remap(turns)
    source_block = "\n\n".join(
        f"[{i + 1}] {s.get('title', 'unknown')} — {s.get('snippet', '')}"
        for i, s in enumerate(sources)
    ) or "(no sources were cited in this consultation yet)"
    convo_block = "\n\n".join(
        f"Q: {t.get('question', '')}\nA: {a}"
        for t, a in zip(turns, remapped_answers)
    ) or "(no turns recorded in this consultation yet)"
    prior_block = (
        f"\n\nExisting draft to revise or extend:\n{_html_to_markdown_lite(prior_document)}"
        if prior_document else ""
    )
    instruction_block = (
        f"\n\nSpecific instruction from the practitioner: {instruction}" if instruction else ""
    )
    # De-identified, pooled across every practitioner (app/clinical_
    # patterns.py) — background context for phrasing/approach only, never
    # a source of fact about THIS client, so it's kept clearly separate
    # from the consultation/sources blocks above rather than merged in.
    pattern_block = f"\n\n{pattern_context}" if pattern_context else ""
    patient_block = f"\n\nClient context:\n{patient_context_text}" if patient_context_text else ""
    # Comes last and is labeled for exactly what it's for — a request that
    # spans more than this one session (trends, a comparative table across
    # dated panels, "what's still open") has to be answered from this, not
    # from convo_block above, which only ever covers THIS session's chat.
    history_block = (
        f"\n\nFull patient clinical history on file (every lab, condition, "
        f"and prior session recorded for this client — use this for any "
        f"request spanning multiple sessions or asking about trends across "
        f"dated panels):\n{patient_history_text}"
        if patient_history_text else ""
    )
    prompt = (
        f"Consultation so far:\n{convo_block}\n\n"
        f"Numbered sources behind that consultation:\n{source_block}"
        f"{prior_block}{instruction_block}{pattern_block}{patient_block}{history_block}"
    )
    return prompt, sources


_MD_HEADING_LINE = re.compile(r"^\s{0,3}(#{1,6})\s+\S")


def strip_empty_headings(markdown_text: str) -> str:
    """Remove any Markdown heading that has no body content before the next
    same-or-higher-level heading (or EOF). Iterates so a parent heading whose
    only child was an empty subheading is also removed."""
    if not markdown_text:
        return markdown_text
    lines = markdown_text.splitlines()
    changed = True
    while changed:
        changed = False
        out: list[str] = []
        i = 0
        while i < len(lines):
            m = _MD_HEADING_LINE.match(lines[i])
            if not m:
                out.append(lines[i])
                i += 1
                continue
            level = len(m.group(1))
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            next_m = _MD_HEADING_LINE.match(lines[j]) if j < len(lines) else None
            if j >= len(lines) or (next_m is not None and len(next_m.group(1)) <= level):
                changed = True
                i = j
                continue
            out.append(lines[i])
            i += 1
        lines = out
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def generate_session_document(
    kind: str, turns: list[dict], prior_document: str | None = None,
    instruction: str | None = None, pattern_context: str | None = None,
    patient_context_text: str | None = None, patient_history_text: str | None = None,
) -> tuple[str, dict, list[dict]]:
    """Drafts a clinician_note or client_report. No deterministic fallback,
    unlike generate_consult_intake_summary above — there's no sane non-LLM
    substitute for freeform drafting, so (like summarize_session) this lets
    openai.APIError propagate to the caller's route rather than swallowing
    it.

    `patient_context_text` (patient.as_query_text()) and
    `patient_history_text` (format_deterministic_consult_summary's output
    over vault.get_patient_history_up_to — every lab/condition/prior-
    session on file, uncapped, chronological) were found live, 2026-11-25,
    to be completely missing from this function: a practitioner asking the
    drafter to "go through all blood panels and generate a comparative
    table" got back "no clinical interpretation is possible" because
    `turns` alone (this session's own chat Q&A, often empty — drafting is
    frequently the first thing a practitioner does in a session) was the
    *only* clinical content this function ever saw. Both are optional
    (every existing caller/test keeps working unchanged) but the route
    should always supply them now — see app/main.py's me_draft_document.

    Returns (markdown_text, usage, sources) — `sources` is the flattened,
    renumbered list the [1]/[2] markers in `markdown_text` refer to, in
    the same shape as a chat turn's own `sources` (label/title/locator/
    document_id/snippet), so the caller can build the same citation-title
    map web/src/lib/markdown.ts's renderAnswerHtml() already uses for chat.

    Not used by app/main.py's me_draft_document route any more (see
    generate_session_document_streaming below) — kept for
    _auto_draft_session_documents, which drafts in a BackgroundTask with
    no SSE connection to stream over in the first place."""
    prompt, sources = _build_document_prompt(
        turns, prior_document, instruction, pattern_context,
        patient_context_text, patient_history_text)
    # Same "let the Reasoner actually think" reasoning as answer() above —
    # drafting a clinical note/client report from a whole consultation's
    # worth of sources and history is exactly the kind of synthesis that
    # benefits from it.
    text, usage = get_client(Role.REASONER).chat_text(
        _DOCUMENT_SYSTEM[kind], prompt, max_tokens=8_192,
        extra_body={**NO_THINKING, "reasoning_effort": "minimal"})
    return strip_empty_headings(text), usage, sources


def generate_session_document_streaming(
    kind: str, turns: list[dict], prior_document: str | None = None,
    instruction: str | None = None, pattern_context: str | None = None,
    patient_context_text: str | None = None, patient_history_text: str | None = None,
):
    """Same prompt and model call as generate_session_document() above, but
    streamed — yields ("delta", text_chunk)/("thinking", text_chunk) as
    they arrive, then one ("done", (markdown_text, usage, sources)).

    Found live, 2026-12-02: a drafting request routinely took 60-170s+ on
    this model's shared Nebius endpoint (the same tail latency documented
    on chat_json's retrieval-phase calls, this time on the much larger
    generation call), and generate_session_document()'s plain chat_text()
    sends not one byte over the SSE connection for that whole span —
    exactly the "upstream goes quiet for 100+ seconds" failure that
    answer_streaming()'s docstring already describes for Consult, except
    document drafting had never been switched over to the streaming
    equivalent. The practitioner saw the "Regenerate"/"Ask AI" button just
    sit there, because the connection was being silently killed by the
    proxy layer before any error ever reached app/main.py's except block."""
    prompt, sources = _build_document_prompt(
        turns, prior_document, instruction, pattern_context,
        patient_context_text, patient_history_text)
    parts: list[str] = []
    usage = {"input_tokens": 0, "output_tokens": 0}
    client = get_client(Role.REASONER)
    stream_kwargs = _reasoner_stream_kwargs(client, allow_thinking=False)
    for kind_, payload in client.chat_text_stream(
            _DOCUMENT_SYSTEM[kind], prompt, max_tokens=8_192, **stream_kwargs):
        if kind_ == "delta":
            parts.append(payload)
            yield "delta", payload
        elif kind_ == "thinking":
            yield "thinking", payload
        else:
            usage = payload
    yield "done", (strip_empty_headings("".join(parts)), usage, sources)

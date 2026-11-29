# Retrieval recall and answer availability

## Problem

Recurring practitioner complaint: "sometimes the results is not what I
expected when I asked questions, most of the times, the results is not
there even though there's actual data from the library I uploaded." This
is broader than the single already-fixed General Lookup bug (short/vague
questions embedding poorly, fixed by adding `seed_search.form_search_query()`
to `general_lookup.lookup()` — see `specs/v15/README.md`'s successor
changelog entry once cut). This doc covers a dedicated investigation into
every other plausible cause, run against real local Neo4j/Postgres data
and confirmed where possible against production's real data.

## Findings, in order of confirmed severity

### 1. CLI ingestion never mirrored into pgvector — CONFIRMED BUG, FIXED

`app/ingestion/pipeline.py`'s `ingest()` (the only caller is `app/cli.py`'s
`cmd_ingest`) wrote a document into Neo4j via `store.ingest_document()` but
never called `pgvector_store.save_chunk_embeddings()` the way
`app/main.py`'s `_run_ingest()` (the web-upload path) always has. Any
document ingested via the CLI landed in the knowledge graph — visible to
Deep Research, which reads Neo4j — but stayed **permanently invisible to
General Lookup**, which only ever queries `chunk_embeddings`. No error, no
warning, nothing surfaced to the practitioner.

Confirmed locally: 11 of 12 real documents in the local dev Neo4j had zero
rows in `chunk_embeddings`.

**Checked against production** (the user's actual library): production's
Neo4j (89 documents) and `chunk_embeddings` (91 distinct documents at the
time of checking) matched with no missing documents — production's library
was built entirely through the web-upload path, never the CLI path, so
**this confirmed bug does not explain the production complaint**, even
though it was real and is now fixed (`app/ingestion/pipeline.py`'s
`ingest()` now mirrors into pgvector exactly like `_run_ingest()` does).

### 2. Orphaned pgvector rows for already-deleted documents — CONFIRMED BUG, FIXED (production data)

While checking finding 1 against production, found the reverse mismatch:
**2 documents** existed in `chunk_embeddings` with no corresponding Neo4j
`Document` node at all — meaning they'd been deleted from the library (an
admin action) but their pgvector mirror was never cleaned up. These two
were:

- "Mastering Gastrointestinal Health Series (Part 1): Functional Medicine
  Model and GI Map in Clinical Practice"
- "Neurotransmitters and Brain Chemistry Cases: Supporting Nutrients for
  Mental Health (Nordic Conference 2026 Presentation)"

Effect: a document an admin believed was deleted could still surface in a
General Lookup answer, citing a document that no longer exists in the
library (clicking through would fail). Every HTTP delete route in
`app/main.py` (`remove_source`, the practitioner-owned-document delete, the
folder-delete loop) correctly pairs `store.delete_document()` with
`pgvector_store.delete_document()` — the exact origin of these two specific
orphans wasn't traced (no CLI delete path exists; most likely an older
relink/consolidate operation predating consistent pairing). **Not a
currently-reachable code path as far as could be confirmed** — flagging as
resolved data cleanup, not a live bug, unless a future audit finds the
gap reopening.

Fixed: both orphaned rows removed directly from production's
`chunk_embeddings` (verified against current Neo4j state first, to be sure
neither document actually still existed before deleting its mirror).
Production counts now match exactly (89 = 89).

### 3. The Reasoner's refusal rule is measurably stricter than its own Checker's standard — CONFIRMED ASYMMETRY, OPEN DECISION

This is the most likely remaining explanation for the recurring complaint,
and the one most worth your input before it's changed, since it governs
the app's core anti-fabrication behavior.

`REASONER_SYSTEM` (`app/reasoning/reasoner.py`), which generates every
consult answer, says:

> "A passage that is merely topic-adjacent does NOT cover the question...
> do not construct an answer by inference, extrapolation, or general
> clinical reasoning from nearby context — that is fabrication even if it
> sounds plausible."

Its one stated exception is multi-passage synthesis, but only when the
passages "directly establish the answer" — not inference.

`CHECK_SYSTEM` (`app/reasoning/llm_checker.py`), which judges that same
answer's groundedness *after the fact*, explicitly allows more:

> "a reasonable clinical inference drawn directly from facts the evidence
> actually states — ordinary clinical reasoning connecting those stated
> facts to a conclusion."

So the model that **writes** the answer is told inference is fabrication;
the model that **grades** the answer is told inference is fine. In
practice, the Reasoner is instructed to refuse ("I don't have anything on
it") in a strictly *wider* set of cases than the Checker would actually
flag as unsupported — the generation-time bar is tighter than the
system's own verification-time bar for what counts as grounded. This is a
textual fact, not a hypothesis: the two prompts, read side by side, say
different things about the same question.

**This is a real, plausible source of "the library has it but Consult
says no"** — a passage that states a fact your question could reasonably
be answered from, without using the exact words of the question, is
within the Checker's own definition of "grounded" but outside the
Reasoner's own permission to write it.

**Not fixed — this needs a decision, not a unilateral prompt change**,
because it sits exactly on the line this app's whole design has been
built around (never fabricate a clinical answer). The two options:

- **(a) Loosen `REASONER_SYSTEM`** to explicitly allow the same "reasonable
  clinical inference from stated facts" latitude the Checker already
  grants — directly closes the gap, at the cost of a wider surface for a
  bad inference to slip through at generation time (though the Checker
  still re-verifies afterward either way).
- **(b) Leave `REASONER_SYSTEM` as-is** and accept that this is the
  intended, conservative trade-off — a clinical app refusing more often
  than strictly necessary is a safer failure mode than answering too
  liberally, even if it produces more "I don't have anything on it"
  moments than ideal.

### 4. Turbo mode's title list hard-filtered by grade — CONFIRMED MINOR BUG, FIXED

`app/reasoning/turbo.py`'s `list_accessible_titles()` called
`store.catalogue(min_grade)`, which — unlike every other retrieval path in
this app — actually **excludes** a document below the grade threshold
rather than just sorting by it (`seed_search.seed()`'s own docstring: grade
is a trust signal, never a gate, everywhere else). A bare title carries no
content to need gating in the first place. Fixed: now calls
`store.catalogue(1)` unconditionally, consistent with the rest of the
system. Narrow impact (Turbo mode's pre-draft context only, not General
Lookup or Deep Research retrieval).

### 5. Traversal/seed relevance-judging strictness — LIKELY ALREADY MITIGATED, NOT INDEPENDENTLY VERIFIED

`llm_judge_relevance()`'s system prompt (`app/retrieval/traversal.py`) does
not read as stringent on inspection — it explicitly tells the judge to
mark something relevant even if only tangentially connected but
patient-specific. The more likely prior starvation point — a narrow
per-hop candidate cap — was already found and fixed earlier
(`traversal_max_candidates_per_hop` 20→5, `specs/v6.2`), with the two-stage
`two_stage_discover()` design (a deliberately wide, document-capped first
stage) added specifically to stop that narrowing from compounding. Could
not independently re-verify with a live multi-document query locally (this
dev environment's configured embedder endpoint 404s) — lower priority than
findings 1-3 above, worth a live spot-check but not treated as a confirmed
open issue.

## Recommendation

Findings 1, 2, and 4 are fixed (code + production data). Finding 3 is the
one open decision — **tell me (a) loosen the Reasoner's refusal rule to
match the Checker's own "reasonable clinical inference" standard, or (b)
leave it as the deliberately conservative default** — before anything
changes there.

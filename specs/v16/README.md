# Specs v16 — Retrieval recall investigation, Ask the Library prompt fix

- [01-retrieval-recall-and-answer-availability.md](01-retrieval-recall-and-answer-availability.md) — Dedicated investigation into "the library has it but Consult says no": confirmed and fixed a CLI-ingestion pgvector mirror gap and two orphaned post-delete pgvector rows (production data); confirmed a real asymmetry between the Reasoner's generation-time refusal rule and the Checker's own, more permissive verification-time standard (open decision, not yet changed); confirmed and fixed a minor grade-gating inconsistency in Turbo mode's title list.

Also shipped in this cycle (not yet given a numbered doc of their own):
- **Ask the Library's own answer prompt**: it was reusing the consult `REASONER_SYSTEM` wholesale, producing "## Confirm with client" / "## Next steps" structure and client-consultation framing in a flow with no client at all. New `reasoner.LIBRARY_CHAT_SYSTEM` + `library_answer_streaming()` answers plainly instead, same citation/anti-fabrication discipline, no fixed consultation template.

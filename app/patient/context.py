"""get_patient_context(): the patient data that shapes retrieval, not just
gets appended at the end (see retrieval/seed_search.py and
retrieval/traversal.py for where this actually gets used).

**Real assumption, worth flagging rather than hiding**: the brief for this
asked for a MySQL patient lookup with clean conditions/medications/labs
columns. This repo has no MySQL — patient ("client") data lives in a
per-practitioner SQLite vault (app/vault.py), where clinical detail is
free-text `record_entries` tagged by kind (lab/history/note/condition/
medication — the last two added alongside this module, see vault.py's
KINDS) plus a JSON questionnaire-response blob. This function adapts to
that, on the explicit decision to not stand up a new database for this.

Two real data-quality gaps this surfaces rather than hides:
1. Entries recorded before "condition"/"medication" existed as kinds are
   filed under "history"/"note" — get_patient_context() cannot tell a
   past condition from a current medication in that older data. It
   returns them separately as `legacy_notes` rather than guessing which
   bucket they belong in.
2. The questionnaire response is a free-form JSON blob (question -> answer
   text), not structured clinical fields — it's included as supplementary
   text, not parsed into conditions/medications.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .. import vault


@dataclass
class PatientContext:
    client_id: str
    name: str
    dob: str | None
    country: str | None
    conditions: list[str] = field(default_factory=list)
    medications: list[str] = field(default_factory=list)
    protocols: list[str] = field(default_factory=list)
    recent_labs: list[dict] = field(default_factory=list)
    lab_state: list[dict] = field(default_factory=list)
    legacy_notes: list[dict] = field(default_factory=list)
    questionnaire_summary: str = ""
    # Filenames only — always present regardless of the current question,
    # so the model (and the "none on file" vs "N on file" distinction)
    # doesn't depend on whether this question's vector search happened to
    # surface anything. The actual content lives in uploaded_documents
    # below, populated separately by load_relevant_documents() once a
    # question is known — see that function's docstring for why this
    # isn't just eagerly loaded here.
    uploaded_document_names: list[str] = field(default_factory=list)
    uploaded_documents: list[dict] = field(default_factory=list)

    def _format_text(self, *, include_documents: bool, max_questionnaire_chars: int | None = None) -> str:
        lines = [f"Client: {self.name}"]
        if self.dob:
            lines.append(f"DOB: {self.dob}")
        lines.append(f"Active conditions: {', '.join(self.conditions) or 'none recorded'}")
        lines.append(f"Current medications: {', '.join(self.medications) or 'none recorded'}")
        lines.append(f"Client-specific protocols (implemented by practitioner): {', '.join(self.protocols) or 'none active'}")
        # Always stated, never omitted when empty — same as conditions/
        # medications above. An omitted line reads as "not checked"; an
        # explicit "none recorded" gives the Reasoner real grounds to say
        # so plainly instead of writing a placeholder like "[lab results]"
        # for a gap it can't otherwise tell apart from data that just
        # wasn't looked at (found live, 2026-09-14).
        if self.recent_labs:
            labs = "; ".join(f"{l['content']} ({l['date']})" for l in self.recent_labs)
            lines.append(f"Recent labs: {labs}")
        else:
            lines.append("Recent labs: none recorded")
        if self.lab_state:
            markers = []
            for m in self.lab_state:
                unit = f" {m['unit']}" if m.get("unit") else ""
                ref = f" (ref {m['reference_range']})" if m.get("reference_range") else ""
                flag = f" [{m['flag']}]" if m.get("flag") and m["flag"] != "unknown" else ""
                trend = f" — {m['trend']}" if m.get("trend") and m["trend"] != "single" else ""
                markers.append(f"{m['display_label']}: {m.get('value', '')}{unit}{ref}{flag}{trend}")
            lines.append(f"Current lab markers: {'; '.join(markers)}")
        if self.legacy_notes:
            legacy = "; ".join(f"[{n['kind']}] {n['content']}" for n in self.legacy_notes)
            lines.append(f"Other recorded history/notes: {legacy}")
        else:
            lines.append("Other recorded history/notes: none recorded")
        q_summary = self.questionnaire_summary
        if max_questionnaire_chars and len(q_summary) > max_questionnaire_chars:
            q_summary = q_summary[:max_questionnaire_chars].rstrip() + "…"
        lines.append(f"Questionnaire responses: {q_summary or 'none recorded'}")
        if self.uploaded_document_names:
            lines.append(f"Uploaded documents on file: {', '.join(self.uploaded_document_names)}")
        else:
            lines.append("Uploaded documents on file: none")
        if include_documents and self.uploaded_documents:
            lines.append("Uploaded document contents:")
            for doc in self.uploaded_documents:
                lines.append(f"--- from {doc['name']} ---\n{doc['text']}")
        return "\n".join(lines)

    def as_query_text(self) -> str:
        """Full patient context including complete uploaded documents and lab
        reports — used by Reasoner and Checker so no clinical data is lost."""
        return self._format_text(include_documents=True)

    def as_retrieval_text(self) -> str:
        """Compact patient context for search-query formation, embedding, and
        reranking — keeps conditions, medications, protocols, and structured
        lab markers without dumping multi-page raw PDFs into every retrieval call."""
        return self._format_text(include_documents=False, max_questionnaire_chars=1500)


def get_patient_context(practitioner_id: str, client_id: str) -> PatientContext | None:
    client = vault.get_client(practitioner_id, client_id)
    if client is None:
        return None

    conditions, medications, protocols, labs, legacy = [], [], [], [], []
    for entry in client["entries"]:
        kind, content = entry["kind"], entry["content"]
        if kind == "condition":
            conditions.append(content)
        elif kind == "medication":
            medications.append(content)
        elif kind == "protocol":
            protocols.append(content)
        elif kind == "lab":
            labs.append({"content": content, "date": entry["created_at"][:10]})
        elif kind in ("history", "note"):
            legacy.append({"kind": kind, "content": content})
        # "session_summary" entries are consult history, not patient
        # baseline data — deliberately excluded from retrieval-shaping
        # context; a past AI answer shouldn't bias what the next
        # traversal considers relevant.

    response = vault.get_questionnaire_response(practitioner_id, client_id)
    questionnaire_summary = ""
    if response:
        answers = response.get("answers") or {}
        questionnaire_summary = "; ".join(f"{q}: {a}" for q, a in answers.items())

    uploaded_document_names = [
        f["original_name"] for f in vault.list_uploaded_files(practitioner_id, client_id)
        if f.get("extraction_status") == "done"
    ]
    lab_state = vault.get_clinical_state(practitioner_id, client_id)

    return PatientContext(
        client_id=client_id,
        name=client["name"],
        dob=client.get("dob"),
        country=client.get("country"),
        conditions=conditions,
        medications=medications,
        protocols=protocols,
        recent_labs=labs,
        lab_state=lab_state,
        legacy_notes=legacy,
        questionnaire_summary=questionnaire_summary,
        uploaded_document_names=uploaded_document_names,
    )


def load_relevant_documents(patient: PatientContext, practitioner_id: str, query_text: str,
                            query_embedding: list[float] | None = None) -> None:
    """Mutates patient.uploaded_documents in place with the full extracted text
    of every uploaded file for this client.

    In a clinical/functional-health setting, no uploaded lab report or client
    document is treated as irrelevant or dropped via top-k filtering or
    character caps — every successfully extracted file is included in full."""
    files = [
        f for f in vault.list_uploaded_files(practitioner_id, patient.client_id)
        if f.get("extraction_status") == "done" and (f.get("extracted_text") or "").strip()
    ]
    if not files:
        return

    patient.uploaded_documents = [
        {"name": f["original_name"], "text": f["extracted_text"]}
        for f in files
    ]

"""Lab-marker extraction for the living client clinical state
(specs/v9/03) — turns a free-text lab entry (record_entries.content for
kind='lab', e.g. "Ferritin 8.10 µg/L (ref 10.0–291.0)", sometimes a
whole pasted panel in one entry) into structured marker rows
(app/vault.py's upsert_clinical_state_marker).

Runs in the background, after the raw entry is already saved
(app/main.py's BackgroundTasks) — never inline in a practitioner's "add
entry" action, and never in the live consult path. Best-effort by
design: a failed extraction must not be a failed save, since the raw
record_entries row is already the real, authoritative data regardless
of whether this derived view updates.
"""
from __future__ import annotations

import logging

from .. import core_store, vault
from ..clients.llm_client import NO_THINKING, Role, get_client
from ..retrieval import pgvector_store

_log = logging.getLogger(__name__)

EXTRACT_MARKERS_SCHEMA = {
    "type": "object",
    "properties": {
        "markers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string", "description": "The marker's name, as "
                              "written (e.g. 'Ferritin', 'Fasting insulin')."},
                    "value": {"type": "string", "description": "The numeric result, as a "
                              "plain number string (e.g. '8.10'), no unit attached."},
                    "unit": {"type": "string", "description": "The unit, if given (e.g. "
                             "'µg/L'). Empty string if none."},
                    "reference_range": {"type": "string", "description": "The reference "
                                        "range as printed, if given (e.g. '10.0-291.0'). "
                                        "Empty string if none."},
                    "flag": {"type": "string", "enum": ["high", "low", "in_range", "unknown"],
                             "description": "'unknown' if no reference range was given to "
                                            "judge against — never guess a normal range."},
                },
                "required": ["label", "value", "unit", "reference_range", "flag"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["markers"],
    "additionalProperties": False,
}

EXTRACT_MARKERS_SYSTEM = (
    "You extract every distinct lab marker reported in a piece of clinical "
    "text — this may be a single value, or a whole panel with many markers "
    "in one block of text. For each marker, extract exactly what's stated: "
    "the name, the numeric value, the unit, and the reference range if one "
    "is given.\n\n"
    "Judge `flag` only from a reference range actually present in the "
    "text — if none is given, flag is 'unknown', never a guessed normal "
    "range from general medical knowledge. If the text states a result "
    "is already flagged (e.g. 'low', 'high', an asterisk, a note like "
    "'(L)'), that stated flag wins over your own range comparison.\n\n"
    "Extract only real markers with an actual value — skip narrative text, "
    "dates, client identifiers, and anything with no numeric result. If "
    "nothing extractable is present, return an empty list."
)


def extract_lab_markers(content: str) -> tuple[list[dict], dict]:
    result, usage = get_client(Role.CHECKER).chat_json(
        EXTRACT_MARKERS_SYSTEM, content, EXTRACT_MARKERS_SCHEMA, extra_body=NO_THINKING)
    return result.get("markers") or [], usage


FUNCTIONAL_FLAG_SYSTEM = (
    "You evaluate extracted lab markers strictly against **functional / optimal reference ranges** "
    "from the practitioner's Knowledge Base passages provided below.\n\n"
    "For each marker:\n"
    "- If the Knowledge Base passages state a functional or optimal range for that marker "
    "(matching or clearly convertible to the marker's unit), set `flag` to 'high', 'low', "
    "or 'in_range' by comparing the marker's `value` against that functional/optimal range "
    "— ignoring conventional laboratory reference ranges.\n"
    "- When a functional range from the Knowledge Base is used, set `reference_range` to "
    "`<functional_range> (functional)`.\n"
    "- If the Knowledge Base passages do NOT state a functional/optimal range for a marker, "
    "do NOT flag or evaluate it against conventional laboratory ranges: set `flag` to 'unknown' "
    "and `reference_range` to '' — never invent a functional range from outside the provided "
    "Knowledge Base passages."
)


def _fetch_functional_kb_passages(markers: list[dict], practitioner_id: str | None = None) -> list[dict]:
    if not markers:
        return []
    labels = ", ".join(m["label"] for m in markers[:25] if m.get("label"))
    if not labels:
        return []
    query = f"functional optimal reference range for lab biomarkers: {labels}"
    [emb] = get_client(Role.EMBEDDER).embed([query])
    accessible = core_store.get_accessible_document_ids(practitioner_id) if practitioner_id else set()
    return pgvector_store.search(emb, top_k=10, min_grade=1, accessible_private_ids=accessible)


def apply_functional_flags(
    markers: list[dict],
    practitioner_id: str | None = None,
    kb_passages: list[dict] | None = None,
) -> list[dict]:
    """Re-evaluate marker flags against functional/optimal ranges in the KB.

    Best-effort: if KB lookup or LLM evaluation fails or returns no passages,
    returns the original markers untouched."""
    if not markers:
        return markers
    try:
        passages = kb_passages if kb_passages is not None else _fetch_functional_kb_passages(markers, practitioner_id)
    except Exception:
        _log.debug("functional KB lookup skipped/failed", exc_info=True)
        return markers
    if not passages:
        return markers

    kb_block = "\n\n".join(
        f"[{p.get('document_title', 'Source')}] {p.get('text', '')}"
        for p in passages if p.get("text")
    )
    marker_lines = "\n".join(
        f"- {m['label']}: {m.get('value', '')} {m.get('unit', '')} "
        f"(lab ref: {m.get('reference_range', '') or 'none'}, lab flag: {m.get('flag', 'unknown')})"
        for m in markers
    )
    prompt = (
        f"Extracted lab markers:\n{marker_lines}\n\n"
        f"Knowledge Base passages:\n---\n{kb_block}\n---"
    )
    try:
        res, _usage = get_client(Role.CHECKER).chat_json(
            FUNCTIONAL_FLAG_SYSTEM, prompt, EXTRACT_MARKERS_SCHEMA, extra_body=NO_THINKING)
        updated = res.get("markers") or []
        return updated if len(updated) == len(markers) else markers
    except Exception:
        _log.warning("functional lab flagging failed; keeping lab-printed flags", exc_info=True)
        return markers


def update_lab_state(practitioner_id: str, client_id: str, entry: dict) -> None:
    """Entry point for app/main.py's BackgroundTasks. Never raises — a
    logged failure here leaves client_clinical_state exactly as it was,
    which is a stale-but-honest state, not a corrupted one; the raw
    entry this was extracted from is unaffected either way."""
    try:
        markers, _usage = extract_lab_markers(entry["content"])
    except Exception:
        _log.exception("lab-marker extraction failed for entry %s (client %s)",
                       entry.get("id"), client_id)
        return
    markers = apply_functional_flags(markers, practitioner_id=practitioner_id)
    for m in markers:
        try:
            vault.upsert_clinical_state_marker(
                practitioner_id, client_id, label=m["label"], value=m.get("value") or None,
                unit=m.get("unit") or None, reference_range=m.get("reference_range") or None,
                flag=m.get("flag"), source_entry_id=entry["id"],
            )
        except Exception:
            _log.exception("clinical-state upsert failed for marker %r (entry %s)",
                           m.get("label"), entry.get("id"))


_SYSTEM_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("iron_cbc", (
        "ferritin", "iron", "transferrin", "tibc", "tsat", "saturacia", "hemoglobin", "hgb",
        "hematocrit", "hct", "rbc", "wbc", "mcv", "mch", "mchc", "rdw", "platelet", "plt",
        "reticulocyte", "erythrocyte", "leukocyte", "neutrophil", "lymphocyte", "monocyte",
        "eosinophil", "basophil",
    )),
    ("thyroid", (
        "tsh", "t3", "t4", "thyroid", "thyroglobulin", "tpo", "trab", "reverse t3", "rt3",
        "ft3", "ft4", "free t3", "free t4",
    )),
    ("hormones", (
        "estradiol", "estrogen", "estriol", "estrone", "e1", "e2", "e3", "16-oh", "2-oh",
        "4-oh", "2-methoxy", "progesterone", "pregnanediol", "testosterone", "dht", "dhea",
        "shbg", "lh", "fsh", "prolactin", "androgen", "etiocholanolone", "androsterone",
        "comt", "amh",
    )),
    ("hpa", (
        "cortisol", "cortisone", "melatonin", "acth", "car ", "adrenal", "epinephrine",
        "norepinephrine", "dopamine", "hva", "vma",
    )),
    ("gut", (
        "zonulin", "calprotectin", "iga", "siga", "beta-glucuronidase", "elastase",
        "steatocrit", "akkermansia", "faecalibacterium", "lactobacillus", "bifidobacterium",
        "candida", "h. pylori", "helicobacter", "giardia", "parasite", "short chain", "butyrate",
        "firmicutes", "bacteroidetes",
    )),
    ("nutrients", (
        "vitamin", "vit d", "25-oh", "b12", "folate", "folic", "homocysteine", "mma",
        "methylmalonic", "zinc", "copper", "magnesium", "selenium", "iodine", "omega",
        "coq10", "glutathione", "calcium",
    )),
    ("metabolic", (
        "glucose", "insulin", "hba1c", "homa", "cholesterol", "hdl", "ldl", "triglyceride",
        "apob", "lp(a)", "uric acid", "alt", "ast", "ggt", "alkaline phosphatase", "alp",
        "bilirubin", "albumin", "creatinine", "egfr", "bun", "urea", "sodium", "potassium",
        "chloride", "bicarbonate",
    )),
    ("inflammation", (
        "crp", "hs-crp", "esr", "il-6", "tnf", "ana", "rf", "ccp", "histamine", "tryptase",
        "ige", "igg", "fibrinogen",
    )),
)


def infer_marker_system(label: str) -> str:
    """Deterministic Functional Medicine system bucket for a biomarker label."""
    low = f" {(label or '').lower()} "
    for system, keywords in _SYSTEM_KEYWORDS:
        if any(kw in low for kw in keywords):
            return system
    return "other"


INTAKE_ATM_SCHEMA = {
    "type": "object",
    "properties": {
        "antecedents": {"type": "array", "items": {"type": "string"}},
        "triggers": {"type": "array", "items": {"type": "string"}},
        "mediators": {"type": "array", "items": {"type": "string"}},
        "conditions": {"type": "array", "items": {"type": "string"}},
        "medications": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["antecedents", "triggers", "mediators", "conditions", "medications"],
    "additionalProperties": False,
}

INTAKE_ATM_SYSTEM = (
    "You are a Functional Medicine clinician reviewing a client's submitted intake questionnaire. "
    "Extract only facts explicitly stated in the Q&A into:\n"
    "- antecedents: genetic, developmental, family history, or early-life predisposing factors\n"
    "- triggers: infections, traumas, hormonal transitions, stress events, or exposures that initiated symptoms\n"
    "- mediators: ongoing sleep, gut, stress, diet, or lifestyle factors perpetuating symptoms\n"
    "- conditions: diagnosed conditions or primary chronic symptoms\n"
    "- medications: current prescription medications or supplements\n\n"
    "Never invent or infer items not present in the Q&A. Keep each item concise (under 12 words)."
)


def extract_intake_atm(practitioner_id: str, client_id: str, questionnaire_title: str, qa_text: str) -> None:
    """Background task: turns a submitted intake Q&A into a Functional Medicine
    ATM Matrix entry plus deduplicated condition/medication entries."""
    if not qa_text.strip():
        return
    try:
        res, _usage = get_client(Role.CHECKER).chat_json(
            INTAKE_ATM_SYSTEM, qa_text[:12_000], INTAKE_ATM_SCHEMA, extra_body=NO_THINKING)
    except Exception:
        _log.exception("intake ATM extraction failed (client %s)", client_id)
        return
    try:
        existing = vault.list_entries(practitioner_id, client_id) if hasattr(vault, "list_entries") else []
        existing_texts = {f"{e.get('kind')}:{(e.get('content') or '').strip().lower()}" for e in existing}
        for cond in (res.get("conditions") or [])[:8]:
            c = str(cond).strip()
            if c and f"condition:{c.lower()}" not in existing_texts:
                vault.add_entry(practitioner_id, client_id, "condition", c)
                existing_texts.add(f"condition:{c.lower()}")
        for med in (res.get("medications") or [])[:12]:
            m = str(med).strip()
            if m and f"medication:{m.lower()}" not in existing_texts:
                vault.add_entry(practitioner_id, client_id, "medication", m)
                existing_texts.add(f"medication:{m.lower()}")
        sections = []
        for key, title in (("antecedents", "Antecedents"), ("triggers", "Triggers"), ("mediators", "Mediators")):
            vals = [str(v).strip() for v in (res.get(key) or []) if str(v).strip()]
            if vals:
                sections.append(f"**{title}:** " + "; ".join(vals))
        if sections:
            atm_body = f"#### Functional Medicine ATM Matrix ({questionnaire_title})\n\n" + "\n\n".join(sections)
            vault.add_entry(practitioner_id, client_id, "history", atm_body)
    except Exception:
        _log.exception("saving intake ATM entries failed (client %s)", client_id)

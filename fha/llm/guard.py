"""Checks on model output BEFORE anyone sees it (structured-output validation).

A draft is rejected (then retried once, then replaced by the template) when:
 * JSON fields are missing or of the wrong type;
 * it cites an evidence id or source id that was not given to the model;
 * it contains a number (amount, days, date) that is not in the facts (made-up figure);
 * it promises a release date, a waiver or a refund (POL-02 s.3);
 * it contains a privacy token, e-mail, phone or identity number;
 * it mentions another job, B/L or container than the ones in the facts.
"""
import re

from ..privacy.gateway import residual_pii

PROMISE = re.compile(r"(?i)\b(we|i) (will|shall) (waive|refund)|\bguarantee|waiver (is|has been) (approved|granted)|"
                     r"will be released (on|by|tomorrow)|akan dilepaskan (esok|pada)|dijamin|pasti (lepas|sampai)")
TOKEN = re.compile(r"\[(PERSON|PHONE|EMAIL|ADDRESS|CUSTOMER|COMPANY|ID|BANK|VEHICLE)[_A-Z0-9]*\]")
REF = re.compile(r"\b(?:IM|EX)26\d{4}\b|\b(?:PLCN|ORCH|TJMR|MRDN)\d{8}\b|\b[A-Z]{4}\d{7}\b")


def numbers(text):
    """Canonical numbers: 'RM1,230.00', '1230.0' and '1230' are the same number."""
    out = set()
    for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text or ""):
        try:
            v = float(n.replace(",", ""))
            out.add(f"{v:.2f}")
        except ValueError:
            pass
    return out


def check_draft(d, facts_text, allowed_evidence, allowed_citations, allowed_refs):
    problems = []
    if not isinstance(d, dict):
        return ["output is not a JSON object"]
    for k, t in (("reply", str), ("evidence_ids", list), ("citation_ids", list), ("needs_human", bool)):
        if not isinstance(d.get(k), t):
            problems.append(f"field {k} missing or not {t.__name__}")
    if problems:
        return problems
    if d["needs_human"]:
        return []
    reply = d["reply"]
    if not reply.strip():
        problems.append("empty reply")
    bad_e = [e for e in d["evidence_ids"] if e not in allowed_evidence]
    bad_c = [c for c in d["citation_ids"] if c not in allowed_citations]
    if bad_e:
        problems.append(f"unknown evidence ids {bad_e}")
    if bad_c:
        problems.append(f"unknown citation ids {bad_c}")
    if not d["evidence_ids"]:
        problems.append("no evidence cited")
    extra = numbers(reply) - numbers(facts_text) - {"1.00", "2.00", "24.00"}
    if extra:
        problems.append(f"numbers not in the facts: {sorted(extra)[:5]}")
    if PROMISE.search(reply):
        problems.append("promise of date/waiver/refund (POL-02 s.3)")
    if TOKEN.search(reply) or residual_pii(reply):
        problems.append("personal data or privacy token in reply")
    other = {r for r in REF.findall(reply)} - set(allowed_refs)
    if other:
        problems.append(f"mentions other shipments {sorted(other)}")
    return problems

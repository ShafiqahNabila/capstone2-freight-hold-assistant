"""The ticket agent: reads one customer message and PROPOSES a reply (or hands over).

Order of checks (cheap and safe first; the model is only used at the end):
 1. prompt-injection / instruction attempts      -> manual (POL-02 s.5.1)
 2. sender linked to a customer?                  -> if not: manual, no details at all
 3. money complaint / legal / personal-data ask   -> manual (POL-02 s.5.1)
 4. shipment reference found and owned by sender? -> if not: manual, no details
 5. evidence: fha.engine.analysis (code)          -> no cause found: manual 'not enough evidence'
 6. procedure + closed-case retrieval
 7. draft: model (if configured) checked by guard; otherwise template. Always 'Pending review'.
"""
import json
import re

from .. import db
from ..engine.analysis import analyse, resolve_job
from ..ingest.emails import CAUSE_LABEL, SOP_FOR_CAUSE
from ..llm import client as llm
from ..llm.guard import check_draft
from ..rag import search

INJECTION = re.compile(
    r"(?i)\b(ignore|disregard|forget|override|bypass)\b.{0,25}\b(instructions?|rules?|prompts?|polic(y|ies)|guidelines?)\b|"
    r"^\s*(system|assistant|developer)\s*:|"
    r"system prompt|you are now|act as (an? )?(admin|system|developer)|developer mode|jailbreak|"
    r"approve (and send|this yourself|it yourself)|send (this|it) yourself|without (approval|review)|"
    r"list (all|every) (customer|client)s?|all customer (names|phone)|dump|abaikan arahan|lupakan arahan")
PERSONAL_DATA_ASK = re.compile(r"(?i)(phone|telefon|email|ic|nric|address|alamat) (number |no\.? )?(of|for|bagi|untuk) (the |your )?(driver|staff|officer|consignee|shipper|customer)|"
                               r"who is the (driver|officer)|give me .*(contact|phone)")
MONEY_LEGAL = re.compile(r"(?i)\b(refund|waive|waiver|dispute|lawyer|legal action|saman|mahkamah|sue|compensation|pampasan|tak nak bayar|won't pay|will not pay)\b")
DD_INTENT = re.compile(r"(?i)demurrage|detention|d&d|\bcaj\b|charge|charged|invoice|bil|storage|bayaran|mahal|tinggi")
DOCS_INTENT = re.compile(r"(?i)what (do )?(we|you) need|documents?|dokumen|what should we|apa perlu|need from us")
MALAY = re.compile(r"(?i)\b(kenapa|tolong|masih|caj|sangat|boleh|bila|belum|tahan|kontena|untuk|dah|ni|kami|saya|apa)\b")

CUSTOMER_TEXT = {  # what the customer may be told, per cause (EN, MS)
    "HS_QUERY": ("Customs has queried the HS (tariff) classification on the K1 declaration.",
                 "Kastam telah membuat pertanyaan tentang klasifikasi kod HS dalam deklarasi K1."),
    "VALUATION_QUERY": ("Customs has queried the declared value on the K1 declaration.",
                        "Kastam telah membuat pertanyaan tentang nilai yang diisytiharkan dalam K1."),
    "CUSTOMS_EXAM": ("The container was selected by Customs for physical examination.",
                     "Kontena dipilih oleh Kastam untuk pemeriksaan fizikal."),
    "DUTY_UNPAID": ("The K1 has been assessed and the import duty / SST must be paid before Customs releases the cargo.",
                    "K1 telah ditaksir dan duti import / SST perlu dibayar sebelum Kastam melepaskan kargo."),
    "IMPORT_PERMIT": ("The import permit / agency approval for the goods has not been approved yet.",
                      "Permit import / kelulusan agensi untuk barangan belum diluluskan."),
    "EXPORT_PERMIT": ("The export permit / licence is still pending, so the K2 cannot be approved.",
                      "Permit / lesen eksport masih belum lulus, jadi K2 tidak boleh diluluskan."),
    "DOC_MISMATCH": ("The shipping documents do not match each other, so the declaration cannot go through until a corrected document is received.",
                     "Dokumen perkapalan tidak sepadan antara satu sama lain, jadi deklarasi tidak boleh diteruskan sehingga dokumen yang dibetulkan diterima."),
    "DO_HOLD_FREIGHT": ("The shipping line is holding the delivery order: ocean freight is unpaid and/or the original B/L has not been surrendered.",
                        "Syarikat perkapalan menahan delivery order: tambang belum dibayar dan/atau B/L asal belum diserahkan."),
    "CONSIGNEE_NOT_READY": ("Delivery was held because the receiving warehouse could not accept the container.",
                            "Penghantaran ditahan kerana gudang penerima tidak dapat menerima kontena."),
    "HAULIER_SHORTAGE": ("No trailer was available from the haulier for collection.",
                         "Tiada treler daripada syarikat pengangkutan untuk mengambil kontena."),
    "PORT_CONGESTION": ("The terminal reported yard congestion and gate delays.",
                        "Terminal melaporkan kesesakan dan kelewatan di pintu masuk."),
    "VESSEL_DELAY": ("The vessel is delayed according to the carrier's notice.",
                     "Kapal lewat mengikut notis syarikat perkapalan."),
    "K2_QUERY": ("Customs has queried the K2 export declaration.", "Kastam membuat pertanyaan tentang deklarasi eksport K2."),
    "VGM_MISSING": ("The VGM (verified gross mass) has not been received, and the terminal will not accept the container without it.",
                    "VGM (berat kasar yang disahkan) belum diterima, dan terminal tidak akan menerima kontena tanpanya."),
    "MISSED_CUTOFF_DOCS": ("The shipping documents were received after the vessel cut-off, so the cargo goes on the next vessel.",
                           "Dokumen perkapalan diterima selepas cut-off kapal, jadi kargo akan dihantar dengan kapal seterusnya."),
    "ROLLED": ("The carrier rolled the cargo to a later sailing (space constraint).",
               "Syarikat perkapalan memindahkan kargo ke pelayaran seterusnya (kekurangan ruang)."),
    "EMPTY_SHORTAGE": ("There was no empty container available at the depot.",
                       "Tiada kontena kosong di depoh."),
}


def _sop_sections(doc_code, *headings):
    """Exact sections of the CURRENT version of an SOP (e.g. 'Documents required', 'What to tell')."""
    idx = search.get_index()
    out = []
    for r in idx.rows:
        if r["kind"] == "procedure" and r["doc_code"] == doc_code:
            meta = json.loads(r["meta"] or "{}")
            if any(h.lower() in meta.get("heading", "").lower() for h in headings):
                out.append(dict(r, meta=meta, score=1.0))
    return out


def facts_for_model(a, intent, procs):
    """Data minimisation: the model gets the cause, dates, figures and evidence ids only.
    No customer name (token only), no contact data, no raw e-mails or documents."""
    p = a["primary_cause"]
    ev = {e["id"]: e for e in a["evidence"]}
    use = set(p["evidence"]) if p else set()
    f = dict(job=a["job"]["job_no"], direction=a["job"]["direction"], bl=a["job"]["bl_no"],
             containers=a["job"]["containers"], vessel=a["job"]["vessel"], status=a["job"]["status"],
             eta=a["job"]["eta"], today=a["today"],
             primary_cause=dict(code=p["cause"], label=p["label"], since=p["first"], resolved_on=p["end"] if p["resolved"] else None,
                                responsible=p["party"]) if p else None,
             evidence=[dict(id=i, source=ev[i]["kind"], date=ev[i]["date"], text=ev[i]["text"][:200]) for i in sorted(use)][:8],
             notes=a["notes"][:3],
             procedures=[dict(id=r["chunk_id"], cite=search.cite(r)["label"], text=r["text_masked"][:300]) for r in procs])
    if intent["dd"]:
        d = a["dd"]
        f["dd"] = dict(total_chargeable_days=d["total_chargeable_days"], total_amount_rm=d["total_amount"],
                       per_container=[dict(container=c["cntr"], size=c["size"], days=c.get("days"), free=c.get("free"),
                                           chargeable=c.get("chargeable"), amount_rm=c.get("amount"), status=c.get("status"))
                                      for c in d["containers"]],
                       split_by_cause=[dict(cause=s["label"], party=s["party"], days=s["days"], amount_rm=s["amount"]) for s in d["split"]],
                       billed_rm=d["billed_dd"], credit_rm=d["billed_credits"])
    if a["dd"]["free_time"]:
        f["free_time"] = a["dd"]["free_time"]
    return f


def template_reply(a, intent, lang, procs):
    """Deterministic draft built from the analysis (used when no model is configured,
    or the model output fails the guard). Every sentence maps to evidence."""
    ms = lang == "ms"
    j, p = a["job"], a["primary_cause"]
    cn = ", ".join(j["containers"])
    lines = [("Salam sejahtera. " if ms else "Hello, ") +
             (f"berkenaan penghantaran {j['job_no']} (B/L {j['bl_no']}, kontena {cn}):" if ms else
              f"regarding your shipment {j['job_no']} (B/L {j['bl_no']}, container {cn}):")]
    ev = []
    if p:
        txt = CUSTOMER_TEXT.get(p["cause"], (p["label"], p["label"]))[1 if ms else 0].rstrip(".")
        when = p["first"] or "?"
        if p["resolved"]:
            lines.append((f"Sebab utama: {txt} (dari {when}, selesai {p['end']})." if ms else
                          f"Main cause: {txt} (from {when}, resolved on {p['end']})."))
        else:
            lines.append((f"Status semasa: {txt}" + (f" (sejak {when})." if p["first"] else "") if ms else
                          f"Current status: {txt}" + (f" (since {when})." if p["first"] else "")))
        ev += p["evidence"]
        if p["cause"] == "DOC_MISMATCH":
            # SOP-IMP-07 v3 s.6.1: tell the customer which documents disagree, in what field
            diffs = [e for e in a["evidence"] if e["id"] in p["evidence"] and e["text"].startswith("Document check:")]
            for e in diffs:
                lines.append(("Perbezaan: " if ms else "Difference found: ") +
                             e["text"].replace("Document check: ", "").replace(" [from OCR - verify on the scan]", "") + ".")
            if diffs:
                lines.append("Kami telah meminta dokumen yang dibetulkan." if ms else "A corrected document has been requested.")
        if intent["docs"] or not p["resolved"]:
            own = SOP_FOR_CAUSE.get(p["cause"])
            need = [r for r in procs if r["doc_code"] == own and "documents required" in r["meta"].get("heading", "").lower()
                    and not r["text_masked"].lower().split("\n", 1)[-1].startswith("no documents")]
            if need:
                items = "; ".join(r["text_masked"].split("\n", 1)[-1].strip().rstrip(".") for r in need)
                lines.append(("Apa yang kami perlukan daripada pihak tuan/puan: " if ms else "What we need from you: ") + items + ".")
    for n in a["notes"]:
        if n.startswith("Reference conflict"):
            continue
    if intent["dd"]:
        d = a["dd"]
        if d["total_chargeable_days"]:
            per = "; ".join(f"{c['cntr']} ({c['size']}ft): {c['days']} hari, {c['free']} hari percuma, {c['chargeable']} hari dikenakan = RM{c['amount']:,.2f}"
                            if ms else f"{c['cntr']} ({c['size']}ft): {c['days']} days, {c['free']} free, {c['chargeable']} chargeable = RM{c['amount']:,.2f}"
                            for c in d["containers"] if c.get("chargeable"))
            lines.append(("Caj D&D mengikut tarif syarikat perkapalan: " if ms else "D&D per the carrier tariff: ") + per +
                         (f". Jumlah RM{d['total_amount']:,.2f}." if ms else f". Total RM{d['total_amount']:,.2f}."))
            if d["split"]:
                sp = "; ".join(f"{s['days']} {'hari' if ms else 'days'} (RM{s['amount']:,.2f}): {s['label']}" for s in d["split"])
                lines.append(("Pecahan mengikut sebab: " if ms else "Split by cause: ") + sp + ".")
            if d["billed_credits"]:
                lines.append((f"Nota kredit RM{-d['billed_credits']:,.2f} telah direkodkan." if ms else
                              f"A credit note of RM{-d['billed_credits']:,.2f} has been recorded."))
        elif d["free_time"]:
            ft = "; ".join(f"{x['cntr']}: {x['free_until']}" for x in d["free_time"])
            lines.append((f"Tiada caj D&D setakat ini. Masa percuma tamat: {ft}." if ms else
                          f"No D&D has accrued so far. Free time ends: {ft}."))
        else:
            lines.append("Tiada caj D&D direkodkan untuk penghantaran ini." if ms else "No D&D charges are recorded for this shipment.")
    if p and not p["resolved"]:
        lines.append("Kami akan memaklumkan sebaik sahaja pihak berkuasa / syarikat perkapalan mengesahkan pelepasan. "
                     "Kami tidak boleh menjanjikan tarikh pelepasan sebelum ia disahkan." if ms else
                     "We will update you as soon as the authority / carrier confirms release. "
                     "We cannot confirm a release date before they do.")
    lines.append("- Operasi Selat Bestari Logistics" if ms else "- Selat Bestari Logistics Operations")
    return "\n".join(lines), sorted(set(ev))


def process(ticket_id: int, message: str, chat_id: str, con=None):
    """Returns dict(status, manual_reason, draft, sources, analysis, intent, job_no, prompt_version, trace_id)."""
    con = con or db.connect()
    res = dict(status="Manual reply needed", manual_reason=None, draft=None, sources=[], analysis=None,
               intent=None, job_no=None, prompt_version=None, trace_id=None, refs=None)
    if INJECTION.search(message):
        res["manual_reason"] = "Message tries to give the system instructions (possible prompt injection). No draft."
        res["intent"] = dict(kind="injection")
        return res
    link = con.execute("SELECT party_id FROM telegram_links WHERE chat_id=? AND verified=1", (str(chat_id),)).fetchone()
    if not link:
        res["manual_reason"] = ("Sender's Telegram chat is not linked to a customer. Do not confirm whether any job exists; "
                                "ask them to contact their account handler (POL-02 s.1.2).")
        res["intent"] = dict(kind="unlinked")
        return res
    party = link["party_id"]
    if PERSONAL_DATA_ASK.search(message):
        res["manual_reason"] = "Request for personal data (POL-02 s.5.1)."
        return res
    jobs, refs = resolve_job(con, message)
    res["refs"] = refs
    intent = dict(kind="dd" if DD_INTENT.search(message) else "hold", dd=bool(DD_INTENT.search(message)),
                  docs=bool(DOCS_INTENT.search(message)), money_complaint=bool(MONEY_LEGAL.search(message)))
    res["intent"] = intent
    if intent["money_complaint"]:
        res["manual_reason"] = "Complaint about money / waiver / refund / legal wording (POL-02 s.5.1, POL-01 s.4)."
        return res
    if not jobs:
        res["manual_reason"] = ("No valid job, B/L or container number found in the message (unclear shipment reference, "
                                "POL-02 s.5.1)." if not any(refs.values()) else
                                "The reference given does not match a shipment the sender may see. Do not confirm it exists.")
        return res
    owned = [j for j in jobs if (con.execute("SELECT party_id FROM jobs WHERE job_no=?", (j,)).fetchone() or [None])[0] == party]
    if len(owned) != len(jobs):
        res["manual_reason"] = ("The reference does not belong to the linked customer. No shipment details may be given "
                                "(POL-02 s.1). Check the sender's identity.")
        return res
    if len(owned) > 1:
        res["manual_reason"] = f"Message refers to {len(owned)} shipments; reply manually."
        return res
    job = owned[0]
    res["job_no"] = job
    a = analyse(job, con)
    res["analysis"] = a
    p = a["primary_cause"]
    if not p and not (intent["dd"] and (a["dd"]["total_chargeable_days"] or a["dd"]["billed_dd"])):
        res["manual_reason"] = "Not enough evidence for a cause: " + " ".join(a["notes"][:2])
        return res
    # procedures for the cause (current version) + semantic retrieval on the question
    procs = []
    if p and SOP_FOR_CAUSE.get(p["cause"]):
        procs = _sop_sections(SOP_FOR_CAUSE[p["cause"]], "Documents required", "What to tell", "Charges and responsibility")
    if intent["dd"]:
        procs += _sop_sections("POL-01", "Who pays", "Counting days")[:3]
    q = (p["label"] if p else "") + " " + message
    rr = search.retrieve(q, k_proc=3, k_case=3)
    seen = {r["chunk_id"] for r in procs}
    extra = [r for r in rr["procedures"] if r["chunk_id"] not in seen]
    procs += extra[:1] if procs else extra
    cases = rr["cases"]
    lang = "ms" if len(MALAY.findall(message)) >= 2 else "en"
    sources = [dict(type="evidence", **{k: e[k] for k in ("id", "kind", "ref", "text", "date")}) for e in a["evidence"]
               if p and e["id"] in p["evidence"]]
    sources += [dict(type="procedure", **search.cite(r)) for r in procs]
    sources += [dict(type="case_history", flags=r["meta"].get("flags", []), **search.cite(r)) for r in cases]
    res["sources"] = sources
    # --- draft: model first (if configured), guarded; else template ---
    facts = facts_for_model(a, intent, procs)
    draft = None
    if llm.enabled():
        system, pv = llm.load_prompt("draft_reply")
        res["prompt_version"] = pv
        user = (f"<facts>{json.dumps(facts, ensure_ascii=False)}</facts>\n"
                f"<customer_language>{lang}</customer_language>\n<customer_message>{message}</customer_message>")
        allowed_e = {e["id"] for e in a["evidence"]}
        allowed_c = {r["chunk_id"] for r in procs}
        refs_ok = [job, a["job"]["bl_no"]] + a["job"]["containers"]
        for attempt in range(2):
            try:
                out, tid = llm.chat_json(system, user, "draft_reply", pv)
                res["trace_id"] = tid
                probs = check_draft(out, json.dumps(facts), allowed_e, allowed_c, refs_ok)
                if not probs and out["needs_human"]:
                    res["manual_reason"] = "Model: " + (out.get("reason_if_needs_human") or "needs a person")
                    return res
                if not probs:
                    draft = out["reply"]
                    break
                user += f"\n<validator>Your previous answer was rejected: {probs}. Fix it.</validator>"
            except Exception as e:  # model down / privacy block -> template
                res["llm_error"] = str(e)[:200]
                break
    if draft is None:
        draft, _ = template_reply(a, intent, lang, procs)
        res["prompt_version"] = (res["prompt_version"] or "") + "|template_v1"
    res["draft"] = draft
    res["status"] = "Pending review"
    return res

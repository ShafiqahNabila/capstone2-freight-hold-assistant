"""Draws docs/architecture.svg (the README architecture diagram).  python scripts/draw_architecture.py"""
from pathlib import Path
from xml.sax.saxutils import escape

W, H = 1200, 790
C = dict(src=("#f3f5f8", "#8b97a6", "#3d4a5a"), gw=("#fff5e3", "#d48a00", "#7a4d00"),
         new=("#e6f4f2", "#0b6e69", "#084c48"), ext=("#f2edfb", "#6a4fb8", "#43307d"))
out = []
DY = 20  # room under the group headings for the top arrow


def t(x, y, s, size=13, w="normal", fill="#1d2733", anchor="start", rot=None):
    tr = f' transform="rotate({rot} {x} {y})"' if rot else ""
    out.append(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{w}" fill="{fill}" text-anchor="{anchor}"{tr}>{escape(s)}</text>')


def box(x, y, w, h, kind, title, lines):
    bg, bd, tc = C[kind]
    y += DY
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="#ffffff" stroke="{bd}" stroke-width="1.6"/>')
    out.append(f'<rect x="{x}" y="{y}" width="5" height="{h}" rx="2" fill="{bd}"/>')
    t(x + 14, y + 22, title, 13.5, "700", tc)
    for i, l in enumerate(lines):
        t(x + 14, y + 41 + i * 16, l, 11.5, "normal", "#3b4654")


def group(x, y, w, h, kind, label, dash=False):
    bg, bd, tc = C[kind]
    d = ' stroke-dasharray="7 5"' if dash else ''
    out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h + DY}" rx="16" fill="{bg}" stroke="{bd}" stroke-width="{2.2 if dash else 1.2}"{d}/>')
    t(x + w / 2, y + 24, label, 12, "700", tc, "middle")


def arrow(d, color="#4a5563", dash=False, both=False):
    da = ' stroke-dasharray="5 4"' if dash else ''
    ms = ' marker-start="url(#a)"' if both else ''
    out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.8"{da} marker-end="url(#a)"{ms}/>')


def lab(x, y, s, color="#4a5563", rot=None, anchor="middle"):
    t(x, y, s, 10.5, "600", color, anchor, rot)


t(W / 2, 34, "Freight Hold Assistant: architecture and data flow", 20, "700", "#1d2733", "middle")
t(W / 2, 56, "Personal data is masked on the PC before anything is stored, indexed or sent to an AI model; a person approves every reply",
  12.5, "normal", "#5f6b7a", "middle")
group(20, 74, 250, 566, "src", "EXISTING SOURCES · raw, local only")
group(298, 74, 214, 566, "gw", "PRIVACY GATEWAY · local code", dash=True)
group(540, 74, 384, 566, "new", "NEW SYSTEM · masked data only")
group(976, 74, 210, 566, "ext", "USERS AND EXTERNAL")

S = [("Legacy exports", ["job list · containers · charges", "old formats, cp1252"]),
     ("SE16 tables + REF files", ["customs refs · permits", "party master (personal data)"]),
     ("Ops_Tracker.xlsx", ["free-text remarks", "English and Malay"]),
     ("575 e-mails", ["carrier · customs · customer", "signatures, phone numbers"]),
     ("474 PDFs", ["text · scans · bundles", "signatures · 9 ID-card copies"]),
     ("Company files", ["procedures (current + old)", "180 closed cases · chat list"])]
for i, (a, b) in enumerate(S):
    box(34, 106 + i * 78, 222, 66, "src", a, b)
t(145, 590 + DY, "Legacy job system: display only,", 11, "600", "#5f6b7a", "middle")
t(145, 606 + DY, "never read directly (no DB access)", 11, "600", "#5f6b7a", "middle")

box(312, 106, 186, 90, "gw", "Local OCR", ["Tesseract, 4-way rotation", "bundles split", "encrypted OCR cache"])
box(312, 214, 186, 122, "gw", "Masking", ["remove: IC, passport,", "bank account, vehicle plate", "tokenise: names, phones,",
                                           "e-mails, addresses", "customer names → tokens"])
box(312, 356, 186, 84, "gw", "Token vault", ["encrypted real values", "staff-only, logged", "re-identification"])
box(312, 458, 186, 84, "gw", "Image redaction", ["ID cards blacked out", "signatures, handwriting", "images never sent to AI"])
t(405, 592 + DY, "Final check before every AI call:", 11, "600", "#7a4d00", "middle")
t(405, 608 + DY, "any phone / e-mail / IC → blocked", 11, "600", "#7a4d00", "middle")

box(554, 106, 176, 126, "new", "Evidence engine", ["rules + plain code", "link: container > B/L > job", "cause · timeline · party",
                                                   "D&D days and RM by cause", "document mismatch check"])
box(744, 106, 166, 126, "new", "Search index", ["current procedures only", "masked closed cases", "(history, flagged)",
                                                "meaning + keyword search", "page-level citations"])
box(554, 258, 356, 96, "new", "Ticket agent", ["injection check → linked customer? → owns the job?",
                                               "→ evidence → procedures → draft → output guard",
                                               "no support → manual hand-over with a reason"])
box(554, 380, 176, 96, "new", "Tickets + audit log", ["exactly-once intake", "outbox: one send/ticket", "who asked, approved, sent"])
box(744, 380, 166, 96, "new", "Reminder worker", ["one e-mail per ticket", "after N minutes", "survives a restart"])
box(554, 502, 356, 104, "new", "Staff web app", ["roles checked on the server:", "ops · supervisor · admin",
                                                 "review, edit, approve or reject every reply",
                                                 "read-only staff chatbot · supervisor dashboard"])

box(990, 106, 182, 96, "ext", "Customer (Telegram)", ["simulator or real bot", "details only for the", "linked customer's jobs"])
box(990, 252, 182, 104, "ext", "AI model (optional)", ["gpt-6-luna, outside MY", "gets masked facts only", "returns JSON, checked",
                                                       "fallback: templates"])
box(990, 380, 182, 96, "ext", "Test mailbox (SMTP)", ["reminder e-mails", "ticket link only,", "no customer data"])
box(990, 502, 182, 104, "ext", "Staff", ["operations executive", "supervisor", "admin"])

d = DY
for y in (151, 275, 500):
    arrow(f"M256,{y + d} H312")
arrow(f"M405,{336 + d} V{356 + d}", dash=True)
lab(450, 350 + d, "real values", "#7a4d00")
arrow(f"M498,{170 + d} H554")
lab(526, 162 + d, "masked")
arrow(f"M498,{96 + d - 4} H827 V{106 + d}")          # masked chunks to the index, under the headings
lab(660, 88 + d, "masked chunks")
arrow(f"M642,{232 + d} V{258 + d}")
arrow(f"M827,{232 + d} V{258 + d}")
arrow(f"M990,{154 + d} H950 V{282 + d} H910")        # customer message
lab(944, 222 + d, "message", rot=-90)
arrow(f"M910,{298 + d} H990")
lab(950, 290 + d, "masked facts")
arrow(f"M990,{336 + d} H910")
lab(950, 350 + d, "checked draft")
arrow(f"M642,{354 + d} V{380 + d}")
arrow(f"M642,{476 + d} V{502 + d}")
arrow(f"M730,{428 + d} H744")
arrow(f"M910,{428 + d} H990")
arrow(f"M910,{554 + d} H990", both=True)
arrow(f"M910,{592 + d} H1182 Q1192,{592 + d} 1192,{582 + d} V{162 + d} Q1192,{152 + d} 1182,{152 + d} H1172", color="#0b6e69")
lab(1182, 380 + d, "approved replies only", "#0b6e69", rot=90)

ly = 690 + DY
x = 40
for k, label in [("src", "Existing data (raw, stays on the PC)"), ("gw", "Privacy gateway (runs locally)"),
                 ("new", "New system (masked data only)"), ("ext", "Users and external services")]:
    bg, bd, tc = C[k]
    out.append(f'<rect x="{x}" y="{ly - 11}" width="16" height="14" rx="3" fill="{bg}" stroke="{bd}" stroke-width="1.5"/>')
    t(x + 24, ly, label, 12, "normal", "#3b4654")
    x += 290
t(W / 2, ly + 34, "Code does the facts, links and arithmetic; the AI only words the reply from masked facts and is checked; "
      "nothing is sent without a person's approval.", 12, "600", "#3b4654", "middle")

svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" font-family="Segoe UI, Helvetica, Arial, sans-serif">
<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#4a5563"/></marker></defs>
<rect width="{W}" height="{H}" fill="#ffffff"/>
{chr(10).join(out)}
</svg>'''
Path(__file__).resolve().parent.parent.joinpath("docs", "architecture.svg").write_text(svg, encoding="utf-8")
print("wrote docs/architecture.svg")

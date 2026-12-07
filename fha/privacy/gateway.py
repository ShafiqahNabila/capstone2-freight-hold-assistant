"""Privacy gateway: every piece of text passes through mask() BEFORE it is
stored in app.db, embedded, indexed, logged or sent to a model.

Layers (applied in this order):
 1. REMOVE   identity numbers (NRIC/MyKad, passport), bank accounts, vehicle plates
 2. TOKENISE e-mail addresses, phone numbers, street addresses
 3. TOKENISE person names: known-name lexicon (party master contacts, staff,
             e-mail display names, Telegram contacts) + context patterns
             (Dear X / Attn X / Signed X / Driver X / X bin|binti|a/l|a/p Y)
 4. TOKENISE customer company names -> [CUSTOMER_Pxxxx]  (minimisation: the model
             never needs the customer's name to explain a hold)

assert_clean() is the last check before any model call: if a residual pattern
is found the call is blocked (fail closed).
"""
import re
from dataclasses import dataclass, field

from .vault import Vault

# ---- 1. always removed (never stored, never shown to the model) ----
_D = r"[0-9OoIl]"  # OCR often reads 0 as O and 1 as l/I
RX_NRIC = re.compile(rf"(?<![\w/]){_D}{{6}}\s?-\s?{_D}{{2}}\s?-\s?{_D}{{4}}(?![\w/])|(?<![\w/.,])\d{{12}}(?![\w/.,])")
RX_PASSPORT = re.compile(r"(?i)(passport(?:\s*no\.?)?\s*[:#]?\s*)[A-Z]{1,2}\d{6,9}")
RX_BANK = re.compile(r"(?i)\b(bank\s*a/?c|a/c(?:\s*no)?|acct|account\s*(?:no|number)?)\s*[:;#.,]?\s*[\dOoIlSB$][\dOoIlSB$\- ]{5,}[\dOoIlSB$]")
RX_VEHICLE = re.compile(r"(?i)\b(vehicle|lorry|prime mover|plate)(\s*(?:no\.?)?\s*[:#]?\s*)[A-Z]{1,3}\s?\d{1,4}\s?[A-Z]?\b")
RX_IC_LABEL = re.compile(r"(?i)\b(IC|NRIC|MyKad|I/C|No\.?\s*K/P|K/P)\s*(?:No\.?)?\s*[:#]?\s*[0-9OoIl\- ]{6,16}")

# ---- 2. tokenised ----
RX_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
RX_PHONE = re.compile(r"(?<![\w/])(?:\+\s?\d{1,3}[\s-]{0,3}\(?\d{1,4}\)?(?:[\s-]{0,3}\d{2,5}){1,3}|0\d{1,2}[\s-]{1,3}\d{3,4}[\s-]{0,3}\d{3,4})(?![\w/])")
# OCR-tolerant variant (handwritten notes: 'O12-5S5 114}' etc.)
_P = r"[0-9OoSIl|}\]]"
RX_PHONE_OCR = re.compile(rf"(?<![\w/])(?:\+\s?6\s?0|[0O][1lI])\s?{_P}?[\s-]{{0,3}}{_P}{{3,4}}[\s-]{{0,3}}{_P}{{3,4}}{_P}?(?![\w/])")
RX_ADDRESS = re.compile(r"(?i)\b(?:Lot|No\.?|Unit|Block|Blok)\s*\d+[A-Za-z]?,[^\n]{3,140}?(?:Malaysia|Singapore|\b\d{5}\b[^\n,]{0,30}|(?=\n)|$)")

# Malaysian mobile where OCR lost the '+' ("6019-876  5432", made-up); separators required so HS codes are safe
RX_PHONE_60 = re.compile(r"(?<![\w/.,])60\s?1\d[\s-]{1,3}\d{3,4}[\s-]{1,3}\d{3,4}(?![\w/])")

# ---- 3. person-name context patterns ----
_NAME = r"[A-Z][a-zA-Z'\-]+(?:\s+(?:bin|binti|bt|b\.|a/l|a/p|al|ap|[A-Z][a-zA-Z'\-]+)){0,5}"
RX_MALAY_NAME = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\s+(?:bin|binti|a/l|a/p)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?")
RX_CONTEXT_NAME = re.compile(
    r"(?:(?<=Dear )|(?<=Hi )|(?<=Hello )|(?<=Attn: )|(?<=Attn )|(?<=Contact )|(?<=Signed: )|(?<=Signed )|"
    r"(?<=Driver: )|(?<=signature: )|(?<=Handler: )|(?<=call )|(?<=Encik )|(?<=Puan )|(?<=Tuan )|"
    r"(?<=Mr\. )|(?<=Ms\. )|(?<=Mr )|(?<=Ms )|(?<=Mrs )|(?<=\): ))" + _NAME)
NOT_NAMES = {"Sir", "Madam", "Valued", "Customers", "Customer", "Shipper", "All", "Team", "Boss", "Sir/Madam",
             "Customs", "The", "Pls", "Please", "Carrier", "Consignee", "Selat", "There"}

# residual check used by assert_clean / leak test
LEAK_PATTERNS = {
    "nric": re.compile(r"(?<![\w/])\d{6}-\d{2}-\d{4}(?![\w/])"),
    "email": RX_EMAIL,
    "phone": re.compile(r"(?:\+60|\b01\d)[\s-]?\d{1,2}[\s-]?\d{3,4}[\s-]?\d{3,4}"),
    "phone_ocr": re.compile(r"\b0[1lI][0-9OSl]?[\s-]{0,3}[0-9OSl]{3}[\s-]{0,3}[0-9OSl]{3,4}"),
}


@dataclass
class MaskResult:
    text: str
    found: dict = field(default_factory=dict)  # kind -> count


class Gateway:
    def __init__(self, vault: Vault, customers=None):
        """customers: {party_id: company_name} for local customers."""
        self.v = vault
        self.customers = customers or {}
        self._build_lexicon()

    def _build_lexicon(self):
        names = set()
        for kind, val in self.v.lexicon():
            if kind == "person":
                names.add(val)
        full = sorted({n for n in names if len(n) >= 4}, key=len, reverse=True)
        # whitespace-tolerant: OCR often doubles the space inside a name (e.g. "Ali  bin Abu" with two spaces)
        self._rx_full = re.compile(r"\b(" + "|".join(r"\s+".join(re.escape(p) for p in n.split()) for n in full) + r")\b", re.I) if full else None
        # single given names / surnames from the full names, for "Dear Deepa," style mentions
        skip = {"bin", "binti", "a/l", "a/p", "mohd", "muhammad", "abdul", "nor", "siti", "nur", "tan", "lee",
                "lim", "ng", "ali", "abu"}
        firsts = set()
        for n in names:
            for t in re.split(r"\s+", n):
                if len(t) >= 4 and t.lower() not in skip and t[0].isupper():
                    firsts.add(t)
        firsts -= {w for c in self.customers.values() for w in c.split()}  # don't hit company words
        self._rx_first = re.compile(r"\b(" + "|".join(re.escape(n) for n in sorted(firsts, key=len, reverse=True))
                                    + r")\b") if firsts else None
        comps = sorted(self.customers.items(), key=lambda kv: len(kv[1]), reverse=True)
        self._companies = [(pid, re.compile(r"(?i)\b" + re.escape(name).replace(r"\ ", r"\s+") + r"\b")) for pid, name in comps]
        # truncated names in the legacy job list ("Lestari Electronics S")
        self._company_prefix = [(pid, name.lower()) for pid, name in comps]

    # ------------------------------------------------------------------
    def customer_token(self, party_id: str) -> str:
        return f"[CUSTOMER_{party_id}]"

    def mask(self, text: str, mask_customers: bool = True) -> MaskResult:
        if not text:
            return MaskResult(text or "")
        found = {}

        def bump(k):
            found[k] = found.get(k, 0) + 1

        def sub(rx, repl_fn, s):
            return rx.sub(repl_fn, s)

        t = text
        # 1. removal
        t = sub(RX_IC_LABEL, lambda m: (bump("id_number"), m.group(1) + " [ID_REMOVED]")[1], t)
        t = sub(RX_NRIC, lambda m: (bump("id_number"), "[ID_REMOVED]")[1], t)
        t = sub(RX_PASSPORT, lambda m: (bump("passport"), m.group(1) + "[ID_REMOVED]")[1], t)
        t = sub(RX_BANK, lambda m: (bump("bank"), m.group(1) + " [BANK_REMOVED]")[1], t)
        t = sub(RX_VEHICLE, lambda m: (bump("vehicle"), m.group(1) + m.group(2) + "[VEHICLE_REMOVED]")[1], t)
        # 2. tokenise contact data
        t = sub(RX_EMAIL, lambda m: (bump("email"), self.v.token_for("EMAIL", m.group(0)))[1], t)
        t = sub(RX_ADDRESS, lambda m: (bump("address"), self.v.token_for("ADDRESS", m.group(0)))[1], t)
        t = sub(RX_PHONE, lambda m: self._phone(m, bump), t)
        t = sub(RX_PHONE_60, lambda m: (bump("phone"), self.v.token_for("PHONE", m.group(0)))[1], t)
        t = sub(RX_PHONE_OCR, lambda m: (bump("phone"), self.v.token_for("PHONE", m.group(0)))[1], t)
        # 3. names
        if self._rx_full:
            t = self._rx_full.sub(lambda m: (bump("person"), self.v.token_for("PERSON", m.group(0)))[1], t)
        t = RX_MALAY_NAME.sub(lambda m: (bump("person"), self.v.token_for("PERSON", m.group(0)))[1], t)
        t = RX_CONTEXT_NAME.sub(lambda m: self._ctx_name(m, bump), t)
        if self._rx_first:
            t = self._rx_first.sub(lambda m: (bump("person"), self.v.token_for("PERSON", m.group(0)))[1], t)
        # 4. customers
        if mask_customers:
            for pid, rx in self._companies:
                t, n = rx.subn(self.customer_token(pid), t)
                if n:
                    found["customer"] = found.get("customer", 0) + n
        return MaskResult(t, found)

    def _phone(self, m, bump):
        s = m.group(0)
        digits = re.sub(r"\D", "", s)
        if len(digits) < 8 or len(digits) > 15:
            return s
        bump("phone")
        return self.v.token_for("PHONE", s)

    def _ctx_name(self, m, bump):
        s = m.group(0).strip()
        first = s.split()[0]
        if first in NOT_NAMES or s.startswith("[") or first.isupper() and len(first) > 3:
            return m.group(0)
        bump("person")
        return self.v.token_for("PERSON", s)

    def company_from_prefix(self, truncated: str):
        """Legacy job list truncates customer names to 23 chars."""
        p = " ".join(truncated.split()).lower()
        for pid, name in self._company_prefix:
            if name.startswith(p) or p.startswith(name):
                return pid
        return None


def residual_pii(text: str) -> dict:
    """Patterns that must never appear in anything sent to or from a model."""
    out = {}
    for k, rx in LEAK_PATTERNS.items():
        hits = rx.findall(text or "")
        if hits:
            out[k] = len(hits)
    return out


class PrivacyViolation(Exception):
    pass


def assert_clean(text: str, known_names=None):
    hits = residual_pii(text)
    if known_names:
        low = (text or "").lower()
        n = [x for x in known_names if len(x) >= 6 and x.lower() in low]
        if n:
            hits["known_name"] = len(n)
    if hits:
        raise PrivacyViolation(f"blocked: residual personal data {hits}")
    return True

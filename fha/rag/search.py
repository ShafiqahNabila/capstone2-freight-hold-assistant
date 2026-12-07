"""Retrieval over the masked chunks.

semantic(): meaning-based search. Default embeddings are computed locally
            (LSA: TF-IDF -> SVD, plus a small Malay/English synonym layer), so no
            text leaves the machine. With EMBED_PROVIDER=openai_compatible the
            same masked chunks are embedded through the /embeddings API.
keyword():  plain BM25 baseline, used for the comparison in the evaluation.
"""
import json
import math
import re
from collections import Counter

import numpy as np
from sklearn.decomposition import TruncatedSVD
from sklearn.feature_extraction.text import TfidfVectorizer

from .. import config, db

SYN = {  # Malay -> English, and domain synonyms (applied to queries AND chunks)
    "kenapa": "why", "tahan": "hold held", "ditahan": "held hold", "kontena": "container", "caj": "charge",
    "mahal": "high charge", "tinggi": "high", "lambat": "delay late", "lewat": "late delay", "bayar": "pay payment",
    "cukai": "duty tax", "kastam": "customs", "lesen": "licence permit", "permit": "permit licence approval",
    "dokumen": "document", "gudang": "warehouse", "penuh": "full", "periksa": "examination inspect",
    "pemeriksaan": "examination", "tunggu": "waiting pending", "kapal": "vessel", "lori": "haulier trailer",
    "pelepasan": "release", "lepas": "release", "salah": "wrong mismatch", "tak sama": "mismatch",
    "demurrage": "demurrage d&d detention", "detention": "detention d&d demurrage", "d&d": "demurrage detention",
    "stuck": "held hold delay", "held": "hold", "late": "delay", "waive": "waiver", "waiver": "waive waiver",
    "refund": "waiver credit", "nilai": "value valuation declared", "tanya": "query ask", "barang": "goods",
    "hantar": "send", "dihantar": "send", "perlu": "need required", "siapa": "who", "bila": "when",
    "pemeriksaan kastam": "customs examination", "send": "send required documents", "promise": "promise never", "roll": "rolled roll-over", "rolled": "roll-over roll",
    "vgm": "verified gross mass weight", "cutoff": "cut-off", "hs": "classification tariff code",
    "valuation": "declared value", "value": "valuation declared", "exam": "examination", "inspection": "examination",
    "trailer": "haulier", "truck": "haulier", "congested": "congestion", "d/o": "delivery order",
    "fault": "responsibility pays paid", "pay": "pays paid responsibility", "pays": "pay paid", "paid": "pay pays",
    "examines": "examination", "examined": "examination", "examine": "examination", "charged": "charge pays responsibility",
    "free time": "free time", "tariff": "rate tariff", "rate": "tariff rate", "dispute": "dispute disputes",
    "telegram": "customer communication", "personal": "personal data protection", "data": "data protection",
}
STOP = set("the a an of to and or is are was be for on in at by it this that with from as do does i we you our my your "
           "what how when which who can should must please pls".split())
TOK = re.compile(r"[a-z0-9&\-/]+")


def expand(text: str) -> str:
    low = text.lower()
    extra = [v for k, v in SYN.items() if re.search(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", low)]
    return low + " " + " ".join(extra)


def toks(text):
    return [t for t in TOK.findall(text.lower()) if t not in STOP]


SUFFIXES = ("ations", "ation", "ings", "ing", "ies", "ied", "ers", "er", "es", "ed", "s")


def stem(w):
    if len(w) > 4 and not w[-1].isdigit():
        for suf in SUFFIXES:
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[: -len(suf)]
                break
        if w.endswith("e") and len(w) > 4:  # escalate / escalated -> escalat
            w = w[:-1]
    return w


def analyzer(text):
    t = [stem(w) for w in toks(text)]
    return t + [a + " " + b for a, b in zip(t, t[1:])]


class BM25:
    def __init__(self, docs, k1=1.4, b=0.75):
        self.docs = [toks(d) for d in docs]
        self.k1, self.b = k1, b
        self.avg = sum(map(len, self.docs)) / max(len(self.docs), 1)
        df = Counter(t for d in self.docs for t in set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tf = [Counter(d) for d in self.docs]

    def scores(self, q):
        qt = toks(q)
        out = np.zeros(len(self.docs))
        for i, (tf, d) in enumerate(zip(self.tf, self.docs)):
            s = 0.0
            for t in qt:
                if t in tf:
                    s += self.idf[t] * tf[t] * (self.k1 + 1) / (tf[t] + self.k1 * (1 - self.b + self.b * len(d) / self.avg))
            out[i] = s
        return out


class Index:
    def __init__(self, con):
        rows = [dict(r) for r in con.execute("SELECT * FROM rag_chunks ORDER BY kind, chunk_id")]
        self.rows = rows
        # the document title is NOT repeated in every chunk: it made every tariff chunk look like a D&D answer
        texts = [r["text_masked"] for r in rows]
        self.bm25 = BM25(texts)
        self.vec = TfidfVectorizer(sublinear_tf=True, analyzer=analyzer)
        X = self.vec.fit_transform([expand(t) for t in texts])
        k = min(96, X.shape[1] - 1, X.shape[0] - 1)
        self.svd = TruncatedSVD(n_components=k, random_state=7)
        Z = self.svd.fit_transform(X)
        self.tfidf = X
        self.Z = Z / (np.linalg.norm(Z, axis=1, keepdims=True) + 1e-9)
        self.api = None
        if config.EMBED_PROVIDER == "openai_compatible":
            from ..llm.client import embed
            self.api = np.array(embed(texts))
            self.api = self.api / (np.linalg.norm(self.api, axis=1, keepdims=True) + 1e-9)

    def _sem_scores(self, q):
        if self.api is not None:
            from ..llm.client import embed
            v = np.array(embed([q])[0])
            return self.api @ (v / (np.linalg.norm(v) + 1e-9))
        x = self.vec.transform([expand(q)])
        z = self.svd.transform(x)[0]
        z = z / (np.linalg.norm(z) + 1e-9)
        lsa = self.Z @ z
        # blend with the sparse cosine of the expanded query: LSA alone blurs short exact phrases
        sparse = (self.tfidf @ x.T).toarray().ravel()
        self._last_sparse = sparse
        bm = self.bm25.scores(expand(q))
        bm = bm / (bm.max() + 1e-9)
        return 0.4 * lsa + 0.3 * sparse + 0.3 * bm

    def on_topic(self, q):
        """Gate for 'no matching procedure or case': the query must share at least one
        domain word (after the synonym layer) with the corpus that is not trivial."""
        vocab = self.vec.vocabulary_
        idf = self.vec.idf_
        words = [stem(w) for w in toks(expand(q))]
        words = [w for w in words if w in vocab and idf[vocab[w]] > 1.5 and len(w) > 2]
        content = [w for w in toks(q) if len(w) > 2]
        need = 1 if len(content) <= 3 else 2   # a long question must share at least two domain words
        return len(set(words)) >= need, words

    def search(self, q, kind=None, k=5, mode="semantic", exclude_flags=()):
        s = self._sem_scores(q) if mode == "semantic" else self.bm25.scores(q)
        order = np.argsort(-s)
        out = []
        for i in order:
            r = self.rows[i]
            if kind and r["kind"] != kind:
                continue
            meta = json.loads(r["meta"] or "{}")
            if exclude_flags and set(meta.get("flags", [])) & set(exclude_flags):
                continue
            out.append(dict(r, score=float(s[i]), meta=meta))
            if len(out) >= k:
                break
        return out


_IDX = None


def reset():
    global _IDX
    _IDX = None


def get_index(con=None):
    global _IDX
    if _IDX is None:
        _IDX = Index(con or db.connect())
    return _IDX


# relevance thresholds below which we say "no matching procedure or case"
MIN_SEM = 0.20
MIN_BM25 = 3.0


def cite(r):
    """Citation text + link that opens the PDF at the page."""
    if r["kind"] == "procedure":
        label = f"{r['doc_code']} v{r['version']} §{r['section']}, p.{r['page']}"
        link = f"/files/procedures/{r['file']}#page={r['page']}"
    else:
        label = f"{r['doc_code']} §{r['section']} ({r['meta'].get('heading', '').split(' ', 1)[-1]}), p.{r['page']}"
        link = f"/files/cases/{r['file']}#page={r['page']}"
    return dict(id=r["chunk_id"], label=label, link=link, title=r["title"])


def retrieve(q, k_proc=4, k_case=3, mode="semantic"):
    idx = get_index()
    ok, _ = idx.on_topic(q)
    if not ok:
        return dict(procedures=[], cases=[], none=True)
    procs = idx.search(q, "procedure", k_proc, mode)
    cases = idx.search(q, "case", k_case * 4, mode)
    thr = MIN_SEM if mode == "semantic" else MIN_BM25
    procs = [p for p in procs if p["score"] >= thr]
    # one hit per case; flag (do not hide) bad practice and incomplete records
    seen, cs = set(), []
    for c in cases:
        if c["score"] < thr or c["doc_code"] in seen:
            continue
        seen.add(c["doc_code"])
        cs.append(c)
        if len(cs) >= k_case:
            break
    return dict(procedures=procs, cases=cs, none=not procs and not cs)

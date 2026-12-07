"""Demurrage & detention arithmetic. Plain code, never the model (POL-01 s.2.4).

Rules used (TAR-01 v3 and POL-01 v2, current versions):
* Import: combined D&D clock runs from discharge to empty return.
  days = empty_return - discharge (calendar days); chargeable = days - free days.
  This convention reproduces the carrier invoices in the e-mails
  (e.g. discharge 17/06, return 28/06, free 5 -> 6 chargeable, RM 1,060 for a 40ft PLCN box).
* Export: detention clock runs from empty pick-up (gate out) to full gate-in.
* Tiers are applied in order, per container (TAR-01 s.3.1).
* Attribution (POL-01 s.2.2-2.3): days caused by a hold = min(remaining chargeable days,
  days of the hold that fall inside the D&D period); amount = total x days caused / chargeable.
  Causes are applied in date order; anything left is 'not explained by the evidence'.
"""
import csv
import datetime as dt

from .. import config


def _d(s):
    return dt.date.fromisoformat(s) if s else None


def load_tariff():
    rows = list(csv.DictReader(open(config.EXPORTS_DIR / "REF_carrier_free_time_and_tariff.csv", encoding="utf-8")))
    t = {}
    for r in rows:
        if not r.get("carrier_code") or not r.get("tier_days"):
            continue
        c = t.setdefault(r["carrier_code"], dict(name=r["carrier"], imp_free=int(r["import_combined_free_days"]),
                                                 exp_free=int(r["export_empty_detention_free_days"]), tiers=[]))
        c["tiers"].append(dict(days=None if r["tier_days"] == "thereafter" else int(r["tier_days"]),
                               r20=float(r["rate_20ft_RM_per_day"]), r40=float(r["rate_40ft_RM_per_day"])))
    return t


TARIFF = None


def tier_amount(carrier, size, chargeable):
    global TARIFF
    TARIFF = TARIFF or load_tariff()
    left, amt, parts = chargeable, 0.0, []
    for tier in TARIFF[carrier]["tiers"]:
        n = left if tier["days"] is None else min(left, tier["days"])
        if n <= 0:
            break
        rate = tier["r40"] if str(size).startswith("4") else tier["r20"]
        amt += n * rate
        parts.append(f"{n} d x RM{rate:.0f}")
        left -= n
    return amt, parts


def container_dd(direction, carrier, c, today=None):
    """One container. Returns dict with the clock, chargeable days and amount."""
    global TARIFF
    TARIFF = TARIFF or load_tariff()
    today = _d(today or config.TODAY)
    if direction == "IMPORT":
        start, end, free = _d(c["disch"]), _d(c["empty_rtn"]), TARIFF[carrier]["imp_free"]
        label = "combined D&D (discharge to empty return)"
    else:
        start, end, free = _d(c["gate_out"]), _d(c["gate_in"]), TARIFF[carrier]["exp_free"]
        label = "export detention (empty pick-up to full gate-in)"
    if not start:
        return dict(cntr=c["cntr"], size=c["size"], status="clock not started", chargeable=0, amount=0.0, label=label)
    running = end is None
    end = end or today
    days = (end - start).days
    chargeable = max(0, days - free)
    amt, parts = tier_amount(carrier, c["size"], chargeable)
    return dict(cntr=c["cntr"], size=c["size"], start=start.isoformat(), end=end.isoformat(), running=running,
                days=days, free=free, chargeable=chargeable, amount=round(amt, 2), calc=" + ".join(parts), label=label,
                status="still running (to today)" if running else "closed")


def attribute(cdd, holds):
    """Split one container's chargeable days by cause.
    holds: list of dict(cause, label, party, start, end, evidence) sorted by start."""
    if not cdd.get("chargeable"):
        return []
    clock_s, clock_e = _d(cdd["start"]), _d(cdd["end"])
    remaining = cdd["chargeable"]
    out = []
    for h in sorted(holds, key=lambda h: h["start"] or "9999"):
        if remaining <= 0:
            break
        if h.get("no_dd"):
            continue
        s, e = _d(h["start"]), _d(h["end"])
        if not s or not e:
            continue
        overlap = (min(e, clock_e) - max(s, clock_s)).days
        if overlap <= 0:
            continue
        n = min(remaining, overlap)
        out.append(dict(cause=h["cause"], label=h["label"], party=h["party"], days=n,
                        amount=round(cdd["amount"] * n / cdd["chargeable"], 2),
                        hold=f"{h['start']} to {h['end']}", overlap_days=overlap, evidence=h.get("evidence", [])))
        remaining -= n
    if remaining > 0:
        out.append(dict(cause="UNEXPLAINED", label="Not explained by the evidence", party="Not determined - needs review",
                        days=remaining, amount=round(cdd["amount"] * remaining / cdd["chargeable"], 2), evidence=[]))
    return out

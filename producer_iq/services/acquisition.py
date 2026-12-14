"""Acquisition-cost bookkeeping.

Acquisition cost is recorded exactly once, at its source, and pushed down to each lead's
``cost`` so every analysis can simply sum lead costs:
  * a lead batch: (total purchase cost - credits) spread evenly over the batch's leads
  * a mailing round: printing + postage + list + vendor fees spread over the round's respondents
  * otherwise the per-lead cost entered on the lead (or imported)
"""
from datetime import date

from ..extensions import db
from ..models import Lead, LeadBatch, MailingRound
from ..money import D, ZERO, q2


def _spread(total, leads):
    """Spread ``total`` across leads to the cent; any rounding remainder goes to the first leads."""
    n = len(leads)
    if n == 0:
        return
    total = q2(total)
    base = q2(total / n)
    remainder = total - base * n
    step = D("0.01") if remainder > 0 else D("-0.01")
    for i, l in enumerate(sorted(leads, key=lambda x: x.id or 0)):
        extra = step if i < abs(int(remainder * 100)) else ZERO
        l.cost = base + extra


def rebalance_batch(batch: LeadBatch):
    leads = Lead.query.filter_by(batch_id=batch.id).all()
    _spread(batch.net_cost, leads)


def rebalance_round(rnd: MailingRound):
    leads = Lead.query.filter_by(mailing_round_id=rnd.id).all()
    _spread(rnd.total_cost, leads)


def rebalance_for(lead_ids_or_leads):
    batches, rounds = set(), set()
    for l in lead_ids_or_leads:
        if l.batch_id:
            batches.add(l.batch_id)
        if l.mailing_round_id:
            rounds.add(l.mailing_round_id)
    db.session.flush()
    for b in LeadBatch.query.filter(LeadBatch.id.in_(batches)).all() if batches else []:
        rebalance_batch(b)
    for r in MailingRound.query.filter(MailingRound.id.in_(rounds)).all() if rounds else []:
        rebalance_round(r)


def batch_total(quantity, cost_per_lead):
    return q2(D(cost_per_lead) * int(quantity or 0))


# ---------------------------------------------------------------- mortgage timing
def _days(a, b):
    if a is None or b is None:
        return None
    return (b - a).days


def mortgage_timings(lead, today=None):
    """Derived day counts. Returns None for any value lacking the data (never estimated)."""
    m = lead.mortgage
    today = today or date.today()
    if not m:
        return {}
    subs = m.subsequent_dates()
    last_mail = subs[-1] if subs else m.original_mailer_date
    return {
        "since_origination": _days(m.origination_date, today),
        "original_to_subsequent": _days(m.original_mailer_date, subs[0]) if subs else None,
        "mail_to_response": _days(last_mail, m.response_date),
        "response_to_acquisition": _days(m.response_date, lead.acquired_date),
        "acquisition_to_first_contact": _days(lead.acquired_date, lead.first_contact_date),
    }


# ---------------------------------------------------------------- mailer campaign metrics
def round_metrics(rnd: MailingRound):
    leads = Lead.query.filter_by(mailing_round_id=rnd.id).all()
    responses = len(leads)
    dups = sum(1 for l in leads if l.duplicate_of_id)
    unique = responses - dups
    sent = rnd.mailers_sent
    undeliverable = rnd.undeliverable or 0
    delivered = (sent - undeliverable) if sent else None
    cost = rnd.total_cost
    return {
        "round": rnd, "responses": responses, "unique": unique, "duplicates": dups,
        "sent": sent, "undeliverable": rnd.undeliverable, "delivered": delivered,
        "response_rate": (D(unique) * 100 / delivered) if delivered else None,
        "cost": cost,
        "cost_per_mailer": q2(cost / sent) if sent else None,
        "cost_per_response": q2(cost / unique) if unique else None,
    }


def campaign_metrics(campaign):
    rounds = [round_metrics(r) for r in campaign.rounds]
    tot = {"responses": sum(r["responses"] for r in rounds), "unique": sum(r["unique"] for r in rounds),
           "duplicates": sum(r["duplicates"] for r in rounds), "cost": sum((r["cost"] for r in rounds), ZERO)}
    sent_known = all(r["sent"] for r in rounds) and rounds
    tot["sent"] = sum(r["sent"] for r in rounds) if sent_known else None
    tot["undeliverable"] = sum((r["undeliverable"] or 0) for r in rounds) if sent_known else None
    tot["delivered"] = (tot["sent"] - tot["undeliverable"]) if sent_known else None
    tot["response_rate"] = (D(tot["unique"]) * 100 / tot["delivered"]) if tot["delivered"] else None
    tot["cost_per_response"] = q2(tot["cost"] / tot["unique"]) if tot["unique"] else None
    return rounds, tot

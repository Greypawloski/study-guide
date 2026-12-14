"""Synthetic demonstration dataset (every record fictional and flagged is_demo).

Built-in scenarios:
  * Analog final expense leads cost more than digital ones but earn more net profit (better contact,
    persistency and fewer chargebacks).
  * Digital final expense leads convert to applications well but persist poorly -> chargebacks.
  * One high-production month (four months ago) had a large digital purchase, then heavy chargebacks:
    strong production, weak cash profit.
  * Second-chance mortgage mailer batches are recent: they look very profitable because their
    policies have not yet had time to lapse (immature cohort).
"""
import random
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from ..extensions import db
from ..models import (_CLOCK, AllocationScenario, Application, Appointment, Campaign, Carrier, ChargebackTransaction,
                      Client, Close, CommissionSchedule, CommissionTransaction, ContactAttempt, DailyActivity, Expense,
                      Experiment, ExperimentResult, Goal, Lead, LeadBatch, LeadSource, LeadStageHistory, LeadVendor,
                      Lookup, MailingRound, MortgageInfo, Policy, PolicyStatusHistory, PremiumPayment, Presentation,
                      Product, SessionSegment, Task, Territory, UserSettings, WorkSession)
from ..money import D, q2
from . import acquisition as ACQ
from . import dialing as DL
from . import finance as F
from . import ledger as L
from . import ops

FIRST = ["James", "Mary", "Robert", "Patricia", "John", "Jennifer", "Michael", "Linda", "David", "Elizabeth", "William",
         "Barbara", "Richard", "Susan", "Joseph", "Jessica", "Thomas", "Karen", "Charles", "Sarah", "Daniel", "Nancy",
         "Matthew", "Lisa", "Anthony", "Betty", "Mark", "Sandra", "Donald", "Ashley", "Steven", "Dorothy", "Paul",
         "Kimberly", "Andrew", "Donna", "Joshua", "Carol", "Kenneth", "Michelle", "Kevin", "Emily", "Brian", "Amanda",
         "George", "Helen", "Timothy", "Melissa", "Ronald", "Deborah", "Gloria", "Rosa", "Luis", "Carmen", "Jose"]
LAST = ["Sample", "Testcase", "Demo", "Fictional", "Example", "Placeholder", "Mockford", "Synthwell", "Notreal",
        "Pretendson", "Madeup", "Imagina", "Fakesley", "Dummond", "Specimen", "Prototype", "Templeton", "Modelo"]
CITIES = [("Mesa", "AZ", "852", "Maricopa"), ("Chandler", "AZ", "852", "Maricopa"), ("Gilbert", "AZ", "852", "Maricopa"),
          ("Phoenix", "AZ", "850", "Maricopa"), ("Glendale", "AZ", "853", "Maricopa"), ("Peoria", "AZ", "853", "Maricopa"),
          ("Tucson", "AZ", "857", "Pima"), ("Casa Grande", "AZ", "851", "Pinal"), ("Prescott", "AZ", "863", "Yavapai"),
          ("Las Vegas", "NV", "891", "Clark"), ("El Paso", "TX", "799", "El Paso")]

# channel profiles: pickup per dial, opportunity per reached pickup, one-call share, show, close,
# avg AP, issue rate, pay rate, monthly lapse hazard (first year)
PROFILE = {
    "Traditional analog final expense lead": dict(pick=.17, opp=.60, onecall=.55, show=.78, close=.56, ap=980, issue=.88, pay=.93, lapse=.016),
    "Digital final expense lead": dict(pick=.10, opp=.67, onecall=.70, show=.62, close=.63, ap=820, issue=.80, pay=.82, lapse=.085),
    "Second-chance mortgage protection mailer": dict(pick=.17, opp=.58, onecall=.40, show=.82, close=.60, ap=1900, issue=.86, pay=.92, lapse=.045),
    "First-response mortgage protection mailer": dict(pick=.19, opp=.57, onecall=.30, show=.82, close=.48, ap=1720, issue=.85, pay=.91, lapse=.025),
    "Aged mortgage protection mailer": dict(pick=.07, opp=.35, onecall=.40, show=.60, close=.38, ap=1300, issue=.80, pay=.85, lapse=.030),
    "Agency-provided lead": dict(pick=.12, opp=.50, onecall=.50, show=.70, close=.46, ap=900, issue=.82, pay=.88, lapse=.030),
    "Organic referral": dict(pick=.45, opp=.80, onecall=.30, show=.90, close=.70, ap=1350, issue=.90, pay=.95, lapse=.008),
}
WINDOW_MULT = {"morning": 1.0, "evening": 1.3, "nonprime": .7}


def count(user_id):
    return Lead.query.filter_by(user_id=user_id, is_demo=True).count()


def _get(model, user_id, **kw):
    o = model.query.filter_by(user_id=user_id, **{k: v for k, v in kw.items() if k == "name"}).first()
    if o:
        return o
    o = model(user_id=user_id, is_demo=True, **kw)
    db.session.add(o)
    db.session.flush()
    return o


def _utc(day, hh, mm, tz):
    return datetime.combine(day, time(hh, mm), tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)


def generate(user_id, today=None, seed=42):
    rnd = random.Random(seed)
    s = db.session.get(UserSettings, user_id)
    if not s:
        ops.seed_defaults(user_id)
        db.session.flush()
        s = db.session.get(UserSettings, user_id)
    ops.seed_defaults(user_id)
    tz = ZoneInfo(s.timezone or "America/Phoenix")
    today = today or datetime.now(timezone.utc).astimezone(tz).date()
    rules = s.task_rules
    windows = s.windows
    lk = lambda kind, name: ops.lookup_by_name(user_id, kind, name)
    stats = {}
    try:
        # ------------------------------------------------------------ reference data
        src = {
            "fe_mail": _get(LeadSource, user_id, name="Heritage Mail Leads (demo)", channel="analog", default_cost=32),
            "fe_digital": _get(LeadSource, user_id, name="Summit Digital FE (demo)", channel="digital", default_cost=18),
            "mp_mail": _get(LeadSource, user_id, name="HomeShield Mailers (demo)", channel="analog", default_cost=40),
            "aged": _get(LeadSource, user_id, name="Aged Lead Exchange (demo)", channel="digital", default_cost=6),
            "agency": _get(LeadSource, user_id, name="Agency Lead Program (demo)", channel="agency", default_cost=0),
            "referral": _get(LeadSource, user_id, name="Client referrals (demo)", channel="referral", default_cost=0),
        }
        ven = {
            "heritage": _get(LeadVendor, user_id, name="Heritage Mail Co (demo)"),
            "summit": _get(LeadVendor, user_id, name="Summit Digital (demo)"),
            "homeshield": _get(LeadVendor, user_id, name="HomeShield Direct (demo)"),
            "aged": _get(LeadVendor, user_id, name="Aged Lead Exchange (demo)"),
        }
        terr = [
            _get(Territory, user_id, name="East Valley (demo)", zips="852"),
            _get(Territory, user_id, name="West Valley (demo)", zips="853, 850"),
            _get(Territory, user_id, name="Southern AZ (demo)", zips="857, 851"),
        ]
        fe_cat, mp_cat = lk("product_category", "Final expense"), lk("product_category", "Mortgage protection")
        term_cat = lk("product_category", "Term life")
        carriers = {}
        for name, prods in (("Northstar Life (demo)", [("Golden Years FE", fe_cat)]),
                            ("Cedar Mutual (demo)", [("Legacy Whole Life FE", fe_cat)]),
                            ("Harborline Life (demo)", [("HomeGuard Term 30", mp_cat)]),
                            ("Bluewater Life (demo)", [("Mortgage Shield ROP", mp_cat)]),
                            ("Keystone National (demo)", [("Simple Term 20", term_cat)])):
            c = _get(Carrier, user_id, name=name)
            plist = []
            for pn, cat in prods:
                p = Product.query.filter_by(carrier_id=c.id, name=pn).first() or Product(
                    user_id=user_id, carrier_id=c.id, name=pn, category_id=cat.id if cat else None,
                    commissionable_pct=100, is_demo=True)
                db.session.add(p)
                db.session.flush()
                plist.append(p)
            carriers[name] = (c, plist)
        sched_specs = {"Northstar Life (demo)": (110, 75, 9), "Cedar Mutual (demo)": (100, 75, 9),
                       "Harborline Life (demo)": (105, 75, 9), "Bluewater Life (demo)": (95, 50, 6),
                       "Keystone National (demo)": (90, 75, 9)}
        for name, (fy, adv, mo) in sched_specs.items():
            c = carriers[name][0]
            if not CommissionSchedule.query.filter_by(user_id=user_id, carrier_id=c.id).first():
                sch = CommissionSchedule(user_id=user_id, name=f"{name.replace(' (demo)', '')} street level", carrier_id=c.id,
                                         fy_rate=fy, advance_pct=adv, advance_months=mo, earning_months=12,
                                         renewal_rate=3, renewal_years=4, chargeback_months=12,
                                         chargeback_method="table" if name.startswith("Bluewater") else "prorata",
                                         chargeback_table='[[6, "100"], [9, "50"], [12, "25"]]' if name.startswith("Bluewater") else "[]",
                                         deduction_pct=2 if name.startswith("Cedar") else 0, payment_delay_days=10,
                                         is_demo=True)
                db.session.add(sch)
        db.session.flush()
        fe_products = carriers["Northstar Life (demo)"][1] + carriers["Cedar Mutual (demo)"][1]
        mp_products = carriers["Harborline Life (demo)"][1] + carriers["Bluewater Life (demo)"][1]
        term_products = carriers["Keystone National (demo)"][1]

        # ------------------------------------------------------------ batches & campaigns
        def m(months_ago, day=5):
            d_ = (today.replace(day=1) - timedelta(days=30 * months_ago)).replace(day=1)
            d_ = d_.replace(day=min(day, 28))
            return min(d_, today) if months_ago == 0 else d_
        batch_specs = [
            # name, vendor, source, channel, months ago, qty, cpl, round, freshness, credits
            ("Batch A — 2nd-chance MP mailers", "homeshield", "mp_mail", "Second-chance mortgage protection mailer", 2, 45, 38, 2, "fresh", 76),
            ("Batch B — analog FE", "heritage", "fe_mail", "Traditional analog final expense lead", 13, 40, 32, None, "fresh", 0),
            ("Batch C — digital FE", "summit", "fe_digital", "Digital final expense lead", 11, 50, 18, None, "fresh", 0),
            ("Batch D — 1st-response MP mailers", "homeshield", "mp_mail", "First-response mortgage protection mailer", 14, 35, 45, 1, "fresh", 0),
            ("Batch E — analog FE", "heritage", "fe_mail", "Traditional analog final expense lead", 8, 25, 32, None, "fresh", 64),
            ("Batch F — digital FE (big buy)", "summit", "fe_digital", "Digital final expense lead", 5, 40, 18, None, "fresh", 0),
            ("Batch G — 2nd-chance MP mailers", "homeshield", "mp_mail", "Second-chance mortgage protection mailer", 1, 25, 38, 2, "fresh", 0),
            ("Batch H — aged MP", "aged", "aged", "Aged mortgage protection mailer", 10, 15, 6, 1, "aged", 0),
            ("Batch I — analog FE", "heritage", "fe_mail", "Traditional analog final expense lead", 0, 25, 32, None, "fresh", 0),
        ]
        batches = []
        for name, v, sk, chan, mo, qty, cpl, rnd_, fresh, credits in batch_specs:
            b = LeadBatch.query.filter_by(user_id=user_id, name=name + " (demo)").first()
            if not b:
                b = LeadBatch(user_id=user_id, name=name + " (demo)", vendor_id=ven[v].id, source_id=src[sk].id,
                              channel_id=lk("lead_channel", chan).id, purchase_date=m(mo), quantity=qty,
                              cost_per_lead=cpl, total_cost=q2(D(cpl) * qty), credits=credits, exclusive=sk != "aged",
                              solicitation_round=rnd_, freshness=fresh, lead_age_days=120 if fresh == "aged" else 3,
                              is_demo=True)
                db.session.add(b)
                db.session.flush()
            batches.append((b, sk, chan, qty))
        camp = Campaign.query.filter_by(user_id=user_id, name="Own MP mailer — Mesa (demo)").first()
        if not camp:
            camp = Campaign(user_id=user_id, name="Own MP mailer — Mesa (demo)", source_id=src["mp_mail"].id, is_mailer=True,
                            territory_id=terr[0].id, mailing_vendor="Valley Print & Mail (demo)", template="Pink postcard v2",
                            start_date=m(6), is_demo=True)
            db.session.add(camp)
            db.session.flush()
            r1 = MailingRound(user_id=user_id, campaign=camp, round_no=1, mail_date=m(6), mailers_sent=1500, undeliverable=42,
                              printing_cost=390, postage_cost=615, list_cost=225, vendor_fees=120, is_demo=True)
            r2 = MailingRound(user_id=user_id, campaign=camp, round_no=2, mail_date=m(3), mailers_sent=1400, undeliverable=31,
                              printing_cost=364, postage_cost=574, list_cost=0, vendor_fees=110, is_demo=True)
            db.session.add_all([r1, r2])
            db.session.flush()
        rounds = camp.rounds

        # ------------------------------------------------------------ leads
        cat = {"fe": lk("lead_category", "Final expense"), "mp": lk("lead_category", "Mortgage protection"),
               "ref": lk("lead_category", "Referrals"), "gen": lk("lead_category", "General life insurance")}
        meth = {"mail": lk("acq_method", "Direct mail"), "card": lk("acq_method", "Handwritten response card"),
                "fb": lk("acq_method", "Facebook advertisement"), "form": lk("acq_method", "Internet form"),
                "aged_mail": lk("acq_method", "Aged direct-mail lead"), "agency": lk("acq_method", "Agency-provided lead"),
                "ref": lk("acq_method", "Organic referral")}
        sm = {"kt": lk("sales_method", "In-person (kitchen table)"), "tel": lk("sales_method", "Telesales")}
        specs = []  # (acquired, source key, channel name, batch, round, extras)
        for b, sk, chan, qty in batches:
            for i in range(qty):
                specs.append((b.purchase_date + timedelta(days=rnd.randint(0, 6)), sk, chan, b, None))
        for r in rounds:
            chan = "First-response mortgage protection mailer" if r.round_no == 1 else "Second-chance mortgage protection mailer"
            for i in range(15 if r.round_no == 1 else 12):
                specs.append((r.mail_date + timedelta(days=rnd.randint(6, 30)), "mp_mail", chan, None, r))
        for i in range(20):
            specs.append((today - timedelta(days=rnd.randint(1, 400)), "agency", "Agency-provided lead", None, None))
        for i in range(12):
            specs.append((today - timedelta(days=rnd.randint(1, 400)), "referral", "Organic referral", None, None))
        specs = [x for x in specs if x[0] <= today]
        specs.sort(key=lambda x: x[0])

        leads = []
        start_code = (db.session.query(db.func.max(Lead.id)).filter(Lead.user_id == user_id).scalar() or 0) + 1
        for idx, (acq, sk, chan, b, r) in enumerate(specs):
            city, st, z3, county = rnd.choice(CITIES[:9] if rnd.random() < .9 else CITIES)
            is_mp = "mortgage" in chan
            mailish = sk in ("fe_mail", "mp_mail")
            l = Lead(user_id=user_id, is_demo=True, code=f"L-{start_code + idx:05d}", first_name=rnd.choice(FIRST),
                     last_name=rnd.choice(LAST), phone=f"555-01{rnd.randint(0, 99):02d}", city=city, state=st,
                     zip=f"{z3}{rnd.randint(0, 99):02d}", county=county, acquired_date=acq, source_id=src[sk].id,
                     vendor_id=b.vendor_id if b else (ven["homeshield"].id if r else None),
                     batch_id=b.id if b else None, mailing_round_id=r.id if r else None, campaign_id=camp.id if r else None,
                     category_id=(cat["mp"] if is_mp else cat["ref"] if sk == "referral" else cat["fe"] if sk.startswith("fe") else cat["gen"]).id,
                     method_id=(meth["aged_mail"] if sk == "aged" else meth["card"] if sk == "fe_mail" else meth["mail"] if mailish
                                else meth["fb"] if sk == "fe_digital" else meth["agency"] if sk == "agency" else meth["ref"]).id,
                     channel_id=lk("lead_channel", chan).id, solicitation_round=(b.solicitation_round if b else (r.round_no if r else None)),
                     freshness=(b.freshness if b else "fresh"), exclusive=sk != "aged",
                     sales_method_id=(sm["kt"] if (is_mp or sk == "fe_mail") and rnd.random() < .7 else sm["tel"]).id,
                     contact_permission="express_written" if sk != "referral" else "existing_client",
                     cost=0 if sk in ("agency", "referral") else D(src[sk].default_cost),
                     age=rnd.randint(52, 82) if not is_mp else rnd.randint(30, 62), created_at=datetime.combine(acq, time(15)))
            l.phone_norm = f"55501{rnd.randint(0, 99999):05d}{idx}"[:10]
            db.session.add(l)
            leads.append((l, chan))
        db.session.flush()
        for l, chan in leads:
            ops.assign_territory(l, terr)
            _CLOCK["now"] = datetime.combine(l.acquired_date, time(16))
            db.session.add(LeadStageHistory(lead=l, from_stage=None, to_stage="new", at=_CLOCK["now"]))
            if "mortgage" in chan:
                orig = l.acquired_date - timedelta(days=rnd.randint(60, 420))
                first_mail = orig + timedelta(days=rnd.randint(20, 45))
                subs = [first_mail + timedelta(days=rnd.randint(40, 70))] if (l.solicitation_round or 1) >= 2 else []
                last_mail = subs[-1] if subs else first_mail
                l.mortgage = MortgageInfo(origination_date=orig, original_amount=D(rnd.randint(18, 52) * 10000),
                                          balance_estimate=D(rnd.randint(15, 48) * 10000), original_term_years=30,
                                          loan_purpose=rnd.choice(["purchase", "purchase", "refinance"]),
                                          property_zip=l.zip, original_mailer_date=first_mail,
                                          subsequent_mailer_dates=",".join(d.isoformat() for d in subs) or None,
                                          response_date=min(l.acquired_date, last_mail + timedelta(days=rnd.randint(5, 25))),
                                          previous_outcome="No contact on first mailer" if subs else None)
        db.session.flush()
        for b, *_ in batches:
            ACQ.rebalance_batch(b)
        for r in rounds:
            ACQ.rebalance_round(r)
        # duplicates (respondents who answered both rounds)
        r2_leads = [l for l, _ in leads if l.mailing_round_id == rounds[1].id][:2]
        r1_leads = [l for l, _ in leads if l.mailing_round_id == rounds[0].id][:2]
        for a, b_ in zip(r2_leads, r1_leads):
            a.duplicate_of_id = b_.id

        # ------------------------------------------------------------ sales simulation
        dial_plan = []  # (day, window, lead, outcome) — times assigned later
        policies = []
        appts_to_do = []
        for l, chan in leads:
            pr = PROFILE[chan]
            n_attempts = rnd.choice([1, 2, 2, 3, 3, 4, 5, 6])
            day = l.acquired_date
            reached = False
            for k in range(n_attempts):
                day = day + timedelta(days=0 if k == 0 else rnd.randint(1, 4))
                while day.weekday() >= 5:
                    day += timedelta(days=1)
                if day > today:
                    break
                win = rnd.choices(["morning", "evening", "nonprime"], [45, 40, 15])[0]
                attempt_factor = [1.0, .9, .8, .65, .55, .45][min(k, 5)]
                if rnd.random() < pr["pick"] * WINDOW_MULT[win] * attempt_factor * 1.9:
                    if rnd.random() < .06:
                        dial_plan.append((day, win, l, rnd.choice(["wrong_number", "household"])))
                        continue
                    reached = True
                    r = rnd.random()
                    if r < pr["opp"]:
                        if rnd.random() < pr["onecall"]:
                            dial_plan.append((day, win, l, "one_call"))
                        else:
                            dial_plan.append((day, win, l, "appt_set"))
                    elif r < pr["opp"] + .15:
                        dial_plan.append((day, win, l, "callback"))
                        reached = False
                        continue
                    else:
                        dial_plan.append((day, win, l, rnd.choice(["not_interested", "not_interested", "rejection"])))
                    break
                else:
                    dial_plan.append((day, win, l, rnd.choice(["no_answer", "no_answer", "voicemail", "voicemail", "busy"])))
            if l.dnc is False and rnd.random() < .01:
                l.dnc = True

        # assign dial times and build sessions: one session per (day, window) with channel-grouped segments
        buckets = {}
        for day, win, l, outcome in dial_plan:
            buckets.setdefault((day, win), []).append((l, outcome))
        wstart = {w["key"]: w for w in windows}
        attempt_objs = []
        for (day, win), items in sorted(buckets.items(), key=lambda kv: (kv[0][0], kv[0][1])):
            w = wstart.get(win, windows[0])
            hh, mm = map(int, w["start"].split(":"))
            cur = _utc(day, hh, mm, tz) + timedelta(minutes=rnd.randint(0, 20))
            items.sort(key=lambda x: x[0].channel_id or 0)
            sess = WorkSession(user_id=user_id, started_at=cur, status="ended", is_demo=True, kind="prospecting")
            db.session.add(sess)
            seg, last_chan = None, None
            for j, (l, outcome) in enumerate(items):
                if l.channel_id != last_chan:
                    if seg:
                        seg.end = cur
                    seg = SessionSegment(session=sess, start=cur, activity="dialing", channel_id=l.channel_id,
                                         vendor_id=l.vendor_id, batch_id=l.batch_id, campaign_id=l.campaign_id)
                    db.session.add(seg)
                    last_chan = l.channel_id
                if j and j % 25 == 0:
                    seg.end = cur
                    db.session.add(SessionSegment(session=sess, start=cur, end=cur + timedelta(minutes=10), activity="break"))
                    cur += timedelta(minutes=10)
                    seg = SessionSegment(session=sess, start=cur, activity="dialing", channel_id=l.channel_id,
                                         vendor_id=l.vendor_id, batch_id=l.batch_id, campaign_id=l.campaign_id)
                    db.session.add(seg)
                _CLOCK["now"] = cur
                att, _, _ = ops.record_outcome(l, outcome, rules, tz, windows, when=cur, session=sess, local_today=day,
                                               user_id=user_id)
                att.is_demo = True
                attempt_objs.append((att, l, outcome, day))
                cur += timedelta(minutes=rnd.randint(2, 4) + (18 if outcome == "one_call" else 0))
            seg.end = cur
            sess.ended_at = cur
            db.session.flush()
            sess.minutes = int(DL.active_seconds(sess) // 60)
        db.session.flush()

        # appointments, presentations, closes, applications, policies
        def chan_of(l):
            return next(c for x, c in leads if x is l)
        for att, l, outcome, day in attempt_objs:
            pr = PROFILE[chan_of(l)]
            pres = None
            if outcome == "appt_set":
                ad = day + timedelta(days=rnd.randint(1, 4))
                while ad.weekday() >= 5:
                    ad += timedelta(days=1)
                when = _utc(ad, rnd.choice([10, 13, 17, 18]), 0, tz)
                _CLOCK["now"] = att.at
                ap = ops.schedule_appointment(l, when, "in_person" if l.sales_method and "person" in l.sales_method.name else "phone",
                                              rules, origin_attempt=att)
                ap.is_demo = True
                ap.booked_at = att.at
                if ad >= today:
                    continue
                if rnd.random() < .12:
                    ops.reschedule_appointment(ap, when + timedelta(days=2))
                    when = when + timedelta(days=2)
                if rnd.random() < pr["show"]:
                    _CLOCK["now"] = when
                    ops.complete_appointment(ap, "completed")
                    pres = Presentation.query.filter_by(appointment_id=ap.id).first()
                else:
                    ops.complete_appointment(ap, rnd.choice(["no_show", "cancelled"]),
                                             reason_id=lk("appt_cancel_reason", "No-show").id)
            elif outcome == "one_call":
                pres = Presentation.query.filter_by(attempt_id=att.id).first()
            if not pres:
                continue
            pres.is_demo = True
            pday = pres.at.replace(tzinfo=timezone.utc).astimezone(tz).date()
            if rnd.random() < pr["close"]:
                _CLOCK["now"] = pres.at + timedelta(minutes=30)
                is_mp = "mortgage" in chan_of(l)
                prods = mp_products if is_mp else (fe_products if "final" in chan_of(l) else fe_products + term_products)
                prod = rnd.choice(prods)
                ap_target = pr["ap"] * rnd.uniform(.7, 1.35)
                monthly = q2(D(ap_target) / 12)
                c = ops.record_close(l, pday, presentation=pres, expected_ap=q2(D(ap_target)),
                                     product_category_id=prod.category_id)
                c.is_demo = True
                n_apps = 2 if rnd.random() < .06 else 1
                for a_i in range(n_apps):
                    sub_day = pday + timedelta(days=rnd.choice([0, 0, 1]))
                    if sub_day > today:
                        sub_day = today
                    _CLOCK["now"] = datetime.combine(sub_day, time(20))
                    pol = ops.submit_application(l, {"carrier_id": prod.carrier_id, "product_id": prod.id, "app_date": sub_day,
                                                     "modal_premium": monthly if a_i == 0 else q2(monthly / 3),
                                                     "frequency": "monthly", "face_amount": D(rnd.randint(5, 40) * 1000 if not is_mp else rnd.randint(10, 40) * 10000)},
                                                 rules, close=c, day=sub_day)
                    pol.is_demo = True
                    pol.application.is_demo = True
                    if pol.client:
                        pol.client.is_demo = True
                    policies.append((pol, pr, sub_day))
            else:
                pres.outcome = rnd.choice(["no_sale", "followup", "no_sale"])

        # policy lifecycle --------------------------------------------------------
        big_month = m(5, 1)
        for pol, pr, sub_day in policies:
            if rnd.random() > pr["issue"]:
                d_ = sub_day + timedelta(days=rnd.randint(5, 20))
                if d_ <= today:
                    _CLOCK["now"] = datetime.combine(d_, time(18))
                    reason = lk("decline_reason", rnd.choice(["Health underwriting", "Prescription history"]))
                    ops.set_status(pol, rnd.choice(["declined", "declined", "withdrawn"]), d_, rules, reason_id=reason.id)
                continue
            issue = sub_day + timedelta(days=rnd.randint(6, 24))
            if issue > today:
                continue
            _CLOCK["now"] = datetime.combine(issue, time(18))
            ops.set_status(pol, "approved", issue - timedelta(days=2), rules)
            ops.set_status(pol, "issued_unpaid", issue, rules)
            pol.effective_date = issue + timedelta(days=rnd.randint(0, 10))
            if rnd.random() > pr["pay"] or pol.effective_date > today:
                if pol.effective_date + timedelta(days=45) < today and rnd.random() < .6:
                    _CLOCK["now"] = datetime.combine(pol.effective_date + timedelta(days=45), time(18))
                    ops.set_status(pol, "cancelled", pol.effective_date + timedelta(days=45), rules,
                                   reason_id=lk("cancel_reason", "Bank draft failed").id)
                continue
            # premium payments until lapse
            hazard = pr["lapse"] * (3.0 if pol.app_date and big_month <= pol.app_date < big_month + timedelta(days=31) else 1)
            k = 0
            lapsed = False
            while True:
                due = F.add_months(pol.effective_date, k)
                if due > today:
                    break
                if k > 0 and rnd.random() < (hazard if k < 12 else hazard / 3):
                    _CLOCK["now"] = datetime.combine(due, time(12))
                    pay = ops.record_payment(pol, due, pol.modal_premium, rules, status="failed", due_date=due)
                    if due + timedelta(days=40) <= today:
                        ops.set_status(pol, "overdue", due + timedelta(days=5), rules)
                        ops.set_status(pol, "pending_lapse", due + timedelta(days=20), rules)
                        reason = lk("cancel_reason", rnd.choice(["Could not afford", "Replaced by another policy", "Bank draft failed", "Unknown"]))
                        ops.set_status(pol, "lapsed", due + timedelta(days=35), rules, reason_id=reason.id)
                        lapsed = True
                    else:
                        ops.set_status(pol, "overdue", min(today, due + timedelta(days=5)), rules)
                        if due + timedelta(days=20) <= today:
                            ops.set_status(pol, "pending_lapse", due + timedelta(days=20), rules)
                    break
                paid_on = due + timedelta(days=rnd.randint(0, 3))
                if paid_on > today:
                    break
                _CLOCK["now"] = datetime.combine(paid_on, time(12))
                ops.record_payment(pol, paid_on, pol.modal_premium, rules, due_date=due)
                k += 1
            db.session.flush()
            # commissions ---------------------------------------------------------
            t = F.Terms.from_obj(pol)
            cp = D(pol.commissionable_premium)
            if pol.first_payment_date:
                adv_day = pol.first_payment_date + timedelta(days=t.payment_delay_days)
                if adv_day <= today:
                    adv = F.advance_amount(cp, t)
                    if rnd.random() < .04:
                        adv = q2(adv * D("0.8"))  # underpaid advance (shows up in reconciliation)
                    db.session.add(CommissionTransaction(user_id=user_id, policy_id=pol.id, txn_date=adv_day, kind="advance",
                                                         amount=adv, reference=f"STMT-{adv_day:%y%m}", is_demo=True))
                    if t.deduction_pct > 0:
                        db.session.add(CommissionTransaction(user_id=user_id, policy_id=pol.id, txn_date=adv_day, kind="deduction",
                                                             amount=-F.deduction(adv, t), reference=f"STMT-{adv_day:%y%m}", is_demo=True))
                span = t.earning_months - t.advance_months
                per = (F.deferred_total(cp, t) / span) if span > 0 else D(0)
                paid_pays = [x for x in pol.payments if x.status == "paid"]
                for i_, x in enumerate(paid_pays, start=1):
                    if t.advance_months < i_ <= t.earning_months:
                        d_ = x.paid_date + timedelta(days=t.payment_delay_days)
                        if d_ <= today:
                            db.session.add(CommissionTransaction(user_id=user_id, policy_id=pol.id, txn_date=d_, kind="deferred",
                                                                 amount=q2(per), reference=f"STMT-{d_:%y%m}", is_demo=True))
                    elif i_ > t.earning_months and t.renewal_rate > 0:
                        d_ = x.paid_date + timedelta(days=t.payment_delay_days)
                        if d_ <= today:
                            db.session.add(CommissionTransaction(user_id=user_id, policy_id=pol.id, txn_date=d_, kind="renewal",
                                                                 amount=q2(cp * t.renewal_rate / 100 / 12), is_demo=True))
            db.session.flush()
            if lapsed:
                mm = L.policy_money(pol, today)
                cb_day = (pol.lapse_date or today) + timedelta(days=rnd.randint(20, 45))
                if mm.pending_chargeback > 0 and cb_day <= today:
                    db.session.add(ChargebackTransaction(user_id=user_id, policy_id=pol.id, txn_date=cb_day, kind="chargeback",
                                                         amount=mm.pending_chargeback, reason_id=pol.cancel_reason_id,
                                                         reference=f"CB-{cb_day:%y%m}", is_demo=True))
        db.session.flush()

        # ------------------------------------------------------------ expenses
        ex = lambda name: lk("expense_category", name)
        mo_start = today.replace(day=1)
        for i in range(15, -1, -1):
            d0 = (mo_start - timedelta(days=30 * i)).replace(day=1)
            for name, amt, payee, alloc in (("CRM subscriptions", 99, "ProducerIQ hosting & tools", "leads"),
                                            ("Dialer subscriptions", 149, "CloudDialer", "hours"),
                                            ("Phone and internet", 85, "Telco", "none"),
                                            ("Errors and omissions insurance", 45, "E&O carrier", "none"),
                                            ("Agency fees", 50, "Agency", "none")):
                dd = d0 + timedelta(days=2)
                if dd <= today:
                    db.session.add(Expense(user_id=user_id, date=dd, category_id=ex(name).id, amount=amt, payee=payee + " (demo)",
                                           allocation=alloc, is_demo=True))
            dd = d0 + timedelta(days=rnd.randint(8, 25))
            if dd <= today:
                db.session.add(Expense(user_id=user_id, date=dd, category_id=ex("Mileage").id, amount=D(rnd.randint(90, 260)),
                                       payee="Mileage log (demo)", territory_id=rnd.choice(terr).id, is_demo=True))
                db.session.add(Expense(user_id=user_id, date=dd, category_id=ex("Advertising").id, amount=D(rnd.randint(60, 180)),
                                       payee="Facebook boost (demo)", is_direct=True, lead_source_id=src["fe_digital"].id, is_demo=True))
        for b, *_ in batches:  # bookkeeping mirror of lead purchases (excluded from analytics)
            db.session.add(Expense(user_id=user_id, date=b.purchase_date, category_id=ex("Lead purchases").id, amount=b.net_cost,
                                   payee=b.vendor.name if b.vendor else "Vendor", description=b.name, batch_id=b.id, is_demo=True))
        for r in rounds:
            db.session.add(Expense(user_id=user_id, date=r.mail_date, category_id=ex("Direct-mail campaigns").id, amount=r.total_cost,
                                   payee="Valley Print & Mail (demo)", description=f"Round {r.round_no}", campaign_id=camp.id, is_demo=True))
        lic = today - timedelta(days=200)
        db.session.add(Expense(user_id=user_id, date=lic, category_id=ex("Licensing").id, amount=180, payee="State DOI (demo)", is_demo=True))
        db.session.add(Expense(user_id=user_id, date=lic, category_id=ex("Continuing education").id, amount=95, payee="CE provider (demo)", is_demo=True))

        # aggregate (non-event) entries for a few days
        for back in (30, 31, 45):
            dday = today - timedelta(days=back)
            if dday.weekday() < 5 and not DailyActivity.query.filter_by(user_id=user_id, date=dday).first():
                db.session.add(DailyActivity(user_id=user_id, date=dday, calls=60, contacts=7, appts_booked=1, hours_worked=3,
                                             prospecting_hours=3, notes="Dialed from external dialer (demo aggregate)", is_demo=True))

        # goals, benchmarks, experiment
        if not Goal.query.filter_by(user_id=user_id).first():
            db.session.add(Goal(user_id=user_id, effective_month=today.replace(day=1) - timedelta(days=330)))
        from ..views.activity import seed_benchmarks
        seed_benchmarks(user_id)
        sc_ch = lk("lead_channel", "Second-chance mortgage protection mailer")
        fe_ch = lk("lead_channel", "Traditional analog final expense lead")
        import json
        db.session.add(Experiment(user_id=user_id, name="Second-chance MP mailers vs. analog FE (demo)",
                                  hypothesis="Second-chance mortgage mailers earn more profit per lead than analog final expense leads at a similar cost.",
                                  start_date=today - timedelta(days=300), target_sample=50, primary_metric="profit_per_lead",
                                  arms_json=json.dumps([{"label": "2nd-chance MP mailer", "dimension": "channel", "value": str(sc_ch.id)},
                                                        {"label": "Analog FE", "dimension": "channel", "value": str(fe_ch.id)}]),
                                  secondary_json=json.dumps(["paid_conversion", "cb_rate_policy", "persist_90"]),
                                  status="running", budget=4000, decision="undecided", is_demo=True))
        db.session.flush()
        _CLOCK["now"] = None
        # past automatic tasks: mark done (history), keep upcoming ones open
        for t in Task.query.filter(Task.user_id == user_id, Task.status == "open", Task.due_date < today - timedelta(days=2)).all():
            t.is_demo = True
            t.status = "done"
            t.completed_at = datetime.combine(t.due_date, time(17))
        for t in Task.query.filter(Task.user_id == user_id, Task.is_demo.is_(False)).all():
            if t.lead and t.lead.is_demo:
                t.is_demo = True
        for x in ContactAttempt.query.filter_by(user_id=user_id).all():
            if x.lead and x.lead.is_demo:
                x.is_demo = True
        for model in (Presentation, Close, Appointment, Client, Application):
            for x in model.query.filter_by(user_id=user_id, is_demo=False).all():
                if x.lead and x.lead.is_demo:
                    x.is_demo = True
        db.session.commit()
        stats = {"leads": len(leads), "dials": len(attempt_objs), "applications": len(policies),
                 "policies": sum(1 for p_, *_ in policies if p_.issue_date), "batches": len(batches)}
        return stats
    finally:
        _CLOCK["now"] = None


def clear(user_id):
    """Delete every demo record. User account, settings, picklists and benchmarks are kept."""
    n = 0
    demo_pols = Policy.query.filter_by(user_id=user_id, is_demo=True).all()
    pol_ids = [p.id for p in demo_pols]
    for model in (Task, CommissionTransaction, ChargebackTransaction, ExperimentResult):
        if model is ExperimentResult:
            q = ExperimentResult.query.join(Experiment).filter(Experiment.user_id == user_id, Experiment.is_demo.is_(True))
            for x in q.all():
                db.session.delete(x)
                n += 1
            continue
        n += model.query.filter_by(user_id=user_id, is_demo=True).delete(synchronize_session=False)
    if pol_ids:
        PremiumPayment.query.filter(PremiumPayment.policy_id.in_(pol_ids)).delete(synchronize_session=False)
        PolicyStatusHistory.query.filter(PolicyStatusHistory.policy_id.in_(pol_ids)).delete(synchronize_session=False)
    for model in (Policy, Application, Close, Presentation, Appointment, ContactAttempt, Client):
        n += model.query.filter_by(user_id=user_id, is_demo=True).delete(synchronize_session=False)
    sess_ids = [w.id for w in WorkSession.query.filter_by(user_id=user_id, is_demo=True)]
    if sess_ids:
        SessionSegment.query.filter(SessionSegment.session_id.in_(sess_ids)).delete(synchronize_session=False)
        n += WorkSession.query.filter(WorkSession.id.in_(sess_ids)).delete(synchronize_session=False)
    lead_ids = [l.id for l in Lead.query.filter_by(user_id=user_id, is_demo=True)]
    if lead_ids:
        LeadStageHistory.query.filter(LeadStageHistory.lead_id.in_(lead_ids)).delete(synchronize_session=False)
        MortgageInfo.query.filter(MortgageInfo.lead_id.in_(lead_ids)).delete(synchronize_session=False)
        db.session.execute(db.text("DELETE FROM lead_tags WHERE lead_id IN (%s)" % ",".join(str(int(i)) for i in lead_ids)))
        Lead.query.filter(Lead.duplicate_of_id.in_(lead_ids)).update({"duplicate_of_id": None}, synchronize_session=False)
        n += Lead.query.filter(Lead.id.in_(lead_ids)).delete(synchronize_session=False)
    for model in (Expense, DailyActivity, Experiment, AllocationScenario, MailingRound, LeadBatch, Campaign,
                  CommissionSchedule, Product, Carrier, Territory, LeadSource, LeadVendor):
        n += model.query.filter_by(user_id=user_id, is_demo=True).delete(synchronize_session=False)
    db.session.commit()
    return n

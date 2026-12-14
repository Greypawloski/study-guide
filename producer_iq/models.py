"""ProducerIQ data model.

Every business table is scoped by ``user_id`` so the app can later host several agents.
Money columns use integer cents (``Money``); rates use exact Decimal strings (``Rate``).
Rows created by the demo generator carry ``is_demo=True`` so they can be removed cleanly.
"""
import json
from datetime import datetime, timezone

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db
from .money import Money, Rate


_CLOCK = {"now": None}  # set only by the synthetic demo generator to back-date records


def utcnow():
    return _CLOCK["now"] or datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- vocabularies
PIPELINE_STAGES = [
    ("new", "New lead", "open"),
    ("attempted", "Contact attempted", "open"),
    ("contacted", "Contact established", "open"),
    ("qualified", "Qualified", "open"),
    ("appt_set", "Appointment scheduled", "open"),
    ("appt_done", "Appointment completed", "open"),
    ("app_started", "Application started", "open"),
    ("app_submitted", "Application submitted", "open"),
    ("underwriting", "Underwriting", "open"),
    ("approved", "Approved", "open"),
    ("issued", "Issued", "won"),
    ("first_premium", "First premium collected", "won"),
    ("active", "Active policy", "won"),
    ("followup", "Follow-up required", "open"),
    ("not_interested", "Not interested", "closed"),
    ("unqualified", "Unqualified", "closed"),
    ("declined", "Declined", "closed"),
    ("withdrawn", "Withdrawn", "closed"),
    ("lost", "Lost", "closed"),
]
STAGE_LABELS = {k: v for k, v, _ in PIPELINE_STAGES}
STAGE_KIND = {k: t for k, _, t in PIPELINE_STAGES}
STAGE_ORDER = {k: i for i, (k, _, _) in enumerate(PIPELINE_STAGES)}

POLICY_STATUSES = [
    ("pending", "Pending"),
    ("approved", "Approved"),
    ("issued_unpaid", "Issued but unpaid"),
    ("active", "Active and paid"),
    ("overdue", "Payment overdue"),
    ("pending_lapse", "Pending lapse"),
    ("lapsed", "Lapsed"),
    ("cancelled", "Cancelled"),
    ("reinstated", "Reinstated"),
    ("declined", "Declined"),
    ("withdrawn", "Withdrawn"),
    ("death_claim", "Death claim"),
]
POLICY_STATUS_LABELS = dict(POLICY_STATUSES)
# Statuses in which the policy has been issued (counts as issued business)
ISSUED_STATUSES = {"issued_unpaid", "active", "overdue", "pending_lapse", "lapsed",
                   "cancelled", "reinstated", "death_claim"}
IN_FORCE_STATUSES = {"issued_unpaid", "active", "overdue", "pending_lapse", "reinstated"}
TERMINATED_STATUSES = {"lapsed", "cancelled", "declined", "withdrawn", "death_claim"}
NOT_ISSUED_STATUSES = {"pending", "approved", "declined", "withdrawn"}

FREQUENCIES = [("monthly", "Monthly", 12), ("quarterly", "Quarterly", 4),
               ("semiannual", "Semiannual", 2), ("annual", "Annual", 1),
               ("custom", "Custom", None)]
FREQ_FACTOR = {k: f for k, _, f in FREQUENCIES}

COMMISSION_KINDS = [
    ("advance", "Advance"), ("as_earned", "As-earned"), ("deferred", "Deferred"),
    ("renewal", "Renewal"), ("adjustment", "Adjustment"), ("correction", "Correction"),
    ("deduction", "Agency deduction"),
]
LOOKUP_KINDS = {
    "lead_category": "Lead categories",
    "acq_method": "Acquisition methods",
    "sales_method": "Sales methods",
    "product_category": "Product categories",
    "lost_reason": "Lost-sale reasons",
    "decline_reason": "Declined-application reasons",
    "cancel_reason": "Policy cancellation reasons",
    "appt_cancel_reason": "Appointment cancellation reasons",
    "expense_category": "Expense categories",
    "lead_channel": "Lead classifications (acquisition channels)",
}
FRESHNESS = [("fresh", "Fresh response"), ("aged", "Aged"), ("recycled", "Recycled")]
SOLICITATION_ROUNDS = [(1, "1st mailer (first response)"), (2, "2nd mailer (second chance)"),
                       (3, "3rd+ mailer")]
LOAN_PURPOSES = [("purchase", "Purchase"), ("refinance", "Refinance"), ("unknown", "Unknown")]
CHANNELS = [("analog", "Analog (mail / print)"), ("digital", "Digital"),
            ("referral", "Referral"), ("agency", "Agency-provided"),
            ("self", "Self-generated"), ("other", "Other")]

lead_tags = db.Table(
    "lead_tags",
    db.Column("lead_id", db.Integer, db.ForeignKey("leads.id", ondelete="CASCADE"), primary_key=True),
    db.Column("tag_id", db.Integer, db.ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
)


class DemoMixin:
    is_demo = db.Column(db.Boolean, default=False, nullable=False, index=True)


class TimestampMixin:
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow, nullable=False)


# ---------------------------------------------------------------- accounts
class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False, default="")
    password_hash = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    is_active_user = db.Column(db.Boolean, default=True, nullable=False)
    session_version = db.Column(db.Integer, default=1, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    last_login_at = db.Column(db.DateTime)

    settings = db.relationship("UserSettings", uselist=False, back_populates="user",
                               cascade="all, delete-orphan")

    def set_password(self, pw):
        self.password_hash = generate_password_hash(pw)

    def check_password(self, pw):
        return check_password_hash(self.password_hash, pw)

    @property
    def is_active(self):
        return self.is_active_user

    def get_id(self):
        # Changing the password bumps session_version and invalidates other sessions.
        return f"{self.id}:{self.session_version}"


class UserSettings(db.Model):
    __tablename__ = "user_settings"
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    timezone = db.Column(db.String(64), default="America/Phoenix", nullable=False)
    theme = db.Column(db.String(10), default="light", nullable=False)
    sidebar_collapsed = db.Column(db.Boolean, default=False, nullable=False)
    working_days = db.Column(db.String(7), default="01234", nullable=False)  # Mon=0
    holidays_json = db.Column(db.Text, default="[]", nullable=False)
    reserve_balance = db.Column(Money, default=0, nullable=False)
    reserve_scenario = db.Column(db.String(16), default="moderate", nullable=False)
    custom_reserve_rate = db.Column(Rate, default="15")
    persistency_include_unpaid = db.Column(db.Boolean, default=False, nullable=False)
    persistency_death_claims = db.Column(db.String(10), default="exclude", nullable=False)
    grace_days = db.Column(db.Integer, default=31, nullable=False)
    min_sample = db.Column(db.Integer, default=30, nullable=False)
    risk_json = db.Column(db.Text, default="{}", nullable=False)
    task_rules_json = db.Column(db.Text, default="{}", nullable=False)
    custom_fields_json = db.Column(db.Text, default="[]", nullable=False)
    prefs_json = db.Column(db.Text, default="{}", nullable=False)
    windows_json = db.Column(db.Text, default="", nullable=False)
    planner_json = db.Column(db.Text, default="{}", nullable=False)

    user = db.relationship("User", back_populates="settings")

    # JSON helpers ----------------------------------------------------------
    def _get(self, attr, default):
        try:
            v = json.loads(getattr(self, attr) or "null")
        except ValueError:
            v = None
        return default if v is None else v

    @property
    def holidays(self):
        return self._get("holidays_json", [])

    @property
    def risk(self):
        base = {"recent_days": 90, "unpaid_days": 15, "large_unearned": "500"}
        base.update(self._get("risk_json", {}))
        return base

    @property
    def task_rules(self):
        from .services.tasks import DEFAULT_RULES
        rules = dict(DEFAULT_RULES)
        for k, v in self._get("task_rules_json", {}).items():
            if k in rules:
                rules[k] = {**rules[k], **v}
        return rules

    @property
    def windows(self):
        from .services.dialing import DEFAULT_WINDOWS
        w = self._get("windows_json", None)
        return w if w else [dict(x) for x in DEFAULT_WINDOWS]

    @property
    def planner(self):
        base = {"weekend_weight": 0.5, "weekday_weight": 1.0, "lead_type_goals": {}, "daily_dials": 300}
        base.update(self._get("planner_json", {}))
        return base

    @property
    def custom_fields(self):
        return self._get("custom_fields_json", [])

    @property
    def prefs(self):
        return self._get("prefs_json", {})

    def set_pref(self, key, value):
        p = self.prefs
        p[key] = value
        self.prefs_json = json.dumps(p)


class LoginAttempt(db.Model):
    __tablename__ = "login_attempts"
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(64), index=True, nullable=False)  # sha256(email|ip)
    at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    success = db.Column(db.Boolean, default=False, nullable=False)


class AuditLog(db.Model):
    __tablename__ = "audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), index=True)
    at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    action = db.Column(db.String(40), nullable=False)
    entity = db.Column(db.String(40), nullable=False)
    entity_id = db.Column(db.Integer)
    details = db.Column(db.Text, default="{}")


# ---------------------------------------------------------------- configuration lists
class Lookup(DemoMixin, db.Model):
    """Configurable picklists (lead categories, acquisition methods, reasons, ...)."""
    __tablename__ = "lookups"
    __table_args__ = (db.UniqueConstraint("user_id", "kind", "name", name="uq_lookup_kind_name"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = db.Column(db.String(32), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    sort = db.Column(db.Integer, default=0, nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)
    meta = db.Column(db.String(40))  # e.g. expense default direct/operating


class LeadSource(DemoMixin, TimestampMixin, db.Model):
    __tablename__ = "lead_sources"
    __table_args__ = (db.UniqueConstraint("user_id", "name", name="uq_source_name"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    channel = db.Column(db.String(16), default="other", nullable=False)
    default_cost = db.Column(Money, default=0)
    active = db.Column(db.Boolean, default=True, nullable=False)
    notes = db.Column(db.Text)


class LeadVendor(DemoMixin, TimestampMixin, db.Model):
    __tablename__ = "lead_vendors"
    __table_args__ = (db.UniqueConstraint("user_id", "name", name="uq_vendor_name"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)
    notes = db.Column(db.Text)


class Campaign(DemoMixin, TimestampMixin, db.Model):
    __tablename__ = "campaigns"
    __table_args__ = (db.UniqueConstraint("user_id", "name", name="uq_campaign_name"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    source_id = db.Column(db.Integer, db.ForeignKey("lead_sources.id", ondelete="SET NULL"))
    vendor_id = db.Column(db.Integer, db.ForeignKey("lead_vendors.id", ondelete="SET NULL"))
    start_date = db.Column(db.Date)
    end_date = db.Column(db.Date)
    active = db.Column(db.Boolean, default=True, nullable=False)
    # Independent mailer campaign fields (all optional; purchased-lead campaigns leave them blank)
    is_mailer = db.Column(db.Boolean, default=False, nullable=False)
    territory_id = db.Column(db.Integer, db.ForeignKey("territories.id", ondelete="SET NULL"))
    mailing_vendor = db.Column(db.String(120))
    template = db.Column(db.String(120))
    response_end_date = db.Column(db.Date)
    notes = db.Column(db.Text)
    source = db.relationship("LeadSource")
    vendor = db.relationship("LeadVendor")
    territory = db.relationship("Territory")
    rounds = db.relationship("MailingRound", back_populates="campaign", cascade="all, delete-orphan",
                             order_by="MailingRound.round_no")


class Territory(DemoMixin, TimestampMixin, db.Model):
    """Custom sales territory: a named set of ZIP codes / ZIP prefixes."""
    __tablename__ = "territories"
    __table_args__ = (db.UniqueConstraint("user_id", "name", name="uq_territory_name"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    zips = db.Column(db.Text, default="")  # comma-separated ZIPs or 3-digit prefixes
    notes = db.Column(db.Text)

    def zip_list(self):
        return [z.strip() for z in (self.zips or "").replace("\n", ",").split(",") if z.strip()]

    def matches(self, zipcode):
        z = (zipcode or "").strip()[:5]
        return bool(z) and any(z == p or (len(p) < 5 and z.startswith(p)) for p in self.zip_list())


class MailingRound(DemoMixin, db.Model):
    __tablename__ = "mailing_rounds"
    __table_args__ = (db.UniqueConstraint("campaign_id", "round_no", name="uq_round_campaign_no"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    campaign_id = db.Column(db.Integer, db.ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    round_no = db.Column(db.Integer, nullable=False, default=1)  # solicitation round
    mail_date = db.Column(db.Date)
    mailers_sent = db.Column(db.Integer)
    undeliverable = db.Column(db.Integer)
    printing_cost = db.Column(Money)
    postage_cost = db.Column(Money)
    list_cost = db.Column(Money)
    vendor_fees = db.Column(Money)
    response_end_date = db.Column(db.Date)
    notes = db.Column(db.String(255))
    campaign = db.relationship("Campaign", back_populates="rounds")

    @property
    def total_cost(self):
        from .money import D
        return sum((D(x) for x in (self.printing_cost, self.postage_cost, self.list_cost, self.vendor_fees)), D(0))


class LeadBatch(DemoMixin, TimestampMixin, db.Model):
    """One purchase of leads from a vendor; every batch gets its own performance record."""
    __tablename__ = "lead_batches"
    __table_args__ = (db.UniqueConstraint("user_id", "name", name="uq_batch_name"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    vendor_id = db.Column(db.Integer, db.ForeignKey("lead_vendors.id", ondelete="SET NULL"), index=True)
    source_id = db.Column(db.Integer, db.ForeignKey("lead_sources.id", ondelete="SET NULL"), index=True)
    channel_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    purchase_date = db.Column(db.Date, nullable=False)
    quantity = db.Column(db.Integer, nullable=False, default=0)
    cost_per_lead = db.Column(Money, default=0, nullable=False)
    total_cost = db.Column(Money, default=0, nullable=False)
    credits = db.Column(Money, default=0, nullable=False)  # replacement / refund credits
    exclusive = db.Column(db.Boolean, default=True, nullable=False)
    lead_age_days = db.Column(db.Integer)
    solicitation_round = db.Column(db.Integer)
    freshness = db.Column(db.String(10))
    notes = db.Column(db.Text)
    vendor = db.relationship("LeadVendor")
    source = db.relationship("LeadSource")
    channel = db.relationship("Lookup")

    @property
    def net_cost(self):
        return self.total_cost - (self.credits or 0)


class Tag(db.Model):
    __tablename__ = "tags"
    __table_args__ = (db.UniqueConstraint("user_id", "name", name="uq_tag_name"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(40), nullable=False)


class Carrier(DemoMixin, TimestampMixin, db.Model):
    __tablename__ = "carriers"
    __table_args__ = (db.UniqueConstraint("user_id", "name", name="uq_carrier_name"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)
    notes = db.Column(db.Text)
    products = db.relationship("Product", back_populates="carrier", order_by="Product.name")


class Product(DemoMixin, TimestampMixin, db.Model):
    __tablename__ = "products"
    __table_args__ = (db.UniqueConstraint("carrier_id", "name", name="uq_product_carrier_name"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    carrier_id = db.Column(db.Integer, db.ForeignKey("carriers.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    commissionable_pct = db.Column(Rate, default="100", nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)
    carrier = db.relationship("Carrier", back_populates="products")
    category = db.relationship("Lookup")


class CommissionSchedule(DemoMixin, TimestampMixin, db.Model):
    """Commission terms by carrier / product / contract. Policies snapshot these terms."""
    __tablename__ = "commission_schedules"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    carrier_id = db.Column(db.Integer, db.ForeignKey("carriers.id", ondelete="CASCADE"), index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="CASCADE"), index=True)
    contract = db.Column(db.String(80))  # producer contract / level
    fy_rate = db.Column(Rate, default="100", nullable=False)
    advance_pct = db.Column(Rate, default="75", nullable=False)
    advance_months = db.Column(db.Integer, default=9, nullable=False)
    earning_months = db.Column(db.Integer, default=12, nullable=False)
    renewal_rate = db.Column(Rate, default="0", nullable=False)
    renewal_years = db.Column(db.Integer, default=0, nullable=False)
    chargeback_months = db.Column(db.Integer, default=12, nullable=False)
    chargeback_method = db.Column(db.String(10), default="prorata", nullable=False)
    chargeback_table = db.Column(db.Text, default="[]")  # [[through_month, pct_of_advance], ...]
    deduction_pct = db.Column(Rate, default="0", nullable=False)
    payment_delay_days = db.Column(db.Integer, default=0, nullable=False)
    effective_from = db.Column(db.Date)
    effective_to = db.Column(db.Date)
    active = db.Column(db.Boolean, default=True, nullable=False)
    carrier = db.relationship("Carrier")
    product = db.relationship("Product")


# ---------------------------------------------------------------- leads & sales
class Lead(DemoMixin, TimestampMixin, db.Model):
    __tablename__ = "leads"
    __table_args__ = (db.UniqueConstraint("user_id", "code", name="uq_lead_code"),
                      db.Index("ix_leads_user_status", "user_id", "status"))
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    code = db.Column(db.String(16), nullable=False)
    first_name = db.Column(db.String(60), nullable=False)
    last_name = db.Column(db.String(60), nullable=False, default="")
    phone = db.Column(db.String(32))
    phone_norm = db.Column(db.String(15), index=True)
    email = db.Column(db.String(255))
    email_norm = db.Column(db.String(255), index=True)
    city = db.Column(db.String(80))
    state = db.Column(db.String(2))
    zip = db.Column(db.String(10))
    age = db.Column(db.Integer)
    age_range = db.Column(db.String(12))
    acquired_date = db.Column(db.Date, nullable=False, index=True)
    source_id = db.Column(db.Integer, db.ForeignKey("lead_sources.id", ondelete="SET NULL"), index=True)
    vendor_id = db.Column(db.Integer, db.ForeignKey("lead_vendors.id", ondelete="SET NULL"), index=True)
    campaign_id = db.Column(db.Integer, db.ForeignKey("campaigns.id", ondelete="SET NULL"), index=True)
    cost = db.Column(Money, default=0, nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"), index=True)
    method_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"), index=True)
    sales_method_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"), index=True)
    lead_age_days = db.Column(db.Integer)  # age of the lead when acquired (aged leads)
    exclusive = db.Column(db.Boolean, default=True, nullable=False)
    channel_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"), index=True)
    batch_id = db.Column(db.Integer, db.ForeignKey("lead_batches.id", ondelete="SET NULL"), index=True)
    mailing_round_id = db.Column(db.Integer, db.ForeignKey("mailing_rounds.id", ondelete="SET NULL"), index=True)
    solicitation_round = db.Column(db.Integer)  # 1 first response, 2 second chance, 3+ subsequent
    freshness = db.Column(db.String(10))  # fresh / aged / recycled
    county = db.Column(db.String(60))
    timezone = db.Column(db.String(40))  # prospect timezone (from state, editable)
    territory_id = db.Column(db.Integer, db.ForeignKey("territories.id", ondelete="SET NULL"), index=True)
    duplicate_of_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="SET NULL"))
    preferred_contact = db.Column(db.String(12), default="phone")
    status = db.Column(db.String(20), default="new", nullable=False)
    stage_changed_at = db.Column(db.DateTime, default=utcnow)
    contact_attempts = db.Column(db.Integer, default=0, nullable=False)
    first_contact_date = db.Column(db.Date)
    last_contact_date = db.Column(db.Date)
    next_followup = db.Column(db.Date, index=True)
    appointment_at = db.Column(db.DateTime)
    contact_permission = db.Column(db.String(16), default="unknown", nullable=False)
    dnc = db.Column(db.Boolean, default=False, nullable=False, index=True)
    lost_reason_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    notes = db.Column(db.Text)
    custom_json = db.Column(db.Text, default="{}")

    source = db.relationship("LeadSource")
    vendor = db.relationship("LeadVendor")
    campaign = db.relationship("Campaign")
    category = db.relationship("Lookup", foreign_keys=[category_id])
    method = db.relationship("Lookup", foreign_keys=[method_id])
    sales_method = db.relationship("Lookup", foreign_keys=[sales_method_id])
    lost_reason = db.relationship("Lookup", foreign_keys=[lost_reason_id])
    channel = db.relationship("Lookup", foreign_keys=[channel_id])
    batch = db.relationship("LeadBatch")
    mailing_round = db.relationship("MailingRound")
    territory = db.relationship("Territory")
    mortgage = db.relationship("MortgageInfo", uselist=False, back_populates="lead",
                               cascade="all, delete-orphan")
    tags = db.relationship("Tag", secondary=lead_tags, lazy="selectin")
    attempts = db.relationship("ContactAttempt", back_populates="lead", cascade="all, delete-orphan",
                               order_by="ContactAttempt.at.desc()")
    appointments = db.relationship("Appointment", back_populates="lead", cascade="all, delete-orphan",
                                   order_by="Appointment.scheduled_at.desc()")
    applications = db.relationship("Application", back_populates="lead", cascade="all, delete-orphan")
    policies = db.relationship("Policy", back_populates="lead")
    stage_history = db.relationship("LeadStageHistory", back_populates="lead", cascade="all, delete-orphan",
                                    order_by="LeadStageHistory.at")
    presentations = db.relationship("Presentation", back_populates="lead", cascade="all, delete-orphan",
                                    order_by="Presentation.at")
    closes = db.relationship("Close", back_populates="lead", cascade="all, delete-orphan", order_by="Close.at")

    @property
    def name(self):
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def custom(self):
        try:
            return json.loads(self.custom_json or "{}")
        except ValueError:
            return {}


class MortgageInfo(db.Model):
    """Optional mortgage-protection attributes (one row per lead, only when relevant)."""
    __tablename__ = "mortgage_info"
    id = db.Column(db.Integer, primary_key=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, unique=True)
    origination_date = db.Column(db.Date)
    original_amount = db.Column(Money)
    balance_estimate = db.Column(Money)
    original_term_years = db.Column(db.Integer)
    remaining_term_years = db.Column(Rate)
    loan_purpose = db.Column(db.String(10))  # purchase / refinance / unknown
    property_zip = db.Column(db.String(10))
    original_mailer_date = db.Column(db.Date)
    subsequent_mailer_dates = db.Column(db.String(255))  # comma-separated ISO dates
    response_date = db.Column(db.Date)
    previous_responses = db.Column(db.Text)
    previous_contacts = db.Column(db.Text)
    previous_outcome = db.Column(db.String(120))
    previous_no_purchase_reason = db.Column(db.String(160))
    previous_coverage = db.Column(db.String(160))  # only if voluntarily disclosed
    lead = db.relationship("Lead", back_populates="mortgage")

    def subsequent_dates(self):
        from datetime import date as _d
        out = []
        for part in (self.subsequent_mailer_dates or "").split(","):
            part = part.strip()
            if part:
                try:
                    out.append(_d.fromisoformat(part))
                except ValueError:
                    pass
        return sorted(out)


class LeadStageHistory(db.Model):
    __tablename__ = "lead_stage_history"
    id = db.Column(db.Integer, primary_key=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True)
    from_stage = db.Column(db.String(20))
    to_stage = db.Column(db.String(20), nullable=False)
    at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    reason_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    lead = db.relationship("Lead", back_populates="stage_history")
    reason = db.relationship("Lookup")


class Client(DemoMixin, TimestampMixin, db.Model):
    """A lead that has become a client (first application). Contact details stay on the lead
    to avoid duplicating personal information."""
    __tablename__ = "clients"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, unique=True)
    client_since = db.Column(db.Date)
    notes = db.Column(db.Text)
    lead = db.relationship("Lead")


class ContactAttempt(DemoMixin, db.Model):
    """One contact event. Every outbound call attempt is a dial (never de-duplicated)."""
    __tablename__ = "contact_attempts"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    session_id = db.Column(db.Integer, db.ForeignKey("work_sessions.id", ondelete="SET NULL"), index=True)
    at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    channel = db.Column(db.String(12), default="call", nullable=False)
    outcome = db.Column(db.String(20), nullable=False)
    is_dial = db.Column(db.Boolean, default=True, nullable=False)       # outbound call attempt
    pickup = db.Column(db.Boolean, default=False, nullable=False)       # a live person answered
    reached_prospect = db.Column(db.Boolean, default=False, nullable=False)  # the intended prospect
    attempt_no = db.Column(db.Integer)                                  # nth dial to this lead
    window = db.Column(db.String(12))                                   # producer-time dialing window
    local_hour = db.Column(db.Integer)                                  # producer local hour 0-23
    local_dow = db.Column(db.Integer)                                   # producer local weekday 0=Mon
    prospect_hour = db.Column(db.Integer)                               # prospect local hour if known
    channel_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))  # attribution snapshot
    vendor_id = db.Column(db.Integer, db.ForeignKey("lead_vendors.id", ondelete="SET NULL"))
    batch_id = db.Column(db.Integer, db.ForeignKey("lead_batches.id", ondelete="SET NULL"))
    campaign_id = db.Column(db.Integer, db.ForeignKey("campaigns.id", ondelete="SET NULL"))
    notes = db.Column(db.Text)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)
    lead = db.relationship("Lead", back_populates="attempts")
    session = db.relationship("WorkSession")
    lead_channel = db.relationship("Lookup", foreign_keys=[channel_id])


class Presentation(DemoMixin, db.Model):
    """A completed, substantive sales consultation. kind: one_call (on the original prospecting
    call), appointment, followup."""
    __tablename__ = "presentations"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True)
    at = db.Column(db.DateTime, default=utcnow, nullable=False, index=True)
    kind = db.Column(db.String(12), default="appointment", nullable=False)
    attempt_id = db.Column(db.Integer, db.ForeignKey("contact_attempts.id", ondelete="SET NULL"), index=True)
    appointment_id = db.Column(db.Integer, db.ForeignKey("appointments.id", ondelete="SET NULL"), index=True)
    session_id = db.Column(db.Integer, db.ForeignKey("work_sessions.id", ondelete="SET NULL"))
    outcome = db.Column(db.String(12), default="pending", nullable=False)  # pending/closed/appointment/followup/no_sale
    notes = db.Column(db.String(255))
    lead = db.relationship("Lead", back_populates="presentations")
    attempt = db.relationship("ContactAttempt")
    appointment = db.relationship("Appointment")
    closes = db.relationship("Close", back_populates="presentation")


class Close(DemoMixin, db.Model):
    """The prospect agreed to buy. Independent of applications (one close may yield several)."""
    __tablename__ = "closes"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True)
    presentation_id = db.Column(db.Integer, db.ForeignKey("presentations.id", ondelete="SET NULL"), index=True)
    session_id = db.Column(db.Integer, db.ForeignKey("work_sessions.id", ondelete="SET NULL"))
    close_date = db.Column(db.Date, nullable=False, index=True)
    at = db.Column(db.DateTime, default=utcnow, nullable=False)
    sales_method_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    product_category_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    expected_ap = db.Column(Money)
    notes = db.Column(db.String(255))
    lead = db.relationship("Lead", back_populates="closes")
    presentation = db.relationship("Presentation", back_populates="closes")
    sales_method = db.relationship("Lookup", foreign_keys=[sales_method_id])
    product_category = db.relationship("Lookup", foreign_keys=[product_category_id])
    applications = db.relationship("Application", back_populates="close")


class Appointment(DemoMixin, TimestampMixin, db.Model):
    __tablename__ = "appointments"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True)
    scheduled_at = db.Column(db.DateTime, nullable=False, index=True)
    kind = db.Column(db.String(12), default="in_person", nullable=False)
    status = db.Column(db.String(12), default="scheduled", nullable=False)
    cancel_reason_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    origin_attempt_id = db.Column(db.Integer, db.ForeignKey("contact_attempts.id", ondelete="SET NULL"), index=True)
    session_id = db.Column(db.Integer, db.ForeignKey("work_sessions.id", ondelete="SET NULL"))
    booked_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    reschedule_count = db.Column(db.Integer, default=0, nullable=False)
    notes = db.Column(db.Text)
    lead = db.relationship("Lead", back_populates="appointments")
    origin_attempt = db.relationship("ContactAttempt")
    cancel_reason = db.relationship("Lookup")


class Application(DemoMixin, TimestampMixin, db.Model):
    """Snapshot of a submitted application. The live case lives on the linked Policy."""
    __tablename__ = "applications"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="CASCADE"), nullable=False, index=True)
    carrier_id = db.Column(db.Integer, db.ForeignKey("carriers.id", ondelete="SET NULL"))
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="SET NULL"))
    close_id = db.Column(db.Integer, db.ForeignKey("closes.id", ondelete="SET NULL"), index=True)
    started_date = db.Column(db.Date)
    written_date = db.Column(db.Date, index=True)       # application completed
    submitted_date = db.Column(db.Date, index=True)     # None until submitted to the carrier
    annual_premium = db.Column(Money, default=0, nullable=False)
    status = db.Column(db.String(16), default="submitted", nullable=False)  # written/submitted/underwriting/...
    decline_reason_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    decided_date = db.Column(db.Date)
    lead = db.relationship("Lead", back_populates="applications")
    carrier = db.relationship("Carrier")
    product = db.relationship("Product")
    decline_reason = db.relationship("Lookup")
    close = db.relationship("Close", back_populates="applications")
    policy = db.relationship("Policy", back_populates="application", uselist=False)


class Policy(DemoMixin, TimestampMixin, db.Model):
    __tablename__ = "policies"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    application_id = db.Column(db.Integer, db.ForeignKey("applications.id", ondelete="SET NULL"), unique=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="SET NULL"), index=True)
    client_id = db.Column(db.Integer, db.ForeignKey("clients.id", ondelete="SET NULL"), index=True)
    carrier_id = db.Column(db.Integer, db.ForeignKey("carriers.id", ondelete="SET NULL"), index=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id", ondelete="SET NULL"), index=True)
    policy_number_last4 = db.Column(db.String(4))
    app_date = db.Column(db.Date, index=True)
    approval_date = db.Column(db.Date)
    issue_date = db.Column(db.Date, index=True)
    effective_date = db.Column(db.Date)
    first_payment_date = db.Column(db.Date)
    face_amount = db.Column(Money, default=0)
    modal_premium = db.Column(Money, default=0, nullable=False)
    frequency = db.Column(db.String(12), default="monthly", nullable=False)
    payments_per_year = db.Column(db.Integer, default=12, nullable=False)
    annual_premium = db.Column(Money, default=0, nullable=False)
    commissionable_premium = db.Column(Money, default=0, nullable=False)
    commissionable_override = db.Column(db.Boolean, default=False, nullable=False)
    # snapshot of commission terms --------------------------------------------
    schedule_id = db.Column(db.Integer, db.ForeignKey("commission_schedules.id", ondelete="SET NULL"))
    fy_rate = db.Column(Rate, default="100", nullable=False)
    advance_pct = db.Column(Rate, default="75", nullable=False)
    advance_months = db.Column(db.Integer, default=9, nullable=False)
    earning_months = db.Column(db.Integer, default=12, nullable=False)
    renewal_rate = db.Column(Rate, default="0", nullable=False)
    renewal_years = db.Column(db.Integer, default=0, nullable=False)
    chargeback_months = db.Column(db.Integer, default=12, nullable=False)
    chargeback_method = db.Column(db.String(10), default="prorata", nullable=False)
    chargeback_table = db.Column(db.Text, default="[]")
    deduction_pct = db.Column(Rate, default="0", nullable=False)
    payment_delay_days = db.Column(db.Integer, default=0, nullable=False)
    # ------------------------------------------------------------------------
    status = db.Column(db.String(16), default="pending", nullable=False, index=True)
    payment_status = db.Column(db.String(12), default="none", nullable=False)
    next_premium_date = db.Column(db.Date)
    last_paid_date = db.Column(db.Date)
    cancel_date = db.Column(db.Date)
    lapse_date = db.Column(db.Date)
    reinstate_date = db.Column(db.Date)
    cancel_reason_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    notes = db.Column(db.Text)

    application = db.relationship("Application", back_populates="policy")
    lead = db.relationship("Lead", back_populates="policies")
    client = db.relationship("Client")
    carrier = db.relationship("Carrier")
    product = db.relationship("Product")
    schedule = db.relationship("CommissionSchedule")
    cancel_reason = db.relationship("Lookup")
    history = db.relationship("PolicyStatusHistory", back_populates="policy", cascade="all, delete-orphan",
                              order_by="(PolicyStatusHistory.effective_date, PolicyStatusHistory.id)")
    payments = db.relationship("PremiumPayment", back_populates="policy", cascade="all, delete-orphan",
                               order_by="PremiumPayment.due_date")
    commissions = db.relationship("CommissionTransaction", back_populates="policy",
                                  order_by="CommissionTransaction.txn_date")
    chargebacks = db.relationship("ChargebackTransaction", back_populates="policy",
                                  order_by="ChargebackTransaction.txn_date")

    @property
    def is_issued(self):
        return self.status in ISSUED_STATUSES and self.issue_date is not None

    @property
    def is_paid(self):
        return self.first_payment_date is not None

    @property
    def label(self):
        who = self.lead.name if self.lead else "Policy"
        prod = self.product.name if self.product else ""
        return f"{who} · {prod}".strip(" ·")


class PolicyStatusHistory(db.Model):
    __tablename__ = "policy_status_history"
    id = db.Column(db.Integer, primary_key=True)
    policy_id = db.Column(db.Integer, db.ForeignKey("policies.id", ondelete="CASCADE"), nullable=False, index=True)
    status = db.Column(db.String(16), nullable=False)
    effective_date = db.Column(db.Date, nullable=False)
    recorded_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    note = db.Column(db.String(255))
    policy = db.relationship("Policy", back_populates="history")


class PremiumPayment(db.Model):
    __tablename__ = "premium_payments"
    id = db.Column(db.Integer, primary_key=True)
    policy_id = db.Column(db.Integer, db.ForeignKey("policies.id", ondelete="CASCADE"), nullable=False, index=True)
    due_date = db.Column(db.Date)
    paid_date = db.Column(db.Date, index=True)
    amount = db.Column(Money, default=0, nullable=False)
    months_covered = db.Column(Rate, default="1", nullable=False)
    status = db.Column(db.String(10), default="paid", nullable=False)  # paid / failed / reversed
    note = db.Column(db.String(255))
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    policy = db.relationship("Policy", back_populates="payments")


class CommissionTransaction(DemoMixin, db.Model):
    __tablename__ = "commission_transactions"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    policy_id = db.Column(db.Integer, db.ForeignKey("policies.id", ondelete="SET NULL"), index=True)
    txn_date = db.Column(db.Date, nullable=False, index=True)
    kind = db.Column(db.String(12), nullable=False)
    amount = db.Column(Money, nullable=False)  # signed: deductions/corrections may be negative
    reference = db.Column(db.String(80))
    note = db.Column(db.String(255))
    reverses_id = db.Column(db.Integer, db.ForeignKey("commission_transactions.id", ondelete="SET NULL"))
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    policy = db.relationship("Policy", back_populates="commissions")


class ChargebackTransaction(DemoMixin, db.Model):
    __tablename__ = "chargeback_transactions"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    policy_id = db.Column(db.Integer, db.ForeignKey("policies.id", ondelete="SET NULL"), index=True)
    txn_date = db.Column(db.Date, nullable=False, index=True)
    kind = db.Column(db.String(10), default="chargeback", nullable=False)  # chargeback / reversal
    amount = db.Column(Money, nullable=False)  # always positive; reversal reduces net chargebacks
    reason_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    reference = db.Column(db.String(80))
    note = db.Column(db.String(255))
    reverses_id = db.Column(db.Integer, db.ForeignKey("chargeback_transactions.id", ondelete="SET NULL"))
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    policy = db.relationship("Policy", back_populates="chargebacks")
    reason = db.relationship("Lookup")

    @property
    def signed(self):
        return self.amount if self.kind == "chargeback" else -self.amount


# ---------------------------------------------------------------- operations
class Expense(DemoMixin, TimestampMixin, db.Model):
    __tablename__ = "expenses"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False, index=True)
    category_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"), index=True)
    amount = db.Column(Money, nullable=False)
    payee = db.Column(db.String(120))
    description = db.Column(db.String(255))
    is_direct = db.Column(db.Boolean, default=False, nullable=False)
    lead_source_id = db.Column(db.Integer, db.ForeignKey("lead_sources.id", ondelete="SET NULL"), index=True)
    campaign_id = db.Column(db.Integer, db.ForeignKey("campaigns.id", ondelete="SET NULL"))
    carrier_id = db.Column(db.Integer, db.ForeignKey("carriers.id", ondelete="SET NULL"))
    policy_id = db.Column(db.Integer, db.ForeignKey("policies.id", ondelete="SET NULL"))
    batch_id = db.Column(db.Integer, db.ForeignKey("lead_batches.id", ondelete="SET NULL"), index=True)
    mailing_round_id = db.Column(db.Integer, db.ForeignKey("mailing_rounds.id", ondelete="SET NULL"))
    territory_id = db.Column(db.Integer, db.ForeignKey("territories.id", ondelete="SET NULL"))
    # How a shared operating expense is allocated across cohorts in profitability analysis.
    allocation = db.Column(db.String(12), default="none", nullable=False)  # none/leads/hours/policies
    category = db.relationship("Lookup")
    lead_source = db.relationship("LeadSource")
    campaign = db.relationship("Campaign")
    carrier = db.relationship("Carrier")
    policy = db.relationship("Policy")


class WorkSession(DemoMixin, db.Model):
    """A work/dialing session. Timers live on the server (status + open segment), so refreshing,
    closing the browser or switching devices never resets them. Segments record what was being
    done (dialing / presentation / admin / break) and which lead type was being worked."""
    __tablename__ = "work_sessions"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    started_at = db.Column(db.DateTime, nullable=False, index=True)
    ended_at = db.Column(db.DateTime)
    status = db.Column(db.String(8), default="ended", nullable=False)  # running / paused / ended
    minutes = db.Column(db.Integer, default=0, nullable=False)  # active (non-break) minutes when ended
    kind = db.Column(db.String(12), default="prospecting", nullable=False)
    lead_source_id = db.Column(db.Integer, db.ForeignKey("lead_sources.id", ondelete="SET NULL"))
    campaign_id = db.Column(db.Integer, db.ForeignKey("campaigns.id", ondelete="SET NULL"))
    sales_method_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    batch_id = db.Column(db.Integer, db.ForeignKey("lead_batches.id", ondelete="SET NULL"))
    territory_id = db.Column(db.Integer, db.ForeignKey("territories.id", ondelete="SET NULL"))
    current_lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="SET NULL"))
    is_manual = db.Column(db.Boolean, default=False, nullable=False)
    note = db.Column(db.String(255))
    lead_source = db.relationship("LeadSource")
    campaign = db.relationship("Campaign")
    sales_method = db.relationship("Lookup")
    current_lead = db.relationship("Lead")
    segments = db.relationship("SessionSegment", back_populates="session", cascade="all, delete-orphan",
                               order_by="SessionSegment.start")


class SessionSegment(db.Model):
    __tablename__ = "session_segments"
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("work_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    start = db.Column(db.DateTime, nullable=False)
    end = db.Column(db.DateTime)
    activity = db.Column(db.String(12), default="dialing", nullable=False)  # dialing/presentation/admin/break
    channel_id = db.Column(db.Integer, db.ForeignKey("lookups.id", ondelete="SET NULL"))
    vendor_id = db.Column(db.Integer, db.ForeignKey("lead_vendors.id", ondelete="SET NULL"))
    batch_id = db.Column(db.Integer, db.ForeignKey("lead_batches.id", ondelete="SET NULL"))
    campaign_id = db.Column(db.Integer, db.ForeignKey("campaigns.id", ondelete="SET NULL"))
    session = db.relationship("WorkSession", back_populates="segments")
    channel = db.relationship("Lookup")
    vendor = db.relationship("LeadVendor")
    batch = db.relationship("LeadBatch")
    campaign = db.relationship("Campaign")

    def seconds(self, now=None):
        end = self.end or now or utcnow()
        return max(0, (end - self.start).total_seconds())


class Benchmark(db.Model):
    """Producer-configured reference benchmark for a KPI, general or for a lead type / vendor /
    acquisition method. Not independently verified industry statistics."""
    __tablename__ = "benchmarks"
    __table_args__ = (db.UniqueConstraint("user_id", "kpi", "scope", "scope_id", name="uq_benchmark_scope"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    kpi = db.Column(db.String(32), nullable=False)
    scope = db.Column(db.String(10), default="general", nullable=False)  # general / channel / vendor / method
    scope_id = db.Column(db.Integer, default=0, nullable=False)
    min_value = db.Column(Rate)
    target_low = db.Column(Rate)
    target_high = db.Column(Rate)
    stretch = db.Column(Rate)
    source = db.Column(db.String(120), default="Producer-supplied")
    established = db.Column(db.Date)
    notes = db.Column(db.String(255))


ACTIVITY_FIELDS = [
    ("calls", "Dials (not logged individually)"), ("contacts", "Pickups"), ("texts", "Text messages"),
    ("appts_booked", "Appointments booked"), ("appts_completed", "Appointments completed"),
    ("presentations", "Presentations"), ("closes", "Closes"),
    ("apps_submitted", "Applications submitted"), ("followups", "Follow-ups completed"),
    ("referrals", "Referrals received"),
]
HOUR_FIELDS = [
    ("hours_worked", "Hours worked (outside timed sessions)"), ("admin_hours", "Administrative hours"),
    ("prospecting_hours", "Prospecting hours"), ("appointment_hours", "Sales appointment hours"),
    ("travel_hours", "Travel time (hours)"),
]


class DailyActivity(DemoMixin, db.Model):
    """Aggregate daily entry for activity NOT logged as individual events. Totals always equal
    event-level records + these aggregate figures, so nothing is counted twice."""
    __tablename__ = "daily_activities"
    __table_args__ = (db.UniqueConstraint("user_id", "date", name="uq_activity_day"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False, index=True)
    calls = db.Column(db.Integer, default=0, nullable=False)
    contacts = db.Column(db.Integer, default=0, nullable=False)
    texts = db.Column(db.Integer, default=0, nullable=False)
    appts_booked = db.Column(db.Integer, default=0, nullable=False)
    appts_completed = db.Column(db.Integer, default=0, nullable=False)
    apps_submitted = db.Column(db.Integer, default=0, nullable=False)
    followups = db.Column(db.Integer, default=0, nullable=False)
    referrals = db.Column(db.Integer, default=0, nullable=False)
    presentations = db.Column(db.Integer, default=0, nullable=False)
    closes = db.Column(db.Integer, default=0, nullable=False)
    hours_worked = db.Column(Rate, default="0", nullable=False)
    admin_hours = db.Column(Rate, default="0", nullable=False)
    prospecting_hours = db.Column(Rate, default="0", nullable=False)
    appointment_hours = db.Column(Rate, default="0", nullable=False)
    travel_hours = db.Column(Rate, default="0", nullable=False)
    notes = db.Column(db.String(255))


GOAL_FIELDS = [
    ("submitted_ap", "Monthly submitted annualized premium", "money"),
    ("issued_ap", "Monthly issued annualized premium", "money"),
    ("paid_ap", "Monthly paid annualized premium", "money"),
    ("commission", "Monthly commission income", "money"),
    ("net_profit", "Monthly net profit", "money"),
    ("daily_calls", "Daily calls", "int"),
    ("daily_contacts", "Daily contacts", "int"),
    ("weekly_appts", "Weekly appointments", "int"),
    ("weekly_apps", "Weekly applications", "int"),
    ("max_chargeback_rate", "Maximum acceptable chargeback rate (%)", "rate"),
    ("min_persistency", "Minimum 12-month persistency target (%)", "rate"),
    ("weekly_hours", "Weekly working hours", "rate"),
]


class Goal(db.Model):
    """Goals take effect from a month onward; the latest row on/before a month applies."""
    __tablename__ = "goals"
    __table_args__ = (db.UniqueConstraint("user_id", "effective_month", name="uq_goal_month"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    effective_month = db.Column(db.Date, nullable=False)
    submitted_ap = db.Column(Money, default=25000)
    issued_ap = db.Column(Money, default=20000)
    paid_ap = db.Column(Money, default=18000)
    commission = db.Column(Money, default=15000)
    net_profit = db.Column(Money, default=8000)
    daily_calls = db.Column(db.Integer, default=80)
    daily_contacts = db.Column(db.Integer, default=12)
    weekly_appts = db.Column(db.Integer, default=12)
    weekly_apps = db.Column(db.Integer, default=6)
    max_chargeback_rate = db.Column(Rate, default="15")
    min_persistency = db.Column(Rate, default="80")
    weekly_hours = db.Column(Rate, default="45")
    # manual funnel assumptions used when history is thin (percent)
    assume_json = db.Column(db.Text, default="{}")


class Task(DemoMixin, TimestampMixin, db.Model):
    __tablename__ = "tasks"
    __table_args__ = (db.UniqueConstraint("user_id", "auto_key", name="uq_task_auto_key"),
                      db.Index("ix_tasks_user_status_due", "user_id", "status", "due_date"))
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("leads.id", ondelete="CASCADE"), index=True)
    policy_id = db.Column(db.Integer, db.ForeignKey("policies.id", ondelete="CASCADE"), index=True)
    title = db.Column(db.String(160), nullable=False)
    kind = db.Column(db.String(24), default="manual", nullable=False)
    due_date = db.Column(db.Date, nullable=False)
    due_time = db.Column(db.Time)
    priority = db.Column(db.Integer, default=2, nullable=False)  # 1 high, 2 normal, 3 low
    status = db.Column(db.String(10), default="open", nullable=False)  # open/done/skipped
    completed_at = db.Column(db.DateTime)
    auto_key = db.Column(db.String(80))
    notes = db.Column(db.Text)
    lead = db.relationship("Lead")
    policy = db.relationship("Policy")


# ---------------------------------------------------------------- experiments & simulations
class Experiment(DemoMixin, TimestampMixin, db.Model):
    """A structured comparison of acquisition strategies. Each arm is a cohort definition:
    {"label": ..., "dimension": "channel|source|vendor|batch|campaign|method|round|freshness|
    territory|sales_method|state", "value": "<id or key>"}."""
    __tablename__ = "experiments"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    hypothesis = db.Column(db.Text)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date)
    arms_json = db.Column(db.Text, default="[]", nullable=False)
    budget = db.Column(Money)
    target_sample = db.Column(db.Integer, default=50, nullable=False)  # leads per arm
    primary_metric = db.Column(db.String(32), default="profit_per_lead", nullable=False)
    secondary_json = db.Column(db.Text, default="[]")
    status = db.Column(db.String(12), default="running", nullable=False)  # planned/running/complete
    results = db.Column(db.Text)
    conclusion = db.Column(db.Text)
    decision = db.Column(db.String(16))  # scale / maintain / reduce / discontinue / undecided
    snapshots = db.relationship("ExperimentResult", back_populates="experiment",
                                cascade="all, delete-orphan", order_by="ExperimentResult.taken_at")

    @property
    def arms(self):
        try:
            return json.loads(self.arms_json or "[]")
        except ValueError:
            return []

    @property
    def secondary(self):
        try:
            return json.loads(self.secondary_json or "[]")
        except ValueError:
            return []


class ExperimentResult(db.Model):
    """Point-in-time snapshot of an experiment's arm metrics (for monitoring over time)."""
    __tablename__ = "experiment_results"
    id = db.Column(db.Integer, primary_key=True)
    experiment_id = db.Column(db.Integer, db.ForeignKey("experiments.id", ondelete="CASCADE"), nullable=False, index=True)
    taken_at = db.Column(db.DateTime, default=utcnow, nullable=False)
    data_json = db.Column(db.Text, nullable=False)
    note = db.Column(db.String(255))
    experiment = db.relationship("Experiment", back_populates="snapshots")


class AllocationScenario(DemoMixin, db.Model):
    """A saved capital-allocation simulation (inputs and the computed result)."""
    __tablename__ = "allocation_scenarios"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    budget = db.Column(Money, nullable=False)
    objective = db.Column(db.String(24), nullable=False)
    inputs_json = db.Column(db.Text, nullable=False)
    result_json = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

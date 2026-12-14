"""Flask-WTF forms (server-side validation + CSRF). Select choices are filled in by views."""
from decimal import Decimal, InvalidOperation

from flask_wtf import FlaskForm
from flask_wtf.file import FileAllowed, FileField, FileRequired
from wtforms import (BooleanField, DateField, DateTimeLocalField, DecimalField, EmailField, HiddenField,
                     IntegerField, PasswordField, SelectField, SelectMultipleField, StringField, TextAreaField,
                     TimeField)
from wtforms.validators import (DataRequired, Email, EqualTo, InputRequired, Length, NumberRange, Optional,
                                Regexp, ValidationError)

from .models import CHANNELS, COMMISSION_KINDS, FREQUENCIES, FRESHNESS, LOAN_PURPOSES, POLICY_STATUSES


class MoneyField(DecimalField):
    """Accepts $1,234.50 style input; stores Decimal with 2 places."""

    def process_formdata(self, valuelist):
        if valuelist and valuelist[0] not in (None, ""):
            raw = str(valuelist[0]).replace("$", "").replace(",", "").strip()
            try:
                self.data = Decimal(raw).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError):
                self.data = None
                raise ValueError("Enter a dollar amount, e.g. 1250.00")
        else:
            self.data = None


def opt_int(v):
    return int(v) if v not in (None, "", "None") else None


def IdSelect(label, **kw):
    return SelectField(label, coerce=opt_int, validate_choice=False, validators=[Optional()], **kw)


class LoginForm(FlaskForm):
    email = EmailField("Email", validators=[DataRequired(), Email(), Length(max=255)])
    password = PasswordField("Password", validators=[DataRequired(), Length(max=200)])
    remember = BooleanField("Keep me signed in on this device")


class PasswordForm(FlaskForm):
    current = PasswordField("Current password", validators=[DataRequired()])
    new = PasswordField("New password", validators=[DataRequired(), Length(min=10, max=200)])
    confirm = PasswordField("Repeat new password", validators=[DataRequired(), EqualTo("new", "Passwords must match")])

    def validate_new(self, field):
        if not any(c.isalpha() for c in field.data) or not any(c.isdigit() for c in field.data):
            raise ValidationError("Use letters and numbers.")


STATES = [""] + "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()


class LeadForm(FlaskForm):
    first_name = StringField("First name", validators=[DataRequired(), Length(max=60)])
    last_name = StringField("Last name", validators=[Optional(), Length(max=60)])
    phone = StringField("Phone", validators=[Optional(), Length(max=32), Regexp(r"^[\d\s()+.\-x]*$", message="Digits, spaces and ()-+ only")])
    email = EmailField("Email", validators=[Optional(), Email(), Length(max=255)])
    city = StringField("City", validators=[Optional(), Length(max=80)])
    state = SelectField("State", choices=[(s, s or "—") for s in STATES], validators=[Optional()])
    zip = StringField("ZIP", validators=[Optional(), Regexp(r"^\d{5}(-\d{4})?$", message="5-digit ZIP")])
    county = StringField("County", validators=[Optional(), Length(max=60)])
    age = IntegerField("Age", validators=[Optional(), NumberRange(18, 110)])
    age_range = SelectField("Age range", choices=[("", "—"), ("18-39", "18–39"), ("40-49", "40–49"), ("50-59", "50–59"),
                                                  ("60-69", "60–69"), ("70-79", "70–79"), ("80+", "80+")], validators=[Optional()])
    acquired_date = DateField("Date received", validators=[DataRequired()])
    source_id = IdSelect("Lead source")
    vendor_id = IdSelect("Vendor")
    campaign_id = IdSelect("Campaign")
    batch_id = IdSelect("Lead batch")
    mailing_round_id = IdSelect("Mailing round")
    cost = MoneyField("Acquisition cost", validators=[Optional(), NumberRange(0, 100000)])
    category_id = IdSelect("Lead category")
    method_id = IdSelect("Acquisition method")
    channel_id = IdSelect("Lead classification")
    solicitation_round = SelectField("Solicitation round", coerce=opt_int, validate_choice=False,
                                     choices=[("", "Unknown / n.a."), (1, "1st mailer (first response)"),
                                              (2, "2nd mailer (second chance)"), (3, "3rd mailer"), (4, "4th+ mailer")],
                                     validators=[Optional()])
    freshness = SelectField("Freshness", choices=[("", "—")] + FRESHNESS, validators=[Optional()])
    sales_method_id = IdSelect("Sales method")
    territory_id = IdSelect("Territory")
    lead_age_days = IntegerField("Lead age when acquired (days)", validators=[Optional(), NumberRange(0, 20000)])
    exclusive = BooleanField("Exclusive lead", default=True)
    preferred_contact = SelectField("Preferred contact", choices=[("phone", "Phone"), ("text", "Text"), ("email", "Email"),
                                                                  ("mail", "Mail"), ("in_person", "In person")])
    contact_permission = SelectField("Contact permission", choices=[
        ("unknown", "Not verified"), ("express_written", "Express written consent"), ("verbal", "Verbal consent"),
        ("inbound", "Inbound inquiry"), ("existing_client", "Existing client relationship"), ("revoked", "Revoked")])
    dnc = BooleanField("Do not contact")
    next_followup = DateField("Next follow-up", validators=[Optional()])
    tags = StringField("Tags (comma-separated)", validators=[Optional(), Length(max=300)])
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=5000)])
    # mortgage protection (optional)
    m_origination_date = DateField("Mortgage origination date", validators=[Optional()])
    m_original_amount = MoneyField("Original mortgage amount", validators=[Optional(), NumberRange(0, 100000000)])
    m_balance_estimate = MoneyField("Estimated outstanding balance", validators=[Optional(), NumberRange(0, 100000000)])
    m_original_term_years = IntegerField("Original term (years)", validators=[Optional(), NumberRange(1, 50)])
    m_remaining_term_years = DecimalField("Remaining term (years, est.)", validators=[Optional(), NumberRange(0, 50)])
    m_loan_purpose = SelectField("Purchase or refinance", choices=[("", "—")] + LOAN_PURPOSES, validators=[Optional()])
    m_property_zip = StringField("Property ZIP", validators=[Optional(), Regexp(r"^\d{5}(-\d{4})?$", message="5-digit ZIP")])
    m_original_mailer_date = DateField("Original mailer date", validators=[Optional()])
    m_subsequent_mailer_dates = StringField("Subsequent mailer dates (YYYY-MM-DD, comma-separated)",
                                            validators=[Optional(), Length(max=255),
                                                        Regexp(r"^[\d\-,\s]*$", message="Use YYYY-MM-DD dates separated by commas")])
    m_response_date = DateField("Most recent response date", validators=[Optional()])
    m_previous_responses = TextAreaField("Previous response history", validators=[Optional(), Length(max=2000)])
    m_previous_contacts = TextAreaField("Previous contact attempts", validators=[Optional(), Length(max=2000)])
    m_previous_outcome = StringField("Previous sales outcome", validators=[Optional(), Length(max=120)])
    m_previous_no_purchase_reason = StringField("Reason for not purchasing previously", validators=[Optional(), Length(max=160)])
    m_previous_coverage = StringField("Previous coverage (only if volunteered)", validators=[Optional(), Length(max=160)])

    def validate_mailing_round_id(self, field):
        if field.data and self.batch_id.data:
            raise ValidationError("A lead comes from either a purchased batch or your own mailing round, not both.")


MORTGAGE_FIELDS = ["origination_date", "original_amount", "balance_estimate", "original_term_years",
                   "remaining_term_years", "loan_purpose", "property_zip", "original_mailer_date",
                   "subsequent_mailer_dates", "response_date", "previous_responses", "previous_contacts",
                   "previous_outcome", "previous_no_purchase_reason", "previous_coverage"]


class AttemptForm(FlaskForm):
    outcome = SelectField("Outcome", choices=[], validators=[DataRequired()])
    channel = SelectField("Channel", choices=[("call", "Call"), ("text", "Text"), ("email", "Email"),
                                              ("in_person", "In person"), ("mail", "Mail")])
    followup = DateField("Next follow-up", validators=[Optional()])
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=2000)])
    consent_ok = BooleanField("I verified consent and applicable rules before contacting this lead")


class AppointmentForm(FlaskForm):
    scheduled_at = DateTimeLocalField("When", format="%Y-%m-%dT%H:%M", validators=[DataRequired()])
    kind = SelectField("Type", choices=[("in_person", "In person"), ("phone", "Phone"), ("video", "Video")])
    notes = StringField("Notes", validators=[Optional(), Length(max=500)])


class ApplicationForm(FlaskForm):
    carrier_id = SelectField("Carrier", coerce=opt_int, validate_choice=False, validators=[InputRequired()])
    product_id = SelectField("Product", coerce=opt_int, validate_choice=False, validators=[InputRequired()])
    app_date = DateField("Application date", validators=[DataRequired()])
    face_amount = MoneyField("Face amount", validators=[Optional(), NumberRange(0, 100000000)])
    modal_premium = MoneyField("Premium", validators=[InputRequired(), NumberRange(0.01, 1000000)])
    frequency = SelectField("Premium frequency", choices=[(k, l) for k, l, _ in FREQUENCIES])
    payments_per_year = IntegerField("Payments per year (custom)", validators=[Optional(), NumberRange(1, 365)])
    commissionable_premium = MoneyField("Commissionable premium override", validators=[Optional(), NumberRange(0, 10000000)])
    policy_number_last4 = StringField("Policy # (last 4 only)", validators=[Optional(), Regexp(r"^[A-Za-z0-9]{1,4}$", message="Up to 4 characters")])

    def validate_payments_per_year(self, field):
        if self.frequency.data == "custom" and not field.data:
            raise ValidationError("Custom schedules need payments per year.")


class PolicyEditForm(ApplicationForm):
    approval_date = DateField("Approval date", validators=[Optional()])
    issue_date = DateField("Issue date", validators=[Optional()])
    effective_date = DateField("Effective date", validators=[Optional()])
    next_premium_date = DateField("Next premium date", validators=[Optional()])
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=5000)])
    fy_rate = DecimalField("First-year commission %", validators=[InputRequired(), NumberRange(0, 300)])
    advance_pct = DecimalField("Advance %", validators=[InputRequired(), NumberRange(0, 100)])
    advance_months = IntegerField("Advance months", validators=[InputRequired(), NumberRange(0, 24)])
    earning_months = IntegerField("Earning months", validators=[InputRequired(), NumberRange(1, 24)])
    renewal_rate = DecimalField("Renewal %", validators=[InputRequired(), NumberRange(0, 100)])
    renewal_years = IntegerField("Renewal years", validators=[InputRequired(), NumberRange(0, 30)])
    chargeback_months = IntegerField("Chargeback period (months)", validators=[InputRequired(), NumberRange(0, 36)])
    chargeback_method = SelectField("Chargeback method", choices=[("prorata", "Pro-rata unearned advance"), ("table", "Carrier table")])
    chargeback_table = StringField("Chargeback table", validators=[Optional(), Length(max=500)])
    deduction_pct = DecimalField("Agency deduction %", validators=[InputRequired(), NumberRange(0, 100)])
    payment_delay_days = IntegerField("Payment delay (days)", validators=[InputRequired(), NumberRange(0, 180)])


class StatusForm(FlaskForm):
    status = SelectField("New status", choices=POLICY_STATUSES)
    effective_date = DateField("Effective date", validators=[DataRequired()])
    reason_id = IdSelect("Reason")
    note = StringField("Note", validators=[Optional(), Length(max=255)])


class PaymentForm(FlaskForm):
    status = SelectField("Result", choices=[("paid", "Paid"), ("failed", "Failed"), ("reversed", "Reversed")])
    due_date = DateField("Due date", validators=[Optional()])
    paid_date = DateField("Paid / attempted date", validators=[DataRequired()])
    amount = MoneyField("Amount", validators=[InputRequired(), NumberRange(0, 1000000)])
    months = DecimalField("Months covered", validators=[Optional(), NumberRange(0, 24)])
    note = StringField("Note", validators=[Optional(), Length(max=255)])


class CommissionForm(FlaskForm):
    policy_id = IdSelect("Policy")
    txn_date = DateField("Deposit date", validators=[DataRequired()])
    kind = SelectField("Type", choices=COMMISSION_KINDS)
    amount = MoneyField("Amount", validators=[InputRequired(), NumberRange(-1000000, 1000000)])
    reference = StringField("Statement reference", validators=[Optional(), Length(max=80)])
    note = StringField("Note", validators=[Optional(), Length(max=255)])


class ChargebackForm(FlaskForm):
    policy_id = IdSelect("Policy")
    txn_date = DateField("Date", validators=[DataRequired()])
    kind = SelectField("Type", choices=[("chargeback", "Chargeback"), ("reversal", "Chargeback reversal")])
    amount = MoneyField("Amount", validators=[InputRequired(), NumberRange(0.01, 1000000)])
    reason_id = IdSelect("Reason")
    reference = StringField("Reference", validators=[Optional(), Length(max=80)])
    note = StringField("Note", validators=[Optional(), Length(max=255)])


class ScheduleForm(FlaskForm):
    name = StringField("Name", validators=[DataRequired(), Length(max=120)])
    carrier_id = SelectField("Carrier", coerce=opt_int, validate_choice=False, validators=[InputRequired()])
    product_id = IdSelect("Product (blank = all products)")
    contract = StringField("Producer contract / level", validators=[Optional(), Length(max=80)])
    fy_rate = DecimalField("First-year commission %", default=Decimal(100), validators=[InputRequired(), NumberRange(0, 300)])
    advance_pct = DecimalField("Advance %", default=Decimal(75), validators=[InputRequired(), NumberRange(0, 100)])
    advance_months = IntegerField("Advance months", default=9, validators=[InputRequired(), NumberRange(0, 24)])
    earning_months = IntegerField("Earning (vesting) months", default=12, validators=[InputRequired(), NumberRange(1, 24)])
    renewal_rate = DecimalField("Renewal %", default=Decimal(0), validators=[InputRequired(), NumberRange(0, 100)])
    renewal_years = IntegerField("Renewal years", default=0, validators=[InputRequired(), NumberRange(0, 30)])
    chargeback_months = IntegerField("Chargeback period (months)", default=12, validators=[InputRequired(), NumberRange(0, 36)])
    chargeback_method = SelectField("Chargeback method", choices=[("prorata", "Pro-rata unearned advance"), ("table", "Carrier table")])
    chargeback_table = StringField("Chargeback table (month:% pairs, e.g. 6:100, 9:50, 12:25)", validators=[Optional(), Length(max=500)])
    deduction_pct = DecimalField("Agency deduction %", default=Decimal(0), validators=[InputRequired(), NumberRange(0, 100)])
    payment_delay_days = IntegerField("Payment delay (days)", default=7, validators=[InputRequired(), NumberRange(0, 180)])
    effective_from = DateField("Effective from", validators=[Optional()])
    effective_to = DateField("Effective to", validators=[Optional()])
    active = BooleanField("Active", default=True)


class CarrierForm(FlaskForm):
    name = StringField("Carrier name", validators=[DataRequired(), Length(max=80)])
    notes = StringField("Notes", validators=[Optional(), Length(max=255)])


class ProductForm(FlaskForm):
    carrier_id = SelectField("Carrier", coerce=opt_int, validate_choice=False, validators=[InputRequired()])
    name = StringField("Product name", validators=[DataRequired(), Length(max=120)])
    category_id = IdSelect("Product category")
    commissionable_pct = DecimalField("Commissionable % of premium", default=Decimal(100), validators=[InputRequired(), NumberRange(0, 100)])


class ExpenseForm(FlaskForm):
    date = DateField("Date", validators=[DataRequired()])
    category_id = SelectField("Category", coerce=opt_int, validate_choice=False, validators=[InputRequired()])
    amount = MoneyField("Amount", validators=[InputRequired(), NumberRange(0.01, 1000000)])
    payee = StringField("Payee", validators=[Optional(), Length(max=120)])
    description = StringField("Description", validators=[Optional(), Length(max=255)])
    is_direct = BooleanField("Direct cost of a lead source / campaign / batch")
    lead_source_id = IdSelect("Lead source")
    campaign_id = IdSelect("Campaign")
    batch_id = IdSelect("Lead batch")
    carrier_id = IdSelect("Carrier")
    policy_id = IdSelect("Policy")
    territory_id = IdSelect("Territory")
    allocation = SelectField("Shared-cost allocation", choices=[("none", "Not allocated (general overhead)"),
                                                                ("leads", "Spread by lead count"),
                                                                ("hours", "Spread by working hours"),
                                                                ("policies", "Spread by paid policies")])


class TaskForm(FlaskForm):
    title = StringField("Task", validators=[DataRequired(), Length(max=160)])
    due_date = DateField("Due", validators=[DataRequired()])
    due_time = TimeField("Time", validators=[Optional()])
    priority = SelectField("Priority", coerce=int, choices=[(1, "High"), (2, "Normal"), (3, "Low")], default=2)
    lead_id = IdSelect("Lead / client")
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=2000)])


class BatchForm(FlaskForm):
    name = StringField("Batch name", validators=[DataRequired(), Length(max=80)])
    vendor_id = IdSelect("Vendor")
    source_id = IdSelect("Lead source")
    channel_id = IdSelect("Lead classification")
    purchase_date = DateField("Purchase date", validators=[DataRequired()])
    quantity = IntegerField("Quantity purchased", validators=[InputRequired(), NumberRange(0, 100000)])
    cost_per_lead = MoneyField("Cost per lead", validators=[Optional(), NumberRange(0, 10000)])
    total_cost = MoneyField("Total purchase cost (blank = qty × cost)", validators=[Optional(), NumberRange(0, 10000000)])
    credits = MoneyField("Replacement / refund credits", validators=[Optional(), NumberRange(0, 10000000)])
    exclusive = BooleanField("Exclusive", default=True)
    lead_age_days = IntegerField("Lead age (days)", validators=[Optional(), NumberRange(0, 20000)])
    solicitation_round = SelectField("Solicitation round", coerce=opt_int, validate_choice=False,
                                     choices=[("", "Unknown / n.a."), (1, "1st mailer"), (2, "2nd mailer (second chance)"),
                                              (3, "3rd mailer"), (4, "4th+ mailer")], validators=[Optional()])
    freshness = SelectField("Freshness", choices=[("", "—")] + FRESHNESS, validators=[Optional()])
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=2000)])


class CampaignForm(FlaskForm):
    name = StringField("Campaign name / ID", validators=[DataRequired(), Length(max=120)])
    source_id = IdSelect("Lead source")
    vendor_id = IdSelect("Lead vendor")
    start_date = DateField("Launch date", validators=[Optional()])
    end_date = DateField("End date", validators=[Optional()])
    is_mailer = BooleanField("Independent mailer campaign (I run the mailing)")
    territory_id = IdSelect("Geographic territory")
    mailing_vendor = StringField("Mailing vendor", validators=[Optional(), Length(max=120)])
    template = StringField("Mailer template", validators=[Optional(), Length(max=120)])
    response_end_date = DateField("Response collection ends", validators=[Optional()])
    notes = TextAreaField("Notes", validators=[Optional(), Length(max=2000)])


class RoundForm(FlaskForm):
    round_no = IntegerField("Solicitation round", default=1, validators=[InputRequired(), NumberRange(1, 12)])
    mail_date = DateField("Mail date", validators=[Optional()])
    mailers_sent = IntegerField("Mailers sent", validators=[Optional(), NumberRange(0, 10000000)])
    undeliverable = IntegerField("Undeliverable", validators=[Optional(), NumberRange(0, 10000000)])
    printing_cost = MoneyField("Printing", validators=[Optional(), NumberRange(0, 10000000)])
    postage_cost = MoneyField("Postage", validators=[Optional(), NumberRange(0, 10000000)])
    list_cost = MoneyField("Mailing list", validators=[Optional(), NumberRange(0, 10000000)])
    vendor_fees = MoneyField("Vendor fees", validators=[Optional(), NumberRange(0, 10000000)])
    response_end_date = DateField("Response period ends", validators=[Optional()])
    notes = StringField("Notes", validators=[Optional(), Length(max=255)])

    def validate_undeliverable(self, field):
        if field.data and self.mailers_sent.data is not None and field.data > self.mailers_sent.data:
            raise ValidationError("Can't exceed mailers sent.")


class TerritoryForm(FlaskForm):
    name = StringField("Territory name", validators=[DataRequired(), Length(max=80)])
    zips = TextAreaField("ZIP codes or 3-digit prefixes (comma-separated)", validators=[Optional(), Length(max=5000),
                         Regexp(r"^[\d,\s]*$", message="Digits and commas only")])
    notes = StringField("Notes", validators=[Optional(), Length(max=255)])


class ExperimentForm(FlaskForm):
    name = StringField("Experiment name", validators=[DataRequired(), Length(max=120)])
    hypothesis = TextAreaField("Hypothesis", validators=[Optional(), Length(max=2000)])
    start_date = DateField("Start date", validators=[DataRequired()])
    end_date = DateField("End date", validators=[Optional()])
    dimension = SelectField("Compare by", choices=[])
    arm_values = SelectMultipleField("Arms (choose 2+)", choices=[], validate_choice=False)
    budget = MoneyField("Acquisition budget", validators=[Optional(), NumberRange(0, 10000000)])
    target_sample = IntegerField("Target leads per arm", default=50, validators=[InputRequired(), NumberRange(5, 100000)])
    primary_metric = SelectField("Primary success metric", choices=[])
    secondary = SelectMultipleField("Secondary metrics", choices=[], validate_choice=False)
    status = SelectField("Status", choices=[("planned", "Planned"), ("running", "Running"), ("complete", "Complete")])
    results = TextAreaField("Results notes", validators=[Optional(), Length(max=5000)])
    conclusion = TextAreaField("Conclusion", validators=[Optional(), Length(max=5000)])
    decision = SelectField("Follow-up decision", choices=[("undecided", "Undecided"), ("scale", "Scale"),
                                                          ("maintain", "Maintain"), ("reduce", "Reduce"),
                                                          ("discontinue", "Discontinue")])


class ImportForm(FlaskForm):
    file = FileField("CSV file", validators=[FileRequired(), FileAllowed(["csv"], "CSV files only")])


class RestoreForm(FlaskForm):
    file = FileField("Backup file (.db)", validators=[FileRequired(), FileAllowed(["db", "sqlite", "sqlite3"], "SQLite backup only")])
    confirm = StringField("Type RESTORE to confirm", validators=[DataRequired()])

    def validate_confirm(self, field):
        if field.data.strip() != "RESTORE":
            raise ValidationError("Type RESTORE exactly.")


class SourceForm(FlaskForm):
    name = StringField("Name", validators=[DataRequired(), Length(max=80)])
    channel = SelectField("Medium", choices=CHANNELS)
    default_cost = MoneyField("Default cost per lead", validators=[Optional(), NumberRange(0, 10000)])


class SimpleNameForm(FlaskForm):
    name = StringField("Name", validators=[DataRequired(), Length(max=80)])

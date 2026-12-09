from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.osv import expression
from dateutil.relativedelta import relativedelta


IQAMA_REQUEST_TYPES = ("iqama_new", "iqama_renewal")
MEDICAL_INSURANCE_REQUEST_TYPES = ("medical_insurance_new", "medical_insurance_renewal")
DEPENDENT_FEE_REQUEST_TYPE = "dependent_fee"
HR_COMPLIANCE_REQUEST_TYPES = IQAMA_REQUEST_TYPES + MEDICAL_INSURANCE_REQUEST_TYPES
NEW_COMPLIANCE_REQUEST_TYPES = ("iqama_new", "medical_insurance_new")
COMPLIANCE_RENEWAL_REQUEST_TYPES = ("iqama_renewal", "medical_insurance_renewal")
SERVICE_PERIOD_REQUEST_TYPES = IQAMA_REQUEST_TYPES + MEDICAL_INSURANCE_REQUEST_TYPES
TICKET_REIMBURSEMENT_TYPE = "ticket"
SELF_COMPANY_REQUEST_TYPES = (
    "exit_reentry",
    DEPENDENT_FEE_REQUEST_TYPE,
) + COMPLIANCE_RENEWAL_REQUEST_TYPES
SAUDI_RESTRICTED_REQUEST_TYPES = ("exit_reentry",) + IQAMA_REQUEST_TYPES
SELF_PAYMENT_RESPONSIBILITY = "self"
COMPANY_PAYMENT_RESPONSIBILITY = "company"
EXIT_REENTRY_SINGLE_ENTRY = "single"
EXIT_REENTRY_MULTIPLE_ENTRY = "multiple"
ACCOUNTING_GROUP_XML_IDS = (
    "account.group_account_invoice",
    "account.group_account_user",
    "account.group_account_manager",
    "pr_account.custom_group_accounting_manager",
    "pr_account.custom_group_account_supervisor",
)
ACCOUNTING_EPR_RULE_BYPASS_MODES = ("read", "write")


def _open_attachment_preview_action(record, attachments, title=None):
    attachments = attachments.exists()
    if not attachments:
        raise UserError(_("No attachments found to preview."))
    if len(attachments) == 1:
        return attachments.action_preview_inline()

    tree_view = record.env.ref(
        "prt_report_attachment_preview.view_attachment_preview_tree",
        raise_if_not_found=False,
    )
    form_view = record.env.ref(
        "prt_report_attachment_preview.view_attachment_preview_form",
        raise_if_not_found=False,
    )
    views = []
    if tree_view:
        views.append((tree_view.id, "tree"))
    if form_view:
        views.append((form_view.id, "form"))
    action = {
        "type": "ir.actions.act_window",
        "name": title or _("Attachments"),
        "res_model": "ir.attachment",
        "view_mode": "tree,form",
        "domain": [("id", "in", attachments.ids)],
        "target": "current",
        "context": {
            "create": False,
            "delete": False,
        },
    }
    if views:
        action["views"] = views
    return action


def _get_budget_cost_centers(env, budget):
    """Return ordered unique cost centers from a budget's lines using sudo."""
    analytic_accounts = env["account.analytic.account"]
    if not budget:
        return analytic_accounts
    budget_lines = (
        budget.sudo()
        .crossovered_budget_line
        .filtered("analytic_account_id")
        .sorted(key=lambda line: line.id if isinstance(line.id, int) else 0)
    )
    ordered_ids = []
    seen_ids = set()
    for line in budget_lines:
        account_id = line.analytic_account_id.id
        if account_id and account_id not in seen_ids:
            seen_ids.add(account_id)
            ordered_ids.append(account_id)
    return analytic_accounts.browse(ordered_ids)


def _get_default_cost_center_for_budget(env, budget):
    """Return the first cost center configured on a budget, or an empty recordset."""
    return _get_budget_cost_centers(env, budget)[:1]


class PrEmployeeServiceRequest(models.Model):
    _name = "pr.employee.service.request"
    _description = "Employee Service Request"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"

    name = fields.Char(string="Request Number", default="New", readonly=True, copy=False, tracking=True)
    request_type = fields.Selection(
        [
            ("reimbursement", "Reimbursement"),
            ("exit_reentry", "Exit/Re-entry"),
            ("iqama_new", "New Iqama & Work Permit"),
            ("iqama_renewal", "Iqama & Work Permit Renewal"),
            ("medical_insurance_new", "New Medical Insurance"),
            ("medical_insurance_renewal", "Medical Insurance Renewal"),
            (DEPENDENT_FEE_REQUEST_TYPE, "Dependent Fee"),
        ],
        string="Request Type",
        required=True,
        default="reimbursement",
        tracking=True,
    )
    requested_by_id = fields.Many2one(
        "res.users",
        string="Requested By",
        default=lambda self: self.env.user,
        readonly=True,
        tracking=True,
    )
    employee_id = fields.Many2one(
        "hr.employee",
        string="Employee",
        default=lambda self: self._default_employee_id(),
        required=True,
        tracking=True,
    )
    department_id = fields.Many2one("hr.department", related="employee_id.department_id", store=True, readonly=True)
    employee_manager_user_id = fields.Many2one(
        "res.users",
        string="Employee Manager",
        compute="_compute_employee_manager_user_id",
        store=True,
        readonly=True,
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        default=lambda self: self.env.company,
        required=True,
        tracking=True,
    )
    currency_id = fields.Many2one("res.currency", related="company_id.currency_id", readonly=True)
    request_date = fields.Date(
        string="Request Date",
        default=fields.Date.context_today,
        required=True,
        tracking=True,
    )
    payment_responsibility = fields.Selection(
        [
            (COMPANY_PAYMENT_RESPONSIBILITY, "By Company"),
            (SELF_PAYMENT_RESPONSIBILITY, "Self"),
        ],
        string="Payment Responsibility",
        default=SELF_PAYMENT_RESPONSIBILITY,
        required=True,
        tracking=True,
        help="Self-paid requests do not create employee payment requests or accounting vouchers.",
    )
    exit_reentry_entry_type = fields.Selection(
        [
            (EXIT_REENTRY_SINGLE_ENTRY, "Single Entry"),
            (EXIT_REENTRY_MULTIPLE_ENTRY, "Multiple Entry"),
        ],
        string="Exit/Re-entry Type",
        default=EXIT_REENTRY_SINGLE_ENTRY,
        required=True,
        tracking=True,
        help="Multiple-entry Exit/Re-entry visas are always self-paid.",
    )
    exit_reentry_historical_company_paid = fields.Boolean(
        string="Already Taken on Company Expense",
        copy=False,
        tracking=True,
        help=(
            "Use this for old company-paid Exit/Re-entry visas that were already "
            "paid outside this workflow. It requires Dept. Manager, HR, and MD "
            "approval without Accounts/Finance or payment vouchers, and still "
            "consumes the company-paid entitlement."
        ),
    )
    contract_id = fields.Many2one(
        "hr.contract",
        string="Contract",
        readonly=True,
        copy=False,
        tracking=True,
    )
    contract_exit_reentry_benefit_type = fields.Selection(
        related="contract_id.exit_reentry_benefit_type",
        string="Contract Category",
        readonly=True,
    )
    exit_reentry_company_eligible = fields.Boolean(
        string="Company Exit/Re-entry Eligible",
        compute="_compute_exit_reentry_eligibility",
    )
    exit_reentry_eligibility_message = fields.Char(
        string="Eligibility Note",
        compute="_compute_exit_reentry_eligibility",
    )
    state = fields.Selection(
        [
            ("draft", "Draft"),
            ("employee_manager_approval", "Dept. Manager"),
            ("hr_supervisor_approval", "HR Supervisor"),
            ("hr_manager_approval", "HR Manager"),
            ("accounts_approval", "Accounts"),
            ("finance_approval", "Finance"),
            ("md_approval", "Managing Director"),
            ("payment_approval", "Voucher Requested"),
            ("paid", "Paid"),
            ("issued", "Issued"),
            ("rejected", "Rejected"),
            ("cancelled", "Cancelled"),
        ],
        string="Status",
        default="draft",
        tracking=True,
        copy=False,
    )

    reimbursement_type = fields.Selection(
        [
            ("fuel", "Fuel"),
            ("food", "Food"),
            ("business_trip", "Business Trip"),
            ("petty_cash", "Petty Cash"),
            ("ticket", "Ticket"),
            ("travel", "Travel"),
            ("medical", "Medical"),
            ("mobile", "Mobile/Internet"),
            ("office", "Office Expense"),
            ("government", "Government Fee"),
            ("other", "Other"),
        ],
        string="Reimbursement Category",
        default="fuel",
        tracking=True,
    )
    expense_date = fields.Date(string="Expense Date", tracking=True)
    requested_amount = fields.Monetary(
        string="Requested Amount",
        currency_field="currency_id",
        tracking=True,
    )
    approved_amount = fields.Monetary(
        string="Approved / Payable Amount",
        currency_field="currency_id",
        tracking=True,
    )
    payment_method = fields.Selection(
        [("bank", "Bank Transfer"), ("cash", "Cash")],
        string="Payment Method",
        default="bank",
        tracking=True,
    )
    payment_account_id = fields.Many2one(
        "account.account",
        string="Pay From Account",
        tracking=True,
        domain="[('account_type', 'in', ['asset_cash', 'asset_current'])]",
    )
    expense_bucket_id = fields.Many2one(
        "crossovered.budget",
        string="Budget",
        tracking=True,
        domain="[('state', 'in', ['validate', 'done']), ('pr_under_revision', '=', False)]",
        help="Approved backend budget to consume for this HR request.",
    )
    cost_center_id = fields.Many2one(
        "account.analytic.account",
        string="Cost Center",
        tracking=True,
        help="Cost center that will receive the BPV/CPV analytic distribution.",
    )
    allowed_cost_center_ids = fields.Many2many(
        "account.analytic.account",
        compute="_compute_allowed_cost_center_ids",
        compute_sudo=True,
        store=False,
    )
    expense_account_id = fields.Many2one(
        "account.account",
        string="Employee / Expense Account",
        tracking=True,
        domain="[('account_type', 'in', ['expense', 'expense_direct_cost', 'expense_depreciation', 'asset_current', 'liability_payable'])]",
    )
    payment_reference = fields.Char(string="Payment Reference", tracking=True)
    paid_date = fields.Date(string="Paid Date", tracking=True)
    attachment_ids = fields.Many2many(
        "ir.attachment",
        "pr_employee_service_request_attachment_rel",
        "request_id",
        "attachment_id",
        string="Receipts / Attachments",
    )
    attachment_count = fields.Integer(string="Attachments", compute="_compute_attachment_count")
    cash_payment_id = fields.Many2one(
        "pr.account.cash.payment",
        string="CPV",
        readonly=True,
        copy=False,
        tracking=True,
    )
    bank_payment_id = fields.Many2one(
        "pr.account.bank.payment",
        string="BPV",
        readonly=True,
        copy=False,
        tracking=True,
    )
    payment_request_id = fields.Many2one(
        "pr.employee.payment.request",
        string="Payment Request",
        readonly=True,
        copy=False,
        tracking=True,
    )
    payment_request_state = fields.Selection(
        [
            ("requested", "Requested"),
            ("voucher_created", "Voucher Created"),
            ("cancelled", "Cancelled"),
        ],
        string="Payment Request Status",
        compute="_compute_payment_request_state",
    )
    payment_voucher_state = fields.Selection(
        [
            ("draft", "Draft"),
            ("submit", "Submitted"),
            ("finance_approve", "Accounts Approval"),
            ("posted", "Posted"),
            ("reject", "Rejected"),
            ("cancel", "Cancelled"),
        ],
        string="Voucher Status",
        compute="_compute_payment_voucher_state",
    )

    destination_country_id = fields.Many2one("res.country", string="Destination Country", tracking=True)
    travel_date = fields.Date(string="Travel Date", tracking=True)
    return_date = fields.Date(string="Return Date", tracking=True)
    duration_days = fields.Integer(string="Duration (Days)", compute="_compute_duration_days", store=True)
    passport_no = fields.Char(string="Passport No.", tracking=True)
    iqama_no = fields.Char(string="Iqama No.", tracking=True)
    qiwa_renewal_reference = fields.Char(
        string="Qiwa Renewal Reference",
        tracking=True,
        copy=False,
        help="Reference number received from the Qiwa portal after renewing the Iqama.",
    )
    visa_number = fields.Char(string="Exit/Re-entry Visa No.", tracking=True)
    issue_date = fields.Date(string="Issue Date", tracking=True)
    visa_expiry_date = fields.Date(string="Visa Expiry Date", tracking=True)
    visa_fee = fields.Monetary(string="Visa Fee", currency_field="currency_id", tracking=True)
    service_from_date = fields.Date(string="From Date", tracking=True)
    service_to_date = fields.Date(string="To Date", tracking=True)
    service_expiry_date = fields.Date(string="Expiry Date", tracking=True)
    work_permit_expiry_date = fields.Date(string="Work Permit Expiry Date", tracking=True)
    place_of_issue = fields.Char(string="Place of Issue", tracking=True)
    insurance_company = fields.Char(string="Insurance Company", tracking=True)
    insurance_category = fields.Char(string="Insurance Category", tracking=True)
    iqama_profession = fields.Char(string="Iqama / Work Permit Profession", tracking=True)
    moi_fee_amount = fields.Monetary(
        string="MOI Fee",
        currency_field="currency_id",
        tracking=True,
        help="Ministry of Interior fee for the Iqama.",
    )
    mol_fee_amount = fields.Monetary(
        string="MOL Fee",
        currency_field="currency_id",
        tracking=True,
        help="Ministry of Labor fee for the work permit.",
    )
    iqama_id = fields.Many2one("hr.employee.iqama", string="Iqama", readonly=True, copy=False, tracking=True)
    iqama_line_id = fields.Many2one("hr.employee.iqama.line", string="Iqama Renewal Line", readonly=True, copy=False, tracking=True)
    insurance_id = fields.Many2one(
        "hr.employee.medical.insurance",
        string="Medical Insurance",
        readonly=True,
        copy=False,
        tracking=True,
    )
    insurance_line_id = fields.Many2one(
        "hr.employee.medical.insurance.line",
        string="Medical Insurance Line",
        readonly=True,
        copy=False,
        tracking=True,
    )
    dependent_relation_id = fields.Many2one(
        "hr.employee.dependent.relation",
        string="Beneficiary Relationship",
        tracking=True,
        help="Select Self, Wife,Child",
    )
    dependent_fee_duration = fields.Selection(
        [
            ("3", "3 Months"),
            ("6", "6 Months"),
            ("9", "9 Months"),
            ("12", "12 Months"),
        ],
        string="Duration",
        tracking=True,
        help="Optional coverage duration for a dependent fee request.",
    )
    work_permit_id = fields.Many2one("hr.work.permit", string="Work Permit", readonly=True, copy=False, tracking=True)

    reason = fields.Text(string="Reason / Notes", required=True, tracking=True)
    rejection_reason = fields.Text(string="Rejection Reason", readonly=True, tracking=True)

    hr_supervisor_approved_by_id = fields.Many2one("res.users", string="HR Supervisor Approved By", readonly=True, copy=False)
    hr_supervisor_approved_date = fields.Datetime(string="HR Supervisor Approved On", readonly=True, copy=False)
    employee_manager_approved_by_id = fields.Many2one("res.users", string="Manager Approved By", readonly=True, copy=False)
    employee_manager_approved_date = fields.Datetime(string="Manager Approved On", readonly=True, copy=False)
    hr_manager_approved_by_id = fields.Many2one("res.users", string="HR Manager Approved By", readonly=True, copy=False)
    hr_manager_approved_date = fields.Datetime(string="HR Manager Approved On", readonly=True, copy=False)
    accounts_approved_by_id = fields.Many2one("res.users", string="Accounts Approved By", readonly=True, copy=False)
    accounts_approved_date = fields.Datetime(string="Accounts Approved On", readonly=True, copy=False)
    md_approved_by_id = fields.Many2one("res.users", string="MD Approved By", readonly=True, copy=False)
    md_approved_date = fields.Datetime(string="MD Approved On", readonly=True, copy=False)
    finance_approved_by_id = fields.Many2one("res.users", string="Finance Approved By", readonly=True, copy=False)
    finance_approved_date = fields.Datetime(string="Finance Approved On", readonly=True, copy=False)

    is_employee_manager = fields.Boolean(compute="_compute_is_employee_manager")
    dashboard_approve_role = fields.Selection(
        [
            ("md", "MD"),
            ("finance", "Finance"),
            ("accounts", "Accounts"),
            ("hr_manager", "HR Manager"),
            ("hr_supervisor", "HR Supervisor"),
            ("employee_manager", "Dept. Manager"),
            ("none", "None"),
        ],
        string="Dashboard Approve Role",
        compute="_compute_dashboard_approve_role",
    )
    can_reject = fields.Boolean(compute="_compute_can_reject")
    can_reset_to_draft = fields.Boolean(compute="_compute_can_reset_or_cancel")
    can_cancel = fields.Boolean(compute="_compute_can_reset_or_cancel")
    is_current_user_service_request_approver = fields.Boolean(
        compute="_compute_is_current_user_service_request_approver",
        search="_search_is_current_user_service_request_approver",
    )
    is_current_user_financial_approver = fields.Boolean(
        compute="_compute_is_current_user_financial_approver",
        search="_search_is_current_user_financial_approver",
    )

    @api.model
    def _get_user_service_request_roles(self, user=None):
        """Determine all approval roles a user holds for employee service requests.
        Returns a set of role identifiers:
        - 'md': Managing Director / Admin
        - 'finance': Finance Manager
        - 'accounts': Accounts
        - 'hr_manager': HR Manager
        - 'hr_supervisor': HR Supervisor
        - 'employee_manager': Direct Employee Manager
        """
        if user is None:
            user = self.env.user
        elif isinstance(user, int):
            user = self.env["res.users"].browse(user)

        roles = set()

        # 1. MD
        if user.has_group("pr_hr.group_hr_md"):
            roles.add("md")

        # 2. Finance Manager
        is_finance_manager = user.has_group("pr_account.custom_group_accounting_manager")
        if is_finance_manager:
            roles.add("finance")

        # 3. Accounts (Accountant only; Accounting Manager implies account.group_account_manager)
        if not is_finance_manager and user.has_group("account.group_account_manager"):
            roles.add("accounts")

        # 4. HR Manager
        if user.has_group("pr_hr.group_hr_manager"):
            roles.add("hr_manager")

        # 5. HR Supervisor
        if (
            user.has_group("pr_hr.group_hr_supervisor")
        ):
            roles.add("hr_supervisor")

        # 6. Direct Employee Manager
        is_manager = (
            self.env["hr.employee"].sudo().search_count([("parent_id.user_id", "=", user.id)]) > 0
            or self.env["hr.employee"].sudo().search_count([("department_id.manager_id.user_id", "=", user.id)]) > 0
            or self.env["pr.employee.service.request"].sudo().search_count([
                ("state", "=", "employee_manager_approval"),
                ("employee_manager_user_id", "=", user.id),
            ]) > 0
        )
        if is_manager:
            roles.add("employee_manager")

        return roles

    @api.model
    def _get_user_primary_service_request_role(self, user=None):
        """Determine a user's single primary approval role using strict cascading priority:
        1. Managing Director (`md`): `pr_hr.group_hr_md` -> `md`
        2. Finance Manager (`finance`): `pr_account.custom_group_accounting_manager` -> `finance`
        3. Accounts (`accounts`): `account.group_account_manager` (and NOT finance) -> `accounts`
        4. HR Manager (`hr_manager`): `pr_hr.group_hr_manager` or `hr.group_hr_manager` -> `hr_manager`
        5. HR Supervisor (`hr_supervisor`): `pr_hr.group_hr_supervisor` or
           `pr_hr_recruitment_request.group_onboarding_supervisor` -> `hr_supervisor`
        6. Employee Manager (`employee_manager`): User manages at least one employee or has pending
           employee manager approvals -> `employee_manager`
        7. None: No approval role.
        """
        roles = self._get_user_service_request_roles(user)
        for candidate in ("md", "finance", "accounts", "hr_manager", "hr_supervisor", "employee_manager"):
            if candidate in roles:
                return candidate
        return None

    @api.depends(
        "state",
        "employee_manager_user_id",
        "payment_responsibility",
        "request_type",
        "exit_reentry_historical_company_paid",
    )
    @api.depends_context("uid")
    def _compute_is_current_user_service_request_approver(self):
        user = self.env.user
        roles = self._get_user_service_request_roles(user)
        for rec in self:
            is_approver = False
            if "md" in roles and rec.state == "md_approval":
                is_approver = True
            elif "finance" in roles and rec.state == "finance_approval" and not rec._is_non_financial_request():
                is_approver = True
            elif "accounts" in roles and rec.state == "accounts_approval" and not rec._is_non_financial_request():
                is_approver = True
            elif "hr_manager" in roles and rec.state == "hr_manager_approval":
                is_approver = True
            elif "hr_supervisor" in roles and rec.state == "hr_supervisor_approval":
                is_approver = True
            elif (
                "employee_manager" in roles
                and rec.state == "employee_manager_approval"
                and rec.employee_manager_user_id == user
            ):
                is_approver = True

            rec.is_current_user_service_request_approver = is_approver

    @api.model
    def _search_is_current_user_service_request_approver(self, operator, value):
        if operator not in ("=", "!="):
            raise NotImplementedError(
                "Employee service request approver search only supports '=' and '!='."
            )

        user = self.env.user
        roles = self._get_user_service_request_roles(user)

        domain_list = []
        if "md" in roles:
            domain_list.append([("state", "=", "md_approval")])
        if "finance" in roles:
            domain_list.append([
                ("state", "=", "finance_approval"),
                ("payment_responsibility", "!=", "self"),
                ("exit_reentry_historical_company_paid", "=", False),
            ])
        if "accounts" in roles:
            domain_list.append([
                ("state", "=", "accounts_approval"),
                ("payment_responsibility", "!=", "self"),
                ("exit_reentry_historical_company_paid", "=", False),
            ])
        if "hr_manager" in roles:
            domain_list.append([("state", "=", "hr_manager_approval")])
        if "hr_supervisor" in roles:
            domain_list.append([("state", "=", "hr_supervisor_approval")])
        if "employee_manager" in roles:
            domain_list.append([
                ("state", "=", "employee_manager_approval"),
                ("employee_manager_user_id", "=", user.id),
            ])

        if domain_list:
            approver_domain = expression.OR(domain_list)
        else:
            approver_domain = [("id", "=", 0)]

        positive_search = (operator == "=" and bool(value)) or (
            operator == "!=" and not bool(value)
        )
        return approver_domain if positive_search else expression.distribute_not([expression.NOT_OPERATOR] + expression.normalize_domain(approver_domain))

    @api.depends(
        "state",
        "payment_responsibility",
        "request_type",
        "exit_reentry_historical_company_paid",
    )
    @api.depends_context("uid")
    def _compute_is_current_user_financial_approver(self):
        user = self.env.user
        roles = self._get_user_service_request_roles(user)
        for rec in self:
            if not rec._is_non_financial_request():
                is_fin_approver = False
                if "accounts" in roles and rec.state == "accounts_approval":
                    is_fin_approver = True
                elif "finance" in roles and rec.state == "finance_approval":
                    is_fin_approver = True
                rec.is_current_user_financial_approver = is_fin_approver
            else:
                rec.is_current_user_financial_approver = False

    @api.model
    def _search_is_current_user_financial_approver(self, operator, value):
        if operator not in ("=", "!="):
            raise NotImplementedError(
                "Employee service request financial approver search only supports '=' and '!='."
            )

        user = self.env.user
        roles = self._get_user_service_request_roles(user)

        domain_list = []
        if "accounts" in roles:
            domain_list.append([
                ("state", "=", "accounts_approval"),
                ("payment_responsibility", "!=", "self"),
                ("exit_reentry_historical_company_paid", "=", False),
            ])
        if "finance" in roles:
            domain_list.append([
                ("state", "=", "finance_approval"),
                ("payment_responsibility", "!=", "self"),
                ("exit_reentry_historical_company_paid", "=", False),
            ])

        if domain_list:
            approver_domain = expression.OR(domain_list)
        else:
            approver_domain = [("id", "=", 0)]

        positive_search = (operator == "=" and bool(value)) or (
            operator == "!=" and not bool(value)
        )
        return approver_domain if positive_search else expression.distribute_not([expression.NOT_OPERATOR] + expression.normalize_domain(approver_domain))

    @api.model
    def _default_employee_id(self):
        employee = self.env["hr.employee"].sudo().search([
            ("user_id", "=", self.env.uid),
            "|",
            ("company_id", "=", False),
            ("company_id", "=", self.env.company.id),
        ], limit=1)
        return employee.id if employee else False

    @api.depends("employee_id", "employee_id.parent_id", "employee_id.department_id.manager_id")
    def _compute_employee_manager_user_id(self):
        for rec in self:
            manager = rec.employee_id.parent_id
            if not manager and rec.employee_id.department_id:
                manager = rec.employee_id.department_id.manager_id
            if manager == rec.employee_id:
                manager = rec.employee_id.department_id.parent_id.manager_id if rec.employee_id.department_id.parent_id else False
            rec.employee_manager_user_id = manager.user_id if manager and manager.user_id else False

    @api.depends("attachment_ids")
    def _compute_attachment_count(self):
        for rec in self:
            rec.attachment_count = len(rec._get_supporting_attachments())

    def _get_supporting_attachments(self):
        self.ensure_one()
        chatter_attachments = self.env["ir.attachment"].sudo().search([
            ("res_model", "=", self._name),
            ("res_id", "=", self.id),
        ])
        return self.attachment_ids.sudo() | chatter_attachments

    def action_view_attachments(self):
        self.ensure_one()
        return _open_attachment_preview_action(
            self,
            self._get_supporting_attachments(),
            _("Attachments - %s") % self.display_name,
        )

    @api.depends("cash_payment_id.state", "bank_payment_id.state")
    def _compute_payment_voucher_state(self):
        for rec in self:
            voucher = rec.cash_payment_id or rec.bank_payment_id
            rec.payment_voucher_state = voucher.state if voucher else False

    @api.depends("payment_request_id.state")
    def _compute_payment_request_state(self):
        for rec in self:
            rec.payment_request_state = rec.payment_request_id.state if rec.payment_request_id else False

    @api.depends("travel_date", "return_date")
    def _compute_duration_days(self):
        for rec in self:
            if rec.travel_date and rec.return_date and rec.return_date >= rec.travel_date:
                rec.duration_days = (rec.return_date - rec.travel_date).days + 1
            else:
                rec.duration_days = 0

    @api.depends(
        "employee_id",
        "request_type",
        "request_date",
        "travel_date",
        "contract_id",
        "exit_reentry_entry_type",
        "exit_reentry_historical_company_paid",
    )
    def _compute_exit_reentry_eligibility(self):
        for rec in self:
            if rec.request_type != "exit_reentry" or not rec.employee_id:
                rec.exit_reentry_company_eligible = False
                rec.exit_reentry_eligibility_message = False
                continue
            if rec._is_saudi_restricted_request():
                rec.exit_reentry_company_eligible = False
                rec.exit_reentry_eligibility_message = _(
                    "Saudi employees do not require Exit/Re-entry requests."
                )
                continue
            if rec.exit_reentry_entry_type == EXIT_REENTRY_MULTIPLE_ENTRY:
                rec.exit_reentry_company_eligible = False
                rec.exit_reentry_eligibility_message = _(
                    "Multiple-entry Exit/Re-entry visas must be Self-paid."
                )
                continue
            if rec.exit_reentry_historical_company_paid:
                rec.exit_reentry_company_eligible = False
                rec.exit_reentry_eligibility_message = _(
                    "This record is for already availed exit re-entry service provided by company in current contract period."
                )
                continue
            eligible, message, _contract = rec._get_exit_reentry_company_eligibility()
            rec.exit_reentry_company_eligible = eligible
            rec.exit_reentry_eligibility_message = message

    @api.depends("employee_manager_user_id")
    def _compute_is_employee_manager(self):
        user = self.env.user
        for rec in self:
            rec.is_employee_manager = (rec.employee_manager_user_id == user)

    @api.depends(
        "state",
        "employee_manager_user_id",
        "payment_responsibility",
        "request_type",
        "exit_reentry_historical_company_paid",
    )
    @api.depends_context("uid", "from_approval_dashboard")
    def _compute_dashboard_approve_role(self):
        if not self.env.context.get("from_approval_dashboard"):
            for rec in self:
                rec.dashboard_approve_role = False
            return

        user = self.env.user
        is_md = user.has_group("pr_hr.group_hr_md")
        is_finance = user.has_group("pr_account.custom_group_accounting_manager")
        is_accounts = (
            user.has_group("account.group_account_manager")
            and not is_finance
        )
        is_hr_manager = user.has_group("pr_hr.group_hr_manager")
        is_hr_supervisor = user.has_group("pr_hr.group_hr_supervisor")

        for rec in self:
            is_non_financial = rec._is_non_financial_request()
            role = "none"

            # Determine if the user holds continuous rights to skip to MD or Finance.
            # From accounts_approval, skipping to MD requires holding both Accounts and Finance.
            # Prior to accounts_approval, skipping over Accounts requires holding Accounts.
            can_skip_to_md_from_accounts = is_non_financial or (is_accounts and is_finance)
            can_skip_over_accounts = is_non_financial or is_accounts

            if is_md and rec.state in (
                "employee_manager_approval",
                "hr_supervisor_approval",
                "hr_manager_approval",
                "accounts_approval",
                "finance_approval",
                "md_approval",
            ) and (
                rec.state == "md_approval"
                or (rec.state == "finance_approval" and (is_finance or is_non_financial))
                or (rec.state == "accounts_approval" and can_skip_to_md_from_accounts)
                or (rec.state in ("employee_manager_approval", "hr_supervisor_approval", "hr_manager_approval") and can_skip_over_accounts)
            ):
                if rec.state == "hr_supervisor_approval" and is_hr_supervisor:
                    role = "hr_supervisor"
                elif rec.state == "hr_manager_approval" and is_hr_manager:
                    role = "hr_manager"
                elif rec.state == "employee_manager_approval" and rec.employee_manager_user_id == user:
                    role = "employee_manager"
                else:
                    role = "md"
            elif (
                is_finance
                and not is_non_financial
                and rec.state in (
                    "employee_manager_approval",
                    "hr_supervisor_approval",
                    "hr_manager_approval",
                    "accounts_approval",
                    "finance_approval",
                )
                and (rec.state == "finance_approval" or is_accounts)
            ):
                if rec.state == "hr_supervisor_approval" and is_hr_supervisor:
                    role = "hr_supervisor"
                elif rec.state == "hr_manager_approval" and is_hr_manager:
                    role = "hr_manager"
                elif rec.state == "employee_manager_approval" and rec.employee_manager_user_id == user:
                    role = "employee_manager"
                else:
                    role = "finance"
            elif (
                is_accounts
                and not is_non_financial
                and rec.state in (
                    "employee_manager_approval",
                    "hr_supervisor_approval",
                    "hr_manager_approval",
                    "accounts_approval",
                )
            ):
                if rec.state == "hr_supervisor_approval" and is_hr_supervisor:
                    role = "hr_supervisor"
                elif rec.state == "hr_manager_approval" and is_hr_manager:
                    role = "hr_manager"
                elif rec.state == "employee_manager_approval" and rec.employee_manager_user_id == user:
                    role = "employee_manager"
                else:
                    role = "accounts"
            elif is_hr_manager and rec.state in (
                "employee_manager_approval",
                "hr_supervisor_approval",
                "hr_manager_approval",
            ):
                if rec.state == "hr_supervisor_approval" and is_hr_supervisor:
                    role = "hr_supervisor"
                elif rec.state == "employee_manager_approval" and rec.employee_manager_user_id == user:
                    role = "employee_manager"
                else:
                    role = "hr_manager"
            elif is_hr_supervisor and rec.state in (
                "employee_manager_approval",
                "hr_supervisor_approval",
            ):
                if rec.state == "employee_manager_approval" and rec.employee_manager_user_id == user:
                    role = "employee_manager"
                else:
                    role = "hr_supervisor"
            elif (
                rec.employee_manager_user_id == user
                and rec.state == "employee_manager_approval"
            ):
                role = "employee_manager"
            rec.dashboard_approve_role = role

    @api.depends(
        "state",
        "employee_manager_user_id",
        "payment_responsibility",
        "request_type",
        "exit_reentry_historical_company_paid",
    )
    @api.depends_context("uid")
    def _compute_can_reject(self):
        user = self.env.user

        is_md = user.has_group("pr_hr.group_hr_md")
        is_finance = user.has_group("pr_account.custom_group_accounting_manager")
        is_accounts = (
            user.has_group("account.group_account_manager")
            and not user.has_group("pr_account.custom_group_accounting_manager")
        )
        is_hr_manager = user.has_group("pr_hr.group_hr_manager")
        is_hr_supervisor = user.has_group("pr_hr.group_hr_supervisor")
        approval_states = (
            "employee_manager_approval",
            "hr_supervisor_approval",
            "hr_manager_approval",
            "accounts_approval",
            "finance_approval",
            "md_approval",
        )
        for rec in self:
            if rec.state not in approval_states:
                rec.can_reject = False
                continue
            is_non_financial = rec._is_non_financial_request()
            if is_md:
                rec.can_reject = True
            elif is_finance and not is_non_financial and rec.state in ("employee_manager_approval", "hr_supervisor_approval", "hr_manager_approval", "accounts_approval", "finance_approval"):
                rec.can_reject = True
            elif is_accounts and not is_non_financial and rec.state in ("employee_manager_approval", "hr_supervisor_approval", "hr_manager_approval", "accounts_approval"):
                rec.can_reject = True
            elif is_hr_manager and rec.state in ("employee_manager_approval", "hr_supervisor_approval", "hr_manager_approval"):
                rec.can_reject = True
            elif is_hr_supervisor and rec.state in ("employee_manager_approval", "hr_supervisor_approval"):
                rec.can_reject = True
            elif rec.employee_manager_user_id == user and rec.state == "employee_manager_approval":
                rec.can_reject = True
            else:
                rec.can_reject = False

    @api.depends(
        "state",
        "requested_by_id",
        "employee_id.user_id",
        "cash_payment_id.state",
        "bank_payment_id.state",
    )
    def _compute_can_reset_or_cancel(self):
        user = self.env.user

        is_hr_manager = user.has_group("pr_hr.group_hr_manager")
        approval_states = (
            "employee_manager_approval",
            "hr_supervisor_approval",
            "hr_manager_approval",
            "accounts_approval",
            "finance_approval",
            "md_approval",
        )
        for rec in self:
            is_owner = (rec.requested_by_id == user or rec.employee_id.user_id == user)
            can_manage = is_owner or is_hr_manager
            payment_is_final = rec._has_posted_payment_artifacts() if can_manage else True
            rec.can_reset_to_draft = (
                can_manage
                and not payment_is_final
                and rec.state in approval_states + ("payment_approval", "rejected", "cancelled")
            )
            rec.can_cancel = (
                can_manage
                and not payment_is_final
                and rec.state in ("draft",) + approval_states + ("payment_approval", "rejected")
            )

    def _check_approval_permission(self, role):
        self.ensure_one()
        user = self.env.user
        if role == "employee_manager":
            return self.employee_manager_user_id == user
        if role == "hr_supervisor":
            return user.has_group("pr_hr.group_hr_supervisor")
        if role == "hr_manager":
            return user.has_group("pr_hr.group_hr_manager")
        if role == "accounts":
            return (
                user.has_group("account.group_account_manager")
                and not user.has_group("pr_account.custom_group_accounting_manager")
            )
        if role == "finance":
            return user.has_group("pr_account.custom_group_accounting_manager")
        if role == "md":
            return user.has_group("pr_hr.group_hr_md")
        if role == "hr_or_manager":
            return (
                user.has_group("pr_hr.group_hr_supervisor")
                or user.has_group("pr_hr.group_hr_manager")
            )
        if role == "accounting":
            return any(user.has_group(xmlid) for xmlid in ACCOUNTING_GROUP_XML_IDS)
        return False

    @api.depends(
        "expense_bucket_id",
        "expense_bucket_id.crossovered_budget_line",
        "expense_bucket_id.crossovered_budget_line.analytic_account_id",
    )
    def _compute_allowed_cost_center_ids(self):
        for rec in self:
            rec.allowed_cost_center_ids = _get_budget_cost_centers(
                self.env, rec.expense_bucket_id
            )

    def onchange(self, values, field_names, fields_spec):
        # Track the user-edited fields from this UI onchange cycle so secondary
        # onchange passes do not treat employee-defaulted budgets as direct budget edits.
        return super(
            PrEmployeeServiceRequest,
            self.with_context(
                pr_service_request_onchange_fields=tuple(field_names or ())
            ),
        ).onchange(values, field_names, fields_spec)

    @api.onchange("employee_id", "payment_method")
    def _onchange_employee_or_payment_method(self):
        for rec in self:
            if rec.employee_id:
                rec.company_id = rec.employee_id.company_id or self.env.company
                rec.passport_no = rec.employee_id.passport_id or rec.passport_no
                rec.iqama_no = rec.employee_id.identification_id or rec.iqama_no
                current_contract = rec._get_current_contract()
                if current_contract:
                    rec.contract_id = current_contract.id
                if not rec.cost_center_id and not rec.expense_bucket_id:
                    rec.cost_center_id = rec._get_default_hr_cost_center()
                if rec.cost_center_id and not rec.expense_bucket_id:
                    rec.expense_bucket_id = rec._get_default_hr_budget(rec.cost_center_id)
                employee_account = rec._get_employee_account()
                if employee_account and not rec.expense_account_id:
                    rec.expense_account_id = employee_account
            if not rec.payment_account_id:
                rec.payment_account_id = rec._get_default_payment_account()

    @api.onchange("expense_bucket_id")
    def _onchange_expense_bucket_id(self):
        changed_fields = self.env.context.get("pr_service_request_onchange_fields")
        is_direct_budget_edit = (
            changed_fields is None or "expense_bucket_id" in changed_fields
        )
        for rec in self:
            if is_direct_budget_edit:
                rec.cost_center_id = _get_default_cost_center_for_budget(
                    self.env, rec.expense_bucket_id
                )
            elif rec.expense_bucket_id and (
                not rec.cost_center_id
                or rec.cost_center_id not in rec.allowed_cost_center_ids
            ):
                rec.cost_center_id = _get_default_cost_center_for_budget(
                    self.env, rec.expense_bucket_id
                )

    @api.onchange("cost_center_id")
    def _onchange_cost_center_id(self):
        for rec in self:
            if rec.cost_center_id and not rec.expense_bucket_id:
                rec.expense_bucket_id = rec._get_default_hr_budget(rec.cost_center_id)

    @api.onchange(
        "request_type",
        "payment_responsibility",
        "employee_id",
        "travel_date",
        "request_date",
        "exit_reentry_entry_type",
        "exit_reentry_historical_company_paid",
    )
    def _onchange_payment_responsibility_eligibility(self):
        for rec in self:
            if rec.request_type not in SELF_COMPANY_REQUEST_TYPES:
                rec.payment_responsibility = COMPANY_PAYMENT_RESPONSIBILITY
                rec.exit_reentry_historical_company_paid = False
                continue
            current_contract = rec._get_current_contract()
            if current_contract:
                rec.contract_id = current_contract.id
            if rec.request_type != "exit_reentry":
                rec.exit_reentry_historical_company_paid = False
                continue
            if rec.exit_reentry_entry_type == EXIT_REENTRY_MULTIPLE_ENTRY:
                rec.payment_responsibility = SELF_PAYMENT_RESPONSIBILITY
                rec.exit_reentry_historical_company_paid = False
                rec.approved_amount = 0.0
                return {
                    "warning": {
                        "title": _("Multiple-entry is Self-paid"),
                        "message": _("Multiple-entry Exit/Re-entry visas cannot be charged to the company."),
                    }
                }
            if rec.exit_reentry_historical_company_paid:
                rec.exit_reentry_entry_type = EXIT_REENTRY_SINGLE_ENTRY
                rec.payment_responsibility = COMPANY_PAYMENT_RESPONSIBILITY
                rec.approved_amount = 0.0
                continue
            if rec.payment_responsibility != COMPANY_PAYMENT_RESPONSIBILITY:
                continue
            eligible, message, _contract = rec._get_exit_reentry_company_eligibility()
            if not eligible:
                rec.payment_responsibility = SELF_PAYMENT_RESPONSIBILITY
                return {
                    "warning": {
                        "title": _("Company-paid Exit/Re-entry is not eligible"),
                        "message": message,
                    }
                }

    @api.onchange(
        "requested_amount",
        "visa_fee",
        "moi_fee_amount",
        "mol_fee_amount",
        "request_type",
        "payment_responsibility",
        "exit_reentry_historical_company_paid",
    )
    def _onchange_amounts(self):
        for rec in self:
            if rec._is_non_financial_request() or rec._is_historical_company_paid_exit_reentry():
                rec.approved_amount = 0.0
                if rec.request_type in IQAMA_REQUEST_TYPES:
                    rec.requested_amount = rec.moi_fee_amount + rec.mol_fee_amount
                continue
            if rec.request_type in IQAMA_REQUEST_TYPES:
                rec.requested_amount = rec.moi_fee_amount + rec.mol_fee_amount
                rec.approved_amount = rec.requested_amount
            elif not rec.approved_amount:
                rec.approved_amount = rec._get_payment_amount()

    @api.onchange("request_type", "employee_id")
    def _onchange_compliance_request_defaults(self):
        for rec in self:
            if not rec.employee_id:
                continue
            if rec._is_saudi_restricted_request():
                return {
                    "warning": {
                        "title": _("Not required for Saudi employees"),
                        "message": _(
                            "Saudi employees do not require Iqama/Work Permit or Exit/Re-entry requests."
                        ),
                    }
                }
            if rec.request_type not in SELF_COMPANY_REQUEST_TYPES:
                rec.payment_responsibility = COMPANY_PAYMENT_RESPONSIBILITY
            if rec.request_type != "exit_reentry":
                rec.exit_reentry_historical_company_paid = False
                rec.exit_reentry_entry_type = EXIT_REENTRY_SINGLE_ENTRY
            elif not rec.exit_reentry_entry_type:
                rec.exit_reentry_entry_type = EXIT_REENTRY_SINGLE_ENTRY
            rec.passport_no = rec.employee_id.passport_id or rec.passport_no
            rec.iqama_no = rec.employee_id.identification_id or rec.iqama_no
            if rec.request_type in IQAMA_REQUEST_TYPES:
                rec.iqama_id = False
                rec.iqama_line_id = False
                rec.work_permit_id = False
            if rec.request_type in MEDICAL_INSURANCE_REQUEST_TYPES:
                rec.insurance_id = False
                rec.insurance_line_id = False

            if rec.request_type == "iqama_renewal":
                iqama = rec._find_employee_iqama()
                if iqama:
                    rec.iqama_id = iqama.id
                    rec.iqama_no = iqama.identification_id or rec.iqama_no
                    rec.place_of_issue = iqama.place_of_issue or rec.place_of_issue
                    rec.service_from_date = rec._next_service_from_date(iqama.iqama_line_ids)
                    rec.service_expiry_date = iqama.expiry_date or rec.service_expiry_date
                work_permit = rec._find_employee_work_permit()
                if work_permit:
                    rec.work_permit_id = work_permit.id
                    rec.visa_number = work_permit.visa_number or rec.visa_number
                    rec.iqama_profession = work_permit.iqama_profession or rec.iqama_profession
                    rec.work_permit_expiry_date = (
                        work_permit.work_permit_expiry_date
                        or rec.work_permit_expiry_date
                    )
                rec.issue_date = rec.service_from_date or rec.issue_date
                rec.iqama_profession = rec.iqama_profession or rec.employee_id.job_id.name
            elif rec.request_type == "iqama_new":
                rec.iqama_profession = rec.iqama_profession or rec.employee_id.job_id.name
            elif rec.request_type == "medical_insurance_renewal":
                insurance = rec._find_employee_insurance()
                if insurance:
                    rec.insurance_id = insurance.id
                    rec.iqama_no = insurance.identification_id or rec.iqama_no
                    rec.insurance_company = insurance.insurance_company or rec.insurance_company
                    rec.insurance_category = insurance.insurance_category or rec.insurance_category
                    rec.service_from_date = rec._next_service_from_date(insurance.insurance_line_ids)
                    rec.service_expiry_date = insurance.expiry_date or rec.service_expiry_date

    @api.onchange("service_to_date")
    def _onchange_service_to_date(self):
        for rec in self:
            if rec.service_to_date:
                rec.service_expiry_date = rec.service_to_date

    @api.constrains(
        "request_type",
        "employee_id",
        "dependent_relation_id",
        "requested_amount",
        "payment_responsibility",
        "exit_reentry_entry_type",
        "exit_reentry_historical_company_paid",
        "moi_fee_amount",
        "mol_fee_amount",
        "travel_date",
        "return_date",
        "service_from_date",
        "service_to_date",
    )
    def _check_request_values(self):
        for rec in self:
            if rec._is_saudi_restricted_request():
                raise ValidationError(_(
                    "Saudi employees do not require Iqama/Work Permit or Exit/Re-entry requests."
                ))
            if rec.request_type == "reimbursement" and rec.requested_amount <= 0.0:
                raise ValidationError(_("Requested Amount must be greater than zero for reimbursement requests."))
            if rec.request_type == DEPENDENT_FEE_REQUEST_TYPE:
                if rec.requested_amount <= 0.0:
                    raise ValidationError(_("Requested Amount must be greater than zero for dependent fee requests."))
            if rec.request_type in IQAMA_REQUEST_TYPES and (
                rec.moi_fee_amount < 0.0 or rec.mol_fee_amount < 0.0
            ):
                raise ValidationError(_("MOI and MOL fees cannot be negative."))
            if (
                rec._get_requested_compliance_amount() <= 0.0
                and rec.request_type in HR_COMPLIANCE_REQUEST_TYPES
                and not rec._is_self_paid_request()
            ):
                if rec.request_type in COMPLIANCE_RENEWAL_REQUEST_TYPES:
                    raise ValidationError(_("Requested Amount must be greater than zero for renewal requests."))
                raise ValidationError(_("Requested Amount must be greater than zero for new compliance requests."))
            if rec.request_type == "exit_reentry":
                if rec.exit_reentry_entry_type == EXIT_REENTRY_MULTIPLE_ENTRY:
                    if rec.payment_responsibility != SELF_PAYMENT_RESPONSIBILITY:
                        raise ValidationError(_("Multiple-entry Exit/Re-entry visas must be Self-paid."))
                    if rec.exit_reentry_historical_company_paid:
                        raise ValidationError(_("Historical company-paid Exit/Re-entry records must be single-entry."))
                if rec.exit_reentry_historical_company_paid:
                    if rec.payment_responsibility != COMPANY_PAYMENT_RESPONSIBILITY:
                        raise ValidationError(_("Historical Exit/Re-entry records are only for company-paid visas."))
                    if rec.exit_reentry_entry_type != EXIT_REENTRY_SINGLE_ENTRY:
                        raise ValidationError(_("Historical company-paid Exit/Re-entry records must be single-entry."))
            if rec.request_type == "exit_reentry" and rec.travel_date and rec.return_date:
                if rec.return_date < rec.travel_date:
                    raise ValidationError(_("Return Date cannot be before Travel Date."))
            if rec.request_type in SERVICE_PERIOD_REQUEST_TYPES and rec.service_from_date and rec.service_to_date:
                if rec.service_to_date < rec.service_from_date:
                    raise ValidationError(_("To Date cannot be before From Date."))

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        request_type = (
            values.get("request_type")
            or self.env.context.get("default_request_type")
            or "reimbursement"
        )
        if (
            request_type not in SELF_COMPANY_REQUEST_TYPES
            and "payment_responsibility" in fields_list
        ):
            values["payment_responsibility"] = COMPANY_PAYMENT_RESPONSIBILITY
        return values

    @api.model
    def _normalize_exit_reentry_create_vals(self, vals):
        vals = dict(vals)
        request_type = (
            vals.get("request_type")
            or self.env.context.get("default_request_type")
            or "reimbursement"
        )
        if request_type in IQAMA_REQUEST_TYPES:
            vals["requested_amount"] = (
                (vals.get("moi_fee_amount") or 0.0)
                + (vals.get("mol_fee_amount") or 0.0)
            )
        if request_type not in SELF_COMPANY_REQUEST_TYPES:
            vals["payment_responsibility"] = COMPANY_PAYMENT_RESPONSIBILITY
            vals["exit_reentry_historical_company_paid"] = False
            return vals
        if request_type == "exit_reentry":
            entry_type = vals.get("exit_reentry_entry_type") or EXIT_REENTRY_SINGLE_ENTRY
            if entry_type == EXIT_REENTRY_MULTIPLE_ENTRY:
                vals["payment_responsibility"] = SELF_PAYMENT_RESPONSIBILITY
                vals["exit_reentry_historical_company_paid"] = False
                vals["approved_amount"] = 0.0
            elif vals.get("exit_reentry_historical_company_paid"):
                vals["exit_reentry_entry_type"] = EXIT_REENTRY_SINGLE_ENTRY
                vals["payment_responsibility"] = COMPANY_PAYMENT_RESPONSIBILITY
                vals["approved_amount"] = 0.0
        elif request_type:
            vals["exit_reentry_historical_company_paid"] = False
        return vals

    def _normalize_exit_reentry_write_vals(self, vals):
        self.ensure_one()
        vals = dict(vals)
        request_type = vals.get("request_type", self.request_type)
        if request_type in IQAMA_REQUEST_TYPES and (
            "request_type" in vals
            or "moi_fee_amount" in vals
            or "mol_fee_amount" in vals
        ):
            moi_fee = vals.get("moi_fee_amount", self.moi_fee_amount) or 0.0
            mol_fee = vals.get("mol_fee_amount", self.mol_fee_amount) or 0.0
            vals["requested_amount"] = moi_fee + mol_fee
        if request_type not in SELF_COMPANY_REQUEST_TYPES:
            vals["payment_responsibility"] = COMPANY_PAYMENT_RESPONSIBILITY
            vals["exit_reentry_historical_company_paid"] = False
            return vals
        if request_type != "exit_reentry":
            if "request_type" in vals:
                vals["exit_reentry_historical_company_paid"] = False
            return vals

        entry_type = vals.get(
            "exit_reentry_entry_type",
            self.exit_reentry_entry_type or EXIT_REENTRY_SINGLE_ENTRY,
        )
        historical = vals.get(
            "exit_reentry_historical_company_paid",
            self.exit_reentry_historical_company_paid,
        )
        if entry_type == EXIT_REENTRY_MULTIPLE_ENTRY:
            vals["payment_responsibility"] = SELF_PAYMENT_RESPONSIBILITY
            vals["exit_reentry_historical_company_paid"] = False
            vals["approved_amount"] = 0.0
        elif historical:
            vals["exit_reentry_entry_type"] = EXIT_REENTRY_SINGLE_ENTRY
            vals["payment_responsibility"] = COMPANY_PAYMENT_RESPONSIBILITY
            vals["approved_amount"] = 0.0
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [self._normalize_exit_reentry_create_vals(vals) for vals in vals_list]
        records = super().create(vals_list)
        for rec in records:
            if rec.name in (False, "New", _("New")):
                rec.name = self.env["ir.sequence"].next_by_code("pr.employee.service.request") or _("New")
            if not rec.passport_no:
                rec.passport_no = rec.employee_id.passport_id or False
            if not rec.iqama_no:
                rec.iqama_no = rec.employee_id.identification_id or False
            updates = {}
            current_contract = rec._get_current_contract()
            if current_contract and not rec.contract_id:
                updates["contract_id"] = current_contract.id
            if not rec.cost_center_id:
                cost_center = rec._get_default_hr_cost_center()
                if cost_center:
                    updates["cost_center_id"] = cost_center.id
            if not rec.expense_bucket_id:
                cost_center = rec.cost_center_id or self.env["account.analytic.account"].browse(updates.get("cost_center_id"))
                budget = rec._get_default_hr_budget(cost_center)
                if budget:
                    updates["expense_bucket_id"] = budget.id
            if not rec.expense_account_id:
                employee_account = rec._get_employee_account()
                if employee_account:
                    updates["expense_account_id"] = employee_account.id
            if not rec.payment_account_id:
                payment_account = rec._get_default_payment_account()
                if payment_account:
                    updates["payment_account_id"] = payment_account.id
            if updates:
                rec.write(updates)
        records._apply_exit_reentry_company_eligibility(auto_message=False)
        return records

    def write(self, vals):
        if self.env.context.get("skip_employee_service_request_lock"):
            return super().write(vals)
        if {
            "request_type",
            "payment_responsibility",
            "exit_reentry_entry_type",
            "exit_reentry_historical_company_paid",
            "moi_fee_amount",
            "mol_fee_amount",
        }.intersection(vals):
            if len(self) > 1:
                for rec in self:
                    rec.write(rec._normalize_exit_reentry_write_vals(vals))
                return True
            vals = self._normalize_exit_reentry_write_vals(vals)
        protected = {
            "request_type",
            "employee_id",
            "reimbursement_type",
            "expense_date",
            "requested_amount",
            "payment_method",
            "payment_responsibility",
            "exit_reentry_entry_type",
            "exit_reentry_historical_company_paid",
            "attachment_ids",
            "destination_country_id",
            "travel_date",
            "return_date",
            "passport_no",
            "iqama_no",
            "service_from_date",
            "service_to_date",
            "service_expiry_date",
            "work_permit_expiry_date",
            "place_of_issue",
            "insurance_company",
            "insurance_category",
            "dependent_relation_id",
            "iqama_profession",
            "moi_fee_amount",
            "mol_fee_amount",
            "reason",
        }
        if protected.intersection(vals):
            for rec in self:
                if rec.state != "draft":
                    raise UserError(_("Submitted requests cannot be edited. Reject and reset to draft first."))
        budget_fields = {"expense_bucket_id", "cost_center_id"}
        if budget_fields.intersection(vals):
            can_edit_budget = (
                self.env.user.has_group("pr_hr.group_hr_supervisor")
                or self.env.user.has_group("pr_hr.group_hr_manager")
                or self.env.user.has_group("pr_hr.group_hr_md")
                or any(self.env.user.has_group(xmlid) for xmlid in ACCOUNTING_GROUP_XML_IDS)
            )
            for rec in self:
                if rec.state == "draft":
                    continue
                if rec.state in ("payment_approval", "paid", "issued", "rejected", "cancelled") or rec.payment_request_id:
                    raise UserError(_("Budget and Cost Center cannot be changed after the payment request is created."))
                if not can_edit_budget:
                    raise UserError(_("Only HR/MD approvers can edit Budget and Cost Center after submission."))
        approval_fields = {"approved_amount", "payment_account_id", "expense_account_id", "visa_fee"}
        if approval_fields.intersection(vals):
            can_edit_approval = (
                self.env.user.has_group("pr_hr.group_hr_supervisor")
                or self.env.user.has_group("pr_hr.group_hr_manager")
                or self.env.user.has_group("pr_hr.group_hr_md")
                or any(self.env.user.has_group(xmlid) for xmlid in ACCOUNTING_GROUP_XML_IDS)
            )
            for rec in self:
                if rec.state != "draft" and not can_edit_approval:
                    raise UserError(_("Only HR/MD approvers can edit approval and voucher accounting fields."))
        res = super().write(vals)
        if {
            "request_type",
            "employee_id",
            "payment_responsibility",
            "exit_reentry_entry_type",
            "exit_reentry_historical_company_paid",
            "travel_date",
            "request_date",
        }.intersection(vals):
            self._apply_exit_reentry_company_eligibility(auto_message=True)
        return res

    def unlink(self):
        for rec in self:
            if rec.state not in ("draft", "cancelled", "rejected"):
                raise UserError(_("Only draft, cancelled, or rejected requests can be deleted."))
            if rec.cash_payment_id or rec.bank_payment_id:
                raise UserError(_("This request already created a payment voucher and cannot be deleted."))
        return super().unlink()

    def _check_before_submit(self):
        for rec in self:
            if not rec.employee_id:
                raise UserError(_("Please select an employee."))
            if rec._is_saudi_restricted_request():
                raise UserError(_(
                    "Saudi employees do not require Iqama/Work Permit or Exit/Re-entry requests."
                ))

            if rec.request_type == "reimbursement":
                if rec.requested_amount <= 0.0:
                    raise UserError(_("Please enter a reimbursement amount greater than zero."))
                if not rec.reimbursement_type:
                    raise UserError(_("Please select the reimbursement category."))
                if not rec.expense_date:
                    raise UserError(_("Please enter the expense date."))
            if rec.request_type == DEPENDENT_FEE_REQUEST_TYPE:
                if not rec.dependent_relation_id:
                    raise UserError(_("Please select the beneficiary relationship for this fee request."))
                if rec.requested_amount <= 0.0:
                    raise UserError(_("Please enter a dependent fee amount greater than zero."))
            if rec.request_type == "exit_reentry":
                if not rec.destination_country_id:
                    raise UserError(_("Please select the destination country."))
                if not rec.travel_date or not rec.return_date:
                    raise UserError(_("Please enter travel and return dates."))
                if rec.return_date < rec.travel_date:
                    raise UserError(_("Return Date cannot be before Travel Date."))
            if rec.request_type in HR_COMPLIANCE_REQUEST_TYPES:
                if not rec._is_self_paid_request():
                    if rec._get_requested_compliance_amount() <= 0.0:
                        raise UserError(_("Please enter the expected fee amount greater than zero."))
                    if rec.request_type in COMPLIANCE_RENEWAL_REQUEST_TYPES:
                        if not rec.expense_bucket_id:
                            raise UserError(_("Please select the approved Budget for this renewal."))
                        if not rec.cost_center_id:
                            raise UserError(_("Please select the Cost Center for this renewal."))
                        if not rec.expense_account_id:
                            raise UserError(_("Please select the Employee / Expense Account for this renewal."))
                        if not rec.attachment_ids:
                            raise UserError(_("Please attach the renewal supporting document(s)."))
                    else:
                        if not rec.expense_bucket_id:
                            raise UserError(_("Please select the approved Budget for this request."))
                        if not rec.cost_center_id:
                            raise UserError(_("Please select the Cost Center for this request."))
                        if not rec.expense_account_id:
                            raise UserError(_("Please select the Employee / Expense Account for this request."))
                        if not rec.attachment_ids:
                            raise UserError(_("Please attach the supporting document(s)."))
            if rec.request_type in HR_COMPLIANCE_REQUEST_TYPES:
                if not rec.iqama_no:
                    raise UserError(_("Please enter the Iqama No."))
            if rec.request_type in SERVICE_PERIOD_REQUEST_TYPES:
                if not rec.service_from_date or not rec.service_to_date:
                    raise UserError(_("Please enter From Date and To Date."))
                if rec.service_to_date < rec.service_from_date:
                    raise UserError(_("To Date cannot be before From Date."))
                if not rec.service_expiry_date:
                    raise UserError(_("Please enter the expiry date."))
            if rec.request_type in IQAMA_REQUEST_TYPES:
                if not rec.iqama_profession:
                    raise UserError(_("Please enter the Iqama / Work Permit Profession."))
                if not rec.issue_date:
                    raise UserError(_("Please enter the Iqama / Work Permit issuance date."))
                if not rec.work_permit_expiry_date:
                    raise UserError(_("Please enter the Work Permit expiry date."))
            if rec.request_type in MEDICAL_INSURANCE_REQUEST_TYPES:
                if not rec.insurance_company or not rec.insurance_category:
                    raise UserError(_("Please enter insurance company and category."))
            rec._check_new_or_renewal_target()

    def _is_ticket_reimbursement(self):
        self.ensure_one()
        return self.request_type == "reimbursement" and self.reimbursement_type == TICKET_REIMBURSEMENT_TYPE

    def _is_department_manager_flow(self):
        self.ensure_one()
        return self.request_type == "reimbursement" and not self._is_ticket_reimbursement()

    def _is_new_compliance_request(self):
        self.ensure_one()
        return self.request_type in NEW_COMPLIANCE_REQUEST_TYPES

    def _is_compliance_renewal(self):
        self.ensure_one()
        return self.request_type in COMPLIANCE_RENEWAL_REQUEST_TYPES

    def _is_hr_flow(self):
        self.ensure_one()
        return (
            self._is_ticket_reimbursement()
            or self.request_type == "exit_reentry"
            or self.request_type == DEPENDENT_FEE_REQUEST_TYPE
            or self.request_type in HR_COMPLIANCE_REQUEST_TYPES
        )

    @staticmethod
    def _is_saudi_country(country):
        return bool(
            country
            and (
                (country.code or "").upper() == "SA"
                or ("is_homeland" in country._fields and country.is_homeland)
                or (country.name or "").strip().casefold()
                in ("saudi", "saudi arabia", "kingdom of saudi arabia")
            )
        )

    def _is_saudi_employee(self):
        self.ensure_one()
        return self._is_saudi_country(self.employee_id.country_id)

    def _is_saudi_restricted_request(self):
        self.ensure_one()
        return self.request_type in SAUDI_RESTRICTED_REQUEST_TYPES and self._is_saudi_employee()

    def _is_self_paid_request(self):
        self.ensure_one()
        return (
            self.request_type in SELF_COMPANY_REQUEST_TYPES
            and self.payment_responsibility == SELF_PAYMENT_RESPONSIBILITY
        )

    def _is_non_financial_request(self):
        self.ensure_one()
        return (
            self._is_self_paid_request()
            or self._is_historical_company_paid_exit_reentry()
        )

    def _is_historical_company_paid_exit_reentry(self):
        self.ensure_one()
        return (
            self.request_type == "exit_reentry"
            and self.exit_reentry_historical_company_paid
            and self.payment_responsibility == COMPANY_PAYMENT_RESPONSIBILITY
        )

    def _is_company_paid_exit_reentry_consumption(self):
        self.ensure_one()
        return (
            self.request_type == "exit_reentry"
            and self.exit_reentry_entry_type in (False, EXIT_REENTRY_SINGLE_ENTRY)
            and self.payment_responsibility == COMPANY_PAYMENT_RESPONSIBILITY
            and self.state not in ("cancelled", "rejected")
        )

    def _get_current_contract(self):
        self.ensure_one()
        employee = self.employee_id
        if not employee:
            return self.env["hr.contract"]
        contract = employee.contract_id if "contract_id" in employee._fields else self.env["hr.contract"]
        if contract and contract.state == "open":
            return contract.sudo()
        return self.env["hr.contract"].sudo().search([
            ("employee_id", "=", employee.id),
            ("state", "=", "open"),
        ], order="date_start desc, id desc", limit=1)

    def _get_exit_reentry_eligibility_date(self):
        self.ensure_one()
        return self.travel_date or self.request_date or fields.Date.context_today(self)

    def _get_exit_reentry_company_schedule(self, contract):
        benefit_type = contract.exit_reentry_benefit_type or "non_executive"
        if benefit_type == "executive":
            return 11, 12
        return 23, 24

    def _get_exit_reentry_company_window(self, contract, target_date):
        self.ensure_one()
        if not contract or not contract.date_start:
            return False, False
        first_offset_months, interval_months = self._get_exit_reentry_company_schedule(contract)
        window_start = contract.date_start + relativedelta(months=first_offset_months)
        if target_date < window_start:
            return window_start, False
        while window_start + relativedelta(months=interval_months) <= target_date:
            window_start += relativedelta(months=interval_months)
        window_end = window_start + relativedelta(months=interval_months) - relativedelta(days=1)
        return window_start, window_end

    def _consumes_exit_reentry_company_window(self, contract, window_start, window_end):
        self.ensure_one()
        if not self._is_company_paid_exit_reentry_consumption():
            return False
        consumed_date = self._get_exit_reentry_eligibility_date()
        if not consumed_date or consumed_date < contract.date_start or consumed_date > window_end:
            return False
        if window_start <= consumed_date <= window_end:
            return True
        first_offset_months, _interval_months = self._get_exit_reentry_company_schedule(contract)
        first_window_start = contract.date_start + relativedelta(months=first_offset_months)
        return window_start == first_window_start and consumed_date < window_start

    def _get_exit_reentry_company_eligibility(self):
        self.ensure_one()
        if self.request_type != "exit_reentry":
            return False, False, self.env["hr.contract"]
        if self.exit_reentry_entry_type == EXIT_REENTRY_MULTIPLE_ENTRY:
            return (
                False,
                _("Multiple-entry Exit/Re-entry visas must be Self-paid."),
                self.env["hr.contract"],
            )
        if self._is_saudi_employee():
            return (
                False,
                _("Saudi employees do not require Exit/Re-entry requests."),
                self.env["hr.contract"],
            )
        contract = self.contract_id or self._get_current_contract()
        if not contract:
            return (
                False,
                _("No running contract was found. The request will be handled as Self-paid."),
                contract,
            )
        if not contract.date_start:
            return (
                False,
                _("The current contract has no start date. The request will be handled as Self-paid."),
                contract,
            )
        target_date = self._get_exit_reentry_eligibility_date()
        window_start, window_end = self._get_exit_reentry_company_window(contract, target_date)
        benefit_label = dict(contract._fields["exit_reentry_benefit_type"].selection).get(
            contract.exit_reentry_benefit_type or "non_executive",
            _("Non Executive"),
        )
        if not window_end:
            return (
                False,
                _("This Employee will be Eligible for company-paid Exit/Re-entry from %(date)s.")
                % {"category": benefit_label, "date": window_start},
                contract,
            )

        candidate_requests = self.sudo().search([
            ("id", "!=", self.id or 0),
            ("employee_id", "=", self.employee_id.id),
            ("request_type", "=", "exit_reentry"),
            ("payment_responsibility", "=", COMPANY_PAYMENT_RESPONSIBILITY),
            ("state", "not in", ["cancelled", "rejected"]),
        ])
        used_request = candidate_requests.filtered(
            lambda request: request._consumes_exit_reentry_company_window(
                contract,
                window_start,
                window_end,
            )
        )[:1]
        if used_request:
            return (
                False,
                _("Company-paid Exit/Re-entry was already used in this entitlement period by %s.")
                % used_request.display_name,
                contract,
            )
        return (
            True,
            _("%(category)s company-paid entitlement is available for %(start)s to %(end)s.")
            % {"category": benefit_label, "start": window_start, "end": window_end},
            contract,
        )

    def _apply_exit_reentry_company_eligibility(self, auto_message=True):
        for rec in self.filtered(lambda request: request.request_type == "exit_reentry"):
            contract = rec._get_current_contract()
            if contract and rec.contract_id != contract:
                rec.with_context(skip_employee_service_request_lock=True).write({"contract_id": contract.id})
            if rec.exit_reentry_entry_type == EXIT_REENTRY_MULTIPLE_ENTRY:
                needs_update = (
                    rec.payment_responsibility != SELF_PAYMENT_RESPONSIBILITY
                    or rec.exit_reentry_historical_company_paid
                    or rec.approved_amount
                )
                if needs_update:
                    rec.with_context(skip_employee_service_request_lock=True).write({
                        "payment_responsibility": SELF_PAYMENT_RESPONSIBILITY,
                        "exit_reentry_historical_company_paid": False,
                        "approved_amount": 0.0,
                    })
                if auto_message and needs_update:
                    rec.message_post(body=_("Multiple-entry Exit/Re-entry switched to Self-paid."))
                continue
            if rec._is_historical_company_paid_exit_reentry():
                if rec.approved_amount:
                    rec.with_context(skip_employee_service_request_lock=True).write({"approved_amount": 0.0})
                continue
            if rec.payment_responsibility != COMPANY_PAYMENT_RESPONSIBILITY:
                continue
            eligible, message, _contract = rec._get_exit_reentry_company_eligibility()
            if eligible:
                continue
            rec.with_context(skip_employee_service_request_lock=True).write({
                "payment_responsibility": SELF_PAYMENT_RESPONSIBILITY,
                "approved_amount": 0.0,
            })
            if auto_message:
                rec.message_post(body=_("Payment responsibility switched to Self: %s") % message)

    def _check_new_or_renewal_target(self):
        self.ensure_one()
        if self.request_type == "iqama_new" and self._find_employee_iqama():
            raise UserError(_("An existing Iqama is already recorded for this employee. Please use Iqama Renewal."))
        if self.request_type == "iqama_renewal" and not (self.iqama_id or self._find_employee_iqama()):
            raise UserError(_("No existing Iqama was found for this employee. Please use New Iqama."))
        if self.request_type == "medical_insurance_new" and self._find_employee_insurance():
            raise UserError(
                _("An existing Medical Insurance record is already recorded for this employee. Please use Medical Insurance Renewal.")
            )
        if self.request_type == "medical_insurance_renewal" and not (self.insurance_id or self._find_employee_insurance()):
            raise UserError(_("No existing Medical Insurance record was found for this employee. Please use New Medical Insurance."))

    def _check_before_md_approval(self):
        for rec in self:
            if rec._is_non_financial_request() or rec._is_historical_company_paid_exit_reentry():
                continue
            amount = rec._get_payment_amount()
            if amount <= 0.0:
                if rec.request_type == "exit_reentry":
                    raise UserError(_("Please enter the visa fee or approved payable amount before MD approval."))
                raise UserError(_("Please enter an approved amount greater than zero before MD approval."))
            if not rec.expense_bucket_id:
                raise UserError(_("Please select the approved Budget before MD approval."))
            if not rec.cost_center_id:
                raise UserError(_("Please select the Cost Center before MD approval."))
            rec._check_selected_budget_or_raise(amount)

    def _check_before_accounts_approval(self):
        for rec in self:
            if rec._is_non_financial_request() or rec._is_historical_company_paid_exit_reentry():
                continue
            amount = rec._get_payment_amount()
            if amount <= 0.0:
                if rec.request_type == "exit_reentry":
                    raise UserError(_("Please enter the visa fee or approved payable amount before Accounts approval."))
                raise UserError(_("Please enter an approved amount greater than zero before Accounts approval."))
            if not rec.expense_bucket_id:
                raise UserError(_("Please select the approved Budget before Accounts approval."))
            if not rec.cost_center_id:
                raise UserError(_("Please select the Cost Center before Accounts approval."))
            if not rec.expense_account_id:
                raise UserError(_("Please select the Employee / Expense Account before Accounts approval."))
            rec._check_selected_budget_or_raise(amount)

    def _notify_group(self, group_xml_ids, summary, note):
        users = self.env["res.users"]
        for xmlid in group_xml_ids:
            group = self.env.ref(xmlid, raise_if_not_found=False)
            if group:
                users |= self.env["res.users"].browse(group.sudo().users.ids)
        if "account.group_account_manager" in group_xml_ids:
            users = users.filtered(
                lambda user: not user.has_group("pr_account.custom_group_accounting_manager")
            )
        self._notify_users(users, summary, note)

    def _notify_users(self, users, summary, note):
        users = users.filtered(lambda user: user.active)
        activity_type = self.env.ref("mail.mail_activity_data_todo", raise_if_not_found=False)
        for rec in self:
            for user in users:
                if activity_type:
                    rec.activity_schedule(
                        activity_type_id=activity_type.id,
                        user_id=user.id,
                        summary=summary,
                        note=note,
                    )
            emails = ",".join(users.filtered(lambda user: user.email).mapped("email"))
            if emails:
                self.env["mail.mail"].sudo().create({
                    "email_from": "noreply@petroraq.com",
                    "email_to": emails,
                    "subject": summary,
                    "body_html": "<p>%s</p>" % note,
                }).send()

    def _get_stage_label(self, state=None):
        target_state = state or self.state
        selection = dict(self._fields["state"]._description_selection(self.env))
        return selection.get(target_state, target_state)

    def _clear_pending_approval_activities(self):
        todo_type = self.env.ref("mail.mail_activity_data_todo", raise_if_not_found=False)
        for rec in self:
            activities = rec.activity_ids
            if todo_type:
                activities = activities.filtered(lambda a: a.activity_type_id == todo_type)
            approval_summaries = (
                _("Employee Request Approval Needed"),
                _("Employee Payment Request Needed"),
                "Employee Request Approval Needed",
                "Employee Payment Request Needed",
            )
            to_clear = activities.filtered(lambda a: a.summary in approval_summaries)
            if to_clear:
                to_clear.action_done()

    def _get_submit_target_routing(self):
        self.ensure_one()
        manager_user = self.employee_manager_user_id
        creator_user = self.requested_by_id or self.create_uid or self.env.user

        creator_roles = self._get_user_service_request_roles(creator_user)
        manager_roles = self._get_user_service_request_roles(manager_user) if manager_user else set()

        creator_is_dept_manager = (
            "employee_manager" in creator_roles
            or (manager_user and manager_user == creator_user)
            or (self.employee_id and self.employee_id.department_id and self.employee_id.department_id.manager_id.user_id == creator_user)
            or (self.employee_id and self.employee_id.parent_id and self.employee_id.parent_id.user_id == creator_user)
            or (self.employee_id and self.employee_id.user_id == creator_user and "employee_manager" in creator_roles)
        )

        # If employee has an assigned department manager and the creator is NOT the department manager,
        # the request must start with the highest consecutive access right of the assigned department manager.
        if manager_user and not creator_is_dept_manager:
            if self._is_non_financial_request():
                manager_chain = (
                    ("employee_manager", "employee_manager_approval"),
                    ("hr_supervisor", "hr_supervisor_approval"),
                    ("hr_manager", "hr_manager_approval"),
                    ("md", "md_approval"),
                )
            else:
                manager_chain = (
                    ("employee_manager", "employee_manager_approval"),
                    ("hr_supervisor", "hr_supervisor_approval"),
                    ("hr_manager", "hr_manager_approval"),
                    ("accounts", "accounts_approval"),
                    ("finance", "finance_approval"),
                    ("md", "md_approval"),
                )

            target_role, target_state = manager_chain[0]
            for role, state in manager_chain[1:]:
                if role in manager_roles:
                    target_role, target_state = role, state
                else:
                    break
            return target_role, target_state

        # Otherwise, the department manager stage is cleared. Auto-advance through all consecutively
        # held roles along the sequential chain and stop at the first missing required role.
        active_roles = creator_roles | manager_roles

        if self._is_non_financial_request():
            chain = (
                ("hr_supervisor", "hr_supervisor_approval"),
                ("hr_manager", "hr_manager_approval"),
                ("md", "md_approval"),
            )
        else:
            chain = (
                ("hr_supervisor", "hr_supervisor_approval"),
                ("hr_manager", "hr_manager_approval"),
                ("accounts", "accounts_approval"),
                ("finance", "finance_approval"),
                ("md", "md_approval"),
            )

        target_role = chain[-1][0]
        for role, state in chain:
            if role not in active_roles:
                target_role = role
                break

        # Pass target_role through dynamic forward escalation so candidate approvers
        # for that stage (e.g. HR Supervisor user possessing HR Manager + Finance/MD)
        # are checked and escalated along the chain to the first missing role.
        return self._get_forward_escalated_stage(target_role)

    def action_submit(self):
        self._apply_exit_reentry_company_eligibility(auto_message=True)
        self._check_before_submit()
        for rec in self:
            if rec.state != "draft":
                continue
            _target_role, target_state = rec._get_submit_target_routing()
            vals = {"rejection_reason": False, "approved_amount": 0.0}
            if rec._is_non_financial_request():
                vals["approved_amount"] = 0.0
            elif target_state in ("accounts_approval", "finance_approval", "md_approval"):
                vals["approved_amount"] = rec._get_payment_amount()
            if rec.request_type in IQAMA_REQUEST_TYPES:
                vals["requested_amount"] = rec._get_requested_compliance_amount()
            vals["state"] = target_state
            rec.write(vals)
            if target_state == "employee_manager_approval":
                if rec.employee_manager_user_id:
                    rec._notify_users(
                        rec.employee_manager_user_id,
                        _("Employee Request Approval Needed"),
                        _("%s <b>%s</b> is waiting for Employment Manager approval.")
                        % (rec._get_type_label(), rec.display_name),
                    )
                rec.message_post(body=_("Request submitted for Employment Manager approval."))
            elif target_state == "hr_supervisor_approval":
                rec._notify_group(
                    ["pr_hr.group_hr_supervisor"],
                    _("Employee Request Approval Needed"),
                    _("%s <b>%s</b> is waiting for HR Supervisor approval.")
                    % (rec._get_type_label(), rec.display_name),
                )
                rec.message_post(
                    body=_("Request submitted directly for HR Supervisor approval based on manager access rights.")
                )
            elif target_state == "hr_manager_approval":
                rec._notify_group(
                    ["pr_hr.group_hr_manager"],
                    _("Employee Request Approval Needed"),
                    _("%s <b>%s</b> is waiting for HR Manager approval.")
                    % (rec._get_type_label(), rec.display_name),
                )
                rec.message_post(
                    body=_("Request submitted directly for HR Manager approval based on manager access rights.")
                )
            elif target_state == "accounts_approval":
                rec._notify_group(
                    ["account.group_account_manager", "pr_account.custom_group_account_supervisor"],
                    _("Employee Request Approval Needed"),
                    _("%s <b>%s</b> is waiting for Accounts approval.")
                    % (rec._get_type_label(), rec.display_name),
                )
                rec.message_post(
                    body=_("Request submitted directly for Accounts approval based on manager access rights.")
                )
            elif target_state == "finance_approval":
                rec._notify_group(
                    ["pr_account.custom_group_accounting_manager"],
                    _("Employee Request Approval Needed"),
                    _("%s <b>%s</b> is waiting for Finance approval.")
                    % (rec._get_type_label(), rec.display_name),
                )
                rec.message_post(
                    body=_("Request submitted directly for Finance approval based on manager access rights.")
                )
            elif target_state == "md_approval":
                rec._notify_group(
                    ["pr_hr.group_hr_md"],
                    _("Employee Request Approval Needed"),
                    _("%s <b>%s</b> is waiting for MD approval.")
                    % (rec._get_type_label(), rec.display_name),
                )
                rec.message_post(
                    body=_("Request submitted directly for MD approval based on manager access rights.")
                )

    def _validate_dashboard_intermediate_approvals(self, target_role):
        """When approving from the Approval Dashboard, verify that the current user
        possesses all intermediate approval roles between the record's current state
        and the target approval role. If any intermediate role is missing, raise a UserError."""
        if not self.env.context.get("from_approval_dashboard"):
            return

        STAGE_ORDER_FINANCIAL = (
            ("employee_manager_approval", "employee_manager", _("Employment Manager")),
            ("hr_supervisor_approval", "hr_supervisor", _("HR Supervisor")),
            ("hr_manager_approval", "hr_manager", _("HR Manager")),
            ("accounts_approval", "accounts", _("Accounts")),
            ("finance_approval", "finance", _("Finance")),
            ("md_approval", "md", _("Managing Director")),
        )
        STAGE_ORDER_NON_FINANCIAL = (
            ("employee_manager_approval", "employee_manager", _("Employment Manager")),
            ("hr_supervisor_approval", "hr_supervisor", _("HR Supervisor")),
            ("hr_manager_approval", "hr_manager", _("HR Manager")),
            ("md_approval", "md", _("Managing Director")),
        )

        stage_chain = (
            STAGE_ORDER_NON_FINANCIAL
            if self._is_non_financial_request()
            else STAGE_ORDER_FINANCIAL
        )
        state_keys = [stage[0] for stage in stage_chain]
        role_keys = [stage[1] for stage in stage_chain]

        if self.state not in state_keys or target_role not in role_keys:
            return

        current_idx = state_keys.index(self.state)
        target_idx = role_keys.index(target_role)

        if target_idx > current_idx:
            for idx in range(current_idx, target_idx):
                _st, intermediate_role, role_label = stage_chain[idx]
                if not self._check_approval_permission(intermediate_role):
                    raise UserError(
                        _("You cannot approve this request until %s approval is completed.")
                        % role_label
                    )

    def _notify_for_target_state(self, target_state):
        self.ensure_one()
        type_label = self._get_type_label()
        name = self.display_name
        if target_state == "hr_supervisor_approval":
            self._notify_group(
                ["pr_hr.group_hr_supervisor"],
                _("Employee Request Approval Needed"),
                _("%s <b>%s</b> is waiting for HR Supervisor approval.") % (type_label, name),
            )
        elif target_state == "hr_manager_approval":
            self._notify_group(
                ["pr_hr.group_hr_manager"],
                _("Employee Request Approval Needed"),
                _("%s <b>%s</b> is waiting for HR Manager approval.") % (type_label, name),
            )
        elif target_state == "accounts_approval":
            self._notify_group(
                ["account.group_account_manager", "pr_account.custom_group_account_supervisor"],
                _("Employee Request Approval Needed"),
                _("%s <b>%s</b> is waiting for Accounts approval.") % (type_label, name),
            )
        elif target_state == "finance_approval":
            self._notify_group(
                ["pr_account.custom_group_accounting_manager"],
                _("Employee Request Approval Needed"),
                _("%s <b>%s</b> is waiting for Finance approval.") % (type_label, name),
            )
        elif target_state == "md_approval":
            self._notify_group(
                ["pr_hr.group_hr_md"],
                _("Employee Request Approval Needed"),
                _("%s <b>%s</b> is waiting for MD approval.") % (type_label, name),
            )

    def _get_forward_escalated_stage(self, default_next_role):
        """Inspect the user(s) holding default_next_role and determine if the record
        can escalate further along the chain to their highest continuous access rights
        without skipping any unheld intermediate rights."""
        self.ensure_one()
        is_non_financial = self._is_non_financial_request()
        if is_non_financial:
            chain = (
                ("hr_supervisor", "hr_supervisor_approval"),
                ("hr_manager", "hr_manager_approval"),
                ("md", "md_approval"),
            )
        else:
            chain = (
                ("hr_supervisor", "hr_supervisor_approval"),
                ("hr_manager", "hr_manager_approval"),
                ("accounts", "accounts_approval"),
                ("finance", "finance_approval"),
                ("md", "md_approval"),
            )

        role_keys = [stage[0] for stage in chain]
        if default_next_role not in role_keys:
            role_to_state = dict(chain)
            return default_next_role, role_to_state.get(default_next_role, default_next_role)

        start_idx = role_keys.index(default_next_role)
        sub_chain = chain[start_idx:]

        candidates = self.env["res.users"]
        if self._check_approval_permission(default_next_role):
            candidates |= self.env.user

        role_to_xmlid = {
            "hr_supervisor": "pr_hr.group_hr_supervisor",
            "hr_manager": "pr_hr.group_hr_manager",
            "accounts": "account.group_account_manager",
            "finance": "pr_account.custom_group_accounting_manager",
            "md": "pr_hr.group_hr_md",
        }
        xmlid = role_to_xmlid.get(default_next_role)
        if xmlid:
            group = self.env.ref(xmlid, raise_if_not_found=False)
            if group:
                group_users = self.env["res.users"].browse(group.sudo().users.ids).filtered(
                    lambda u: u.active and (not self.company_id or self.company_id in u.company_ids)
                )
                if default_next_role == "accounts":
                    group_users = group_users.filtered(
                        lambda u: not u.has_group("pr_account.custom_group_accounting_manager")
                    )
                candidates |= group_users

        if not candidates:
            return sub_chain[0]

        best_role, best_state = sub_chain[0]
        for user in candidates:
            u_roles = self._get_user_service_request_roles(user)

            # Check if this candidate holds authority beyond default_next_role along remaining chain
            higher_roles_held = [r for r, _s in sub_chain[1:] if r in u_roles]

            if higher_roles_held:
                # The candidate has authority beyond default_next_role.
                # Auto-advance along sub_chain[1:] through consecutively held roles,
                # and stop at the first missing required role.
                curr_role, curr_state = sub_chain[0]
                for r, s in sub_chain[1:]:
                    curr_role, curr_state = r, s
                    if r not in u_roles:
                        # Found the first missing role: stop here!
                        break
            else:
                # Standard continuous traversal starting at default_next_role
                curr_role, curr_state = sub_chain[0]
                for r, s in sub_chain:
                    if r in u_roles:
                        curr_role, curr_state = r, s
                    else:
                        break

            if role_keys.index(curr_role) > role_keys.index(best_role):
                best_role, best_state = curr_role, curr_state

        return best_role, best_state

    def action_employee_manager_approve(self):
        for rec in self:
            if rec.state != "employee_manager_approval":
                raise UserError(_("This request is not waiting for Employment Manager approval."))
            if not rec._check_approval_permission("employee_manager"):
                raise AccessError(_("Only the employee's manager can approve this stage."))
            rec._clear_pending_approval_activities()
            next_role, next_state = rec._get_forward_escalated_stage("hr_supervisor")
            vals = {
                "state": next_state,
                "employee_manager_approved_by_id": self.env.user.id,
                "employee_manager_approved_date": fields.Datetime.now(),
            }
            if next_state in ("accounts_approval", "finance_approval", "md_approval") and not rec._is_non_financial_request():
                vals["approved_amount"] = rec._get_payment_amount()
            rec.write(vals)
            rec._notify_for_target_state(next_state)
            if next_state != "hr_supervisor_approval":
                rec.message_post(
                    body=_("Employment Manager approved this request. Advanced directly to %s based on approver access rights.")
                    % rec._get_stage_label(next_state)
                )
            else:
                rec.message_post(body=_("Employment Manager approved this request."))

    def action_hr_supervisor_approve(self):
        for rec in self:
            rec._validate_dashboard_intermediate_approvals("hr_supervisor")
            if rec.state not in ("employee_manager_approval", "hr_supervisor_approval"):
                raise UserError(_("This request cannot be approved at the HR Supervisor stage."))
            if not rec._check_approval_permission("hr_supervisor"):
                raise AccessError(_("Only HR Supervisor can approve this stage."))
            prior_state = rec.state
            rec._clear_pending_approval_activities()
            next_role, next_state = rec._get_forward_escalated_stage("hr_manager")
            vals = {
                "state": next_state,
                "hr_supervisor_approved_by_id": self.env.user.id,
                "hr_supervisor_approved_date": fields.Datetime.now(),
            }
            if next_state in ("accounts_approval", "finance_approval", "md_approval") and not rec._is_non_financial_request():
                vals["approved_amount"] = rec._get_payment_amount()
            rec.write(vals)
            rec._notify_for_target_state(next_state)
            if next_state != "hr_manager_approval":
                rec.message_post(
                    body=_("HR Supervisor approved this request. Advanced directly to %s based on approver access rights.")
                    % rec._get_stage_label(next_state)
                )
            elif prior_state != "hr_supervisor_approval":
                rec.message_post(body=_("HR Supervisor approved this request via skip-level approval."))
            else:
                rec.message_post(body=_("HR Supervisor approved this request."))

    def action_hr_manager_approve(self):
        for rec in self:
            rec._validate_dashboard_intermediate_approvals("hr_manager")
            if rec.state not in ("employee_manager_approval", "hr_supervisor_approval", "hr_manager_approval"):
                raise UserError(_("This request cannot be approved at the HR Manager stage."))
            if not rec._check_approval_permission("hr_manager"):
                raise AccessError(_("Only HR Manager can approve this stage."))
            prior_state = rec.state
            rec._clear_pending_approval_activities()
            if rec._is_non_financial_request():
                rec.write({
                    "state": "md_approval",
                    "approved_amount": 0.0,
                    "hr_manager_approved_by_id": self.env.user.id,
                    "hr_manager_approved_date": fields.Datetime.now(),
                })
                if rec._is_self_paid_request():
                    rec._notify_group(
                        ["pr_hr.group_hr_md"],
                        _("Employee Request Approval Needed"),
                        _("%s <b>%s</b> is waiting for MD approval (Self-sponsored).") % (rec._get_type_label(), rec.display_name),
                    )
                    if prior_state != "hr_manager_approval":
                        rec.message_post(body=_("HR Manager approved this self-sponsored request via skip-level approval and forwarded to Managing Director."))
                    else:
                        rec.message_post(body=_("HR Manager approved this self-sponsored request and forwarded to Managing Director."))
                else:
                    rec._notify_group(
                        ["pr_hr.group_hr_md"],
                        _("Employee Request Approval Needed"),
                        _("%s <b>%s</b> is waiting for MD approval.") % (rec._get_type_label(), rec.display_name),
                    )
                    if prior_state != "hr_manager_approval":
                        rec.message_post(body=_("HR Manager approved this request via skip-level approval and forwarded to Managing Director."))
                    else:
                        rec.message_post(body=_("HR Manager approved this request and forwarded to Managing Director."))
                continue

            next_role, next_state = rec._get_forward_escalated_stage("accounts")
            rec.write({
                "state": next_state,
                "approved_amount": rec._get_payment_amount(),
                "hr_manager_approved_by_id": self.env.user.id,
                "hr_manager_approved_date": fields.Datetime.now(),
            })
            rec._notify_for_target_state(next_state)
            if next_state != "accounts_approval":
                rec.message_post(
                    body=_("HR Manager approved this request. Advanced directly to %s based on accountant access rights.")
                    % rec._get_stage_label(next_state)
                )
            elif prior_state != "hr_manager_approval":
                rec.message_post(body=_("HR Manager approved this request via skip-level approval."))
            else:
                rec.message_post(body=_("HR Manager approved this request."))

    def action_accounts_approve(self):
        for rec in self:
            rec._validate_dashboard_intermediate_approvals("accounts")
            if rec._is_non_financial_request():
                raise UserError(_("This request does not require Accounts approval."))
            if rec.state not in ("employee_manager_approval", "hr_supervisor_approval", "hr_manager_approval", "accounts_approval"):
                raise UserError(_("This request cannot be approved at the Accounts stage."))
            if not rec._check_approval_permission("accounts"):
                raise AccessError(_("Only Accounts can approve this stage."))
            prior_state = rec.state
            rec._check_before_accounts_approval()
            rec._clear_pending_approval_activities()
            next_role, next_state = rec._get_forward_escalated_stage("finance")
            rec.write({
                "state": next_state,
                "approved_amount": rec._get_payment_amount(),
                "accounts_approved_by_id": self.env.user.id,
                "accounts_approved_date": fields.Datetime.now(),
            })
            rec._notify_for_target_state(next_state)
            if next_state != "finance_approval":
                rec.message_post(
                    body=_("Accounts approved this request. Advanced directly to %s based on finance access rights.")
                    % rec._get_stage_label(next_state)
                )
            elif prior_state != "accounts_approval":
                rec.message_post(body=_("Accounts approved this request via skip-level approval."))
            else:
                rec.message_post(body=_("Accounts approved this request."))

    def action_finance_approve(self):
        for rec in self:
            rec._validate_dashboard_intermediate_approvals("finance")
            if rec._is_non_financial_request():
                raise UserError(_("This request does not require Finance approval."))
            if rec.state not in ("employee_manager_approval", "hr_supervisor_approval", "hr_manager_approval", "accounts_approval", "finance_approval"):
                raise UserError(_("This request cannot be approved at the Finance stage."))
            if not rec._check_approval_permission("finance"):
                raise AccessError(_("Only Finance can approve this stage."))
            prior_state = rec.state
            rec._check_before_accounts_approval()
            rec._clear_pending_approval_activities()
            rec.write({
                "state": "md_approval",
                "approved_amount": rec._get_payment_amount(),
                "finance_approved_by_id": self.env.user.id,
                "finance_approved_date": fields.Datetime.now(),
            })
            rec._notify_group(
                ["pr_hr.group_hr_md"],
                _("Employee Request Approval Needed"),
                _("%s <b>%s</b> is waiting for MD approval.") % (rec._get_type_label(), rec.display_name),
            )
            if prior_state != "finance_approval":
                rec.message_post(body=_("Finance approved this request via skip-level approval."))
            else:
                rec.message_post(body=_("Finance approved this request."))

    def action_md_approve(self):
        for rec in self:
            rec._validate_dashboard_intermediate_approvals("md")
            if rec.state not in (
                "employee_manager_approval",
                "hr_supervisor_approval",
                "hr_manager_approval",
                "accounts_approval",
                "finance_approval",
                "md_approval",
            ):
                raise UserError(_("This request cannot be approved at the MD stage."))
            if not rec._check_approval_permission("md"):
                raise AccessError(_("Only MD can approve this stage."))
            prior_state = rec.state
            rec._check_before_md_approval()
            rec._clear_pending_approval_activities()
            if rec._is_non_financial_request():
                approval_vals = {
                    "approved_amount": 0.0,
                    "md_approved_by_id": self.env.user.id,
                    "md_approved_date": fields.Datetime.now(),
                }
                if rec.request_type == "exit_reentry":
                    approval_vals["state"] = "paid"
                    rec.write(approval_vals)
                    if rec._is_historical_company_paid_exit_reentry():
                        rec.message_post(
                            body=_(
                                "Historical company-paid Exit/Re-entry approved by Managing Director. "
                                "No accounting entry will be created; HR can issue the visa."
                            )
                        )
                    else:
                        rec.message_post(
                            body=_(
                                "Self-paid Exit/Re-entry approved by Managing Director. "
                                "No accounting entry will be created; HR can issue the visa."
                            )
                        )
                elif rec.request_type == DEPENDENT_FEE_REQUEST_TYPE:
                    approval_vals["state"] = "issued"
                    rec.write(approval_vals)
                    rec.message_post(
                        body=_(
                            "Self-paid dependent fee approved by Managing Director and recorded. "
                            "No payment request or accounting voucher was created."
                        )
                    )
                else:
                    rec.write(approval_vals)
                    if rec.request_type in IQAMA_REQUEST_TYPES:
                        rec._issue_iqama_request()
                    elif rec.request_type in MEDICAL_INSURANCE_REQUEST_TYPES:
                        rec._issue_medical_insurance()
                    rec.message_post(body=_("Self-paid renewal approved by Managing Director and issued without accounting entries."))
                if prior_state != "md_approval":
                    rec.message_post(body=_("Managing Director approved this request via skip-level approval."))
                continue
            payment_request = rec._create_payment_request()
            rec.write({
                "state": "payment_approval",
                "approved_amount": rec._get_payment_amount(),
                "md_approved_by_id": self.env.user.id,
                "md_approved_date": fields.Datetime.now(),
            })
            if prior_state != "md_approval":
                rec.message_post(
                    body=_("MD approved this request via skip-level approval and created payment request %s for Accounts.")
                    % payment_request.display_name
                )
            else:
                rec.message_post(
                    body=_("MD approved this request and created payment request %s for Accounts.")
                    % payment_request.display_name
                )

    def action_create_payment_request(self):
        for rec in self:
            if (
                rec.state != "payment_approval"
                or rec.payment_request_id
                or rec.cash_payment_id
                or rec.bank_payment_id
                or rec._is_non_financial_request()
                or rec._is_historical_company_paid_exit_reentry()
            ):
                raise UserError(_("A payment request can only be created after final approval and before any payment request or voucher exists."))
            if not rec._check_approval_permission("accounting"):
                raise AccessError(_("Only Accounts/Finance can create payment requests."))
            payment_request = rec._create_payment_request(notify_accounts=False)
            rec.message_post(
                body=_("Payment request %s created for Accounts to select transfer type and create CPV/BPV.")
                % payment_request.display_name
            )
        return self[:1].action_open_payment_request() if len(self) == 1 else True

    def action_issue(self):
        for rec in self:
            if rec.state != "paid" or rec.request_type not in ("exit_reentry",) + HR_COMPLIANCE_REQUEST_TYPES:
                raise UserError(_("Only paid employee service requests can be issued."))
            if not rec._check_approval_permission("hr_or_manager"):
                raise AccessError(_("Only HR can issue paid employee service requests."))
            if rec.request_type == "exit_reentry":
                if not rec.visa_number:
                    raise UserError(_("Please enter the Exit/Re-entry Visa No. before issuing."))
                rec.write({"state": "issued", "issue_date": rec.issue_date or fields.Date.context_today(rec)})
                rec.message_post(body=_("Exit/Re-entry request has been issued."))
            elif rec.request_type in IQAMA_REQUEST_TYPES:
                rec._issue_iqama_request()
            elif rec.request_type in MEDICAL_INSURANCE_REQUEST_TYPES:
                rec._issue_medical_insurance()

    def _iter_payment_artifacts(self):
        self.ensure_one()
        vouchers = []
        for voucher in (self.cash_payment_id, self.bank_payment_id):
            if voucher:
                vouchers.append(voucher)
        if self.payment_request_id:
            for voucher in (self.payment_request_id.cash_payment_id, self.payment_request_id.bank_payment_id):
                if voucher and voucher not in vouchers:
                    vouchers.append(voucher)
        return vouchers

    def _has_posted_payment_artifacts(self):
        self.ensure_one()
        for voucher in self._iter_payment_artifacts():
            voucher = voucher.sudo()
            if (
                voucher.state == "posted"
                or voucher.accounting_manager_state == "posted"
                or (voucher.journal_entry_id and voucher.journal_entry_id.state == "posted")
            ):
                return True
        return False

    def _cleanup_payment_artifacts(self):
        for rec in self:
            if rec._has_posted_payment_artifacts() or rec.state in ("paid", "issued"):
                raise UserError(_("This request already has posted accounting/payment activity and cannot be reset or cancelled."))
            payment_request = rec.payment_request_id
            for voucher in rec._iter_payment_artifacts():
                voucher = voucher.sudo()
                if voucher.journal_entry_id:
                    raise UserError(_("Voucher %s already has an accounting entry and cannot be removed by reset/cancel.") % voucher.display_name)
                if voucher.state != "draft":
                    voucher.sudo().action_draft()
                voucher.sudo().unlink()
            if payment_request:
                payment_request.sudo().unlink()
            rec.with_context(skip_employee_service_request_lock=True).write({
                "payment_request_id": False,
                "cash_payment_id": False,
                "bank_payment_id": False,
                "payment_reference": False,
                "paid_date": False,
            })

    def _reset_approval_tracking_vals(self):
        return {
            "approved_amount": 0.0,
            "rejection_reason": False,
            "payment_reference": False,
            "paid_date": False,
            "employee_manager_approved_by_id": False,
            "employee_manager_approved_date": False,
            "hr_supervisor_approved_by_id": False,
            "hr_supervisor_approved_date": False,
            "hr_manager_approved_by_id": False,
            "hr_manager_approved_date": False,
            "accounts_approved_by_id": False,
            "accounts_approved_date": False,
            "finance_approved_by_id": False,
            "finance_approved_date": False,
            "md_approved_by_id": False,
            "md_approved_date": False,
        }

    def action_cancel(self):
        for rec in self:
            if not rec.can_cancel:
                raise UserError(_("You can only cancel non-final requests that do not have posted accounting."))
            rec._cleanup_payment_artifacts()
            vals = rec._reset_approval_tracking_vals()
            vals["state"] = "cancelled"
            rec.with_context(skip_employee_service_request_lock=True).write(vals)
            rec.message_post(body=_("Request cancelled by employee."))

    def action_reset_to_draft(self):
        for rec in self:
            if not rec.can_reset_to_draft:
                raise UserError(_("You cannot reset this request to draft."))
            rec._cleanup_payment_artifacts()
            vals = rec._reset_approval_tracking_vals()
            vals["state"] = "draft"
            rec.with_context(skip_employee_service_request_lock=True).write(vals)
            rec.message_post(body=_("Request reset to draft."))

    def action_reject(self):
        self.ensure_one()
        if not self.can_reject:
            raise UserError(_("You cannot reject this request at the current stage."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Reject Request"),
            "res_model": "pr.employee.service.request.reject.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_request_id": self.id},
        }

    def _set_rejected(self, reason):
        for rec in self:
            rec.write({"state": "rejected", "rejection_reason": reason})
            rec.message_post(body=_("Request rejected: %s") % reason)

    def action_open_payment_voucher(self):
        self.ensure_one()
        voucher = self.cash_payment_id or self.bank_payment_id
        if not voucher:
            raise UserError(_("No payment voucher has been created yet."))
        self._copy_attachments_to(voucher)
        return {
            "type": "ir.actions.act_window",
            "name": _("Payment Voucher"),
            "res_model": voucher._name,
            "view_mode": "form",
            "res_id": voucher.id,
            "target": "current",
        }

    def action_open_payment_request(self):
        self.ensure_one()
        if not self.payment_request_id:
            raise UserError(_("No payment request has been created yet."))
        self._copy_attachments_to(self.payment_request_id)
        return {
            "type": "ir.actions.act_window",
            "name": _("Payment Request"),
            "res_model": "pr.employee.payment.request",
            "view_mode": "form",
            "res_id": self.payment_request_id.id,
            "target": "current",
        }

    def _prepare_payment_request_lines(self):
        self.ensure_one()
        expense_account_id = self.expense_account_id.id if self.expense_account_id else False
        if self.request_type in IQAMA_REQUEST_TYPES:
            if self.request_type == "iqama_new":
                moi_label = _("MOI fee - New Iqama - %s") % self.employee_id.name
                mol_label = _("MOL fee - New Work Permit - %s") % self.employee_id.name
            else:
                moi_label = _("MOI fee - Iqama renewal - %s") % self.employee_id.name
                mol_label = _("MOL fee - Work Permit renewal - %s") % self.employee_id.name
            return [
                (0, 0, {
                    "description": description,
                    "amount": line_amount,
                    "expense_account_id": expense_account_id,
                })
                for description, line_amount in (
                    (moi_label, self.moi_fee_amount),
                    (mol_label, self.mol_fee_amount),
                )
                if line_amount > 0.0
            ]
        return [(0, 0, {
            "description": self._get_payment_description(),
            "amount": self._get_payment_amount(),
            "expense_account_id": expense_account_id,
        })]

    def _create_payment_request(self, notify_accounts=True):
        self.ensure_one()
        if self._is_non_financial_request() or self._is_historical_company_paid_exit_reentry():
            raise UserError(_("Non-financial and historical requests do not create payment requests or accounting vouchers."))
        if self.payment_request_id:
            if self.payment_request_id.state == "cancelled":
                self.payment_request_id.state = "requested"
            self._copy_attachments_to(self.payment_request_id)
            return self.payment_request_id
        if self.cash_payment_id or self.bank_payment_id:
            raise UserError(_("A payment voucher already exists for this request."))
        amount = self._get_payment_amount()
        self._check_selected_budget_or_raise(amount)
        payment_request = self.env["pr.employee.payment.request"].sudo().create({
            "service_request_id": self.id,
            "requested_user_id": self.requested_by_id.id or self.env.user.id,
            "employee_id": self.employee_id.id,
            "company_id": self.company_id.id,
            "expense_bucket_id": self.expense_bucket_id.id,
            "cost_center_id": self.cost_center_id.id,
            "line_ids": self._prepare_payment_request_lines(),
        })
        self.payment_request_id = payment_request.id
        self._copy_attachments_to(payment_request)
        if notify_accounts:
            payment_request._notify_accounts()
        return payment_request

    def _copy_attachments_to(self, target):
        self.ensure_one()
        source_attachments = self._get_supporting_attachments()
        if not target or not source_attachments:
            return self.env["ir.attachment"]
        Attachment = self.env["ir.attachment"].sudo()
        existing = Attachment.search([
            ("res_model", "=", target._name),
            ("res_id", "=", target.id),
        ])
        existing_keys = {
            (attachment.name, attachment.checksum)
            for attachment in existing
        }
        linked_attachments = self.env["ir.attachment"]
        for attachment in source_attachments:
            key = (attachment.name, attachment.checksum)
            if key in existing_keys:
                linked_attachments |= existing.filtered(
                    lambda existing_attachment: (
                        existing_attachment.name,
                        existing_attachment.checksum,
                    ) == key
                )[:1]
                continue
            copied_attachment = attachment.copy({
                "res_model": target._name,
                "res_id": target.id,
                "res_field": False,
            })
            linked_attachments |= copied_attachment
            existing_keys.add(key)
        if linked_attachments and "attachment_ids" in target._fields:
            target.sudo().write({
                "attachment_ids": [(4, attachment.id) for attachment in linked_attachments],
            })
        return linked_attachments

    def _create_payment_voucher(self):
        self.ensure_one()
        if self._is_non_financial_request() or self._is_historical_company_paid_exit_reentry():
            raise UserError(_("Non-financial and historical requests do not create payment vouchers."))
        existing_voucher = self.cash_payment_id or self.bank_payment_id
        if existing_voucher:
            return existing_voucher

        amount = self._get_payment_amount()
        line_vals = {
            "account_id": self.expense_account_id.id,
            "description": self._get_payment_description(),
            "reference_number": self.name,
            "amount": amount,
        }
        partner = self._get_employee_partner()
        if partner:
            line_vals["partner_id"] = partner.id
        analytic_distribution = self._get_employee_analytic_distribution()
        if analytic_distribution:
            line_vals["analytic_distribution"] = analytic_distribution
        employee_cost_center = self._get_employee_cost_center()
        if employee_cost_center and self.payment_method == "cash":
            line_vals["cs_employee_id"] = employee_cost_center.id
        if employee_cost_center and self.payment_method == "bank":
            line_vals["cs_employee_id"] = employee_cost_center.id

        payment_vals = {
            "account_id": self.payment_account_id.id,
            "company_id": self.company_id.id,
            "description": self._get_payment_description(),
            "accounting_date": fields.Date.context_today(self),
            "employee_service_request_id": self.id,
        }
        if self.payment_method == "cash":
            line_vals = {key: value for key, value in line_vals.items() if key in self.env["pr.account.cash.payment.line"]._fields}
            payment_vals["cash_payment_line_ids"] = [(0, 0, line_vals)]
            voucher = self.env["pr.account.cash.payment"].sudo().create(payment_vals)
            self.cash_payment_id = voucher.id
        else:
            line_vals = {key: value for key, value in line_vals.items() if key in self.env["pr.account.bank.payment.line"]._fields}
            payment_vals["bank_payment_line_ids"] = [(0, 0, line_vals)]
            voucher = self.env["pr.account.bank.payment"].sudo().create(payment_vals)
            self.bank_payment_id = voucher.id

        voucher.sudo().action_submit()
        self._copy_attachments_to(voucher)
        self.write({"payment_reference": voucher.name})
        return voucher

    def _mark_paid_from_voucher(self, voucher):
        for rec in self:
            if rec.state in ("paid", "issued"):
                continue
            rec.sudo().write({
                "state": "paid",
                "paid_date": fields.Date.context_today(rec),
                "payment_reference": voucher.name,
            })
            rec.message_post(body=_("Payment voucher %s was fully approved. Request marked as paid.") % voucher.display_name)

    def _issue_iqama_request(self):
        self.ensure_one()
        if self.request_type == "iqama_renewal" and not (self.qiwa_renewal_reference or "").strip():
            raise UserError(_("Please enter the Qiwa Renewal Reference before issuing the Iqama renewal."))
        self._check_new_or_renewal_target()
        iqama = self.iqama_id or (self._find_employee_iqama() if self.request_type == "iqama_renewal" else False)
        if not iqama:
            iqama = self.env["hr.employee.iqama"].sudo().create({
                "name": self._get_type_label(),
                "employee_id": self.employee_id.id,
                "identification_id": self.iqama_no,
                "place_of_issue": self.place_of_issue or False,
                "expiry_date": self.service_expiry_date,
                "state": "approve",
            })
        else:
            iqama.sudo().write({
                "identification_id": self.iqama_no,
                "place_of_issue": self.place_of_issue or False,
                "expiry_date": self.service_expiry_date,
                "state": "approve",
            })
        if self.iqama_line_id:
            self.iqama_line_id.sudo().state = "issued"
        else:
            self_relation = self._get_self_relation()
            line_vals = {
                "name": self.name,
                "iqama_id": iqama.id,
                "employee_id": self.employee_id.id,
                "relation_id": self_relation.id,
                "identification_id": self.iqama_no,
                "place_of_issue": self.place_of_issue or False,
                "from_date": self.service_from_date,
                "to_date": self.service_to_date,
                "expiry_date": self.service_expiry_date,
                "country_id": self.employee_id.country_id.id if self.employee_id.country_id else False,
                "amount": self._get_payment_amount(),
                "state": "issued",
            }
            iqama_line_model = self.env["hr.employee.iqama.line"]
            if self.payment_request_id and "payment_request_id" in iqama_line_model._fields:
                line_vals["payment_request_id"] = self.payment_request_id.id
            bank_payment = self.bank_payment_id or self.payment_request_id.bank_payment_id
            if bank_payment and "bank_payment_id" in iqama_line_model._fields:
                line_vals["bank_payment_id"] = bank_payment.id
            iqama_line = iqama_line_model.sudo().create(line_vals)
            self.iqama_line_id = iqama_line.id
        self.iqama_id = iqama.id
        self._copy_attachments_to(iqama)
        work_permit = self._create_or_update_combined_work_permit()
        self.with_context(skip_employee_service_request_lock=True).write({
            "state": "issued",
            "issue_date": self.issue_date or fields.Date.context_today(self),
            "work_permit_id": work_permit.id,
        })
        message = (
            _("New Iqama and Work Permit records have been created.")
            if self.request_type == "iqama_new"
            else _("Iqama and Work Permit renewal has been issued.")
        )
        self.message_post(body=message)

    def _issue_medical_insurance(self):
        self.ensure_one()
        self._check_new_or_renewal_target()
        insurance = self.insurance_id or (
            self._find_employee_insurance() if self.request_type == "medical_insurance_renewal" else False
        )
        if not insurance:
            insurance = self.env["hr.employee.medical.insurance"].sudo().create({
                "name": self._get_type_label(),
                "employee_id": self.employee_id.id,
                "identification_id": self.iqama_no,
                "insurance_company": self.insurance_company,
                "insurance_category": self.insurance_category,
                "expiry_date": self.service_expiry_date,
                "state": "approve",
            })
        else:
            insurance.sudo().write({
                "identification_id": self.iqama_no,
                "insurance_company": self.insurance_company,
                "insurance_category": self.insurance_category,
                "expiry_date": self.service_expiry_date,
                "state": "approve",
            })
        if self.insurance_line_id:
            self.insurance_line_id.sudo().state = "issued"
        else:
            self_relation = self._get_self_relation()
            line_vals = {
                "name": self.name,
                "insurance_id": insurance.id,
                "employee_id": self.employee_id.id,
                "relation_id": self_relation.id,
                "identification_id": self.iqama_no,
                "insurance_company": self.insurance_company,
                "insurance_category": self.insurance_category,
                "from_date": self.service_from_date,
                "to_date": self.service_to_date,
                "expiry_date": self.service_expiry_date,
                "country_id": self.employee_id.country_id.id if self.employee_id.country_id else False,
                "amount": self._get_payment_amount(),
                "state": "issued",
            }
            insurance_line_model = self.env["hr.employee.medical.insurance.line"]
            if self.payment_request_id and "payment_request_id" in insurance_line_model._fields:
                line_vals["payment_request_id"] = self.payment_request_id.id
            bank_payment = self.bank_payment_id or self.payment_request_id.bank_payment_id
            if bank_payment and "bank_payment_id" in insurance_line_model._fields:
                line_vals["bank_payment_id"] = bank_payment.id
            insurance_line = insurance_line_model.sudo().create(line_vals)
            self.insurance_line_id = insurance_line.id
        self.insurance_id = insurance.id
        self._copy_attachments_to(insurance)
        self.with_context(skip_employee_service_request_lock=True).write({
            "state": "issued",
            "issue_date": self.issue_date or fields.Date.context_today(self),
        })
        message = (
            _("New medical insurance record has been created.")
            if self.request_type == "medical_insurance_new"
            else _("Medical insurance renewal has been issued.")
        )
        self.message_post(body=message)

    def _create_or_update_combined_work_permit(self):
        self.ensure_one()
        work_permit = self.work_permit_id or self._find_employee_work_permit()
        if not self.issue_date:
            raise UserError(_("Please enter the Iqama / Work Permit issuance date."))
        visa_number = self.visa_number or self.iqama_no or self.passport_no or self.name
        vals = {
            "name": self.name,
            "employee_id": self.employee_id.id,
            "visa_number": visa_number,
            "iqama_profession": self.iqama_profession or self.employee_id.job_id.name or _("To Be Confirmed"),
            "work_permit_fees": self._get_payment_amount(),
            "iqama_issuance_date": self.issue_date,
            "iqama_expiry_date": self.service_expiry_date,
            "work_permit_expiry_date": self.work_permit_expiry_date,
            "state": "issued",
            "payment_state": "paid",
        }
        if work_permit:
            work_permit.sudo().write(vals)
        else:
            work_permit = self.env["hr.work.permit"].sudo().create(vals)
        bank_payment = self.bank_payment_id or self.payment_request_id.bank_payment_id
        if bank_payment and "bank_payment_id" in work_permit._fields:
            work_permit.sudo().bank_payment_id = bank_payment.id
        self._copy_attachments_to(work_permit)
        if self.visa_number != visa_number:
            self.with_context(skip_employee_service_request_lock=True).visa_number = visa_number
        return work_permit

    def _get_self_relation(self):
        relation = self.env.ref("pr_hr.employee_dependent_relationship_self", raise_if_not_found=False)
        if not relation:
            relation = self.env["hr.employee.dependent.relation"].sudo().search([("name", "=ilike", "Self")], limit=1)
        if not relation:
            raise UserError(_("Please configure the Self dependent relation before issuing this request."))
        return relation

    def _find_employee_iqama(self):
        self.ensure_one()
        domain = [("employee_id", "=", self.employee_id.id)]
        if self.iqama_no:
            exact = self.env["hr.employee.iqama"].sudo().search(domain + [("identification_id", "=", self.iqama_no)], limit=1)
            if exact:
                return exact
        return self.env["hr.employee.iqama"].sudo().search(domain, order="id desc", limit=1)

    def _find_employee_insurance(self):
        self.ensure_one()
        domain = [("employee_id", "=", self.employee_id.id)]
        if self.iqama_no:
            exact = self.env["hr.employee.medical.insurance"].sudo().search(
                domain + [("identification_id", "=", self.iqama_no)],
                limit=1,
            )
            if exact:
                return exact
        return self.env["hr.employee.medical.insurance"].sudo().search(domain, order="id desc", limit=1)

    def _find_employee_work_permit(self):
        self.ensure_one()
        domain = [("employee_id", "=", self.employee_id.id)]
        if self.visa_number:
            exact = self.env["hr.work.permit"].sudo().search(domain + [("visa_number", "=", self.visa_number)], limit=1)
            if exact:
                return exact
        return self.env["hr.work.permit"].sudo().search(domain, order="id desc", limit=1)

    @staticmethod
    def _next_service_from_date(lines):
        if not lines:
            return False
        to_dates = lines.filtered("to_date").mapped("to_date")
        return max(to_dates) + relativedelta(days=1) if to_dates else False

    def _get_payment_amount(self):
        self.ensure_one()
        if self._is_non_financial_request() or self._is_historical_company_paid_exit_reentry():
            return 0.0
        if self.request_type in IQAMA_REQUEST_TYPES:
            return self._get_requested_compliance_amount()
        if self.approved_amount:
            return self.approved_amount
        if self.request_type == "exit_reentry":
            return self.visa_fee
        return self.requested_amount

    def _get_requested_compliance_amount(self):
        self.ensure_one()
        if self.request_type in IQAMA_REQUEST_TYPES:
            return (self.moi_fee_amount or 0.0) + (self.mol_fee_amount or 0.0)
        return self.requested_amount

    def _get_payment_description(self):
        self.ensure_one()
        if self.request_type == "iqama_new":
            return _("%(request)s - New Iqama & Work Permit - %(employee)s (MOI %(moi).2f + MOL %(mol).2f)") % {
                "request": self.name,
                "employee": self.employee_id.name,
                "moi": self.moi_fee_amount,
                "mol": self.mol_fee_amount,
            }
        if self.request_type == "iqama_renewal":
            return _("%(request)s - Iqama & Work Permit renewal - %(employee)s (MOI %(moi).2f + MOL %(mol).2f)") % {
                "request": self.name,
                "employee": self.employee_id.name,
                "moi": self.moi_fee_amount,
                "mol": self.mol_fee_amount,
            }
        return _("%s - %s - %s") % (self.name, self._get_type_label(), self.employee_id.name)

    def _get_type_label(self):
        self.ensure_one()
        return dict(self._fields["request_type"].selection).get(self.request_type, _("Request"))

    def _get_employee_account(self):
        self.ensure_one()
        employee = self.employee_id.sudo()
        if "employee_account_id" in employee._fields and employee.employee_account_id:
            return employee.employee_account_id
        return self.env["account.account"]

    def _get_employee_cost_center(self):
        self.ensure_one()
        if self.cost_center_id:
            return self.cost_center_id
        employee = self.employee_id.sudo()
        if "employee_cost_center_id" in employee._fields and employee.employee_cost_center_id:
            return employee.employee_cost_center_id
        return self.env["account.analytic.account"]

    def _get_employee_analytic_distribution(self):
        self.ensure_one()
        employee_cost_center = self._get_employee_cost_center()
        if not employee_cost_center:
            return False
        if employee_cost_center == self.cost_center_id:
            return {str(employee_cost_center.id): 100.0}
        analytic_distribution = {}
        for field_name in ("project_id", "section_id", "department_id"):
            account = getattr(employee_cost_center, field_name, False)
            if account:
                analytic_distribution[str(account.id)] = 100.0
        analytic_distribution[str(employee_cost_center.id)] = 100.0
        return analytic_distribution

    def _get_employee_partner(self):
        self.ensure_one()
        employee = self.employee_id.sudo()
        if "work_contact_id" in employee._fields and employee.work_contact_id:
            return employee.work_contact_id
        if "address_home_id" in employee._fields and employee.address_home_id:
            return employee.address_home_id
        return self.env["res.partner"]

    def _get_default_payment_account(self):
        self.ensure_one()
        config_key = "pr_employee_service_requests.%s_account_id" % (self.payment_method or "bank")
        try:
            account_id = int(self.env["ir.config_parameter"].sudo().get_param(config_key, "0") or 0)
        except ValueError:
            account_id = 0
        if account_id:
            account = self.env["account.account"].sudo().browse(account_id).exists()
            if account:
                return account

        codes = ["1001.02.00.07"] if self.payment_method == "bank" else ["1001.01.00.01", "1001.01.00.02"]
        account = self.env["account.account"].sudo().search([("code", "in", codes)], limit=1)
        if account:
            return account

        code_prefix = "1001.02" if self.payment_method == "bank" else "1001.01"
        account = self.env["account.account"].sudo().search([("code", "=like", code_prefix + "%")], order="code", limit=1)
        if account:
            return account

        return self.env["account.account"].sudo().search([("account_type", "=", "asset_cash")], order="code", limit=1)

    def _get_default_hr_cost_center(self):
        self.ensure_one()
        employee = self.employee_id.sudo()
        for field_name in (
            "employee_cost_center_id",
            "project_cost_center_id",
            "section_cost_center_id",
            "department_cost_center_id",
        ):
            if field_name in employee._fields:
                cost_center = employee[field_name]
                if cost_center:
                    return cost_center
        department = employee.department_id
        if department and "department_cost_center_id" in department._fields and department.department_cost_center_id:
            return department.department_cost_center_id
        return self.env["account.analytic.account"]

    def _get_default_hr_budget(self, cost_center=False):
        self.ensure_one()
        cost_center = cost_center or self.cost_center_id
        if not cost_center:
            return self.env["crossovered.budget"]
        target_date = self._get_budget_check_date()
        return self.env["crossovered.budget"].sudo().search([
            ("state", "in", ["validate", "done"]),
            ("date_from", "<=", target_date),
            ("date_to", ">=", target_date),
            ("crossovered_budget_line.analytic_account_id", "=", cost_center.id),
            ("pr_under_revision", "=", False),
        ], order="date_from desc, id desc", limit=1)

    def _check_selected_budget_or_raise(self, amount=False):
        self.ensure_one()
        if not self.expense_bucket_id:
            raise UserError(_("Please select the approved Budget."))
        if not self.cost_center_id:
            raise UserError(_("Please select the Cost Center."))
        # Approvers such as MD may lack direct read ACLs on crossovered.budget or analytic accounts.
        budget = self.expense_bucket_id.sudo()
        cost_center = self.cost_center_id.sudo()
        budget._check_active_for_date(self._get_budget_check_date())
        remaining_by_cost_center = budget._get_remaining_by_cost_center()
        if cost_center.id not in remaining_by_cost_center:
            raise UserError(
                _("Cost Center %(cc)s is not included in Budget %(budget)s.")
                % {"cc": cost_center.display_name, "budget": budget.display_name}
            )
        amount = amount if amount is not False else self._get_payment_amount()
        remaining = remaining_by_cost_center.get(cost_center.id, 0.0)
        if amount > remaining:
            raise UserError(
                _("Insufficient budget for %(cc)s. Remaining: %(remaining).2f, Required: %(amount).2f")
                % {"cc": cost_center.display_name, "remaining": remaining, "amount": amount}
            )

    def _get_budget_check_date(self):
        self.ensure_one()
        return (
            self.expense_date
            or self.travel_date
            or self.service_from_date
            or self.issue_date
            or self.request_date
            or fields.Date.context_today(self)
        )


class PrEmployeeServiceRequestRejectWizard(models.TransientModel):
    _name = "pr.employee.service.request.reject.wizard"
    _description = "Employee Service Request Reject Wizard"

    request_id = fields.Many2one("pr.employee.service.request", string="Request", required=True)
    rejection_reason = fields.Text(string="Rejection Reason", required=True)

    def action_confirm_reject(self):
        self.ensure_one()
        self.request_id._set_rejected(self.rejection_reason)
        return {"type": "ir.actions.act_window_close"}


class PrEmployeePaymentRequest(models.Model):
    _name = "pr.employee.payment.request"
    _description = "Employee Payment Request"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"

    name = fields.Char(string="Request Number", default="New", readonly=True, copy=False, tracking=True)
    service_request_id = fields.Many2one(
        "pr.employee.service.request",
        string="Employee Service Request",
        readonly=True,
        copy=False,
        tracking=True,
    )
    iqama_line_id = fields.Many2one(
        "hr.employee.iqama.line",
        string="Iqama Request",
        readonly=True,
        copy=False,
        tracking=True,
    )
    insurance_line_id = fields.Many2one(
        "hr.employee.medical.insurance.line",
        string="Medical Insurance Request",
        readonly=True,
        copy=False,
        tracking=True,
    )
    requested_user_id = fields.Many2one(
        "res.users",
        string="Requested By",
        default=lambda self: self.env.user,
        readonly=True,
        tracking=True,
    )
    request_date = fields.Date(
        string="Request Date",
        default=fields.Date.context_today,
        readonly=True,
        tracking=True,
    )
    employee_id = fields.Many2one("hr.employee", string="Employee", required=True, readonly=True, tracking=True)
    department_id = fields.Many2one("hr.department", related="employee_id.department_id", store=True, readonly=True)
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        default=lambda self: self.env.company,
        required=True,
        readonly=True,
    )
    currency_id = fields.Many2one("res.currency", related="company_id.currency_id", readonly=True)
    expense_bucket_id = fields.Many2one(
        "crossovered.budget",
        string="Budget",
        required=True,
        readonly=True,
        tracking=True,
    )
    cost_center_id = fields.Many2one(
        "account.analytic.account",
        string="Cost Center",
        required=True,
        readonly=True,
        tracking=True,
    )
    transfer_type = fields.Selection(
        [("cash", "Cash"), ("bank", "Bank Transfer")],
        string="Transfer Type",
        tracking=True,
        copy=False,
    )
    pay_from_account_id = fields.Many2one(
        "account.account",
        string="Pay From Account",
        tracking=True,
        copy=False,
        help="Cash or bank account credited by the generated CPV/BPV.",
    )
    line_ids = fields.One2many(
        "pr.employee.payment.request.line",
        "payment_request_id",
        string="Payment Lines",
        copy=True,
    )
    attachment_ids = fields.Many2many(
        "ir.attachment",
        "pr_employee_payment_request_attachment_rel",
        "payment_request_id",
        "attachment_id",
        string="Attachments",
        copy=False,
        help="Supporting documents copied from the employee service request and then copied to the generated CPV/BPV.",
    )
    total_amount = fields.Monetary(
        string="Total Amount",
        currency_field="currency_id",
        compute="_compute_total_amount",
        store=True,
    )
    state = fields.Selection(
        [
            ("requested", "Requested"),
            ("voucher_created", "Voucher Created"),
            ("cancelled", "Cancelled"),
        ],
        string="Status",
        default="requested",
        tracking=True,
        copy=False,
    )
    cash_payment_id = fields.Many2one(
        "pr.account.cash.payment",
        string="CPV",
        readonly=True,
        copy=False,
        tracking=True,
    )
    bank_payment_id = fields.Many2one(
        "pr.account.bank.payment",
        string="BPV",
        readonly=True,
        copy=False,
        tracking=True,
    )
    attachment_count = fields.Integer(string="Attachments", compute="_compute_attachment_count")

    _sql_constraints = [
        (
            "pr_employee_payment_request_service_unique",
            "unique(service_request_id)",
            "A payment request already exists for this employee service request.",
        ),
        (
            "pr_employee_payment_request_iqama_unique",
            "unique(iqama_line_id)",
            "A payment request already exists for this Iqama request.",
        ),
        (
            "pr_employee_payment_request_insurance_unique",
            "unique(insurance_line_id)",
            "A payment request already exists for this medical insurance request.",
        ),
    ]

    def _is_accounting_epr_user(self):
        return any(self.env.user.has_group(xmlid) for xmlid in ACCOUNTING_GROUP_XML_IDS)

    def _apply_ir_rules(self, query, mode="read"):
        if mode in ACCOUNTING_EPR_RULE_BYPASS_MODES and self._is_accounting_epr_user():
            return
        return super()._apply_ir_rules(query, mode=mode)

    def check_access_rule(self, operation):
        if operation in ACCOUNTING_EPR_RULE_BYPASS_MODES and self._is_accounting_epr_user():
            return True
        return super().check_access_rule(operation)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "New") == "New":
                vals["name"] = self.env["ir.sequence"].next_by_code("pr.employee.payment.request") or "New"
        records = super().create(vals_list)
        for record in records:
            if record.service_request_id:
                record.service_request_id.payment_request_id = record.id
            if record.iqama_line_id and "payment_request_id" in record.iqama_line_id._fields:
                record.iqama_line_id.payment_request_id = record.id
            if record.insurance_line_id and "payment_request_id" in record.insurance_line_id._fields:
                record.insurance_line_id.payment_request_id = record.id
        return records

    @api.depends("line_ids.amount")
    def _compute_total_amount(self):
        for rec in self:
            rec.total_amount = sum(rec.line_ids.mapped("amount"))

    @api.depends("attachment_ids", "service_request_id", "service_request_id.attachment_ids")
    def _compute_attachment_count(self):
        for rec in self:
            rec.attachment_count = len(rec._get_supporting_attachments())

    def _get_supporting_attachments(self):
        self.ensure_one()
        Attachment = self.env["ir.attachment"]
        own_attachments = self.attachment_ids.sudo() | Attachment.sudo().search([
            ("res_model", "=", self._name),
            ("res_id", "=", self.id),
        ])
        source_attachments = Attachment
        if self.service_request_id:
            source_attachments |= self.service_request_id._get_supporting_attachments()
        if self.iqama_line_id:
            source_attachments |= Attachment.sudo().search([
                ("res_model", "=", self.iqama_line_id._name),
                ("res_id", "=", self.iqama_line_id.id),
            ])
            if self.iqama_line_id.iqama_id:
                source_attachments |= Attachment.sudo().search([
                    ("res_model", "=", self.iqama_line_id.iqama_id._name),
                    ("res_id", "=", self.iqama_line_id.iqama_id.id),
                ])
        if self.insurance_line_id:
            source_attachments |= Attachment.sudo().search([
                ("res_model", "=", self.insurance_line_id._name),
                ("res_id", "=", self.insurance_line_id.id),
            ])
            if self.insurance_line_id.insurance_id:
                source_attachments |= Attachment.sudo().search([
                    ("res_model", "=", self.insurance_line_id.insurance_id._name),
                    ("res_id", "=", self.insurance_line_id.insurance_id.id),
                ])

        unique_ids = []
        seen_keys = set()
        for attachment in own_attachments | source_attachments:
            key = (
                attachment.name,
                attachment.checksum or attachment.url or attachment.store_fname or attachment.id,
            )
            if key in seen_keys:
                continue
            seen_keys.add(key)
            unique_ids.append(attachment.id)
        return Attachment.browse(unique_ids)

    def action_view_attachments(self):
        self.ensure_one()
        return _open_attachment_preview_action(
            self,
            self._get_supporting_attachments(),
            _("Attachments - %s") % self.display_name,
        )

    def _copy_attachments_to(self, target):
        self.ensure_one()
        source_attachments = self._get_supporting_attachments()
        if not target or not source_attachments:
            return self.env["ir.attachment"]
        Attachment = self.env["ir.attachment"].sudo()
        existing = Attachment.search([
            ("res_model", "=", target._name),
            ("res_id", "=", target.id),
        ])
        existing_keys = {
            (attachment.name, attachment.checksum)
            for attachment in existing
        }
        linked_attachments = self.env["ir.attachment"]
        for attachment in source_attachments:
            key = (attachment.name, attachment.checksum)
            if key in existing_keys:
                linked_attachments |= existing.filtered(
                    lambda existing_attachment: (
                        existing_attachment.name,
                        existing_attachment.checksum,
                    ) == key
                )[:1]
                continue
            copied_attachment = attachment.copy({
                "res_model": target._name,
                "res_id": target.id,
                "res_field": False,
            })
            linked_attachments |= copied_attachment
            existing_keys.add(key)
        if linked_attachments and "attachment_ids" in target._fields:
            target.sudo().write({
                "attachment_ids": [(4, attachment.id) for attachment in linked_attachments],
            })
        return linked_attachments

    @api.onchange("transfer_type")
    def _onchange_transfer_type(self):
        for rec in self:
            rec.pay_from_account_id = rec._get_default_payment_account(rec.transfer_type)

    def _get_default_payment_account(self, transfer_type=False):
        transfer_type = transfer_type or self.transfer_type or "bank"
        codes = ["1001.02.00.07"] if transfer_type == "bank" else ["1001.01.00.01", "1001.01.00.02"]
        account = self.env["account.account"].sudo().search([("code", "in", codes)], limit=1)
        if account:
            return account
        code_prefix = "1001.02" if transfer_type == "bank" else "1001.01"
        account = self.env["account.account"].sudo().search([("code", "=like", code_prefix + "%")], order="code", limit=1)
        if account:
            return account
        return self.env["account.account"].sudo().search([("account_type", "=", "asset_cash")], order="code", limit=1)

    def _check_account_user(self):
        user = self.env.user
        if not any(user.has_group(xmlid) for xmlid in ACCOUNTING_GROUP_XML_IDS):
            raise UserError(_("Only Accounts users can create payment vouchers."))

    def _notify_accounts(self):
        users = self.env["res.users"]
        for xmlid in ACCOUNTING_GROUP_XML_IDS:
            group = self.env.ref(xmlid, raise_if_not_found=False)
            if group:
                users |= group.users
        users = users.filtered(lambda user: user.active)
        activity_type = self.env.ref("mail.mail_activity_data_todo", raise_if_not_found=False)
        for rec in self:
            for user in users:
                if activity_type:
                    rec.activity_schedule(
                        activity_type_id=activity_type.id,
                        user_id=user.id,
                        summary=_("Employee Payment Request"),
                        note=_("Please review payment request %s and create the CPV/BPV.") % rec.display_name,
                    )

    def _check_ready_for_voucher(self):
        for rec in self:
            if rec.state == "cancelled":
                raise UserError(_("Cancelled payment requests cannot create vouchers."))
            if rec.cash_payment_id or rec.bank_payment_id:
                raise UserError(_("A payment voucher already exists for payment request %s.") % rec.name)
            if rec.service_request_id and (rec.service_request_id.cash_payment_id or rec.service_request_id.bank_payment_id):
                raise UserError(_("A payment voucher already exists for employee request %s.") % rec.service_request_id.name)
            if not rec.transfer_type:
                raise UserError(_("Please select Transfer Type: Cash or Bank Transfer."))
            if not rec.pay_from_account_id:
                raise UserError(_("Please select the Pay From Account."))
            if not rec.expense_bucket_id:
                raise UserError(_("Please select the approved Budget."))
            if not rec.cost_center_id:
                raise UserError(_("Please select the Cost Center."))
            if not rec.line_ids:
                raise UserError(_("This payment request has no lines."))
            missing_accounts = rec.line_ids.filtered(lambda line: not line.expense_account_id)
            if missing_accounts:
                raise UserError(_("Please select an Expense Account on every payment request line."))
            invalid_lines = rec.line_ids.filtered(lambda line: line.amount <= 0.0)
            if invalid_lines:
                raise UserError(_("Payment request lines must have a positive amount."))
            rec._check_selected_budget_or_raise()

    def _check_selected_budget_or_raise(self, amount=False):
        for rec in self:
            # Read budget lines with sudo so non-accounting approvers can still trigger budget validation.
            budget = rec.expense_bucket_id.sudo()
            cost_center = rec.cost_center_id.sudo()
            budget._check_active_for_date(rec.request_date)
            remaining_by_cost_center = budget._get_remaining_by_cost_center()
            if cost_center.id not in remaining_by_cost_center:
                raise UserError(
                    _("Cost Center %(cc)s is not included in Budget %(budget)s.")
                    % {"cc": cost_center.display_name, "budget": budget.display_name}
                )
            amount_to_check = amount if amount is not False else rec.total_amount
            remaining = remaining_by_cost_center.get(cost_center.id, 0.0)
            if rec.state in ("requested", "voucher_created"):
                # Active EPRs already reserve budget in po_spent_amount; exclude own reservation when re-checking.
                remaining += rec.total_amount or 0.0
            if amount_to_check > remaining:
                raise UserError(
                    _("Insufficient budget for %(cc)s. Remaining: %(remaining).2f, Required: %(amount).2f")
                    % {
                        "cc": cost_center.display_name,
                        "remaining": remaining,
                        "amount": amount_to_check,
                    }
                )

    def _get_employee_partner(self):
        self.ensure_one()
        employee = self.employee_id.sudo()
        if "work_contact_id" in employee._fields and employee.work_contact_id:
            return employee.work_contact_id
        if "address_home_id" in employee._fields and employee.address_home_id:
            return employee.address_home_id
        return self.env["res.partner"]

    def _prepare_voucher_line_vals(self):
        self.ensure_one()
        line_vals = []
        partner = self._get_employee_partner()
        cost_center_is_project = getattr(self.cost_center_id, "analytic_plan_type", False) == "project"
        cost_center_is_employee = getattr(self.cost_center_id, "analytic_plan_type", False) == "employee"
        for line in self.line_ids:
            amount = line.amount or 0.0
            if amount <= 0.0:
                continue
            line_vals.append({
                "account_id": line.expense_account_id.id,
                "description": line.description or self.name,
                "reference_number": self.name,
                "budget_cost_center_id": self.cost_center_id.id,
                "partner_id": partner.id if partner else False,
                "amount": amount,
                "cs_project_id": self.cost_center_id.id if cost_center_is_project else False,
                "cs_employee_id": self.cost_center_id.id if cost_center_is_employee else False,
                "analytic_distribution": {str(self.cost_center_id.id): 100.0},
            })
        if not line_vals:
            raise UserError(_("Payment request has no positive amount lines to create a voucher."))
        return line_vals

    def _filter_model_vals(self, model_name, vals):
        model_fields = self.env[model_name]._fields
        return {key: value for key, value in vals.items() if key in model_fields}

    def action_create_payment_voucher(self):
        self._check_account_user()
        voucher = False
        voucher_model = False
        for rec in self:
            rec._check_ready_for_voucher()
            line_vals = rec._prepare_voucher_line_vals()
            common_vals = {
                "account_id": rec.pay_from_account_id.id,
                "company_id": rec.company_id.id,
                "description": _("Generated from Employee payment request %s") % rec.name,
                "accounting_date": fields.Date.context_today(rec),
                "employee_payment_request_id": rec.id,
            }
            if rec.service_request_id:
                common_vals["employee_service_request_id"] = rec.service_request_id.id
            if rec.iqama_line_id:
                common_vals["iqama_line_id"] = rec.iqama_line_id.id
            if rec.insurance_line_id:
                common_vals["insurance_line_id"] = rec.insurance_line_id.id

            if rec.transfer_type == "cash":
                voucher_model = "pr.account.cash.payment"
                voucher_vals = rec._filter_model_vals(voucher_model, common_vals)
                line_model = "pr.account.cash.payment.line"
                voucher = self.env[voucher_model].sudo().create({
                    **voucher_vals,
                    "cash_payment_line_ids": [
                        (0, 0, rec._filter_model_vals(line_model, vals)) for vals in line_vals
                    ],
                })
                rec.cash_payment_id = voucher.id
                if rec.service_request_id:
                    rec.service_request_id.sudo().cash_payment_id = voucher.id
            else:
                voucher_model = "pr.account.bank.payment"
                voucher_vals = rec._filter_model_vals(voucher_model, common_vals)
                line_model = "pr.account.bank.payment.line"
                voucher = self.env[voucher_model].sudo().create({
                    **voucher_vals,
                    "bank_payment_line_ids": [
                        (0, 0, rec._filter_model_vals(line_model, vals)) for vals in line_vals
                    ],
                })
                rec.bank_payment_id = voucher.id
                if rec.service_request_id:
                    rec.service_request_id.sudo().bank_payment_id = voucher.id
                if rec.iqama_line_id and "bank_payment_id" in rec.iqama_line_id._fields:
                    rec.iqama_line_id.sudo().bank_payment_id = voucher.id
                if rec.insurance_line_id and "bank_payment_id" in rec.insurance_line_id._fields:
                    rec.insurance_line_id.sudo().bank_payment_id = voucher.id

            rec.state = "voucher_created"
            rec._copy_attachments_to(voucher)
            if rec.service_request_id:
                rec.service_request_id.sudo().payment_reference = voucher.name
            rec.message_post(
                body=_("%s %s created in Draft.")
                % ("CPV" if rec.transfer_type == "cash" else "BPV", voucher.name),
                message_type="notification",
            )

        return {
            "type": "ir.actions.act_window",
            "name": _("Payment Voucher"),
            "res_model": voucher_model,
            "res_id": voucher.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_open_payment_voucher(self):
        self.ensure_one()
        voucher = self.cash_payment_id or self.bank_payment_id
        if not voucher:
            raise UserError(_("No payment voucher has been created yet."))
        self._copy_attachments_to(voucher)
        return {
            "type": "ir.actions.act_window",
            "name": _("Payment Voucher"),
            "res_model": voucher._name,
            "res_id": voucher.id,
            "view_mode": "form",
            "target": "current",
        }

    def _mark_source_paid_from_voucher(self, voucher):
        for rec in self:
            if rec.service_request_id:
                rec.service_request_id._mark_paid_from_voucher(voucher)
            if rec.iqama_line_id:
                vals = {"state": "issued"}
                if voucher._name == "pr.account.bank.payment" and "bank_payment_id" in rec.iqama_line_id._fields:
                    vals["bank_payment_id"] = voucher.id
                rec.iqama_line_id.sudo().write(vals)
            if rec.insurance_line_id:
                vals = {"state": "issued"}
                if voucher._name == "pr.account.bank.payment" and "bank_payment_id" in rec.insurance_line_id._fields:
                    vals["bank_payment_id"] = voucher.id
                rec.insurance_line_id.sudo().write(vals)

    def action_cancel(self):
        for rec in self:
            if rec.cash_payment_id or rec.bank_payment_id:
                raise UserError(_("Cannot cancel a request after a voucher has been created."))
            rec.state = "cancelled"


class PrEmployeePaymentRequestLine(models.Model):
    _name = "pr.employee.payment.request.line"
    _description = "Employee Payment Request Line"
    _order = "id"

    payment_request_id = fields.Many2one(
        "pr.employee.payment.request",
        required=True,
        ondelete="cascade",
    )
    company_id = fields.Many2one(related="payment_request_id.company_id", store=True, readonly=True)
    currency_id = fields.Many2one(related="payment_request_id.currency_id", readonly=True)
    description = fields.Char(string="Description", required=True)
    amount = fields.Monetary(string="Amount", currency_field="currency_id", readonly=True)
    expense_account_id = fields.Many2one(
        "account.account",
        string="Expense Account",
        domain="[('deprecated', '=', False)]",
    )
    remarks = fields.Char(string="Remarks")

    def write(self, vals):
        res = super().write(vals)
        if "expense_account_id" in vals and vals["expense_account_id"]:
            for line in self:
                sr = line.payment_request_id.service_request_id
                if sr and not sr.expense_account_id:
                    sr.with_context(skip_employee_service_request_lock=True).write({
                        "expense_account_id": vals["expense_account_id"]
                    })
        return res

    def _is_accounting_epr_user(self):
        return any(self.env.user.has_group(xmlid) for xmlid in ACCOUNTING_GROUP_XML_IDS)

    def _apply_ir_rules(self, query, mode="read"):
        if mode in ACCOUNTING_EPR_RULE_BYPASS_MODES and self._is_accounting_epr_user():
            return
        return super()._apply_ir_rules(query, mode=mode)

    def check_access_rule(self, operation):
        if operation in ACCOUNTING_EPR_RULE_BYPASS_MODES and self._is_accounting_epr_user():
            return True
        return super().check_access_rule(operation)

    @api.constrains("amount")
    def _check_positive_amount(self):
        for rec in self:
            if rec.amount <= 0.0:
                raise ValidationError(_("Payment request line amount must be greater than zero."))


class AccountCashPayment(models.Model):
    _inherit = "pr.account.cash.payment"

    employee_service_request_id = fields.Many2one(
        "pr.employee.service.request",
        string="Employee Request",
        readonly=True,
        copy=False,
        tracking=True,
    )
    employee_payment_request_id = fields.Many2one(
        "pr.employee.payment.request",
        string="Employee Payment Request",
        readonly=True,
        copy=False,
        tracking=True,
    )
    iqama_line_id = fields.Many2one("hr.employee.iqama.line", string="Iqama", readonly=True, copy=False, tracking=True)
    insurance_line_id = fields.Many2one(
        "hr.employee.medical.insurance.line",
        string="Insurance",
        readonly=True,
        copy=False,
        tracking=True,
    )

    def _check_employee_payment_request_budget(self, line_field):
        for voucher in self.filtered("employee_payment_request_id"):
            if voucher.state != "draft":
                continue
            amount = sum(voucher[line_field].mapped("total_amount"))
            voucher.employee_payment_request_id._check_selected_budget_or_raise(amount)

    def action_submit(self):
        self._check_employee_payment_request_budget("cash_payment_line_ids")
        return super().action_submit()

    def action_post(self):
        res = super().action_post()
        for rec in self.filtered("employee_payment_request_id"):
            rec.employee_payment_request_id._mark_source_paid_from_voucher(rec)
        for rec in self.filtered(lambda voucher: voucher.employee_service_request_id and not voucher.employee_payment_request_id):
            rec.employee_service_request_id._mark_paid_from_voucher(rec)
        for rec in self.filtered(lambda voucher: voucher.iqama_line_id and not voucher.employee_payment_request_id):
            rec.iqama_line_id.sudo().state = "issued"
        for rec in self.filtered(lambda voucher: voucher.insurance_line_id and not voucher.employee_payment_request_id):
            rec.insurance_line_id.sudo().state = "issued"
        return res


class AccountBankPayment(models.Model):
    _inherit = "pr.account.bank.payment"

    employee_service_request_id = fields.Many2one(
        "pr.employee.service.request",
        string="Employee Request",
        readonly=True,
        copy=False,
        tracking=True,
    )
    employee_payment_request_id = fields.Many2one(
        "pr.employee.payment.request",
        string="Employee Payment Request",
        readonly=True,
        copy=False,
        tracking=True,
    )

    def _check_employee_payment_request_budget(self, line_field):
        for voucher in self.filtered("employee_payment_request_id"):
            if voucher.state != "draft":
                continue
            amount = sum(voucher[line_field].mapped("total_amount"))
            voucher.employee_payment_request_id._check_selected_budget_or_raise(amount)

    def action_submit(self):
        self._check_employee_payment_request_budget("bank_payment_line_ids")
        return super().action_submit()

    def action_post(self):
        res = super().action_post()
        for rec in self.filtered("employee_payment_request_id"):
            rec.employee_payment_request_id._mark_source_paid_from_voucher(rec)
        for rec in self.filtered(lambda voucher: voucher.employee_service_request_id and not voucher.employee_payment_request_id):
            rec.employee_service_request_id._mark_paid_from_voucher(rec)
        return res


class HREmployeeIqamaLine(models.Model):
    _inherit = "hr.employee.iqama.line"

    payment_request_id = fields.Many2one(
        "pr.employee.payment.request",
        string="Payment Request",
        readonly=True,
        copy=False,
    )


class HREmployeeMedicalInsuranceLine(models.Model):
    _inherit = "hr.employee.medical.insurance.line"

    payment_request_id = fields.Many2one(
        "pr.employee.payment.request",
        string="Payment Request",
        readonly=True,
        copy=False,
    )


class HREmployeeIqamaLineAddWizard(models.Model):
    _inherit = "hr.employee.iqama.line.add.wizard"

    expense_bucket_id = fields.Many2one(
        "crossovered.budget",
        string="Budget",
        required=True,
        domain="[('state', 'in', ['validate', 'done']), ('pr_under_revision', '=', False)]",
    )
    cost_center_id = fields.Many2one(
        "account.analytic.account",
        string="Cost Center",
        required=True,
    )
    allowed_cost_center_ids = fields.Many2many(
        "account.analytic.account",
        compute="_compute_allowed_cost_center_ids",
        compute_sudo=True,
        store=False,
    )

    @api.depends(
        "expense_bucket_id",
        "expense_bucket_id.crossovered_budget_line",
        "expense_bucket_id.crossovered_budget_line.analytic_account_id",
    )
    def _compute_allowed_cost_center_ids(self):
        for rec in self:
            rec.allowed_cost_center_ids = _get_budget_cost_centers(
                self.env, rec.expense_bucket_id
            )

    def onchange(self, values, field_names, fields_spec):
        return super(
            HREmployeeIqamaLineAddWizard,
            self.with_context(
                pr_service_request_onchange_fields=tuple(field_names or ())
            ),
        ).onchange(values, field_names, fields_spec)

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        employee = self.env["hr.employee"].sudo().browse(values.get("employee_id") or self.env.context.get("default_employee_id"))
        cost_center = self._get_default_hr_cost_center(employee)
        if cost_center and "cost_center_id" in fields_list:
            values["cost_center_id"] = cost_center.id
        if cost_center and "expense_bucket_id" in fields_list:
            budget = self._get_default_hr_budget(cost_center, values.get("from_date"))
            if budget:
                values["expense_bucket_id"] = budget.id
        return values

    @api.onchange("employee_id", "from_date")
    def _onchange_hr_budget_fields(self):
        for rec in self:
            if rec.employee_id and not rec.cost_center_id and not rec.expense_bucket_id:
                rec.cost_center_id = rec._get_default_hr_cost_center(rec.employee_id)
            if rec.cost_center_id and not rec.expense_bucket_id:
                rec.expense_bucket_id = rec._get_default_hr_budget(rec.cost_center_id, rec.from_date)

    @api.onchange("expense_bucket_id")
    def _onchange_expense_bucket_id(self):
        changed_fields = self.env.context.get("pr_service_request_onchange_fields")
        is_direct_budget_edit = (
            changed_fields is None or "expense_bucket_id" in changed_fields
        )
        for rec in self:
            if is_direct_budget_edit:
                rec.cost_center_id = _get_default_cost_center_for_budget(
                    self.env, rec.expense_bucket_id
                )
            elif rec.expense_bucket_id and (
                not rec.cost_center_id
                or rec.cost_center_id not in rec.allowed_cost_center_ids
            ):
                rec.cost_center_id = _get_default_cost_center_for_budget(
                    self.env, rec.expense_bucket_id
                )

    @api.onchange("cost_center_id")
    def _onchange_cost_center_id(self):
        for rec in self:
            if rec.cost_center_id and not rec.expense_bucket_id:
                rec.expense_bucket_id = rec._get_default_hr_budget(rec.cost_center_id, rec.from_date)

    def _get_default_hr_cost_center(self, employee):
        employee = employee.sudo()
        for field_name in (
            "employee_cost_center_id",
            "project_cost_center_id",
            "section_cost_center_id",
            "department_cost_center_id",
        ):
            if field_name in employee._fields:
                cost_center = employee[field_name]
                if cost_center:
                    return cost_center
        department = employee.department_id
        if department and "department_cost_center_id" in department._fields and department.department_cost_center_id:
            return department.department_cost_center_id
        return self.env["account.analytic.account"]

    def _get_default_hr_budget(self, cost_center, target_date=False):
        if not cost_center:
            return self.env["crossovered.budget"]
        target_date = target_date or fields.Date.context_today(self)
        return self.env["crossovered.budget"].sudo().search([
            ("state", "in", ["validate", "done"]),
            ("date_from", "<=", target_date),
            ("date_to", ">=", target_date),
            ("crossovered_budget_line.analytic_account_id", "=", cost_center.id),
            ("pr_under_revision", "=", False),
        ], order="date_from desc, id desc", limit=1)


class HREmployeeMedicalInsuranceLineAddWizard(models.Model):
    _inherit = "hr.employee.medical.insurance.line.add.wizard"

    expense_bucket_id = fields.Many2one(
        "crossovered.budget",
        string="Budget",
        required=True,
        domain="[('state', 'in', ['validate', 'done']), ('pr_under_revision', '=', False)]",
    )
    cost_center_id = fields.Many2one(
        "account.analytic.account",
        string="Cost Center",
        required=True,
    )
    allowed_cost_center_ids = fields.Many2many(
        "account.analytic.account",
        compute="_compute_allowed_cost_center_ids",
        compute_sudo=True,
        store=False,
    )

    @api.depends(
        "expense_bucket_id",
        "expense_bucket_id.crossovered_budget_line",
        "expense_bucket_id.crossovered_budget_line.analytic_account_id",
    )
    def _compute_allowed_cost_center_ids(self):
        for rec in self:
            rec.allowed_cost_center_ids = _get_budget_cost_centers(
                self.env, rec.expense_bucket_id
            )

    def onchange(self, values, field_names, fields_spec):
        return super(
            HREmployeeMedicalInsuranceLineAddWizard,
            self.with_context(
                pr_service_request_onchange_fields=tuple(field_names or ())
            ),
        ).onchange(values, field_names, fields_spec)

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        employee = self.env["hr.employee"].sudo().browse(values.get("employee_id") or self.env.context.get("default_employee_id"))
        cost_center = self._get_default_hr_cost_center(employee)
        if cost_center and "cost_center_id" in fields_list:
            values["cost_center_id"] = cost_center.id
        if cost_center and "expense_bucket_id" in fields_list:
            budget = self._get_default_hr_budget(cost_center, values.get("from_date"))
            if budget:
                values["expense_bucket_id"] = budget.id
        return values

    @api.onchange("employee_id", "from_date")
    def _onchange_hr_budget_fields(self):
        for rec in self:
            if rec.employee_id and not rec.cost_center_id and not rec.expense_bucket_id:
                rec.cost_center_id = rec._get_default_hr_cost_center(rec.employee_id)
            if rec.cost_center_id and not rec.expense_bucket_id:
                rec.expense_bucket_id = rec._get_default_hr_budget(rec.cost_center_id, rec.from_date)

    @api.onchange("expense_bucket_id")
    def _onchange_expense_bucket_id(self):
        changed_fields = self.env.context.get("pr_service_request_onchange_fields")
        is_direct_budget_edit = (
            changed_fields is None or "expense_bucket_id" in changed_fields
        )
        for rec in self:
            if is_direct_budget_edit:
                rec.cost_center_id = _get_default_cost_center_for_budget(
                    self.env, rec.expense_bucket_id
                )
            elif rec.expense_bucket_id and (
                not rec.cost_center_id
                or rec.cost_center_id not in rec.allowed_cost_center_ids
            ):
                rec.cost_center_id = _get_default_cost_center_for_budget(
                    self.env, rec.expense_bucket_id
                )

    @api.onchange("cost_center_id")
    def _onchange_cost_center_id(self):
        for rec in self:
            if rec.cost_center_id and not rec.expense_bucket_id:
                rec.expense_bucket_id = rec._get_default_hr_budget(rec.cost_center_id, rec.from_date)

    def _get_default_hr_cost_center(self, employee):
        employee = employee.sudo()
        for field_name in (
            "employee_cost_center_id",
            "project_cost_center_id",
            "section_cost_center_id",
            "department_cost_center_id",
        ):
            if field_name in employee._fields:
                cost_center = employee[field_name]
                if cost_center:
                    return cost_center
        department = employee.department_id
        if department and "department_cost_center_id" in department._fields and department.department_cost_center_id:
            return department.department_cost_center_id
        return self.env["account.analytic.account"]

    def _get_default_hr_budget(self, cost_center, target_date=False):
        if not cost_center:
            return self.env["crossovered.budget"]
        target_date = target_date or fields.Date.context_today(self)
        return self.env["crossovered.budget"].sudo().search([
            ("state", "in", ["validate", "done"]),
            ("date_from", "<=", target_date),
            ("date_to", ">=", target_date),
            ("crossovered_budget_line.analytic_account_id", "=", cost_center.id),
            ("pr_under_revision", "=", False),
        ], order="date_from desc, id desc", limit=1)


class HrWorkspaceDashboardService(models.AbstractModel):
    _inherit = "de.hr.workspace.dashboard.service"

    @api.model
    def _style_for_menu(self, menu_name):
        name = (menu_name or "").lower()
        if "reimbursement" in name:
            return "fa-money", "danger"
        if "exit" in name or "re-entry" in name:
            return "fa-plane", "warning"
        if "iqama" in name:
            return "fa-id-card-o", "info"
        if "medical" in name or "insurance" in name:
            return "fa-medkit", "success"
        if "work permit" in name:
            return "fa-briefcase", "primary"
        if "letter" in name:
            return "fa-file-text-o", "primary"
        return super()._style_for_menu(menu_name)


class AccountAnalyticAccount(models.Model):
    _inherit = "account.analytic.account"

    def _get_po_budget_spent_map(self, date_from=False, date_to=False, budget=False):
        """Include active Employee Payment Requests (EPR) in spent budget."""
        spent_by_analytic = super()._get_po_budget_spent_map(
            date_from=date_from,
            date_to=date_to,
            budget=budget,
        )
        analytic_ids = set(self.ids)
        if not analytic_ids:
            return spent_by_analytic

        epr_domain = [
            ("state", "in", ["requested", "voucher_created"]),
            ("cost_center_id", "in", list(analytic_ids)),
        ]
        if budget:
            budget_id = budget.id if hasattr(budget, "id") else budget
            epr_domain.append(("expense_bucket_id", "=", budget_id))

        for epr in self.env["pr.employee.payment.request"].sudo().search(epr_domain):
            epr_date = epr.request_date or epr.create_date
            if not self._date_in_period(epr_date, date_from, date_to):
                continue
            cost_center = epr.cost_center_id
            if not cost_center or cost_center.id not in spent_by_analytic:
                continue
            amount = epr.total_amount or 0.0
            company = epr.company_id or self.env.company
            epr_currency = epr.currency_id or company.currency_id
            company_currency = company.currency_id
            if epr_currency and company_currency and epr_currency != company_currency:
                amount = epr_currency._convert(
                    amount,
                    company_currency,
                    company,
                    epr.request_date or fields.Date.context_today(epr),
                )
            spent_by_analytic[cost_center.id] += amount

        return spent_by_analytic

    def _get_budget_scoped_expensed_map(self, date_from=False, date_to=False, budget=False):
        """Include posted CPV/BPV actuals originating from Employee Payment Requests (EPR)."""
        expensed_by_analytic = super()._get_budget_scoped_expensed_map(
            date_from=date_from,
            date_to=date_to,
            budget=budget,
        )
        analytic_ids = set(self.ids)
        if not analytic_ids or not budget:
            return expensed_by_analytic

        budget_id = budget.id if hasattr(budget, "id") else budget
        voucher_sources = [
            ("pr.account.cash.payment.line", "cash_payment_id"),
            ("pr.account.bank.payment.line", "bank_payment_id"),
        ]
        for model_name, parent_field in voucher_sources:
            if model_name not in self.env:
                continue
            domain = [
                ("%s.state" % parent_field, "=", "posted"),
                ("%s.employee_payment_request_id.expense_bucket_id" % parent_field, "=", budget_id),
                ("%s.purchase_requisition_id" % parent_field, "=", False),
            ]
            for line in self.env[model_name].sudo().search(domain):
                parent = line[parent_field]
                voucher_date = getattr(parent, "accounting_date", False) or parent.create_date
                if not self._date_in_period(voucher_date, date_from, date_to):
                    continue
                budget_cost_center = (
                    line.budget_cost_center_id
                    if "budget_cost_center_id" in line._fields and line.budget_cost_center_id
                    else parent.employee_payment_request_id.cost_center_id
                )
                if not budget_cost_center or budget_cost_center.id not in expensed_by_analytic:
                    continue
                amount = getattr(line, "total_amount", 0.0) or getattr(line, "amount", 0.0) or 0.0
                expensed_by_analytic[budget_cost_center.id] -= amount

        return expensed_by_analytic


class CrossoveredBudget(models.Model):
    _inherit = "crossovered.budget"

    employee_payment_request_ids = fields.Many2many(
        "pr.employee.payment.request",
        compute="_compute_employee_payment_requests",
        string="Employee Payment Requests",
    )
    epr_count = fields.Integer(
        string="EPRs",
        compute="_compute_employee_payment_requests",
    )

    @api.depends("crossovered_budget_line.analytic_account_id")
    def _compute_employee_payment_requests(self):
        EPR = self.env["pr.employee.payment.request"].sudo()
        for rec in self:
            eprs = (
                EPR.search([
                    ("expense_bucket_id", "=", rec.id),
                    ("state", "in", ["requested", "voucher_created"]),
                ])
                if rec.id
                else EPR
            )
            rec.employee_payment_request_ids = eprs
            rec.epr_count = len(eprs)

    def action_view_budget_eprs(self):
        self.ensure_one()
        return self._budget_action_for_records(
            _("Employee Payment Requests"),
            "pr.employee.payment.request",
            self.employee_payment_request_ids,
        )

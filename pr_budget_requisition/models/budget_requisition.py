from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools.float_utils import float_compare
from dateutil.relativedelta import relativedelta


class PrBudgetRequisition(models.Model):
    _name = "pr.budget.requisition"
    _description = "Department Budget Requisition"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "id desc"

    name = fields.Char(string="Request Number", default="New", readonly=True, copy=False, tracking=True)
    request_date = fields.Date(
        string="Request Date",
        default=fields.Date.context_today,
        required=True,
        tracking=True,
    )
    requested_by_id = fields.Many2one(
        "res.users",
        string="Requested By",
        default=lambda self: self.env.user,
        readonly=True,
        copy=False,
        tracking=True,
    )
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        default=lambda self: self.env.company,
        required=True,
        readonly=True,
    )
    currency_id = fields.Many2one("res.currency", related="company_id.currency_id", readonly=True)
    department_id = fields.Many2one(
        "hr.department",
        string="Department",
        default=lambda self: self._default_department_id(),
        required=True,
        tracking=True,
    )
    department_manager_user_id = fields.Many2one(
        "res.users",
        string="Department Manager",
        related="department_id.manager_id.user_id",
        store=True,
        readonly=True,
    )
    period_date_from = fields.Date(
        string="Budget Start Date",
        default=lambda self: self._default_period_date_from(),
        required=True,
        tracking=True,
    )
    period_date_to = fields.Date(
        string="Budget End Date",
        default=lambda self: self._default_period_date_to(),
        required=True,
        tracking=True,
    )
    expense_type = fields.Selection(
        [("opex", "Opex"), ("capex", "Capex")],
        string="Expense Type",
        default="opex",
        required=True,
        tracking=True,
    )
    scope = fields.Selection(
        [("department", "Department")],
        string="Applies To",
        default="department",
        required=True,
        readonly=True,
    )
    reason = fields.Text(string="Justification", required=True, tracking=True)
    state = fields.Selection(
        [
            ("draft", "Draft"),
            ("department_approval", "Pending Department Manager"),
            ("accounts_approval", "Pending Accounts"),
            ("md_approval", "Pending Managing Director"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
        ],
        string="Status",
        default="draft",
        tracking=True,
        copy=False,
    )
    rejection_reason = fields.Text(string="Rejection Reason", readonly=True, tracking=True)
    department_approved = fields.Boolean(copy=False, readonly=True)
    department_approved_by_id = fields.Many2one(
        "res.users",
        string="Department Approved By",
        copy=False,
        readonly=True,
    )
    accounts_approved = fields.Boolean(copy=False, readonly=True)
    accounts_approved_by_id = fields.Many2one(
        "res.users",
        string="Accounts Approved By",
        copy=False,
        readonly=True,
    )
    md_approved = fields.Boolean(copy=False, readonly=True)
    md_approved_by_id = fields.Many2one(
        "res.users",
        string="MD Approved By",
        copy=False,
        readonly=True,
    )
    line_ids = fields.One2many(
        "pr.budget.requisition.line",
        "requisition_id",
        string="Budget Lines",
        copy=True,
    )
    total_requested_amount = fields.Monetary(
        string="Total Requested",
        currency_field="currency_id",
        compute="_compute_total_requested_amount",
        store=True,
    )
    total_budget_amount = fields.Monetary(
        string="Current Budget",
        currency_field="currency_id",
        compute="_compute_budget_totals",
    )
    total_spent_amount = fields.Monetary(
        string="Spent Amount",
        currency_field="currency_id",
        compute="_compute_budget_totals",
    )
    total_remaining_amount = fields.Monetary(
        string="Remaining Amount",
        currency_field="currency_id",
        compute="_compute_budget_totals",
    )
    generated_budget_id = fields.Many2one(
        "crossovered.budget",
        string="Generated Budget",
        readonly=True,
        copy=False,
    )
    generated_budget_code = fields.Char(
        string="Budget Code",
        related="generated_budget_id.budget_sequence",
        readonly=True,
    )
    revision_of_id = fields.Many2one(
        "pr.budget.requisition",
        string="Revision Of",
        readonly=True,
        copy=False,
        tracking=True,
    )
    revision_ids = fields.One2many(
        "pr.budget.requisition",
        "revision_of_id",
        string="Revisions",
        readonly=True,
    )
    revision_count = fields.Integer(string="Revisions", compute="_compute_revision_count")
    revision_number = fields.Integer(string="Revision No.", readonly=True, copy=False)
    is_revision = fields.Boolean(string="Revision", compute="_compute_is_revision", store=True)
    is_latest_revision = fields.Boolean(
        string="Latest Revision",
        compute="_compute_is_latest_revision",
        store=True,
        default=True,
    )
    allowed_revision_cost_center_ids = fields.Many2many(
        "account.analytic.account",
        string="Allowed Revision Cost Centers",
        compute="_compute_allowed_revision_cost_center_ids",
    )
    budget_version_label = fields.Char(string="Budget Version", compute="_compute_budget_version_label")

    can_department_approve = fields.Boolean(compute="_compute_role_flags")
    can_accounts_approve = fields.Boolean(compute="_compute_role_flags")
    can_md_approve = fields.Boolean(compute="_compute_role_flags")
    can_reject = fields.Boolean(compute="_compute_role_flags")
    can_reset_to_draft = fields.Boolean(compute="_compute_role_flags")
    can_request_revision = fields.Boolean(compute="_compute_role_flags")

    @api.model
    def _default_department_id(self):
        employee = self.env["hr.employee"].sudo().search([
            ("user_id", "=", self.env.uid),
            "|",
            ("company_id", "=", False),
            ("company_id", "=", self.env.company.id),
        ], limit=1)
        return employee.department_id.id if employee and employee.department_id else False

    @api.model
    def _default_period_date_from(self):
        today = fields.Date.context_today(self)
        return today.replace(day=1)

    @api.model
    def _default_period_date_to(self):
        return self._default_period_date_from() + relativedelta(months=6, days=-1)

    @api.depends("is_revision", "revision_of_id", "revision_of_id.line_ids.cost_center_id")
    def _compute_allowed_revision_cost_center_ids(self):
        for rec in self:
            if rec.is_revision:
                root = rec._get_revision_root()
                rec.allowed_revision_cost_center_ids = root.line_ids.mapped("cost_center_id")
            else:
                rec.allowed_revision_cost_center_ids = False

    @api.depends("line_ids.requested_amount")
    def _compute_total_requested_amount(self):
        for rec in self:
            rec.total_requested_amount = sum(rec.line_ids.mapped("requested_amount"))

    @api.depends("revision_ids")
    def _compute_revision_count(self):
        for rec in self:
            rec.revision_count = len(rec.revision_ids)

    @api.depends("revision_of_id", "revision_number")
    def _compute_is_revision(self):
        for rec in self:
            rec.is_revision = bool(rec.revision_of_id or rec.revision_number)

    @api.depends(
        "state",
        "revision_of_id",
        "revision_number",
        "revision_ids.state",
        "revision_ids.revision_number",
        "revision_of_id.state",
        "revision_of_id.revision_ids.state",
        "revision_of_id.revision_ids.revision_number",
    )
    def _compute_is_latest_revision(self):
        for rec in self:
            root = rec._get_revision_root()
            chain = (root | root.revision_ids).sudo()
            active_candidates = chain.filtered(lambda r: r.state != "rejected")
            candidates = active_candidates or chain
            latest = max(
                candidates,
                key=lambda r: (r.revision_number or 0, r.id or 0),
                default=rec,
            )
            rec.is_latest_revision = (rec.id == latest.id)

    @api.depends(
        "revision_of_id",
        "revision_number",
        "revision_count",
        "state",
        "revision_ids.state",
        "revision_of_id.revision_ids.state",
    )
    def _compute_budget_version_label(self):
        for rec in self:
            root = rec._get_revision_root()
            latest_approved = root._get_latest_revision_source()
            if rec.revision_number:
                if rec.state == "approved" and latest_approved != rec:
                    rec.budget_version_label = _("R%s - Revised") % rec.revision_number
                else:
                    rec.budget_version_label = _("Revised Budget R%s") % rec.revision_number
            elif rec.revision_of_id:
                rec.budget_version_label = _("Revised Budget")
            elif rec.revision_count:
                rec.budget_version_label = _("Original - Revised")
            else:
                rec.budget_version_label = _("Original")

    @api.depends(
        "line_ids.cost_center_id",
        "period_date_from",
        "period_date_to",
        "expense_type",
        "generated_budget_id",
        "generated_budget_id.crossovered_budget_line.planned_amount",
        "generated_budget_id.crossovered_budget_line.analytic_account_id",
    )
    def _compute_budget_totals(self):
        for rec in self:
            cost_centers = rec.line_ids.mapped("cost_center_id")
            budget = rec.generated_budget_id.sudo()
            if budget and cost_centers:
                budget_lines = budget.crossovered_budget_line.filtered(
                    lambda line: line.analytic_account_id in cost_centers
                )
                planned_by_cost_center = {}
                for budget_line in budget_lines:
                    analytic_id = budget_line.analytic_account_id.id
                    planned_by_cost_center[analytic_id] = (
                        planned_by_cost_center.get(analytic_id, 0.0)
                        + (budget_line.planned_amount or 0.0)
                    )
                spent_by_cost_center = cost_centers.sudo()._get_po_budget_spent_map(
                    date_from=rec.period_date_from,
                    date_to=rec.period_date_to,
                    budget=budget,
                )
                rec.total_budget_amount = sum(planned_by_cost_center.values())
                rec.total_spent_amount = sum(
                    spent_by_cost_center.get(analytic_id, 0.0)
                    for analytic_id in planned_by_cost_center
                )
                rec.total_remaining_amount = rec.total_budget_amount - rec.total_spent_amount
                continue

            metrics = cost_centers.sudo()._get_budget_metrics_map(
                date_from=rec.period_date_from,
                date_to=rec.period_date_to,
                expense_type=rec.expense_type,
            ) if cost_centers else {}
            rec.total_budget_amount = sum(metric["allowance"] for metric in metrics.values())
            rec.total_spent_amount = sum(metric["spent"] for metric in metrics.values())
            rec.total_remaining_amount = sum(metric["remaining"] for metric in metrics.values())

    @api.depends_context("uid")
    def _get_user_budget_roles(self, user=None):
        """Resolve dynamic budget requisition approval roles for a user."""
        self.ensure_one()
        user = user or self.env.user
        roles = set()
        if self.department_manager_user_id == user:
            roles.add("department_manager")
        if (
            user.has_group("account.group_account_manager")
            and not user.has_group("pr_account.custom_group_accounting_manager")
        ):
            roles.add("accounts")
        if user.has_group("pr_hr.group_hr_md"):
            roles.add("md")
        return roles

    @api.depends(
        "state",
        "requested_by_id",
        "department_manager_user_id",
        "generated_budget_id",
        "revision_of_id",
        "revision_ids.state",
        "revision_ids.revision_number",
    )
    @api.depends_context("uid", "from_approval_dashboard")
    def _compute_role_flags(self):
        user = self.env.user
        from_dashboard = bool(self.env.context.get("from_approval_dashboard"))
        is_admin = (
            user.has_group("pr_custom_purchase.procurement_admin")
            or user.has_group("purchase.group_purchase_manager")
        )
        for rec in self:
            is_requester = rec.requested_by_id == user
            user_roles = rec._get_user_budget_roles(user)
            is_department_manager = "department_manager" in user_roles
            is_accounts = "accounts" in user_roles
            is_md = "md" in user_roles

            if from_dashboard:
                rec.can_department_approve = rec.state == "department_approval" and is_department_manager
                rec.can_accounts_approve = rec.state == "accounts_approval" and is_accounts
                rec.can_md_approve = rec.state == "md_approval" and is_md
            else:
                can_md = (
                    rec.state in ("department_approval", "accounts_approval", "md_approval") and is_md
                )
                can_accounts = (
                    not can_md
                    and rec.state in ("department_approval", "accounts_approval")
                    and is_accounts
                )
                can_dept = (
                    not can_md
                    and not can_accounts
                    and rec.state == "department_approval"
                    and is_department_manager
                )
                rec.can_md_approve = can_md
                rec.can_accounts_approve = can_accounts
                rec.can_department_approve = can_dept

            rec.can_reject = (
                rec.state in ("draft", "department_approval", "accounts_approval", "md_approval")
                and (
                    (rec.state == "draft" and is_requester)
                    or rec.can_department_approve
                    or rec.can_accounts_approve
                    or rec.can_md_approve
                    or is_admin
                )
            )
            rec.can_reset_to_draft = rec.state == "rejected" and (is_requester or is_admin)
            rec.can_request_revision = rec._can_user_request_revision(user)

    def _can_user_request_revision(self, user):
        self.ensure_one()
        is_admin = (
            user.has_group("pr_custom_purchase.procurement_admin")
            or user.has_group("purchase.group_purchase_manager")
        )
        return (
            self.state == "approved"
            and bool(self.generated_budget_id)
            and self == self._get_latest_revision_source()
            and (
                self.requested_by_id == user
                or self.department_manager_user_id == user
                or is_admin
            )
        )

    @api.model
    def _next_requisition_name(self, sequence_date=False):
        sequence = self.env["ir.sequence"].sudo().search([
            ("code", "=", "pr.budget.requisition"),
            ("company_id", "=", False),
        ], limit=1)
        if not sequence:
            return "New"

        # Lock and synchronize the sequence with every suffix already used.
        # This also repairs databases where yearly date ranges were enabled.
        self.env.cr.execute(
            "SELECT id FROM ir_sequence WHERE id = %s FOR UPDATE",
            [sequence.id],
        )
        used_numbers = []
        for name in self.with_context(active_test=False).sudo().search([]).mapped("name"):
            suffix = (name or "").rsplit("-", 1)[-1]
            if suffix.isdigit():
                used_numbers.append(int(suffix))
        range_next_numbers = sequence.date_range_ids.mapped("number_next_actual")
        required_next = max(
            [max(used_numbers, default=0) + 1, sequence.number_next_actual]
            + range_next_numbers
        )

        if sequence.use_date_range:
            sequence.write({"use_date_range": False})
            sequence.invalidate_recordset(["number_next_actual"])
        if sequence.number_next_actual < required_next:
            sequence.number_next_actual = required_next

        sequence_date = fields.Date.to_date(sequence_date) if sequence_date else fields.Date.context_today(self)
        return sequence.with_context(ir_sequence_date=sequence_date).next_by_id() or "New"

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "New") == "New":
                vals["name"] = self._next_requisition_name(vals.get("period_date_from"))
            if not vals.get("period_date_to"):
                period_date_from = vals.get("period_date_from") or self._default_period_date_from()
                vals["period_date_to"] = period_date_from + relativedelta(months=6, days=-1)
        return super().create(vals_list)

    def write(self, vals):
        revision_identity_fields = {
            "department_id",
            "expense_type",
            "scope",
        }
        if revision_identity_fields.intersection(vals):
            for rec in self:
                if rec.generated_budget_id:
                    raise UserError(
                        _("Budget revisions keep the original department and Opex/Capex type. "
                          "Edit the budget dates or budget lines, or create a new budget for a different department/type.")
                    )
        protected_fields = {
            "request_date",
            "department_id",
            "period_date_from",
            "period_date_to",
            "expense_type",
            "reason",
            "line_ids",
        }
        if protected_fields.intersection(vals):
            for rec in self:
                if rec.state != "draft":
                    raise UserError(_("Submitted budget requisitions cannot be edited. Reject and reset it first."))
        return super().write(vals)

    def unlink(self):
        roots_to_refresh = self.env["pr.budget.requisition"]
        for rec in self:
            if rec.state not in ("draft", "rejected"):
                raise UserError(_("Only draft or rejected budget requisitions can be deleted."))
            if rec.generated_budget_id and not rec.revision_of_id:
                raise UserError(_("This requisition already generated a backend budget and cannot be deleted."))
            if rec.revision_of_id:
                roots_to_refresh |= rec._get_revision_root()
        res = super().unlink()
        if roots_to_refresh:
            (roots_to_refresh | roots_to_refresh.mapped("revision_ids")).sudo()._compute_is_latest_revision()
        return res

    @api.constrains("period_date_from", "period_date_to", "revision_of_id", "generated_budget_id")
    def _check_period_dates(self):
        for rec in self:
            if rec.period_date_from and rec.period_date_to and rec.period_date_to < rec.period_date_from:
                raise ValidationError(_("Budget End Date cannot be before Budget Start Date."))
            if rec.revision_of_id and rec.period_date_from:
                source = rec._get_latest_revision_source()
                baseline_date_from = (
                    source.period_date_from
                    if source and source != rec
                    else (rec.generated_budget_id.date_from if rec.generated_budget_id else False)
                )
                if baseline_date_from and rec.period_date_from > baseline_date_from:
                    raise ValidationError(
                        _(
                            "Budget Start Date on a revision can only move backward "
                            "(on or before %s), not forward."
                        )
                        % baseline_date_from
                    )

    def _planned_amounts_by_cost_center(self):
        self.ensure_one()
        planned_by_cost_center = {}
        for line in self.line_ids:
            if not line.cost_center_id:
                continue
            planned_by_cost_center[line.cost_center_id.id] = (
                planned_by_cost_center.get(line.cost_center_id.id, 0.0) + line.requested_amount
            )
        return planned_by_cost_center

    def _get_spend_scope_budget(self):
        """Return the backend budget whose consumption belongs to this request."""
        self.ensure_one()
        if self.generated_budget_id:
            return self.generated_budget_id.sudo()
        if self.revision_of_id:
            return self._get_revision_backend_budget()
        return self.env["crossovered.budget"]

    def _check_requested_amounts_not_below_spent(self):
        self.ensure_one()
        planned_by_cost_center = self._planned_amounts_by_cost_center()
        if not planned_by_cost_center:
            return
        analytics = self.env["account.analytic.account"].sudo().browse(list(planned_by_cost_center))
        budget = self._get_spend_scope_budget()
        spent_by_analytic = (
            analytics._get_po_budget_spent_map(
                date_from=self.period_date_from,
                date_to=self.period_date_to,
                budget=budget,
            )
            if budget
            else {analytic.id: 0.0 for analytic in analytics}
        )
        precision = self.currency_id.rounding or 0.01
        for analytic in analytics:
            planned_amount = planned_by_cost_center.get(analytic.id, 0.0)
            spent_amount = spent_by_analytic.get(analytic.id, 0.0)
            if float_compare(planned_amount, spent_amount, precision_rounding=precision) < 0:
                raise UserError(
                    _(
                        "Budget for cost center %(cost_center)s cannot be %(planned).2f because "
                        "%(spent).2f is already spent/committed in this period."
                    )
                    % {
                        "cost_center": analytic.display_name,
                        "planned": planned_amount,
                        "spent": spent_amount,
                    }
                )

    def _check_ready_for_submission(self):
        for rec in self:
            if not rec.line_ids:
                raise UserError(_("Add at least one budget item line."))
            if rec.total_requested_amount <= 0:
                raise UserError(_("Total requested amount must be greater than zero."))
            missing_item_lines = rec.line_ids.filtered(lambda line: not line.item_name)
            if missing_item_lines:
                raise UserError(_("Please enter an item description for every budget line."))
            invalid_amount_lines = rec.line_ids.filtered(lambda line: line.requested_amount <= 0.0)
            if invalid_amount_lines:
                raise UserError(_("Every budget item line must have a line total greater than zero."))
            if not rec.department_manager_user_id:
                raise UserError(
                    _("Please set a Department Manager user on the selected department before submitting.")
                )
            rec._check_requested_amounts_not_below_spent()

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

    def _notify_group(self, group_xml_ids, summary, note):
        users = self.env["res.users"]
        for xmlid in group_xml_ids:
            group = self.env.ref(xmlid, raise_if_not_found=False)
            if group:
                users |= group.users
        if "account.group_account_manager" in group_xml_ids:
            users = users.filtered(
                lambda user: not user.has_group("pr_account.custom_group_accounting_manager")
            )
        self._notify_users(users, summary, note)

    def _reset_role_approvals(self):
        self.write({
            "department_approved": False,
            "department_approved_by_id": False,
            "accounts_approved": False,
            "accounts_approved_by_id": False,
            "md_approved": False,
            "md_approved_by_id": False,
        })

    def _backfill_completed_stages(self):
        """Keep requisitions already in progress compatible after this upgrade."""
        for rec in self:
            vals = {}
            if rec.state in ("accounts_approval", "md_approval", "approved"):
                vals["department_approved"] = True
            if rec.state in ("md_approval", "approved"):
                vals["accounts_approved"] = True
            if rec.state == "approved":
                vals["md_approved"] = True
            if vals:
                rec.write(vals)

    def _record_current_user_roles(self, target_stage=False):
        """Record roles held by the current user, and mark skipped stages on backend skip-level approval."""
        self.ensure_one()
        user = self.env.user
        user_roles = self._get_user_budget_roles(user)
        vals = {}
        roles = []

        if not self.department_approved and (
            "department_manager" in user_roles or target_stage in ("accounts", "md")
        ):
            vals["department_approved"] = True
            if "department_manager" in user_roles:
                vals["department_approved_by_id"] = user.id
                roles.append(_("Department Manager"))
            else:
                roles.append(_("Department Manager (Skip-Level)"))

        if not self.accounts_approved and (
            "accounts" in user_roles or target_stage == "md"
        ):
            vals["accounts_approved"] = True
            if "accounts" in user_roles:
                vals["accounts_approved_by_id"] = user.id
                roles.append(_("Accounts"))
            else:
                roles.append(_("Accounts (Skip-Level)"))

        if not self.md_approved and "md" in user_roles:
            vals.update({
                "md_approved": True,
                "md_approved_by_id": user.id,
            })
            roles.append(_("Managing Director"))

        if vals:
            self.write(vals)
        return roles

    def _get_forward_escalated_stage(self, default_next_role):
        """Escalate Accounts to MD when any active non-admin company Accountant holds MD rights."""
        self.ensure_one()
        role_to_state = {
            "department_manager": "department_approval",
            "accounts": "accounts_approval",
            "md": "md_approval",
        }
        if default_next_role != "accounts":
            return default_next_role, role_to_state.get(default_next_role, "accounts_approval")

        group = self.env.ref("account.group_account_manager", raise_if_not_found=False)
        candidates = self.env["res.users"]
        if group:
            excluded_users = (
                (self.env.ref("base.user_admin", raise_if_not_found=False) or self.env["res.users"])
                | (self.env.ref("base.user_root", raise_if_not_found=False) or self.env["res.users"])
            )
            candidates = self.env["res.users"].sudo().browse(group.sudo().users.ids).filtered(
                lambda u: (
                    u.active
                    and u not in excluded_users
                    and (not self.company_id or self.company_id in u.company_ids)
                    and not u.has_group("pr_account.custom_group_accounting_manager")
                )
            )

        if any("md" in self._get_user_budget_roles(candidate) for candidate in candidates):
            return "md", "md_approval"

        return "accounts", "accounts_approval"

    def _get_submit_target_routing(self):
        """Compute initial routing stage on submit using sequential role traversal."""
        self.ensure_one()
        manager_user = self.department_manager_user_id or self.department_id.manager_id.user_id
        creator_user = self.requested_by_id or self.create_uid or self.env.user
        submitter_user = self.env.user

        creator_roles = self._get_user_budget_roles(creator_user)
        submitter_roles = self._get_user_budget_roles(submitter_user)
        manager_roles = self._get_user_budget_roles(manager_user) if manager_user else set()
        creator_is_dept_manager = bool(
            manager_user
            and manager_user in (self.requested_by_id, self.create_uid, submitter_user)
        )

        active_roles = creator_roles | submitter_roles | manager_roles
        if manager_user and not creator_is_dept_manager:
            if "accounts" in manager_roles or "md" in manager_roles:
                target_role = "md" if "accounts" in active_roles else "accounts"
                return self._get_forward_escalated_stage(target_role)
            return "department_manager", "department_approval"

        target_role = "md" if "accounts" in active_roles else "accounts"
        return self._get_forward_escalated_stage(target_role)

    def _validate_dashboard_intermediate_approvals(self, target_role):
        """Block skip-level approvals from Approval Dashboard unless user holds intermediate roles."""
        if not self.env.context.get("from_approval_dashboard"):
            return

        stage_chain = (
            ("department_approval", "department_manager", _("Department Manager")),
            ("accounts_approval", "accounts", _("Accounts")),
            ("md_approval", "md", _("Managing Director")),
        )
        state_keys = [s[0] for s in stage_chain]
        role_keys = [s[1] for s in stage_chain]

        if self.state not in state_keys or target_role not in role_keys:
            return

        current_idx = state_keys.index(self.state)
        target_idx = role_keys.index(target_role)
        if target_idx > current_idx:
            user_roles = self._get_user_budget_roles(self.env.user)
            for idx in range(current_idx, target_idx):
                _state, req_role, label = stage_chain[idx]
                if req_role not in user_roles:
                    raise UserError(
                        _("You cannot approve this budget requisition until %s approval is completed.")
                        % label
                    )

    def _complete_approval(self):
        self.ensure_one()
        budget = self._create_or_validate_generated_budget()
        self.write({
            "state": "approved",
            "generated_budget_id": budget.id,
        })
        if self.revision_of_id or self.revision_number:
            message = _("All required roles approved this revision and updated budget %s.")
        else:
            message = _("All required roles approved this request and generated budget %s.")
        self.message_post(body=message % budget.display_name)

    def _advance_to_next_unapproved_role(self):
        self.ensure_one()
        if not self.department_approved:
            self.state = "department_approval"
            self._notify_users(
                self.department_manager_user_id,
                _("Budget Requisition Approval Needed"),
                _("Budget requisition <b>%s</b> is waiting for Department Manager approval.")
                % self.display_name,
            )
        elif not self.accounts_approved:
            _next_role, next_state = self._get_forward_escalated_stage("accounts")
            if next_state == "md_approval":
                self.write({
                    "accounts_approved": True,
                    "state": "md_approval",
                })
                self._notify_group(
                    ["pr_hr.group_hr_md"],
                    _("Budget Requisition Approval Needed"),
                    _("Budget requisition <b>%s</b> is waiting for Managing Director approval.")
                    % self.display_name,
                )
                self.message_post(
                    body=_("Budget requisition escalated directly to Managing Director approval based on Accounts access rights.")
                )
            else:
                self.state = "accounts_approval"
                self._notify_group(
                    ["account.group_account_manager"],
                    _("Budget Requisition Approval Needed"),
                    _("Budget requisition <b>%s</b> is waiting for Accounts approval.") % self.display_name,
                )
        elif not self.md_approved:
            self.state = "md_approval"
            self._notify_group(
                ["pr_hr.group_hr_md"],
                _("Budget Requisition Approval Needed"),
                _("Budget requisition <b>%s</b> is waiting for Managing Director approval.")
                % self.display_name,
            )
        else:
            self._complete_approval()

    def _approve_current_stage(self, target_stage=False):
        self.ensure_one()
        self._backfill_completed_stages()
        roles = self._record_current_user_roles(target_stage=target_stage)
        if not roles:
            raise UserError(_("Your approval role has already been recorded for this requisition."))
        self.message_post(
            body=_("%(user)s approved this budget requisition for: %(roles)s.")
            % {
                "user": self.env.user.display_name,
                "roles": ", ".join(roles),
            }
        )
        self._advance_to_next_unapproved_role()

    def action_submit(self):
        self._check_ready_for_submission()
        for rec in self:
            if rec.state != "draft":
                continue
            rec._reset_role_approvals()
            _target_role, target_state = rec._get_submit_target_routing()
            vals = {"rejection_reason": False}

            manager_user = rec.department_manager_user_id or rec.department_id.manager_id.user_id
            dept_actor = manager_user or self.env.user
            accounts_actor = next(
                (
                    u for u in (self.env.user, rec.requested_by_id, rec.create_uid, dept_actor)
                    if u and "accounts" in rec._get_user_budget_roles(u)
                ),
                False,
            )

            if target_state in ("accounts_approval", "md_approval"):
                vals["department_approved"] = True
                if dept_actor:
                    vals["department_approved_by_id"] = dept_actor.id
            if target_state == "md_approval" or accounts_actor:
                vals["accounts_approved"] = True
                if accounts_actor:
                    vals["accounts_approved_by_id"] = accounts_actor.id

            rec.write(vals)
            rec._advance_to_next_unapproved_role()
            if rec.state == "department_approval":
                rec.message_post(body=_("Budget requisition submitted for Department Manager approval."))
            elif rec.state == "accounts_approval":
                rec.message_post(body=_("Budget requisition submitted directly for Accounts approval."))
            elif rec.state == "md_approval":
                rec.message_post(body=_("Budget requisition submitted directly for Managing Director approval."))

    def action_department_approve(self):
        for rec in self:
            if rec.state != "department_approval":
                continue
            if "department_manager" not in rec._get_user_budget_roles(self.env.user):
                raise UserError(_("Only the selected Department Manager can approve this stage."))
            rec._approve_current_stage(target_stage="department_manager")

    def action_accounts_approve(self):
        for rec in self:
            if rec.state not in ("department_approval", "accounts_approval"):
                continue
            if "accounts" not in rec._get_user_budget_roles(self.env.user):
                raise UserError(_("Only Accounts can approve this stage."))
            rec._validate_dashboard_intermediate_approvals("accounts")
            rec._approve_current_stage(target_stage="accounts")

    def action_md_approve(self):
        for rec in self:
            if rec.state not in ("department_approval", "accounts_approval", "md_approval"):
                continue
            if "md" not in rec._get_user_budget_roles(self.env.user):
                raise UserError(_("Only Managing Director can approve this stage."))
            rec._validate_dashboard_intermediate_approvals("md")
            rec._approve_current_stage(target_stage="md")

    def action_reset_to_draft(self):
        for rec in self:
            if not rec.can_reset_to_draft:
                raise UserError(_("You cannot reset this requisition to draft."))
            rec.write({"state": "draft", "rejection_reason": False})
            rec._reset_role_approvals()
            rec.message_post(body=_("Budget requisition has been reset to draft."))

    def action_reject(self):
        self.ensure_one()
        if not self.can_reject:
            raise UserError(_("You cannot reject this requisition at the current stage."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Reject Budget Requisition"),
            "res_model": "pr.budget.requisition.reject.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_requisition_id": self.id},
        }

    def _set_rejected(self, reason):
        for rec in self:
            if rec.state == "approved":
                raise UserError(_("Approved budget requisitions cannot be rejected."))
            rec.write({"state": "rejected", "rejection_reason": reason})
            rec.message_post(body=_("Budget requisition rejected: %s") % reason)

    def action_open_generated_budget(self):
        self.ensure_one()
        if not self.generated_budget_id:
            raise UserError(_("No backend budget has been generated yet."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Generated Budget"),
            "res_model": "crossovered.budget",
            "view_mode": "form",
            "res_id": self.generated_budget_id.id,
            "target": "current",
        }

    def _get_revision_root(self):
        self.ensure_one()
        root = self
        while root.revision_of_id:
            root = root.revision_of_id
        return root

    def _get_latest_revision_source(self):
        self.ensure_one()
        root = self._get_revision_root()
        latest_revision = self.sudo().search([
            ("revision_of_id", "=", root.id),
            ("state", "=", "approved"),
            ("generated_budget_id", "!=", False),
        ], order="revision_number desc, id desc", limit=1)
        return latest_revision or root

    def _get_revision_backend_budget(self):
        self.ensure_one()
        source = self._get_latest_revision_source()
        budget = source.generated_budget_id or source._get_revision_root().generated_budget_id
        if not budget:
            raise UserError(_("The original requisition does not have an approved backend budget to revise."))
        return budget.sudo()

    def _get_pending_revision(self):
        self.ensure_one()
        root = self._get_revision_root()
        return self.sudo().search([
            ("revision_of_id", "=", root.id),
            ("state", "not in", ["approved", "rejected"]),
        ], order="id desc", limit=1)

    def _open_requisition_action(self, requisition, name=False):
        return {
            "type": "ir.actions.act_window",
            "name": name or _("Budget Requisition"),
            "res_model": "pr.budget.requisition",
            "view_mode": "form",
            "res_id": requisition.id,
            "target": "current",
        }

    def action_open_revisions(self):
        self.ensure_one()
        root = self._get_revision_root()
        revisions = self.sudo().search(
            ["|", ("id", "=", root.id), ("revision_of_id", "=", root.id)],
            order="revision_number desc, id desc",
        )
        return {
            "type": "ir.actions.act_window",
            "name": _("Budget Revisions"),
            "res_model": "pr.budget.requisition",
            "view_mode": "tree,form",
            "domain": [("id", "in", revisions.ids)],
            "target": "current",
        }

    def action_request_revision(self):
        self.ensure_one()
        pending = self._get_pending_revision()
        if pending:
            return self._open_requisition_action(pending, _("Budget Revision"))
        if not self._can_user_request_revision(self.env.user):
            raise UserError(_("You cannot request a revision for this budget."))
        budget = self.generated_budget_id or self._get_revision_backend_budget()
        if not budget:
            raise UserError(_("No approved backend budget is available to revise."))

        root = self._get_revision_root()
        existing_numbers = root.revision_ids.mapped("revision_number")
        next_rev = max(existing_numbers or [0]) + 1
        new_revision = self.copy(default={
            "name": f"{root.name}-R{next_rev}",
            "requested_by_id": self.env.user.id,
            "revision_of_id": root.id,
            "revision_number": next_rev,
            "state": "draft",
            "generated_budget_id": budget.id,
            "rejection_reason": False,
        })
        new_revision._reset_role_approvals()
        self.message_post(
            body=_("Budget revision %s created while preserving this approved requisition.")
            % new_revision.name
        )
        new_revision.message_post(
            body=_("Budget revision R%s created from %s. Edit the lines, then submit for approval.")
            % (next_rev, self.name)
        )
        return self._open_requisition_action(new_revision, _("Budget Revision"))

    def _apply_planned_amounts_to_budget(self, budget, planned_by_cost_center):
        self.ensure_one()
        BudgetLine = self.env["crossovered.budget.lines"].sudo()
        budget = budget.sudo()
        analytic_ids = set(planned_by_cost_center)
        existing_lines = budget.crossovered_budget_line.filtered("analytic_account_id")
        analytic_ids.update(existing_lines.mapped("analytic_account_id").ids)
        analytics = self.env["account.analytic.account"].sudo().browse(list(analytic_ids))
        spent_by_analytic = analytics._get_po_budget_spent_map(
            date_from=self.period_date_from,
            date_to=self.period_date_to,
            budget=budget,
        )
        precision = self.currency_id.rounding or 0.01
        for analytic in analytics:
            planned_amount = planned_by_cost_center.get(analytic.id, 0.0)
            spent_amount = spent_by_analytic.get(analytic.id, 0.0)
            if float_compare(planned_amount, spent_amount, precision_rounding=precision) < 0:
                raise UserError(
                    _(
                        "Cannot revise budget line %(cost_center)s below already spent/committed amount. "
                        "Proposed: %(planned).2f, spent: %(spent).2f."
                    )
                    % {
                        "cost_center": analytic.display_name,
                        "planned": planned_amount,
                        "spent": spent_amount,
                    }
                )

        existing_by_analytic = {}
        duplicate_lines = self.env["crossovered.budget.lines"].sudo()
        for budget_line in existing_lines:
            analytic_id = budget_line.analytic_account_id.id
            if analytic_id in existing_by_analytic:
                duplicate_lines |= budget_line
            else:
                existing_by_analytic[analytic_id] = budget_line

        for analytic_id, planned_amount in planned_by_cost_center.items():
            budget_line = existing_by_analytic.get(analytic_id)
            vals = {
                "crossovered_budget_id": budget.id,
                "analytic_account_id": analytic_id,
                "date_from": self.period_date_from,
                "date_to": self.period_date_to,
                "planned_amount": planned_amount,
            }
            if budget_line:
                budget_line.write(vals)
            else:
                BudgetLine.create(vals)

        obsolete_lines = (
            existing_lines.filtered(lambda line: line.analytic_account_id.id not in planned_by_cost_center)
            | duplicate_lines
        )
        if obsolete_lines:
            obsolete_lines.unlink()

    def _create_or_validate_generated_budget(self):
        self.ensure_one()
        self._check_ready_for_submission()

        Budget = self.env["crossovered.budget"].sudo()
        budget = self.generated_budget_id.sudo()
        planned_by_cost_center = self._planned_amounts_by_cost_center()
        if self.revision_of_id:
            budget = self._get_revision_backend_budget()

        if not budget:
            budget = Budget.create({
                "name": _("%s - %s Budget") % (self.department_id.name, self.expense_type.upper()),
                "company_id": self.company_id.id,
                "user_id": self.requested_by_id.id,
                "date_from": self.period_date_from,
                "date_to": self.period_date_to,
                "expense_type": self.expense_type,
                "scope": "department",
                "department_id": self.department_id.id,
                "source_budget_limit": self.total_requested_amount,
            })
            budget.message_post(body=_("Generated from department budget requisition %s.") % self.display_name)
        else:
            budget.with_context(allow_budget_revision_date_update=True).write({
                "date_from": self.period_date_from,
                "date_to": self.period_date_to,
                "expense_type": self.expense_type,
                "scope": "department",
                "department_id": self.department_id.id,
                "source_budget_limit": self.total_requested_amount,
            })
            if self.revision_of_id:
                budget.message_post(body=_("Revised from department budget requisition %s.") % self.display_name)

        self._apply_planned_amounts_to_budget(budget, planned_by_cost_center)

        for line in self.line_ids:
            if line.cost_center_id.budget_type != self.expense_type:
                line.cost_center_id.sudo().budget_type = self.expense_type

        if budget.state == "draft":
            budget.action_budget_confirm()
        if budget.state == "confirm":
            budget.approval_state = "md_approval"
            budget.action_budget_validate()
        if budget.state not in ("validate", "done"):
            raise UserError(_("Generated budget could not be validated. Current status: %s") % budget.state)
        budget._sync_cost_center_budget_allowance()
        return budget


class PrBudgetRequisitionLine(models.Model):
    _name = "pr.budget.requisition.line"
    _description = "Department Budget Requisition Line"
    _order = "id"

    def init(self):
        self.env.cr.execute(
            'ALTER TABLE pr_budget_requisition_line '
            'DROP CONSTRAINT IF EXISTS pr_budget_requisition_line_unique'
        )
        self.env.cr.execute(
            'ALTER TABLE pr_budget_requisition_line '
            'DROP CONSTRAINT IF EXISTS pr_budget_requisition_line_pr_budget_requisition_line_unique'
        )

    requisition_id = fields.Many2one("pr.budget.requisition", required=True, ondelete="cascade")
    company_id = fields.Many2one(related="requisition_id.company_id", store=True, readonly=True)
    currency_id = fields.Many2one(related="requisition_id.currency_id", readonly=True)
    product_id = fields.Many2one(
        "product.product",
        string="Product/Item",
        help="Optional product reference. You can also type a custom item description.",
    )
    item_name = fields.Char(
        string="Item Description",
        required=True,
        help="Detailed item being requested, such as coffee, tea, stationery, or pantry supplies.",
    )
    cost_center_id = fields.Many2one(
        "account.analytic.account",
        string="Cost Center",
        required=True,
    )
    budget_code = fields.Char(string="Budget Code", related="cost_center_id.budget_code", readonly=True)
    current_budget = fields.Float(string="Current Budget", compute="_compute_period_budget_metrics")
    budget_spent = fields.Float(string="Spent Amount", compute="_compute_period_budget_metrics")
    budget_left = fields.Float(string="Budget Left", compute="_compute_period_budget_metrics")
    remaining_after_request = fields.Monetary(
        string="Remaining After Approval",
        currency_field="currency_id",
        compute="_compute_remaining_after_request",
    )
    quantity = fields.Float(string="Quantity", default=1.0)
    unit = fields.Char(string="Unit", default="Unit")
    unit_price = fields.Monetary(string="Unit Price", currency_field="currency_id")
    requested_amount = fields.Monetary(string="Total Amount", currency_field="currency_id", required=True)
    remarks = fields.Char(string="Remarks")

    _sql_constraints = [
        (
            "pr_budget_requisition_amount_positive",
            "CHECK(requested_amount > 0)",
            "Line total must be greater than zero.",
        ),
    ]

    @api.depends(
        "cost_center_id",
        "requisition_id.period_date_from",
        "requisition_id.period_date_to",
        "requisition_id.expense_type",
        "requisition_id.generated_budget_id",
        "requisition_id.generated_budget_id.crossovered_budget_line.planned_amount",
        "requisition_id.generated_budget_id.crossovered_budget_line.analytic_account_id",
    )
    def _compute_period_budget_metrics(self):
        for line in self:
            if not line.cost_center_id:
                line.current_budget = 0.0
                line.budget_spent = 0.0
                line.budget_left = 0.0
                continue
            budget = line.requisition_id.generated_budget_id.sudo()
            if budget:
                budget_lines = budget.crossovered_budget_line.filtered(
                    lambda budget_line: budget_line.analytic_account_id == line.cost_center_id
                )
                allowance = sum(budget_lines.mapped("planned_amount"))
                spent = line.cost_center_id.sudo()._get_po_budget_spent_map(
                    date_from=line.requisition_id.period_date_from,
                    date_to=line.requisition_id.period_date_to,
                    budget=budget,
                ).get(line.cost_center_id.id, 0.0)
                line.current_budget = allowance
                line.budget_spent = spent
                line.budget_left = allowance - spent
                continue
            metrics = line.cost_center_id.sudo()._get_budget_metrics_map(
                date_from=line.requisition_id.period_date_from,
                date_to=line.requisition_id.period_date_to,
                expense_type=line.requisition_id.expense_type,
            )
            metric = metrics.get(line.cost_center_id.id, {})
            line.current_budget = metric.get("allowance", 0.0)
            line.budget_spent = metric.get("spent", 0.0)
            line.budget_left = metric.get("remaining", 0.0)

    @api.depends(
        "requested_amount",
        "cost_center_id",
        "budget_left",
        "requisition_id.line_ids.requested_amount",
        "requisition_id.line_ids.cost_center_id",
    )
    def _compute_remaining_after_request(self):
        for line in self:
            if not line.cost_center_id:
                line.remaining_after_request = 0.0
                continue
            requested_for_cost_center = sum(
                line.requisition_id.line_ids.filtered(
                    lambda req_line: req_line.cost_center_id == line.cost_center_id
                ).mapped("requested_amount")
            )
            line.remaining_after_request = requested_for_cost_center - (line.budget_spent or 0.0)

    @api.onchange("product_id")
    def _onchange_product_id(self):
        for line in self:
            product = line.product_id
            if not product:
                continue
            line.item_name = line.item_name or product.display_name
            if product.uom_id and not line.unit:
                line.unit = product.uom_id.name
            if not line.unit_price:
                line.unit_price = product.lst_price or 0.0
            if line.quantity and line.unit_price:
                line.requested_amount = line.quantity * line.unit_price

    @api.onchange("quantity", "unit_price")
    def _onchange_line_amount(self):
        for line in self:
            if line.quantity and line.unit_price:
                line.requested_amount = line.quantity * line.unit_price

    def _check_revision_cost_center(self, requisition, cost_center_id):
        if not requisition or not requisition.is_revision or not cost_center_id:
            return
        allowed_ids = requisition._get_revision_root().line_ids.mapped("cost_center_id").ids
        if allowed_ids and cost_center_id not in allowed_ids:
            raise UserError(_("Budget revisions can only use the cost center(s) from the original requisition."))

    def write(self, vals):
        if {
            "product_id",
            "item_name",
            "cost_center_id",
            "quantity",
            "unit",
            "unit_price",
            "requested_amount",
            "remarks",
        }.intersection(vals):
            for rec in self:
                if rec.requisition_id.state != "draft":
                    raise UserError(_("Submitted budget requisition lines cannot be edited."))
        if "cost_center_id" in vals:
            for rec in self:
                if rec.requisition_id.is_revision and vals["cost_center_id"] != rec.cost_center_id.id:
                    raise UserError(_("You cannot change the Cost Center on an existing budget revision line."))
                self._check_revision_cost_center(rec.requisition_id, vals["cost_center_id"])
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        Requisition = self.env["pr.budget.requisition"]
        for vals in vals_list:
            requisition = Requisition.browse(vals.get("requisition_id"))
            if requisition and requisition.state != "draft":
                raise UserError(_("Submitted budget requisition lines cannot be edited."))
            self._check_revision_cost_center(requisition, vals.get("cost_center_id"))
        return super().create(vals_list)

    def unlink(self):
        for rec in self:
            if rec.requisition_id.state != "draft":
                raise UserError(_("Submitted budget requisition lines cannot be deleted."))
        return super().unlink()


class PrBudgetRequisitionRejectWizard(models.TransientModel):
    _name = "pr.budget.requisition.reject.wizard"
    _description = "Budget Requisition Reject Wizard"

    requisition_id = fields.Many2one("pr.budget.requisition", string="Budget Requisition", required=True)
    rejection_reason = fields.Text(string="Rejection Reason", required=True)

    def action_confirm_reject(self):
        self.ensure_one()
        self.requisition_id._set_rejected(self.rejection_reason)
        return {"type": "ir.actions.act_window_close"}

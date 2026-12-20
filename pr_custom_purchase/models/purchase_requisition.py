import logging
from odoo import _, models, fields, api
from odoo.exceptions import ValidationError
from odoo.exceptions import UserError
from odoo.tools import float_compare, float_round
from dateutil.relativedelta import relativedelta

_logger = logging.getLogger(__name__)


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


class PurchaseRequisition(models.Model):
    _name = "purchase.requisition"
    _description = "Purchase Requisition"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _order = "name desc"

    name = fields.Char(
        string="PR Number", required=True, copy=False, readonly=True, default="New"
    )
    date_request = fields.Date(
        string="PR Date", default=fields.Date.context_today
    )
    requested_by = fields.Char(string="Requested By")
    requested_user_id = fields.Many2one("res.users", string="Requested User", readonly=True)
    department = fields.Char(string="Department")
    supervisor = fields.Char(string="Supervisor")
    supervisor_partner_id = fields.Char(string="supervisor_partner_id")
    required_date = fields.Date(string="Required Date")
    priority = fields.Selection(
        [("low", "Low"), ("medium", "Medium"), ("high", "High"), ("urgent", "Urgent")],
        string="Priority",
        required=True,
        default="low",
    )
    budget_type = fields.Selection(
        [("opex", "Opex"), ("capex", "Capex")], string="Budget Type"
    )
    budget_details = fields.Char(string="Cost Center Code")
    cost_center_id = fields.Many2one("account.analytic.account", string="Cost Center")
    notes = fields.Text(string="Notes")
    approval = fields.Selection(
        [
            ("draft", "Draft"),
            ("pending", "Pending Approval"),
            ("rejected", "Rejected"),
            ("approved", "Approved"),
        ],
        default="draft",
        string="PR Status",
        tracking=True,
    )
    wo_variance_requires_approval = fields.Boolean(
        string="WO Variance Requires Approval",
        compute="_compute_wo_variance_requires_approval",
        store=False,
        help="Quantity/unit cost exceeds WO baseline but total requested amount remains within allowed WO amount.",
    )
    comments = fields.Text(string="Comments")
    attachment_ids = fields.Many2many(
        "ir.attachment",
        "purchase_requisition_attachment_rel",
        "purchase_requisition_id",
        "attachment_id",
        string="Attachments",
        copy=False,
        help="Optional supporting documents copied to Cash PR payment requests and their CPV/BPV.",
    )
    attachment_count = fields.Integer(string="Attachments", compute="_compute_attachment_count")
    vendor_id = fields.Many2one("res.partner", string="Preferred Vendor")
    total_excl_vat = fields.Float(
        string="Total Amount",
        compute="_compute_totals",
        store=True,
        currency_field="currency_id",
    )
    vat_amount = fields.Float(
        string="VAT (15%)",
        compute="_compute_totals",
        store=True,
        currency_field="currency_id",
    )
    total_incl_vat = fields.Float(
        string="Total Incl. VAT",
        compute="_compute_totals",
        store=True,
        currency_field="currency_id",
    )
    pr_type = fields.Selection(
        [
            ("pr", "PR"),
            ("cash", "Cash PR"),
            ("budgetary", "Budgetary PR"),
        ],
        string="Type",
        default="pr",
    )
    is_supervisor = fields.Boolean(
        string="Can Approve",
        compute="_compute_is_supervisor",
    )
    status = fields.Selection(
        [
            ("pr", "PR"),
            ("rfq", "RFQ"),
            ("po", "PO"),
            ("payment", "Payment"),
            ("completed", "Completed"),
        ],
        default="pr",
        string="PR Status",
    )
    linked_rfq_status = fields.Selection(
        [
            ("missing", "Not Created"),
            ("draft", "Draft"),
            ("sent", "RFQ Sent"),
            ("pending", "Pending Approval"),
            ("purchase", "Purchase Order"),
            ("done", "Locked"),
            ("rejected", "Rejected"),
            ("cancel", "Cancelled"),
        ],
        string="RFQ Status",
        compute="_compute_linked_purchase_statuses",
        compute_sudo=True,
    )
    linked_po_status = fields.Selection(
        [
            ("missing", "Not Created"),
            ("draft", "Draft"),
            ("sent", "RFQ Sent"),
            ("pending", "Pending Approval"),
            ("purchase", "Purchase Order"),
            ("done", "Locked"),
            ("rejected", "Rejected"),
            ("cancel", "Cancelled"),
        ],
        string="PO Status",
        compute="_compute_linked_purchase_statuses",
        compute_sudo=True,
    )
    linked_delivery_status = fields.Selection(
        [
            ("missing", "No PO"),
            ("pending", "Not Received"),
            ("partial", "Partially Received"),
            ("done", "Fully Received"),
        ],
        string="Delivery Status",
        compute="_compute_linked_purchase_statuses",
        compute_sudo=True,
    )
    linked_payment_status = fields.Selection(
        [
            ("missing", "No PO"),
            ("not_billed", "Not Billed"),
            ("not_paid", "Not Paid"),
            ("partial", "Partially Paid"),
            ("in_payment", "In Payment"),
            ("paid", "Paid"),
            ("reversed", "Reversed"),
        ],
        string="Payment Status",
        compute="_compute_linked_purchase_statuses",
        compute_sudo=True,
    )
    cash_pr_payment_method = fields.Selection(
        [("cash", "Cash"), ("bank", "Bank Transfer")],
        string="Transfer Type",
        tracking=True,
        copy=False,
    )
    cash_pr_payment_account_id = fields.Many2one(
        "account.account",
        string="Pay From Account",
        tracking=True,
        copy=False,
        help="Cash or bank account credited by the generated CPV/BPV.",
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
    payment_request_id = fields.Many2one(
        "purchase.requisition.payment.request",
        string="Payment Request",
        readonly=True,
        copy=False,
        tracking=True,
    )
    legacy_custom_pr_id = fields.Many2one(
        "custom.pr",
        string="Legacy Custom PR",
        readonly=True,
        copy=False,
        index=True,
        help="Original custom.pr record kept for audit after migrating to the unified requisition workflow.",
    )
    payment_request_state = fields.Selection(
        [
            ("not_requested", "Not Requested"),
            ("requested", "Requested"),
            ("voucher_created", "Voucher Created"),
            ("cancelled", "Cancelled"),
        ],
        string="Payment Request Status",
        compute="_compute_payment_request_state",
    )
    cash_pr_voucher_state = fields.Selection(
        [
            ("not_created", "Not Created"),
            ("draft", "Draft"),
            ("submit", "Submitted"),
            ("finance_approve", "Accounts Approval"),
            ("posted", "Posted"),
            ("cancel", "Cancelled"),
        ],
        string="Voucher Status",
        compute="_compute_cash_pr_voucher_state",
    )
    show_create_payment_voucher_button = fields.Boolean(
        compute="_compute_button_visibility",
        store=False,
    )
    show_request_payment_button = fields.Boolean(
        compute="_compute_button_visibility",
        store=False,
    )
    line_ids = fields.One2many(
        "purchase.requisition.line", "requisition_id", string="Line Items"
    )
    rfq_ids = fields.One2many("purchase.order", "requisition_id", string="RFQs")
    rfq_count = fields.Integer(string="RFQ Count", compute="_compute_rfq_metrics")
    rfq_sent_count = fields.Integer(
        string="RFQs Sent", compute="_compute_linked_purchase_statuses", compute_sudo=True,
        help="Number of RFQ documents marked sent, including those later cancelled. Resends count once.",
    )
    rfq_sent_to = fields.Char(
        string="RFQ Sent To", compute="_compute_linked_purchase_statuses", compute_sudo=True,
        help="Supplier names on RFQs marked sent, including additional RFQ vendors.",
    )
    po_issued_to = fields.Char(
        string="PO Issued To", compute="_compute_linked_purchase_statuses", compute_sudo=True,
        help="Suppliers selected on created POs, including drafts awaiting approval; excludes cancelled or rejected POs.",
    )

    # Computed fields for button visibility logic
    show_create_rfq_button = fields.Boolean(
        compute="_compute_button_visibility", store=False
    )
    show_create_po_button = fields.Boolean(
        compute="_compute_button_visibility", store=False
    )
    show_request_budget_increase_button = fields.Boolean(
        compute="_compute_show_request_budget_increase_button", store=False
    )
    project_id = fields.Many2one("project.project", string="Project")
    expense_bucket_id = fields.Many2one(
        "crossovered.budget",
        string="Expense",
        domain="[('expense_type', '=', expense_type), ('state', 'in', ['validate', 'done']), ('pr_under_revision', '=', False)]",
    )
    allowed_cost_center_ids = fields.Many2many(
        "account.analytic.account",
        compute="_compute_allowed_cost_center_ids",
        store=False,
    )
    expense_scope = fields.Selection(
        [("department", "Department"), ("project", "Project"),("trading", "Trading")],
        string="Expense Scope",
    )
    expense_type = fields.Selection(
        [("opex", "Opex"), ("capex", "Capex")],
        string="Expense Type",
    )

    def _compute_linked_purchase_statuses(self):
        state_priority = {
            "draft": 1,
            "cancel": 2,
            "rejected": 3,
            "sent": 4,
            "pending": 5,
            "purchase": 6,
            "done": 7,
        }
        PurchaseOrder = self.env["purchase.order"].sudo()
        for requisition in self:
            linked_orders = PurchaseOrder.search([
                "|",
                ("requisition_id", "=", requisition.id),
                ("pr_name", "=", requisition.name),
            ])
            rfqs = linked_orders.filtered(
                lambda order: "RFQ" in (order.name or "").upper()
            )
            purchase_orders = linked_orders - rfqs

            # Keep sent RFQs in the cycle after selection cancels the other
            # quotations. Odoo records the transition using this subtype.
            sent_messages = self.env["mail.message"].sudo().search([
                ("model", "=", "purchase.order"),
                ("res_id", "in", rfqs.ids),
                ("subtype_id", "=", self.env.ref("purchase.mt_rfq_sent").id),
            ]) if rfqs else self.env["mail.message"]
            sent_ids = set(sent_messages.mapped("res_id"))
            sent_rfqs = rfqs.filtered(lambda order: order.state == "sent" or order.id in sent_ids)
            requisition.rfq_sent_count = len(sent_rfqs)
            suppliers = set((sent_rfqs.mapped("partner_id") | sent_rfqs.mapped("vendor_ids")).mapped("display_name"))
            suppliers.update(sent_rfqs.filtered(lambda order: not order.partner_id).mapped("rfq_vendor_name"))
            requisition.rfq_sent_to = ", ".join(sorted(filter(None, suppliers))) or False
            issued_orders = purchase_orders.filtered(lambda order: order.state not in ("cancel", "rejected"))
            requisition.po_issued_to = ", ".join(sorted(set(issued_orders.mapped("partner_id.display_name")))) or False

            requisition.linked_rfq_status = (
                max(rfqs, key=lambda order: state_priority.get(order.state, 0)).state
                if rfqs else "missing"
            )
            requisition.linked_po_status = (
                max(purchase_orders, key=lambda order: state_priority.get(order.state, 0)).state
                if purchase_orders else "missing"
            )

            active_purchase_orders = purchase_orders.filtered(
                lambda order: order.state not in ("draft", "sent", "pending", "rejected", "cancel")
            )
            order_lines = active_purchase_orders.mapped("order_line").filtered(
                lambda line: not line.display_type and line.product_qty > 0
            )
            if not active_purchase_orders:
                requisition.linked_delivery_status = "missing"
            elif order_lines and all(
                line.qty_received >= line.product_qty for line in order_lines
            ):
                requisition.linked_delivery_status = "done"
            elif any(line.qty_received > 0 for line in order_lines):
                requisition.linked_delivery_status = "partial"
            else:
                requisition.linked_delivery_status = "pending"

            bills = active_purchase_orders.mapped("invoice_ids").filtered(
                lambda bill: bill.state != "cancel"
            )
            payment_states = set(bills.mapped("payment_state"))
            if not active_purchase_orders:
                requisition.linked_payment_status = "missing"
            elif not bills:
                requisition.linked_payment_status = "not_billed"
            elif payment_states == {"paid"}:
                requisition.linked_payment_status = "paid"
            elif payment_states == {"in_payment"}:
                requisition.linked_payment_status = "in_payment"
            elif payment_states == {"reversed"}:
                requisition.linked_payment_status = "reversed"
            elif "partial" in payment_states or len(payment_states) > 1:
                requisition.linked_payment_status = "partial"
            else:
                requisition.linked_payment_status = "not_paid"

    @api.depends("expense_bucket_id", "expense_bucket_id.crossovered_budget_line",
                 "expense_bucket_id.crossovered_budget_line.analytic_account_id")
    def _compute_allowed_cost_center_ids(self):
        for rec in self:
            rec.allowed_cost_center_ids = rec.expense_bucket_id.crossovered_budget_line.mapped("analytic_account_id")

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

    def _required_date_from_priority(self, priority):
        today = fields.Date.context_today(self)
        offsets = {
            "low": 30,
            "medium": 10,
            "high": 3,
            "urgent": 0,
        }
        return today + relativedelta(days=offsets.get(priority, 0))

    @api.model
    def _find_request_employee(self, user=False, requested_by=False):
        """Find the employee behind a PR even when the employee has no user.

        Some requester employees are maintained in HR without a linked Odoo
        user.  The PR still stores requester information as text/user fields,
        so use the linked user first and then fall back to the typed requester
        name.
        """
        Employee = self.env["hr.employee"].sudo().with_context(active_test=False)
        employee = Employee
        if user:
            employee = Employee.search([("user_id", "=", user.id)], limit=1)
        requester_name = (requested_by or "").strip()
        if not employee and requester_name:
            employee = Employee.search([("name", "=ilike", requester_name)], limit=1)
        return employee

    @api.model
    def _get_budget_department(self, budget):
        if not budget:
            return self.env["hr.department"]
        budget = budget.sudo()
        if "department_id" in budget._fields and budget.department_id:
            return budget.department_id
        if "pr.budget.requisition" in self.env:
            budget_requisition = self.env["pr.budget.requisition"].sudo().search([
                ("generated_budget_id", "=", budget.id),
            ], limit=1)
            if budget_requisition.department_id:
                return budget_requisition.department_id
        return self.env["hr.department"]

    @api.model
    def _get_requisition_supervisor_user(self, requester=False, employee=False, budget=False):
        supervisor_user = requester.supervisor_user_id if requester else False
        if supervisor_user and supervisor_user.active:
            return supervisor_user

        employee = employee.sudo() if employee else self.env["hr.employee"]
        if employee:
            manager_user = employee.parent_id.user_id
            if manager_user and manager_user.active:
                return manager_user
            department_manager_user = employee.department_id.manager_id.user_id
            if department_manager_user and department_manager_user.active:
                return department_manager_user

        budget_department = self._get_budget_department(budget)
        budget_manager_user = budget_department.manager_id.user_id
        if budget_manager_user and budget_manager_user.active:
            return budget_manager_user

        if budget and "department_manager_user_id" in budget._fields and budget.department_manager_user_id:
            if budget.department_manager_user_id.active:
                return budget.department_manager_user_id
        return self.env["res.users"]

    @api.model
    def _get_requester_context_values(self, requested_user=False, requested_by=False, budget=False):
        employee = self._find_request_employee(requested_user, requested_by)
        department = employee.department_id if employee and employee.department_id else self._get_budget_department(budget)
        supervisor_user = self._get_requisition_supervisor_user(
            requester=requested_user,
            employee=employee,
            budget=budget,
        )
        return {
            "employee": employee,
            "department": department,
            "supervisor_user": supervisor_user,
        }

    def _sync_requester_department_supervisor(self):
        if self.env.context.get("skip_pr_requester_sync"):
            return
        for rec in self:
            requested_user = rec.requested_user_id.sudo() if rec.requested_user_id else self.env.user.sudo()
            context_values = rec._get_requester_context_values(
                requested_user=requested_user,
                requested_by=rec.requested_by,
                budget=rec.expense_bucket_id,
            )
            values = {}
            department = context_values["department"]
            if department and not rec.department:
                values["department"] = department.name
            supervisor_user = context_values["supervisor_user"]
            if supervisor_user and (not rec.supervisor or not rec.supervisor_partner_id):
                values["supervisor"] = rec.supervisor or supervisor_user.name
                if supervisor_user.partner_id and not rec.supervisor_partner_id:
                    values["supervisor_partner_id"] = str(supervisor_user.partner_id.id)
            if values:
                rec.with_context(skip_pr_requester_sync=True).sudo().write(values)

    @api.onchange("priority")
    def _onchange_priority_set_required_date(self):
        for rec in self:
            if rec.priority:
                rec.required_date = rec._required_date_from_priority(rec.priority)

    @api.model
    def _to_float(self, value):
        try:
            return float(value or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @api.model
    def _product_from_line_vals(self, vals):
        product_id = vals.get("description")
        if not product_id:
            return self.env["product.product"]
        try:
            product_id = int(product_id)
        except (TypeError, ValueError):
            return self.env["product.product"]
        return self.env["product.product"].browse(product_id).exists()

    @api.model
    def _line_vals_amount(self, vals):
        quantity = self._to_float(vals.get("quantity"))
        if "unit_price" in vals:
            unit_price = self._to_float(vals.get("unit_price"))
        else:
            product = self._product_from_line_vals(vals)
            unit_price = self.env["purchase.requisition.line"]._get_product_purchase_defaults(product)["unit_price"]
        return quantity * unit_price

    @api.model
    def _has_positive_line_command(self, commands):
        for command in commands or []:
            if not isinstance(command, (list, tuple)) or not command:
                continue
            operation = command[0]
            if operation == 0 and len(command) > 2:
                if self._line_vals_amount(command[2] or {}) > 0.0:
                    return True
            elif operation == 1 and len(command) > 2:
                line = self.env["purchase.requisition.line"].browse(command[1]).exists()
                if line:
                    vals = {
                        "description": line.description.id,
                        "quantity": line.quantity,
                        "unit_price": line.unit_price,
                    }
                    vals.update(command[2] or {})
                    if self._line_vals_amount(vals) > 0.0:
                        return True
            elif operation == 4 and len(command) > 1:
                line = self.env["purchase.requisition.line"].browse(command[1]).exists()
                if line and line.total_price > 0.0:
                    return True
            elif operation == 6 and len(command) > 2:
                lines = self.env["purchase.requisition.line"].browse(command[2]).exists()
                if any(line.total_price > 0.0 for line in lines):
                    return True
        return False

    @api.model
    def _check_create_has_positive_line(self, vals):
        if not self._has_positive_line_command(vals.get("line_ids")):
            raise ValidationError(_("A purchase requisition requires at least one line item with a positive amount."))

    @api.model
    def create(self, vals):
        self._check_create_has_positive_line(vals)

        if vals.get("priority"):
            vals["required_date"] = self._required_date_from_priority(vals["priority"])

        if not vals.get("requested_user_id"):
            vals["requested_user_id"] = self.env.user.id

        requester = self.env["res.users"].sudo().browse(vals.get("requested_user_id")) if vals.get(
            "requested_user_id") else self.env.user
        budget = self.env["crossovered.budget"].sudo().browse(vals.get("expense_bucket_id")).exists() if vals.get(
            "expense_bucket_id") else False
        context_values = self._get_requester_context_values(
            requested_user=requester,
            requested_by=vals.get("requested_by"),
            budget=budget,
        )
        employee = context_values["employee"]

        if not vals.get("requested_by"):
            vals["requested_by"] = employee.name if employee else (requester.name if requester else self.env.user.name)

        department = context_values["department"]
        if not vals.get("department") and department:
            vals["department"] = department.name

        supervisor_user = context_values["supervisor_user"]
        if supervisor_user:
            vals["supervisor"] = vals.get("supervisor") or supervisor_user.name
            vals["supervisor_partner_id"] = vals.get("supervisor_partner_id") or str(supervisor_user.partner_id.id)

        if budget:
            self._check_work_order_revision_freeze(budget)

        record = super().create(vals)
        if record.name == "New":
            if record.pr_type == "cash":
                record.name = (
                        self.env["ir.sequence"]
                        .sudo()
                        .next_by_code("cash.purchase.requisition")
                        or "CPR0001"
                )
            elif record.pr_type == "budgetary":
                record.name = (
                    self.env["ir.sequence"].sudo().next_by_code(
                        "budgetary.purchase.requisition"
                    )
                    or "BPR0001"
                )
            else:
                record.name = (
                        self.env["ir.sequence"].sudo().next_by_code("purchase.requisition")
                        or "PR0001"
                )
        return record

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        user = self.env.user
        context_values = self._get_requester_context_values(requested_user=user)
        employee = context_values["employee"]
        supervisor_user = context_values["supervisor_user"]
        department = context_values["department"]

        if employee:
            res.update({
                "requested_by": employee.name,
                "requested_user_id": user.id,
                "department": department.name if department else False,
                "supervisor": supervisor_user.name if supervisor_user else (
                    employee.parent_id.name if employee.parent_id else False
                ),
                "supervisor_partner_id": (
                    str(supervisor_user.partner_id.id)
                    if supervisor_user and supervisor_user.partner_id
                    else (
                        str(employee.parent_id.user_id.partner_id.id)
                        if employee.parent_id and employee.parent_id.user_id and employee.parent_id.user_id.partner_id
                        else False
                    )
                ),
            })
        else:
            res.update({
                "requested_by": user.name,
                "requested_user_id": user.id,
                "supervisor": supervisor_user.name if supervisor_user else False,
                "supervisor_partner_id": (
                    str(supervisor_user.partner_id.id)
                    if supervisor_user and supervisor_user.partner_id
                    else False
                ),
            })

        return res

    # Checking when PR is approved
    def _check_work_order_revision_freeze(self, bucket=None):
        buckets = bucket if bucket is not None else self.mapped("expense_bucket_id")
        for b in buckets.sudo():
            wo = b.work_order_id if "work_order_id" in b._fields else False
            if wo and hasattr(wo, "_has_pending_revision"):
                pending_rev = wo._has_pending_revision()
                if pending_rev:
                    raise UserError(_(
                        "Cannot create or submit a Purchase Requisition while Work Order revision '%s' is pending approval."
                    ) % pending_rev.name)

    def write(self, vals):
        if vals.get("priority"):
            vals["required_date"] = self._required_date_from_priority(vals["priority"])

        if vals.get("expense_bucket_id"):
            budget = self.env["crossovered.budget"].sudo().browse(vals["expense_bucket_id"]).exists()
            if budget:
                self._check_work_order_revision_freeze(budget)
        elif vals.get("approval") == "pending" or "line_ids" in vals:
            self._check_work_order_revision_freeze()

        approval_changed = "approval" in vals
        res = super().write(vals)

        if approval_changed:
            for requisition in self:
                new_approval = vals.get("approval", requisition.approval)
                custom_pr = requisition.legacy_custom_pr_id or (
                    self.env["custom.pr"]
                    .sudo()
                    .search([("name", "=", requisition.name)], limit=1)
                )

                if custom_pr:
                    if not custom_pr.purchase_requisition_id:
                        custom_pr.sudo().purchase_requisition_id = requisition.id
                    # Sync approval → state
                    if new_approval == "approved" and custom_pr.approval != "approved":
                        custom_pr.write(
                            {"approval": "approved"}
                        )
                        self._notify_procurement_admins()

                    elif (
                            new_approval == "rejected" and custom_pr.approval != "rejected"
                    ):
                        custom_pr.write(
                            {"approval": "rejected"}
                        )

                    elif new_approval in ("draft", "pending") and custom_pr.approval != "pending":
                        custom_pr.write({"approval": "pending"})

        if any(field in vals for field in ("requested_user_id", "requested_by", "expense_bucket_id")):
            self._sync_requester_department_supervisor()

        return res

    @api.depends("line_ids.total_price")
    def _compute_totals(self):
        for rec in self:
            total = sum(line.total_price for line in rec.line_ids)
            rec.total_excl_vat = total
            rec.vat_amount = total * 0.15
            rec.total_incl_vat = total + rec.vat_amount

    @api.depends("rfq_ids", "rfq_ids.state")
    def _compute_rfq_metrics(self):
        for rec in self:
            rec.rfq_count = len(rec.rfq_ids)

    @api.onchange("expense_type")
    def _onchange_expense_type(self):
        for rec in self:
            if rec.expense_bucket_id and rec.expense_bucket_id.expense_type != rec.expense_type:
                rec.expense_bucket_id = False

    @api.onchange("expense_bucket_id")
    def _onchange_expense_bucket_id(self):
        for rec in self:
            bucket = rec.expense_bucket_id
            if not bucket:
                continue
            rec.expense_scope = bucket.scope
            rec.expense_type = bucket.expense_type
            department = rec._get_budget_department(bucket)
            if department and not rec.department:
                rec.department = department.name
            employee = rec._find_request_employee(rec.requested_user_id, rec.requested_by)
            supervisor_user = rec._get_requisition_supervisor_user(
                requester=rec.requested_user_id,
                employee=employee,
                budget=bucket,
            )
            if supervisor_user and (not rec.supervisor or not rec.supervisor_partner_id):
                rec.supervisor = rec.supervisor or supervisor_user.name
                if supervisor_user.partner_id and not rec.supervisor_partner_id:
                    rec.supervisor_partner_id = str(supervisor_user.partner_id.id)
            allowed = bucket.crossovered_budget_line.mapped("analytic_account_id")
            for line in rec.line_ids:
                if line.cost_center_id and line.cost_center_id not in allowed:
                    line.cost_center_id = False

    @api.depends(
        "pr_type",
        "approval",
        "status",
        "line_ids.quantity",
        "line_ids.description",
        "line_ids.cost_center_id",
        "rfq_ids",
        "rfq_ids.name",
        "rfq_ids.state",
        "rfq_ids.order_line",
        "rfq_ids.order_line.product_id",
        "rfq_ids.order_line.product_qty",
        "rfq_ids.order_line.custom_requisition_line_id",
        "rfq_ids.order_line.analytic_distribution",
        "cash_payment_id",
        "bank_payment_id",
        "payment_request_id",
        "payment_request_id.state",
    )
    def _compute_button_visibility(self):
        """Compute button visibility from approval state and remaining purchasable quantities."""
        for rec in self:
            has_remaining_qty = rec._has_remaining_product_quantities()
            rec.show_create_rfq_button = (
                rec.pr_type != "cash"
                and rec.approval == "approved"
                and rec.status in ["pr", "rfq", "po", "completed"]
                and has_remaining_qty
            )

            rec.show_create_po_button = False
            rec.show_create_payment_voucher_button = False
            rec.show_request_payment_button = (
                rec.pr_type == "cash"
                and rec.approval == "approved"
                and rec.status in ["pr", "rfq", "po", "payment"]
                and not rec.cash_payment_id
                and not rec.bank_payment_id
                and not rec.payment_request_id
                and has_remaining_qty
            )

    @api.depends("payment_request_id.state")
    def _compute_payment_request_state(self):
        for rec in self:
            rec.payment_request_state = rec.payment_request_id.state if rec.payment_request_id else "not_requested"

    @api.depends("cash_payment_id.state", "bank_payment_id.state")
    def _compute_cash_pr_voucher_state(self):
        for rec in self:
            voucher = rec.cash_payment_id or rec.bank_payment_id
            rec.cash_pr_voucher_state = voucher.sudo().state if voucher else "not_created"

    @api.depends(
        "line_ids.quantity",
        "line_ids.unit_price",
        "line_ids.cost_center_id",
        "line_ids.description",
    )
    def _compute_wo_variance_requires_approval(self):
        for rec in self:
            variance_found = False
            for line in rec.line_ids:
                caps = line._get_wo_product_caps()
                if not caps:
                    continue
                if line.quantity > caps["allowed_qty"] or line.unit_price > caps["allowed_unit_price"]:
                    variance_found = True
                    break
            rec.wo_variance_requires_approval = variance_found

    @api.depends(
        "line_ids.total_price",
        "line_ids.cost_center_id",
        "expense_bucket_id",
        "expense_bucket_id.budget_remaining_amount",
    )
    def _compute_show_request_budget_increase_button(self):
        for rec in self:
            if rec.pr_type == "budgetary":
                rec.show_request_budget_increase_button = False
                continue
            remaining_by_cost_center = rec._get_selected_budget_remaining_by_cost_center()
            rec.show_request_budget_increase_button = any(
                float_compare(
                    item["amount"],
                    remaining_by_cost_center.get(item["cc"].id, item["cc"].budget_left),
                    precision_rounding=rec._budget_currency_rounding(item["cc"]),
                ) > 0
                for item in rec._amount_by_cost_center().values()
            ) and bool(rec._get_selected_budget_requisition())

    def _budget_currency_rounding(self, cost_center):
        """PRs have no company field; budget amounts use their owner's currency."""
        self.ensure_one()
        company = self.expense_bucket_id.company_id or cost_center.company_id or self.env.company
        return company.currency_id.rounding

    def _budget_usage_date(self):
        self.ensure_one()
        return self.date_request or fields.Date.context_today(self)

    def _check_selected_budget_active(self):
        for rec in self.filtered("expense_bucket_id"):
            rec.expense_bucket_id.sudo()._check_active_for_date(rec._budget_usage_date())

    @api.model
    def _analytic_distribution_account_ids(self, distribution):
        account_ids = set()
        for analytic_key in (distribution or {}):
            for key_part in str(analytic_key).split(","):
                key_part = key_part.strip()
                if key_part.isdigit():
                    account_ids.add(int(key_part))
        return account_ids

    def _amount_by_cost_center(self, remaining_quantities=False):
        self.ensure_one()
        amount_by_cost_center = {}
        for line in self.line_ids:
            quantity = line.quantity
            if remaining_quantities is not False:
                quantity = remaining_quantities.get(line.id, 0.0)
                if quantity <= 1e-6:
                    continue
            line_cc = line.cost_center_id.sudo()
            if not line_cc:
                continue
            amount_by_cost_center.setdefault(line_cc.id, {"cc": line_cc, "amount": 0.0})
            amount_by_cost_center[line_cc.id]["amount"] += quantity * (line.unit_price or 0.0)
        return amount_by_cost_center

    def _get_selected_budget_remaining_by_cost_center(self):
        """Remaining budget (planned minus approved POs and vouchers) of the
        selected budget, by cost center. Approved PRs do not reserve budget."""
        self.ensure_one()
        if self.expense_bucket_id:
            return dict(self.expense_bucket_id.sudo()._get_remaining_by_cost_center())
        return {}

    def _get_selected_budget_requisition(self):
        self.ensure_one()
        if not self.expense_bucket_id or "pr.budget.requisition" not in self.env:
            return False
        return self.env["pr.budget.requisition"].sudo().search([
            ("generated_budget_id", "=", self.expense_bucket_id.id),
        ], order="revision_number desc, id desc", limit=1)

    @api.model
    def _get_boq_line_delivered_qty(self, boq_line):
        sale_line = getattr(boq_line, "sale_order_line_id", False)
        if not sale_line:
            return 0.0
        delivered = sale_line.qty_delivered or 0.0
        if delivered <= 0.0:
            return 0.0
        boq_uom = boq_line.uom_id or (boq_line.product_id.uom_id if boq_line.product_id else False)
        if boq_uom and sale_line.product_uom and sale_line.product_uom != boq_uom:
            return sale_line.product_uom._compute_quantity(delivered, boq_uom)
        return delivered

    def _prepare_source_product_line_values(self):
        self.ensure_one()
        bucket = self.expense_bucket_id.sudo()
        if not bucket:
            return []

        def _normalized_price(value):
            return float_round(value or 0.0, precision_digits=8)

        def _normalized_description(value):
            return (value or "").strip()

        def _source_key(cost_center, product, unit_name, unit_price, line_description):
            return (
                cost_center.id,
                product.id,
                unit_name or "",
                _normalized_price(unit_price),
                _normalized_description(line_description),
            )

        def _requested_quantities_by_product(keys):
            quantities = {key: 0.0 for key in keys}
            if not keys:
                return quantities
            domain = [
                ("id", "not in", self.line_ids.ids),
                ("requisition_id.expense_bucket_id", "=", bucket.id),
                ("requisition_id.approval", "in", ("pending", "approved")),
                ("cost_center_id", "in", list({key[0] for key in keys})),
                ("description", "in", list({key[1] for key in keys})),
            ]
            if isinstance(self.id, int):
                domain.append(("requisition_id", "!=", self.id))
            for line in self.env["purchase.requisition.line"].sudo().search(domain):
                key = (line.cost_center_id.id, line.description.id)
                if key in quantities:
                    quantities[key] += line.quantity or 0.0
            return quantities

        def _remaining_quantity(cost_center, product, allowed_qty, delivered_qty=0.0):
            if not cost_center or not product:
                return 0.0
            domain = [
                ("id", "not in", self.line_ids.ids),
                ("requisition_id.expense_bucket_id", "=", bucket.id),
                ("requisition_id.approval", "in", ("pending", "approved")),
                ("cost_center_id", "=", cost_center.id),
                ("description", "=", product.id),
            ]
            if isinstance(self.id, int):
                domain.append(("requisition_id", "!=", self.id))
            other_lines = self.env["purchase.requisition.line"].sudo().search(domain)
            consumed = max(delivered_qty or 0.0, sum(other_lines.mapped("quantity")))
            remaining = (allowed_qty or 0.0) - consumed
            return remaining if remaining > 0.0 else 0.0

        grouped = {}

        def _add_line(cost_center, product, quantity, unit, unit_price, line_description=None):
            if not cost_center or not product or quantity <= 0.0:
                return
            unit_name = unit.name if unit else product.uom_id.name
            key = _source_key(cost_center, product, unit_name, unit_price, line_description)
            data = grouped.setdefault(key, {
                "cost_center_id": cost_center.id,
                "description": product.id,
                "quantity": 0.0,
                "unit": unit_name,
                "unit_price": unit_price or product.standard_price or 0.0,
                "line_description": _normalized_description(line_description) or product.display_name,
            })
            data["quantity"] += quantity
            if unit_price:
                data["unit_price"] = unit_price

        work_order = bucket.work_order_id.sudo() if "work_order_id" in bucket._fields else False
        sale_order = bucket.sale_order_id.sudo() if "sale_order_id" in bucket._fields else False

        if work_order:
            cost_centers_by_section = {
                cc.section_name: cc.analytic_account_id
                for cc in work_order.cost_center_ids.filtered("analytic_account_id")
            }
            boq_items = []
            allowed_qty_by_product = {}
            delivered_qty_by_product = {}
            for boq_line in work_order.boq_line_ids.sorted(key=lambda line: (line.sequence, line.id)):
                if boq_line.display_type in ("line_section", "line_note") or not boq_line.product_id:
                    continue
                cost_center = cost_centers_by_section.get(boq_line.section_name)
                if not cost_center:
                    continue
                product_key = (cost_center.id, boq_line.product_id.id)
                allowed_qty_by_product[product_key] = (
                    allowed_qty_by_product.get(product_key, 0.0) + (boq_line.qty or 0.0)
                )
                delivered_qty_by_product[product_key] = (
                    delivered_qty_by_product.get(product_key, 0.0) + self._get_boq_line_delivered_qty(boq_line)
                )
                boq_items.append((boq_line, cost_center))

            requested_qty_by_product = _requested_quantities_by_product(allowed_qty_by_product.keys())
            remaining_qty_by_product = {
                key: max(
                    (allowed_qty or 0.0)
                    - max(delivered_qty_by_product.get(key, 0.0), requested_qty_by_product.get(key, 0.0)),
                    0.0,
                )
                for key, allowed_qty in allowed_qty_by_product.items()
            }
            existing_keys = {
                _source_key(
                    line.cost_center_id,
                    line.description,
                    line.unit,
                    line.unit_price,
                    line.line_description,
                )
                for line in self.line_ids
                if line.cost_center_id and line.description
            }
            line_values = []
            for boq_line, cost_center in boq_items:
                product = boq_line.product_id
                product_key = (cost_center.id, product.id)
                remaining_for_product = remaining_qty_by_product.get(product_key, 0.0)
                line_available = max((boq_line.qty or 0.0) - self._get_boq_line_delivered_qty(boq_line), 0.0)
                quantity = min(line_available, remaining_for_product)
                remaining_qty_by_product[product_key] = max(remaining_for_product - quantity, 0.0)
                if quantity <= 0.0:
                    continue
                unit = boq_line.uom_id or product.uom_id
                unit_name = unit.name if unit else product.uom_id.name
                unit_price = boq_line.unit_cost or product.standard_price or 0.0
                line_description = boq_line._get_purchase_requisition_description()
                key = _source_key(cost_center, product, unit_name, unit_price, line_description)
                if key in existing_keys:
                    continue
                line_values.append({
                    "cost_center_id": cost_center.id,
                    "description": product.id,
                    "line_description": line_description,
                    "quantity": quantity,
                    "unit": unit_name,
                    "unit_price": unit_price,
                })
            return line_values
        elif sale_order:
            budget_cost_centers = bucket.crossovered_budget_line.mapped("analytic_account_id")
            default_cost_center = budget_cost_centers[:1]
            for sale_line in sale_order.order_line.sorted(key=lambda line: (line.sequence, line.id)):
                if sale_line.display_type or not sale_line.product_id:
                    continue
                distribution = sale_line.analytic_distribution or {}
                line_cc_ids = {int(key) for key in distribution.keys() if str(key).isdigit()}
                if line_cc_ids:
                    cost_centers = budget_cost_centers.filtered(lambda cc: cc.id in line_cc_ids)
                else:
                    cost_centers = default_cost_center if len(budget_cost_centers) == 1 else self.env["account.analytic.account"]
                for cost_center in cost_centers:
                    remaining_qty = _remaining_quantity(
                        cost_center,
                        sale_line.product_id,
                        sale_line.product_uom_qty or 0.0,
                        delivered_qty=sale_line.qty_delivered or 0.0,
                    )
                    unit_price = sale_line.price_unit or sale_line.product_id.standard_price
                    if "cost_price_unit" in sale_line._fields and sale_line.cost_price_unit:
                        unit_price = sale_line.cost_price_unit
                    _add_line(
                        cost_center,
                        sale_line.product_id,
                        remaining_qty,
                        sale_line.product_uom or sale_line.product_id.uom_id,
                        unit_price,
                        sale_line.name or sale_line.product_id.display_name,
                    )

        existing_keys = {
            _source_key(
                line.cost_center_id,
                line.description,
                line.unit,
                line.unit_price,
                line.line_description,
            )
            for line in self.line_ids
            if line.cost_center_id and line.description
        }
        return [vals for key, vals in grouped.items() if key not in existing_keys and vals["quantity"] > 0.0]

    def action_get_all_products(self):
        self.ensure_one()
        if not self.expense_bucket_id:
            raise ValidationError(_("Please select a budget before getting products."))
        if self.expense_bucket_id.state not in ("validate", "done"):
            raise ValidationError(_("Only validated budgets can be used."))
        self.expense_bucket_id._check_active_for_date(self._budget_usage_date())
        self._check_work_order_revision_freeze()

        line_values = self._prepare_source_product_line_values()
        if not line_values:
            raise ValidationError(_("No remaining source product lines were found for the selected budget."))

        self.write({"line_ids": [(0, 0, vals) for vals in line_values]})
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "current",
        }

    def _check_amounts_against_selected_budget(
        self,
        amount_by_cost_center,
        exception_cls=UserError,
        reserved_by_cost_center=None,
    ):
        self.ensure_one()
        self._check_selected_budget_active()
        remaining_by_cost_center = self._get_selected_budget_remaining_by_cost_center()
        reserved_by_cost_center = reserved_by_cost_center or {}
        for item in amount_by_cost_center.values():
            cc = item["cc"]
            amount = item["amount"]
            reserved_entry = reserved_by_cost_center.get(cc.id, 0.0)
            reserved = (
                reserved_entry.get("amount", 0.0)
                if isinstance(reserved_entry, dict)
                else (reserved_entry or 0.0)
            )
            required = max(0.0, amount - reserved)
            remaining = remaining_by_cost_center.get(cc.id, cc.budget_left)
            if float_compare(
                remaining, required, precision_rounding=self._budget_currency_rounding(cc)
            ) < 0:
                raise exception_cls(
                    _("Insufficient budget for cost center %s. Remaining: %s, Required: %s")
                    % (cc.display_name, remaining, required)
                )

    def _resolve_voucher_budget_cost_center(self, voucher_line, raise_if_missing=True):
        """Return the PR cost center that owns a generated voucher line's budget.

        Voucher analytic distributions can also contain project, employee,
        asset, department, and section dimensions. Those dimensions are valid
        for accounting analysis, but they must not each be treated as a budget
        cost center.
        """
        self.ensure_one()
        explicit_cost_center = (
            voucher_line.budget_cost_center_id
            if "budget_cost_center_id" in voucher_line._fields
            else False
        )
        if explicit_cost_center:
            return explicit_cost_center

        # Compatibility for vouchers generated before budget_cost_center_id
        # existed: identify the one selected-budget PR cost center present in
        # the analytic distribution.
        pr_cost_centers = self.line_ids.mapped("cost_center_id")
        if self.expense_bucket_id:
            allowed_cost_centers = self.expense_bucket_id.crossovered_budget_line.mapped(
                "analytic_account_id"
            )
            pr_cost_centers &= allowed_cost_centers

        distribution_ids = set()
        for analytic_key in (voucher_line.analytic_distribution or {}):
            for key_part in str(analytic_key).split(","):
                if key_part.strip().isdigit():
                    distribution_ids.add(int(key_part))
        matching_cost_centers = pr_cost_centers.filtered(
            lambda cost_center: cost_center.id in distribution_ids
        )
        if len(matching_cost_centers) == 1:
            return matching_cost_centers
        if len(pr_cost_centers) == 1:
            return pr_cost_centers

        if raise_if_missing:
            raise UserError(_(
                "Unable to identify the original PR budget cost center for voucher line '%s'. "
                "Please recreate the payment voucher from its payment request."
            ) % (voucher_line.description or _("Unnamed line")))
        return self.env["account.analytic.account"]

    def _get_voucher_budget_amounts(self, voucher_lines):
        """Group voucher amounts only by their originating PR cost centers."""
        self.ensure_one()
        amount_by_cost_center = {}
        for line in voucher_lines:
            cost_center = self._resolve_voucher_budget_cost_center(line)
            amount_by_cost_center.setdefault(cost_center.id, {
                "cc": cost_center,
                "amount": 0.0,
            })
            amount_by_cost_center[cost_center.id]["amount"] += line.amount or 0.0
        return amount_by_cost_center

    @api.constrains("expense_type", "expense_bucket_id", "date_request")
    def _check_expense_bucket_period(self):
        for rec in self:
            if rec.expense_bucket_id and rec.expense_type and rec.expense_bucket_id.expense_type != rec.expense_type:
                raise ValidationError(_("Expense bucket must match selected expense type."))
            if rec.expense_bucket_id:
                rec.expense_bucket_id.sudo()._check_active_for_date(rec._budget_usage_date())

    def action_request_budget_increase(self):
        self.ensure_one()
        line_amounts = self._amount_by_cost_center()
        remaining_by_cost_center = self._get_selected_budget_remaining_by_cost_center()

        exceeded_cost_centers = [
            item for item in line_amounts.values()
            if float_compare(
                item["amount"],
                remaining_by_cost_center.get(item["cc"].id, item["cc"].budget_left),
                precision_rounding=self._budget_currency_rounding(item["cc"]),
            ) > 0
        ]

        if not exceeded_cost_centers:
            raise ValidationError(
                _("All cost center lines are within budget. Budget revision is not required.")
            )

        requisition = self._get_selected_budget_requisition()
        if not requisition:
            raise UserError(
                _("Selected budget was not created from Budget Requisition, so it cannot be revised here.")
            )

        if requisition.state == "approved":
            if not requisition._can_user_request_revision(self.env.user):
                raise UserError(
                    _("Budget is exceeded. Ask the budget requester, department manager, or procurement/admin "
                      "to revise Budget Requisition %s.")
                    % requisition.display_name
                )
            return requisition.with_user(self.env.user).action_request_revision()

        return {
            "type": "ir.actions.act_window",
            "name": _("Budget Revision"),
            "res_model": "pr.budget.requisition",
            "res_id": requisition.id,
            "view_mode": "form",
            "target": "current",
        }

    def _validate_for_submission(self):
        for rec in self:
            if not rec.line_ids:
                raise UserError(_("You must add at least one line before submitting the Purchase Requisition."))
            if rec.total_excl_vat <= 0.0:
                raise UserError(_("Total requested amount must be greater than zero."))
            if rec.pr_type == "budgetary":
                for line in rec.line_ids:
                    if not (line.budgetary_description or "").strip():
                        raise UserError(_("Please enter an open description on every Budgetary PR line."))
                    if not line.budgetary_product_type:
                        raise UserError(_("Please select Service or Product on every Budgetary PR line."))
                    if not line.uom_id:
                        raise UserError(_("Please select a unit of measure on every Budgetary PR line."))
                continue
            rec._check_selected_budget_active()
            rec._check_work_order_revision_freeze()
            for line in rec.line_ids:
                if not line.description:
                    raise UserError(_("Please select a product on every PR line."))
                if not line.cost_center_id:
                    raise UserError(_("Please set a cost center on every PR line."))
            rec.line_ids._check_work_order_product_limits()
            rec.line_ids._check_trading_sale_order_product_limits()
            rec._check_amounts_against_selected_budget(rec._amount_by_cost_center())

    def action_submit(self):
        for rec in self:
            if rec.approval != "draft":
                raise UserError(_("Only draft Purchase Requisitions can be submitted."))
            rec._validate_for_submission()
            rec.write({
                "approval": "pending",
                "rejection_reason": False,
            })
            rec._notify_supervisor()
            rec.message_post(body=_("Purchase Requisition submitted for approval."))
        return True

    def action_reset_to_draft(self):
        self.ensure_one()
        impact = self._get_reset_to_draft_impact()
        return {
            "type": "ir.actions.act_window",
            "name": _("Reset Purchase Requisition to Draft"),
            "res_model": "purchase.requisition.reset.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_requisition_id": self.id,
                "default_warning_message": impact["warning_message"],
            },
        }

    def _get_reset_to_draft_impact(self):
        """Validate reset eligibility and return records that may be deleted."""
        self.ensure_one()
        if self.approval not in ("rejected", "approved"):
            raise UserError(_(
                "Only rejected or approved Purchase Requisitions can be reset to draft."
            ))

        if self.pr_type == "cash":
            payment_requests = self.env[
                "purchase.requisition.payment.request"
            ].sudo().search([
                ("purchase_requisition_id", "=", self.id),
            ])
            cash_vouchers = self.env["pr.account.cash.payment"].sudo().search([
                ("purchase_requisition_id", "=", self.id),
            ])
            bank_vouchers = self.env["pr.account.bank.payment"].sudo().search([
                ("purchase_requisition_id", "=", self.id),
            ])
            cash_vouchers |= self.cash_payment_id.sudo().exists()
            bank_vouchers |= self.bank_payment_id.sudo().exists()
            cash_vouchers |= payment_requests.mapped("cash_payment_id").sudo().exists()
            bank_vouchers |= payment_requests.mapped("bank_payment_id").sudo().exists()

            downstream_names = (
                payment_requests.mapped("display_name")
                + cash_vouchers.mapped("display_name")
                + bank_vouchers.mapped("display_name")
            )
            warning_message = _(
                "Confirming will cancel and permanently delete every linked Payment Request, "
                "CPV/BPV, and its Journal Entry, then reset this Cash PR to Draft. Records: %s"
            ) % (", ".join(downstream_names) or _("none"))
            return {
                "payment_requests": payment_requests,
                "cash_vouchers": cash_vouchers,
                "bank_vouchers": bank_vouchers,
                "vendor_payments": self.env["account.payment"],
                "vendor_bills": self.env["account.move"],
                "pickings": self.env["stock.picking"],
                "rfqs": self.env["purchase.order"],
                "warning_message": warning_message,
            }

        rfqs = self.env["purchase.order"].sudo().search([
            ("requisition_id", "=", self.id),
        ])
        pickings = rfqs.mapped("picking_ids").sudo().exists()
        done_pickings = pickings.filtered(lambda picking: picking.state == "done")
        if done_pickings:
            raise UserError(_(
                "Completed receipt(s) %s must be returned/reversed before resetting this PR."
            ) % ", ".join(done_pickings.mapped("display_name")))

        vendor_bills = rfqs.mapped("invoice_ids").sudo().exists()
        payable_lines = vendor_bills.line_ids.filtered(
            lambda line: line.account_id.account_type == "liability_payable"
        )
        partials = payable_lines.matched_debit_ids | payable_lines.matched_credit_ids
        counterpart_lines = (partials.debit_move_id | partials.credit_move_id) - payable_lines
        payment_moves = counterpart_lines.mapped("move_id").filtered("payment_id")
        vendor_payments = payment_moves.mapped("payment_id").sudo().exists()
        shared_payments = vendor_payments.filtered(
            lambda payment: bool(payment.reconciled_bill_ids - vendor_bills)
        )
        if shared_payments:
            raise UserError(_(
                "Vendor payment(s) %s also settle bills outside this PR and cannot be deleted. "
                "Unreconcile/split those payments first."
            ) % ", ".join(shared_payments.mapped("display_name")))
        downstream_names = (
            vendor_payments.mapped("display_name")
            + vendor_bills.mapped("display_name")
            + pickings.mapped("display_name")
            + rfqs.mapped("display_name")
        )
        warning_message = _(
            "Confirming will cancel and permanently delete linked vendor payments and "
            "journal entries, vendor bills, pending receipts, RFQs/POs, then reset this PR "
            "to Draft. Records: %s"
        ) % (", ".join(downstream_names) or _("none"))
        return {
            "payment_requests": self.env["purchase.requisition.payment.request"],
            "cash_vouchers": self.env["pr.account.cash.payment"],
            "bank_vouchers": self.env["pr.account.bank.payment"],
            "vendor_payments": vendor_payments,
            "vendor_bills": vendor_bills,
            "pickings": pickings,
            "rfqs": rfqs,
            "warning_message": warning_message,
        }

    def _delete_reset_vouchers(self, vouchers):
        """Remove only vouchers and journal entries explicitly linked to this PR."""
        deleted = []
        for voucher in vouchers.exists():
            deleted.append(voucher.display_name)
            journal_entry = voucher.journal_entry_id.sudo().exists()
            if journal_entry:
                reconciled_lines = journal_entry.line_ids.filtered("reconciled")
                if reconciled_lines:
                    reconciled_lines.remove_move_reconcile()
                if journal_entry.state != "draft":
                    journal_entry.button_draft()
                journal_entry.with_context(force_delete=True).unlink()
            voucher.sudo().unlink()
        return deleted

    def _delete_reset_vendor_payments(self, payments):
        deleted = []
        for payment in payments.exists():
            deleted.append(payment.display_name)
            reconciled_lines = payment.move_id.line_ids.filtered("reconciled")
            if reconciled_lines:
                reconciled_lines.remove_move_reconcile()
            if payment.state == "posted":
                payment.action_draft()
            if payment.state != "cancel":
                payment.action_cancel()
            payment.sudo().unlink()
        return deleted

    def _delete_reset_vendor_bills(self, bills):
        deleted = []
        for bill in bills.exists():
            deleted.append(bill.display_name)
            reconciled_lines = bill.line_ids.filtered("reconciled")
            if reconciled_lines:
                reconciled_lines.remove_move_reconcile()
            if bill.state != "draft":
                bill.button_draft()
            bill.with_context(force_delete=True).unlink()
        return deleted

    def _confirm_reset_to_draft(self):
        self.ensure_one()
        impact = self._get_reset_to_draft_impact()
        deleted_documents = []

        deleted_documents.extend(self._delete_reset_vouchers(impact["cash_vouchers"]))
        deleted_documents.extend(self._delete_reset_vouchers(impact["bank_vouchers"]))
        deleted_documents.extend(self._delete_reset_vendor_payments(impact["vendor_payments"]))
        deleted_documents.extend(self._delete_reset_vendor_bills(impact["vendor_bills"]))

        for payment_request in impact["payment_requests"]:
            deleted_documents.append(payment_request.display_name)
            owned_attachments = payment_request._get_supporting_attachments().filtered(
                lambda attachment: (
                    attachment.res_model == payment_request._name
                    and attachment.res_id == payment_request.id
                )
            )
            payment_request.sudo().unlink()
            owned_attachments.sudo().exists().unlink()

        if impact["pickings"]:
            deleted_documents.extend(impact["pickings"].mapped("display_name"))
            active_pickings = impact["pickings"].filtered(lambda picking: picking.state != "cancel")
            if active_pickings:
                active_pickings.action_cancel()
            impact["pickings"].sudo().unlink()

        if impact["rfqs"]:
            deleted_documents.extend(impact["rfqs"].mapped("display_name"))
            active_orders = impact["rfqs"].filtered(lambda order: order.state != "cancel")
            if active_orders:
                active_orders.button_cancel()
            impact["rfqs"].sudo().unlink()

        self.sudo().write({
            "approval": "draft",
            "status": "pr",
            "rejection_reason": False,
            "payment_request_id": False,
            "cash_payment_id": False,
            "bank_payment_id": False,
            "cash_pr_payment_method": False,
            "cash_pr_payment_account_id": False,
        })
        if deleted_documents:
            self.message_post(
                body=_(
                    "Purchase Requisition reset to Draft. Deleted downstream "
                    "record(s): %s"
                ) % ", ".join(deleted_documents)
            )
        else:
            self.message_post(body=_("Purchase Requisition reset to Draft."))
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_supervisor_approve(self):
        for rec in self:
            if rec.approval != "pending":
                continue
            rec._validate_for_submission()
            rec.write({"approval": "approved"})

    def action_supervisor_reject_wizard(self):
        self.ensure_one()
        if self.approval != "pending":
            return False
        return {
            "type": "ir.actions.act_window",
            "name": _("Reject Purchase Requisition"),
            "res_model": "purchase.requisition.reject.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_requisition_id": self.id},
        }

    # Send approval activity only after the requester explicitly submits the PR.
    def _notify_supervisor(self):
        for rec in self:
            try:
                requester = rec.requested_user_id.sudo() if rec.requested_user_id else self.env.user.sudo()
                employee = rec._find_request_employee(requester, rec.requested_by)
                supervisor_user = rec._get_requisition_supervisor_user(
                    requester=requester,
                    employee=employee,
                    budget=rec.expense_bucket_id,
                )

                if not supervisor_user:
                    _logger.warning(
                        "No supervisor/department manager configured for requester or budget on PR=%s",
                        rec.name,
                    )
                    continue

                if not rec.supervisor or not rec.supervisor_partner_id:
                    rec.with_context(skip_pr_requester_sync=True).sudo().write({
                        "supervisor": rec.supervisor or supervisor_user.name,
                        "supervisor_partner_id": (
                            rec.supervisor_partner_id
                            or (str(supervisor_user.partner_id.id) if supervisor_user.partner_id else False)
                        ),
                    })

                rec.activity_schedule(
                    activity_type_id=self.env.ref("mail.mail_activity_data_todo").id,
                    user_id=supervisor_user.id,
                    summary="Review New PR",
                    note=_("Please review the new Purchase Requisition: <b>%s</b>.") % rec.name,
                )
                if supervisor_user.email:
                    self.env["mail.mail"].sudo().create({
                        "email_from": "noreply@petroraq.com",
                        "email_to": supervisor_user.email,
                        "subject": _("Purchase Requisition %s waiting for approval") % rec.name,
                        "body_html": _(
                            "<p>Dear Approver,</p><p>Please review Purchase Requisition <b>%s</b>.</p>") % rec.name,
                    }).send()
                _logger.info("Activity created for supervisor %s on PR=%s", supervisor_user.login, rec.name)

            except Exception as e:
                _logger.error("Error creating supervisor activity for PR=%s: %s", rec.name, str(e))

    # sending approved PR activity to procurment admin
    def _notify_procurement_admins(self):
        for pr in self:
            try:
                group = self.env.ref(
                    "pr_custom_purchase.procurement_admin"
                )  # 🔁 Replace
                procurement_users = (
                    self.env["res.users"].sudo().search([("groups_id", "in", group.id)])
                )
                activity_type_id = self.env.ref("mail.mail_activity_data_todo").id

                for user in procurement_users:
                    pr.activity_schedule(
                        activity_type_id=activity_type_id,
                        user_id=user.id,
                        summary="New Approved PR",
                        note=_(
                            "A new Purchase Requisition <b>%s</b> has been approved."
                        )
                             % pr.name,
                    )
                    if user.email:
                        self.env["mail.mail"].sudo().create({
                            "email_from": "noreply@petroraq.com",
                            "email_to": user.email,
                            "subject": _("Approved Purchase Requisition %s") % pr.name,
                            "body_html": _(
                                "<p>Purchase Requisition <b>%s</b> is approved and ready for processing.</p>") % pr.name,
                        }).send()

                requester_email = pr.requested_user_id.email if pr.requested_user_id else False
                if requester_email:
                    self.env["mail.mail"].sudo().create({
                        "email_from": "noreply@petroraq.com",
                        "email_to": requester_email,
                        "subject": _("Your Purchase Requisition %s is approved") % pr.name,
                        "body_html": _(
                            "<p>Your Purchase Requisition <b>%s</b> has been approved and sent to Procurement.</p>") % pr.name,
                    }).send()

                _logger.info(
                    "Activities scheduled for Procurement Admins on PR=%s", pr.name
                )

            except Exception as e:
                _logger.error(
                    "Error creating procurement admin activities for PR=%s: %s",
                    pr.name,
                    str(e),
                )

    # create RFQ PR
    # def action_create_rfq(self):
    #     """Create RFQ (purchase.order) from this PR and populate Custom Lines tab."""
    #     PurchaseOrder = self.env["purchase.order"]

    #     for pr in self:
    #         if not pr.line_ids:
    #             raise UserError(_("This PR has no line items to create an RFQ."))

    #         matched_project = self.env["project.project"].search(
    #             [
    #                 ("budget_type", "=", pr.budget_type),
    #                 ("budget_code", "=", pr.budget_details),
    #             ],
    #             limit=1,
    #         )

    #         # Create RFQ without normal order_line
    #         rfq_vals = {
    #             "origin": pr.name,
    #             "partner_id": pr.vendor_id.id if pr.vendor_id else False,
    #             'pr_name': self.name,
    #             "date_planned": pr.required_date,
    #             "budget_type": pr.budget_type,
    #             "budget_code": pr.budget_details,
    #             "order_line": [],  # Populate custom tab instead
    #             "date_request": pr.date_request,
    #             "requested_by": pr.requested_by,
    #             "department": pr.department,
    #             "supervisor": pr.supervisor,
    #             "supervisor_partner_id": pr.supervisor_partner_id,
    #         }

    #         # Fill custom_line_ids from PR lines
    #         for line in pr.line_ids:
    #             line_vals = (
    #                 0,
    #                 0,
    #                 {
    #                     "name": line.description,
    #                     "quantity": line.quantity,
    #                     "type": line.type,
    #                     "unit": line.unit,  # ✅ Added this
    #                     "price_unit": line.unit_price,
    #                 },
    #             )
    #             rfq_vals["custom_line_ids"].append(line_vals)

    #         # Create RFQ
    #         rfq = PurchaseOrder.sudo().create(rfq_vals)

    #         # sequence for Rfq
    #         if rfq.state == "draft":
    #             rfq.name = (
    #                 self.env["ir.sequence"].next_by_code("purchase.order.rfq")
    #                 or "RFQ0001"
    #             )

    #         # Update PR status
    #         pr.status = "rfq"

    #         # Log in PR chatter
    #         pr.message_post(
    #             body=_("RFQ %s created from this PR and populated in Custom Lines tab.")
    #             % rfq.name,
    #             message_type="notification",
    #         )

    #     return {
    #         "type": "ir.actions.act_window",
    #         "name": _("Purchase Order"),
    #         "res_model": "purchase.order",
    #         "res_id": rfq.id,
    #         "view_mode": "form",
    #         "target": "current",
    #     }
    def action_view_related_rfqs(self):
        self.ensure_one()

        return {
            "type": "ir.actions.act_window",
            "name": "RFQs",
            "res_model": "purchase.order",
            "view_mode": "tree,form",
            "domain": [("requisition_id", "=", self.id)],
            "context": {
                "default_requisition_id": self.id,
                "default_pr_name": self.name,
            },
        }

    def _ensure_no_purchase_order_exists(self):
        self.ensure_one()
        existing_po = self.env["purchase.order"].sudo().search_count([
            ("requisition_id", "=", self.id),
            ("state", "in", ["pending", "purchase", "done"]),
        ])
        if existing_po:
            raise UserError(_("A Purchase Order already exists for requisition %s.") % self.name)

    def _get_requested_product_quantities(self):
        self.ensure_one()
        quantities = {}
        for line in self.line_ids.filtered("description"):
            quantities.setdefault(line.description.id, 0.0)
            quantities[line.description.id] += line.quantity or 0.0
        return quantities

    def _get_purchased_requisition_line_amounts(self, exclude_order_ids=None):
        """Return untaxed PO amounts (in company currency) already ordered per PR line."""
        self.ensure_one()
        requisition_lines = self.line_ids if self.pr_type == "budgetary" else self.line_ids.filtered("description")
        amounts = {line.id: 0.0 for line in requisition_lines}
        req_id = self._origin.id or (self.id if isinstance(self.id, int) else False)
        if not req_id:
            return amounts
        domain = [
            ("order_id.requisition_id", "=", req_id),
            ("order_id.state", "in", ["sent", "pending", "purchase", "done"]),
            ("order_id.name", "not ilike", "RFQ"),
            ("product_id", "!=", False),
        ]
        if exclude_order_ids:
            domain.append(("order_id.id", "not in", list(exclude_order_ids)))
        po_lines = self.env["purchase.order.line"].sudo().search(domain)
        company_currency = self.env.company.currency_id

        for line in po_lines:
            line_amount = line.price_subtotal or 0.0
            order_currency = line.order_id.currency_id
            if order_currency and company_currency and order_currency != company_currency:
                line_amount = order_currency._convert(
                    line_amount,
                    company_currency,
                    line.order_id.company_id or self.env.company,
                    line.order_id.date_order or fields.Date.context_today(self),
                )

            requisition_line = line.custom_requisition_line_id
            if requisition_line and requisition_line.requisition_id.id == self.id:
                amounts.setdefault(requisition_line.id, 0.0)
                amounts[requisition_line.id] += line_amount
                continue

            distribution_cc_ids = self._analytic_distribution_account_ids(line.analytic_distribution)
            candidates = requisition_lines.filtered(
                lambda req_line: req_line.description.id == line.product_id.id
                and (
                    not distribution_cc_ids
                    or req_line.cost_center_id.id in distribution_cc_ids
                )
            ).sorted(key=lambda req_line: req_line.id)

            amount_to_apply = line_amount
            for req_line in candidates:
                if amount_to_apply <= 1e-6:
                    break
                req_line_budget = (req_line.quantity or 0.0) * (req_line.unit_price or 0.0)
                remaining_capacity = max(req_line_budget - amounts.get(req_line.id, 0.0), 0.0)
                if remaining_capacity <= 1e-6:
                    continue
                applied_amount = min(amount_to_apply, remaining_capacity)
                amounts[req_line.id] = amounts.get(req_line.id, 0.0) + applied_amount
                amount_to_apply -= applied_amount

        return amounts

    def _get_purchased_requisition_line_quantities(self, exclude_order_ids=None):
        self.ensure_one()
        requisition_lines = self.line_ids if self.pr_type == "budgetary" else self.line_ids.filtered("description")
        quantities = {line.id: 0.0 for line in requisition_lines}
        req_id = self._origin.id or (self.id if isinstance(self.id, int) else False)
        if not req_id:
            return quantities
        domain = [
            ("order_id.requisition_id", "=", req_id),
            ("order_id.state", "in", ["sent", "pending", "purchase", "done"]),
            ("order_id.name", "not ilike", "RFQ"),
            ("product_id", "!=", False),
        ]
        if exclude_order_ids:
            domain.append(("order_id.id", "not in", list(exclude_order_ids)))
        po_lines = self.env["purchase.order.line"].sudo().search(domain)

        for line in po_lines:
            requisition_line = line.custom_requisition_line_id
            if requisition_line and requisition_line.requisition_id.id == self.id:
                quantities.setdefault(requisition_line.id, 0.0)
                quantities[requisition_line.id] += line.product_qty or 0.0
                continue

            distribution_cc_ids = self._analytic_distribution_account_ids(line.analytic_distribution)
            candidates = requisition_lines.filtered(
                lambda req_line: req_line.description.id == line.product_id.id
                and (
                    not distribution_cc_ids
                    or req_line.cost_center_id.id in distribution_cc_ids
                )
            ).sorted(key=lambda req_line: req_line.id)

            qty_to_apply = line.product_qty or 0.0
            for req_line in candidates:
                if qty_to_apply <= 1e-6:
                    break
                remaining_capacity = max((req_line.quantity or 0.0) - quantities.get(req_line.id, 0.0), 0.0)
                if remaining_capacity <= 1e-6:
                    continue
                applied_qty = min(qty_to_apply, remaining_capacity)
                quantities[req_line.id] = quantities.get(req_line.id, 0.0) + applied_qty
                qty_to_apply -= applied_qty

        return quantities

    def _get_purchased_product_quantities(self):
        self.ensure_one()
        purchased_by_line = self._get_purchased_requisition_line_quantities()
        quantities = {}
        for line in self.line_ids.filtered("description"):
            quantities.setdefault(line.description.id, 0.0)
            quantities[line.description.id] += purchased_by_line.get(line.id, 0.0)
        return quantities

    def _get_remaining_requisition_line_quantities(self):
        self.ensure_one()
        purchased_quantities = self._get_purchased_requisition_line_quantities()
        lines = self.line_ids if self.pr_type == "budgetary" else self.line_ids.filtered("description")
        return {
            line.id: max((line.quantity or 0.0) - purchased_quantities.get(line.id, 0.0), 0.0)
            for line in lines
        }

    def _get_remaining_product_quantities(self):
        self.ensure_one()
        remaining_by_line = self._get_remaining_requisition_line_quantities()
        quantities = {}
        for line in self.line_ids.filtered("description"):
            quantities.setdefault(line.description.id, 0.0)
            quantities[line.description.id] += remaining_by_line.get(line.id, 0.0)
        return quantities

    def _has_remaining_product_quantities(self):
        self.ensure_one()
        return any(quantity > 1e-6 for quantity in self._get_remaining_requisition_line_quantities().values())

    def _sync_status_from_orders(self):
        PurchaseOrder = self.env["purchase.order"].sudo()
        for rec in self:
            if rec.pr_type == "cash" and rec.status == "payment":
                continue

            domain = [("requisition_id", "=", rec.id)]
            if rec.name and rec.name != "New":
                domain = ["|", ("requisition_id", "=", rec.id), ("pr_name", "=", rec.name)]
            linked_orders = PurchaseOrder.search(domain)
            active_orders = linked_orders.filtered(
                lambda order: order.state not in ("cancel", "rejected")
            )
            if not active_orders:
                new_status = "pr"
            else:
                active_pos = active_orders.filtered(
                    lambda order: "RFQ" not in (order.name or "").upper()
                )
                submitted_pos = active_pos.filtered(
                    lambda order: order.state in ("sent", "pending", "purchase", "done")
                )
                if (
                    submitted_pos
                    and all(order.state == "done" for order in submitted_pos)
                    and not active_pos.filtered(lambda order: order.state == "draft")
                    and not rec._has_remaining_product_quantities()
                ):
                    new_status = "completed"
                elif active_pos.filtered(
                    lambda order: order.state in ("pending", "purchase", "done")
                ):
                    new_status = "po"
                else:
                    new_status = "rfq"

            if rec.status != new_status:
                rec.sudo().status = new_status

    @api.onchange("cash_pr_payment_method")
    def _onchange_cash_pr_payment_method(self):
        for rec in self:
            if rec.pr_type == "cash":
                rec.cash_pr_payment_account_id = rec._get_default_cash_pr_payment_account(
                    rec.cash_pr_payment_method
                )

    def _get_default_cash_pr_payment_account(self, payment_method=False):
        self.ensure_one()
        if payment_method == "cash":
            domain = [
                ("main_head", "=", "assets"),
                ("assets_main_head", "=", "asset_current"),
                ("current_assets_category", "=", "cash_equivalents"),
            ]
        elif payment_method == "bank":
            domain = [
                ("main_head", "=", "assets"),
                ("assets_main_head", "=", "asset_current"),
                ("current_assets_category", "=", "banks"),
            ]
        else:
            return self.env["account.account"]
        return self.env["account.account"].sudo().search(domain, limit=1)

    def _check_cash_pr_account_user(self):
        user = self.env.user
        if not (
            user.has_group("account.group_account_invoice")
            or user.has_group("account.group_account_user")
            or user.has_group("account.group_account_manager")
        ):
            raise UserError(_("Only Accounts users can create Cash PR payment vouchers."))

    def _check_cash_pr_budget(self):
        for pr in self:
            for line in pr.line_ids:
                if not line.cost_center_id:
                    raise UserError(_("Please set a cost center on every PR line."))
            amount_by_cost_center = pr._amount_by_cost_center()
            for item in amount_by_cost_center.values():
                amount = item["amount"]
                if amount <= 0.0:
                    raise UserError(_("Cash PR lines must have a positive amount."))
            reserved = amount_by_cost_center if (pr.pr_type == "cash" and pr.approval == "approved") else None
            pr._check_amounts_against_selected_budget(
                amount_by_cost_center,
                reserved_by_cost_center=reserved,
            )

    def _get_cash_pr_expense_account(self, line):
        self.ensure_one()
        if not line.expense_account_id:
            raise UserError(
                _("Please select the line account for %s before creating the payment voucher.")
                % (line.description.display_name or _("this Cash PR line"))
            )
        return line.expense_account_id

    def _prepare_cash_pr_voucher_line_vals(self):
        self.ensure_one()
        line_vals = []
        for line in self.line_ids:
            amount = line.total_price or 0.0
            if amount <= 0.0:
                continue
            analytic_distribution = (
                {str(line.cost_center_id.id): 100.0}
                if line.cost_center_id
                else False
            )
            cost_center_is_project = (
                line.cost_center_id
                and getattr(line.cost_center_id, "analytic_plan_type", False) == "project"
            )
            line_vals.append({
                "account_id": self._get_cash_pr_expense_account(line).id,
                "description": line._get_document_line_description(),
                "reference_number": self.name,
                "budget_cost_center_id": line.cost_center_id.id,
                "cs_project_id": line.cost_center_id.id if cost_center_is_project else False,
                "partner_id": self.vendor_id.id if self.vendor_id else False,
                "amount": amount,
                "analytic_distribution": analytic_distribution,
            })
        if not line_vals:
            raise UserError(_("Cash PR has no positive amount lines to create a voucher."))
        return line_vals

    def _prepare_payment_request_line_vals(self):
        self.ensure_one()
        line_vals = []
        for line in self.line_ids:
            amount = line.total_price or 0.0
            if amount <= 0.0:
                continue
            line_vals.append((0, 0, {
                "source_line_id": line.id,
                "product_id": line.description.id,
                "description": line._get_document_line_description(),
                "cost_center_id": line.cost_center_id.id,
                "quantity": line.quantity,
                "unit": line.unit,
                "unit_price": line.unit_price,
                "amount": amount,
                "expense_account_id": line.expense_account_id.id,
            }))
        if not line_vals:
            raise UserError(_("Cash PR has no positive amount lines to request payment."))
        return line_vals

    def action_request_cash_pr_payment(self):
        PaymentRequest = self.env["purchase.requisition.payment.request"]
        request = False
        for pr in self:
            if pr.pr_type != "cash":
                raise UserError(_("Payment requests are only for Cash PRs."))
            if pr.approval != "approved":
                raise UserError(_("Supervisor approval is required before requesting payment."))
            if pr.cash_payment_id or pr.bank_payment_id:
                raise UserError(_("A payment voucher already exists for requisition %s.") % pr.name)
            if pr.payment_request_id:
                if pr.payment_request_id.state == "cancelled":
                    pr.payment_request_id.state = "requested"
                request = pr.payment_request_id
                continue
            if not pr.line_ids:
                raise UserError(_("This Cash PR has no line items."))

            pr._check_cash_pr_budget()
            request = PaymentRequest.create({
                "purchase_requisition_id": pr.id,
                "requested_user_id": self.env.user.id,
                "company_id": pr.company_id.id if "company_id" in pr._fields and pr.company_id else self.env.company.id,
                "line_ids": pr._prepare_payment_request_line_vals(),
            })
            request._copy_attachments_from_record(pr)
            pr.status = "payment"
            request._notify_accounts()
            pr.message_post(
                body=_("Payment request %s created and sent to Accounts.") % request.name,
                message_type="notification",
            )

        return {
            "type": "ir.actions.act_window",
            "name": _("Payment Request"),
            "res_model": "purchase.requisition.payment.request",
            "res_id": request.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_create_cash_pr_payment_voucher(self):
        self._check_cash_pr_account_user()
        voucher = False
        voucher_model = False

        for pr in self:
            if pr.pr_type != "cash":
                raise UserError(_("Payment voucher creation is only for Cash PRs."))
            if pr.approval != "approved":
                raise UserError(_("Supervisor approval is required before creating a payment voucher."))
            if pr.cash_payment_id or pr.bank_payment_id:
                raise UserError(_("A payment voucher already exists for requisition %s.") % pr.name)
            if not pr.line_ids:
                raise UserError(_("This Cash PR has no line items."))
            if not pr.cash_pr_payment_method:
                raise UserError(_("Please select Transfer Type: Cash or Bank Transfer."))

            payment_account = (
                pr.cash_pr_payment_account_id
                or pr._get_default_cash_pr_payment_account(pr.cash_pr_payment_method)
            )
            if not payment_account:
                raise UserError(_("Please select the Pay From Account for this Cash PR."))

            pr._check_cash_pr_budget()
            line_vals = pr._prepare_cash_pr_voucher_line_vals()
            common_vals = {
                "account_id": payment_account.id,
                "description": _("Generated from Cash PR %s") % pr.name,
                "accounting_date": fields.Date.context_today(pr),
                "purchase_requisition_id": pr.id,
            }

            if pr.cash_pr_payment_method == "cash":
                voucher_model = "pr.account.cash.payment"
                voucher = self.env[voucher_model].sudo().create({
                    **common_vals,
                    "cash_payment_line_ids": [(0, 0, vals) for vals in line_vals],
                })
                pr.cash_payment_id = voucher.id
            else:
                voucher_model = "pr.account.bank.payment"
                voucher = self.env[voucher_model].sudo().create({
                    **common_vals,
                    "bank_payment_line_ids": [(0, 0, vals) for vals in line_vals],
                })
                pr.bank_payment_id = voucher.id

            pr.status = "payment"
            pr.message_post(
                body=_("%s %s created from this Cash PR in Draft.")
                % ("CPV" if pr.cash_pr_payment_method == "cash" else "BPV", voucher.name),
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

    def action_open_cash_pr_payment_voucher(self):
        self.ensure_one()
        voucher = self.cash_payment_id or self.bank_payment_id
        if not voucher:
            raise UserError(_("No payment voucher has been created yet."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Payment Voucher"),
            "res_model": voucher._name,
            "res_id": voucher.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_open_cash_pr_payment_request(self):
        self.ensure_one()
        if not self.payment_request_id:
            raise UserError(_("No payment request has been created yet."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Payment Request"),
            "res_model": "purchase.requisition.payment.request",
            "res_id": self.payment_request_id.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_create_rfq(self):
        """Create Custom RFQ from this PR and keep PO sequencing independent."""
        CustomRFQ = self.env["purchase.order"]

        rfq = False
        for pr in self:
            if pr.approval != "approved":
                raise UserError(_("Supervisor approval is required before creating RFQ."))
            if not pr.line_ids:
                raise UserError(_("This PR has no line items to create an RFQ."))
            remaining_quantities = pr._get_remaining_requisition_line_quantities()
            if not any(quantity > 1e-6 for quantity in remaining_quantities.values()):
                raise UserError(_("All requested products have already been fully purchased for requisition %s.") % pr.name)

            if pr.pr_type != "budgetary":
                for line in pr.line_ids:
                    if not line.cost_center_id:
                        raise UserError(_("Please set a cost center on every PR line."))
                pr._check_amounts_against_selected_budget(
                    pr._amount_by_cost_center(remaining_quantities=remaining_quantities)
                )

            rfq_vals = {
                "name": self.env["ir.sequence"].sudo().next_by_code("purchase.order.rfq") or _("New"),
                "origin": pr.name,
                "requisition_id": pr.id,
                "partner_id": pr.vendor_id.id if pr.vendor_id else False,
                "pr_name": pr.name,
                "date_planned": pr.required_date,
                "order_line": [],
                "date_request": pr.date_request,
                "requested_by": pr.requested_by,
                "department": pr.department,
                "supervisor": pr.supervisor,
                "supervisor_partner_id": pr.supervisor_partner_id,
                "project_id": pr.project_id.id if pr.project_id else False,
                "budget_type": pr.budget_type,
                "budget_code": pr.budget_details,
            }

            for line in pr.line_ids:
                remaining_qty = remaining_quantities.get(line.id, 0.0)
                if remaining_qty <= 1e-6:
                    continue
                product = line.description
                if pr.pr_type == "budgetary":
                    product = line._get_or_create_budgetary_product()
                analytic_distribution = (
                    {str(line.cost_center_id.id): 100.0}
                    if line.cost_center_id
                    else False
                )
                rfq_vals["order_line"].append((0, 0, {
                    "name": line._get_document_line_description(),
                    "product_id": product.id,
                    "product_qty": remaining_qty,
                    "price_unit": line.unit_price,
                    "date_planned": fields.Datetime.now(),
                    "analytic_distribution": analytic_distribution,
                    "custom_requisition_line_id": line.id,
                }))

            rfq = CustomRFQ.sudo().create(rfq_vals)
            if not rfq.name or rfq.name == "New" or "RFQ" not in (rfq.name or ""):
                rfq.sudo().write({
                    "name": self.env["ir.sequence"].sudo().next_by_code("purchase.order.rfq") or "RFQ0001"
                })

            pr._sync_status_from_orders()
            pr.message_post(
                body=_("Custom RFQ %s created from this PR.") % rfq.name,
                message_type="notification",
            )

        return {
            "type": "ir.actions.act_window",
            "name": _("Custom RFQ"),
            "res_model": "purchase.order",
            "res_id": rfq.id,
            "view_mode": "form",
            "target": "current",
        }

    # create cash PR
    def action_create_purchase_order(self):
        """Create a PO from cash PR using the same approval entry point as RFQ-selected POs."""
        if any(pr.pr_type == "cash" for pr in self):
            return self.filtered(lambda pr: pr.pr_type == "cash").action_request_cash_pr_payment()

        PurchaseOrder = self.env["purchase.order"]

        for pr in self:
            if pr.approval != "approved":
                raise UserError(_("Supervisor approval is required before creating Purchase Order."))
            if not pr.line_ids:
                raise UserError(
                    _("This PR has no line items to create a Purchase Order.")
                )
            remaining_quantities = pr._get_remaining_requisition_line_quantities()
            if not any(quantity > 1e-6 for quantity in remaining_quantities.values()):
                raise UserError(_("All requested products have already been fully purchased for requisition %s.") % pr.name)

            for line in pr.line_ids:
                if not line.cost_center_id:
                    raise UserError(_("Please set a cost center on every PR line."))
            pr._check_amounts_against_selected_budget(
                pr._amount_by_cost_center(remaining_quantities=remaining_quantities)
            )

            # Create PO values aligned with action_create_po_from_rfq (pending + approval flags)
            po_name = self.env["ir.sequence"].sudo().next_by_code("purchase.order") or "PO0001"
            po_vals = {
                "name": po_name,
                "state": "pending",
                "origin": pr.name,
                "pr_name": pr.name,
                "requisition_id": pr.id,
                "partner_id": pr.vendor_id.id if pr.vendor_id else False,
                "date_planned": pr.required_date or fields.Datetime.now(),
                "project_id": pr.project_id.id if pr.project_id else False,
                "budget_type": pr.budget_type,
                "budget_code": pr.budget_details,
                "order_line": [],
                "date_request": pr.date_request,
                "requested_by": pr.requested_by,
                "department": pr.department,
                "supervisor": pr.supervisor,
                "supervisor_partner_id": pr.supervisor_partner_id,
                "pe_approved": False,
                "pm_approved": False,
                "od_approved": False,
                "md_approved": False,
            }

            for line in pr.line_ids:
                remaining_qty = remaining_quantities.get(line.id, 0.0)
                if remaining_qty <= 1e-6:
                    continue
                analytic_distribution = (
                    {str(line.cost_center_id.id): 100.0}
                    if line.cost_center_id
                    else False
                )
                line_vals = (
                    0,
                    0,
                    {
                        "name": line._get_document_line_description(),
                        "product_id": line.description.id,
                        "product_qty": remaining_qty,
                        "product_uom": line.description.uom_po_id.id if line.description.uom_po_id else False,
                        "price_unit": line.unit_price,
                        "date_planned": fields.Datetime.now(),
                        "analytic_distribution": analytic_distribution,
                        "custom_requisition_line_id": line.id,
                    },
                )
                po_vals["order_line"].append(line_vals)

            po = PurchaseOrder.sudo().create(po_vals)

            amount = po.subtotal
            if amount <= 10000:
                po._schedule_activity_for_group(
                    "pr_custom_purchase.project_engineer",
                    "Review Purchase Order",
                    f"PO {po.name} created from cash PR {pr.name}. Please review.",
                )
            elif amount <= 100000:
                for group_xml_id in ["pr_custom_purchase.project_engineer", "pr_custom_purchase.project_manager"]:
                    po._schedule_activity_for_group(
                        group_xml_id,
                        "Review Purchase Order",
                        f"PO {po.name} created from cash PR {pr.name}. Please review.",
                    )
            elif amount <= 500000:
                for group_xml_id in [
                    "pr_custom_purchase.project_engineer",
                    "pr_custom_purchase.project_manager",
                    "pr_custom_purchase.operations_director",
                ]:
                    po._schedule_activity_for_group(
                        group_xml_id,
                        "Review Purchase Order",
                        f"PO {po.name} created from cash PR {pr.name}. Please review.",
                    )
            else:
                for group_xml_id in [
                    "pr_custom_purchase.project_engineer",
                    "pr_custom_purchase.project_manager",
                    "pr_custom_purchase.operations_director",
                    "pr_custom_purchase.managing_director",
                ]:
                    po._schedule_activity_for_group(
                        group_xml_id,
                        "Review Purchase Order",
                        f"PO {po.name} created from cash PR {pr.name}. Please review.",
                    )

            pr.status = "po"
            pr.message_post(
                body=_(
                    "Purchase Order %s created from this PR and moved to pending approval."
                )
                % po.name,
                message_type="notification",
            )

        return {
            "type": "ir.actions.act_window",
            "name": _("Purchase Order"),
            "res_model": "purchase.order",
            "res_id": po.id,
            "view_mode": "form",
            "target": "current",
        }

    # check user if he/she is supervisor
    @api.depends("supervisor_partner_id")
    def _compute_is_supervisor(self):
        for rec in self:
            try:
                supervisor_partner_id = (
                    int(rec.supervisor_partner_id) if rec.supervisor_partner_id else 0
                )
            except (ValueError, TypeError):
                supervisor_partner_id = 0

            current_user = rec.env.user
            current_partner_id = current_user.partner_id.id if current_user.partner_id else 0
            requester_supervisor = rec.requested_user_id.supervisor_user_id if rec.requested_user_id else False
            employee = rec._find_request_employee(rec.requested_user_id, rec.requested_by)
            resolved_supervisor = rec._get_requisition_supervisor_user(
                requester=rec.requested_user_id,
                employee=employee,
                budget=rec.expense_bucket_id,
            )

            rec.is_supervisor = (
                    (requester_supervisor and requester_supervisor.id == current_user.id)
                    or (resolved_supervisor and resolved_supervisor.id == current_user.id)
                    or (supervisor_partner_id == current_partner_id)
            )


class PurchaseRequisitionRejectWizard(models.TransientModel):
    _name = "purchase.requisition.reject.wizard"
    _description = "Purchase Requisition Rejection Wizard"

    requisition_id = fields.Many2one("purchase.requisition", string="Purchase Requisition", required=True)
    rejection_reason = fields.Text(string="Reason for Rejection", required=True)

    def action_confirm_reject(self):
        self.ensure_one()
        if self.requisition_id.approval != "pending":
            return {"type": "ir.actions.act_window_close"}
        self.requisition_id.write({
            "approval": "rejected",
            "rejection_reason": self.rejection_reason,
        })
        return {"type": "ir.actions.act_window_close"}


class PurchaseRequisitionResetWizard(models.TransientModel):
    _name = "purchase.requisition.reset.wizard"
    _description = "Purchase Requisition Reset Wizard"

    requisition_id = fields.Many2one(
        "purchase.requisition",
        string="Purchase Requisition",
        required=True,
        readonly=True,
    )
    warning_message = fields.Text(
        string="Reset Impact",
        required=True,
        readonly=True,
    )
    confirm_reset = fields.Boolean(
        string="I understand that the listed downstream records and journal entries will be permanently deleted.",
    )

    def action_confirm_reset(self):
        self.ensure_one()
        if not self.confirm_reset:
            raise UserError(_("Please confirm the reset and deletion warning."))
        return self.requisition_id._confirm_reset_to_draft()


class PurchaseRequisitionLine(models.Model):
    _name = "purchase.requisition.line"
    _description = "Purchase Requisition Line"

    requisition_id = fields.Many2one(
        "purchase.requisition", string="Requisition", ondelete="cascade"
    )
    description = fields.Many2one(
        'product.product',
        string="Product",
        ondelete="restrict",
        context={'display_default_code': False},
    )
    line_description = fields.Text(
        string="Description",
        help="Line description copied to RFQs, purchase orders, and payment vouchers.",
    )
    budgetary_description = fields.Char(
        string="Description",
        help="Free-text product or service name used to find or create the RFQ product.",
    )
    budgetary_product_type = fields.Selection(
        [("service", "Service"), ("product", "Product")],
        string="Product Type",
    )
    uom_id = fields.Many2one("uom.uom", string="Unit of Measure")
    product_internal_reference = fields.Many2one(
        "product.internal.reference.lookup",
        string="Product Code",
        compute="_compute_product_internal_reference",
        inverse="_inverse_product_internal_reference",
        readonly=False,
    )
    expense_account_id = fields.Many2one(
        "account.account",
        string="Expense Account",
        domain="[('deprecated', '=', False)]",
        help="Debit account used on generated Cash/Bank Payment Voucher lines.",
    )

    type = fields.Char(string="Type")
    quantity = fields.Float(string="Quantity", digits="Product Unit of Measure")
    unit = fields.Char(string="Unit")
    unit_price = fields.Float(string="Unit Cost", digits="Product Price")
    cost_center_id = fields.Many2one(
        "account.analytic.account", string="Cost Center",
        domain="[('id', 'in', requisition_id.allowed_cost_center_ids)]",
    )
    po_created_qty = fields.Float(
        string="PO Created Qty",
        compute="_compute_requisition_line_quantities",
        digits="Product Unit of Measure",
        help="Quantity already ordered in Purchase Orders for this requisition line.",
    )
    remaining_qty = fields.Float(
        string="Remaining Qty",
        compute="_compute_requisition_line_quantities",
        digits="Product Unit of Measure",
        help="Remaining quantity available to be ordered.",
    )

    @api.depends(
        "quantity",
        "description",
        "cost_center_id",
        "requisition_id.pr_type",
        "requisition_id.rfq_ids",
        "requisition_id.rfq_ids.name",
        "requisition_id.rfq_ids.state",
        "requisition_id.rfq_ids.order_line",
        "requisition_id.rfq_ids.order_line.product_id",
        "requisition_id.rfq_ids.order_line.product_qty",
        "requisition_id.rfq_ids.order_line.custom_requisition_line_id",
        "requisition_id.rfq_ids.order_line.analytic_distribution",
    )
    def _compute_requisition_line_quantities(self):
        requisitions = self.mapped("requisition_id")
        purchased_by_req = {}
        for req in requisitions:
            purchased_by_req[req.id] = req._get_purchased_requisition_line_quantities()
        for line in self:
            purchased_map = purchased_by_req.get(line.requisition_id.id, {})
            line.po_created_qty = purchased_map.get(line.id, 0.0)
            line.remaining_qty = max((line.quantity or 0.0) - line.po_created_qty, 0.0)


    @api.model
    def _get_product_purchase_defaults(self, product):
        """Return the PR values configured on the selected product."""
        if not product:
            return {
                "type": False,
                "unit": False,
                "unit_price": 0.0,
            }
        purchase_uom = product.uom_po_id or product.uom_id
        unit_price = product.standard_price or 0.0
        if product.uom_id and purchase_uom and purchase_uom != product.uom_id:
            unit_price = product.uom_id._compute_price(unit_price, purchase_uom)
        detailed_type = (
            product.detailed_type
            if "detailed_type" in product._fields
            else product.type
        )
        return {
            "type": "service" if detailed_type == "service" else "material",
            "unit": purchase_uom.name if purchase_uom else False,
            "unit_price": unit_price,
        }

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            product = self.env["product.product"].browse(vals.get("description")).exists()
            if not product:
                continue
            defaults = self._get_product_purchase_defaults(product)
            vals["type"] = defaults["type"]
            vals["unit"] = defaults["unit"]
            vals.setdefault("unit_price", defaults["unit_price"])
        return super().create(vals_list)

    def write(self, vals):
        if "description" in vals:
            vals = dict(vals)
            product = self.env["product.product"].browse(vals.get("description")).exists()
            defaults = self._get_product_purchase_defaults(product)
            product_actually_changed = any(
                line.description != product
                for line in self
            )
            vals["type"] = defaults["type"]
            vals["unit"] = defaults["unit"]
            if product_actually_changed:
                vals.setdefault("unit_price", defaults["unit_price"])
        return super().write(vals)

    @api.depends("description")
    def _compute_product_internal_reference(self):
        ProductRef = self.env["product.internal.reference.lookup"]
        for line in self:
            line.product_internal_reference = ProductRef.browse(line.description.id) if line.description else False

    def _inverse_product_internal_reference(self):
        for line in self:
            product = line.product_internal_reference.product_id
            if line.description != product:
                line.description = product

    @api.onchange("product_internal_reference")
    def _onchange_product_internal_reference(self):
        for line in self:
            line.description = line.product_internal_reference.product_id
            line._onchange_description()
            if not line.description:
                line.product_internal_reference = False

    @api.onchange("description")
    def _onchange_description(self):
        for rec in self:
            defaults = rec._get_product_purchase_defaults(rec.description)
            rec.type = defaults["type"]
            rec.unit = defaults["unit"]
            rec.unit_price = defaults["unit_price"]

    def _get_document_line_description(self):
        """Return the user-entered description, with a safe fallback for old PR lines."""
        self.ensure_one()
        return (
            (self.budgetary_description or "").strip()
            or
            (self.line_description or "").strip()
            or self.description.with_context(display_default_code=False).display_name
            or ""
        )

    def _get_or_create_budgetary_product(self):
        """Resolve a Budgetary PR line to a product, creating it only when absent."""
        self.ensure_one()
        name = (self.budgetary_description or "").strip()
        if not name or not self.budgetary_product_type or not self.uom_id:
            raise UserError(_("Budgetary PR lines require a description, product type, and unit of measure."))

        Product = self.env["product.product"].sudo().with_context(active_test=False)
        domain = [("name", "=ilike", name)]
        type_field = "detailed_type" if "detailed_type" in Product._fields else "type"
        domain.append((type_field, "=", self.budgetary_product_type))
        product = Product.search(domain, limit=1)
        if not product:
            product_vals = {
                "name": name,
                type_field: self.budgetary_product_type,
                "uom_id": self.uom_id.id,
                "uom_po_id": self.uom_id.id,
                "standard_price": self.unit_price,
                "purchase_ok": True,
                "sale_ok": True,
            }
            if "purchase_method" in Product._fields:
                product_vals["purchase_method"] = "receive"
            product = Product.create(product_vals)
        if self.description != product:
            self.sudo().write({"description": product.id})
        return product

    @api.constrains("cost_center_id", "requisition_id")
    def _check_cost_center_matches_bucket(self):
        for rec in self:
            if rec.requisition_id.pr_type == "budgetary":
                continue
            bucket = rec.requisition_id.expense_bucket_id
            allowed = bucket.crossovered_budget_line.mapped("analytic_account_id")
            if rec.cost_center_id and bucket and rec.cost_center_id not in allowed:
                raise ValidationError(_("Selected cost center must belong to the selected expense bucket."))

    total_price = fields.Float(string="Total", compute="_compute_total", store=True, digits="Product Price")

    @api.depends("quantity", "unit_price")
    def _compute_total(self):
        for rec in self:
            rec.total_price = rec.quantity * rec.unit_price

    @api.constrains("quantity", "unit_price")
    def _check_non_negative_values(self):
        for rec in self:
            if rec.quantity < 0:
                raise ValidationError("Quantity cannot be negative.")
            if rec.unit_price < 0:
                raise ValidationError("Unit Price cannot be negative.")

    @staticmethod
    def _normalize_wo_text(value):
        return " ".join((value or "").split())

    def _match_wo_boq_lines(self, boq_lines):
        """Return the Work Order BOQ line(s) this PR line corresponds to.

        ``boq_lines`` are the BOQ lines of the same section and product. When the
        product appears more than once (e.g. different specifications or unit
        costs), the PR line is matched on its description, which is copied from
        the BOQ line when the PR is created from the Work Order. Without a
        description match, every candidate line is kept.
        """
        self.ensure_one()
        if len(boq_lines) <= 1:
            return boq_lines
        pr_description = self._normalize_wo_text(self.line_description)
        if not pr_description:
            return boq_lines

        def _boq_description(boq_line):
            if hasattr(boq_line, "_get_purchase_requisition_description"):
                return boq_line._get_purchase_requisition_description()
            return boq_line.name

        matched = boq_lines.filtered(
            lambda l: self._normalize_wo_text(_boq_description(l)) == pr_description
        )
        return matched or boq_lines

    def _get_wo_product_caps(self):
        self.ensure_one()

        if not self.cost_center_id or not self.description:
            return False

        if "pr.work.order.cost.center" not in self.env:
            return False

        wo_cc = self.env["pr.work.order.cost.center"].sudo().search([
            ("analytic_account_id", "=", self.cost_center_id.id),
            ("work_order_id.state", "in",
             ["ops_approval", "acc_approval", "final_approval", "approved", "in_progress", "done"]),
        ], limit=1)

        if not wo_cc:
            return False

        boq_lines = wo_cc.work_order_id.boq_line_ids.filtered(
            lambda l: l.display_type not in ("line_section", "line_note")
                      and l.section_name == wo_cc.section_name
                      and l.product_id
                      and l.product_id.id == self.description.id
        )

        if not boq_lines:
            return {
                "allowed_qty": 0.0,
                "allowed_unit_price": 0.0,
                "allowed_amount": 0.0,
                "delivered_qty": 0.0,
                "boq_lines": boq_lines,
                "matched_boq_lines": boq_lines,
                "line_allowed_qty": 0.0,
                "line_delivered_qty": 0.0,
                "line_allowed_unit_price": 0.0,
                "work_order": wo_cc.work_order_id,
                "section_name": wo_cc.section_name,
            }

        matched_boq_lines = self._match_wo_boq_lines(boq_lines)
        req_model = self.env["purchase.requisition"]
        return {
            "allowed_qty": sum(boq_lines.mapped("qty")),
            "allowed_unit_price": max(boq_lines.mapped("unit_cost") or [0.0]),
            "allowed_amount": sum(boq_lines.mapped("total")),
            "delivered_qty": sum(req_model._get_boq_line_delivered_qty(l) for l in boq_lines),
            # Caps of the specific Work Order product line(s) this PR line maps to.
            "boq_lines": boq_lines,
            "matched_boq_lines": matched_boq_lines,
            "line_allowed_qty": sum(matched_boq_lines.mapped("qty")),
            "line_delivered_qty": sum(req_model._get_boq_line_delivered_qty(l) for l in matched_boq_lines),
            "line_allowed_unit_price": max(matched_boq_lines.mapped("unit_cost") or [0.0]),
            "work_order": wo_cc.work_order_id,
            "section_name": wo_cc.section_name,
        }

    def _get_trading_sale_product_caps(self):
        self.ensure_one()

        requisition = self.requisition_id
        bucket = requisition.expense_bucket_id
        if not bucket or bucket.scope != "trading" or not bucket.sale_order_id:
            return False
        if not self.cost_center_id or not self.description:
            return False

        sale_order = bucket.sale_order_id.sudo()
        so_lines = sale_order.order_line.filtered(
            lambda l: not l.display_type and l.product_id and l.product_id.id == self.description.id
        )
        if not so_lines:
            return {
                "sale_order": sale_order,
                "allowed_qty": 0.0,
                "delivered_qty": 0.0,
                "allowed_unit_price": 0.0,
                "allowed_amount": 0.0,
            }

        relevant_lines = self.env["sale.order.line"]
        for line in so_lines:
            distribution = line.analytic_distribution or {}
            line_cc_ids = {int(key) for key in distribution.keys() if str(key).isdigit()}
            if line_cc_ids:
                if self.cost_center_id.id in line_cc_ids:
                    relevant_lines |= line
            elif len(requisition.allowed_cost_center_ids) == 1 and self.cost_center_id in requisition.allowed_cost_center_ids:
                relevant_lines |= line

        if not relevant_lines:
            return {
                "sale_order": sale_order,
                "allowed_qty": 0.0,
                "delivered_qty": 0.0,
                "allowed_unit_price": 0.0,
                "allowed_amount": 0.0,
            }

        return {
            "sale_order": sale_order,
            "allowed_qty": sum(relevant_lines.mapped("product_uom_qty")),
            "delivered_qty": sum(relevant_lines.mapped("qty_delivered")),
            "allowed_unit_price": max(relevant_lines.mapped("price_unit") or [0.0]),
            "allowed_amount": sum(relevant_lines.mapped("price_subtotal")),
        }

    @api.constrains("cost_center_id", "description", "quantity", "unit_price", "requisition_id")
    def _check_work_order_product_limits(self):
        precision = self.env["decimal.precision"]
        qty_digits = precision.precision_get("Product Unit of Measure")
        price_digits = precision.precision_get("Product Price")
        for rec in self:
            if rec.requisition_id.pr_type == "budgetary":
                continue
            if not rec.cost_center_id or not rec.description:
                continue

            caps = rec._get_wo_product_caps()
            if not caps:
                continue

            if not caps["allowed_qty"]:
                raise ValidationError(_(
                    "Product '%(product)s' is not budgeted in Work Order '%(wo)s' section '%(section)s' for cost center '%(cc)s'."
                ) % {
                                          "product": rec.description.display_name,
                                          "wo": caps["work_order"].display_name,
                                          "section": caps["section_name"] or "-",
                                          "cc": rec.cost_center_id.display_name,
                                      })

            current_req_lines = rec.requisition_id.line_ids.filtered(
                lambda l: l.cost_center_id.id == rec.cost_center_id.id
                          and l.description.id == rec.description.id
            )
            current_req_amount = sum(current_req_lines.mapped("total_price"))

            other_pr_lines = self.env["purchase.requisition.line"].sudo().search([
                ("id", "not in", rec.requisition_id.line_ids.ids),
                ("cost_center_id", "=", rec.cost_center_id.id),
                ("description", "=", rec.description.id),
                ("requisition_id.approval", "in", ("pending", "approved")),
            ])
            total_requested_amount = current_req_amount + sum(other_pr_lines.mapped("total_price"))

            # Line-by-line validation against the matching Work Order product line.
            matched_boq_lines = caps["matched_boq_lines"]
            wo_line_label = ", ".join(
                filter(None, {rec._normalize_wo_text(l.name) for l in matched_boq_lines})
            ) or rec.description.display_name

            if float_compare(rec.unit_price, caps["line_allowed_unit_price"], precision_digits=price_digits) > 0:
                raise ValidationError(_(
                    "Unit cost for '%(product)s' (%(wo_line)s) cannot exceed the Work Order '%(wo)s' unit cost "
                    "for cost center '%(cc)s'.\nAllowed max: %(allowed)s, Entered: %(entered)s."
                ) % {
                    "product": rec.description.display_name,
                    "wo_line": wo_line_label,
                    "wo": caps["work_order"].display_name,
                    "cc": rec.cost_center_id.display_name,
                    "allowed": round(caps["line_allowed_unit_price"], price_digits),
                    "entered": round(rec.unit_price, price_digits),
                })

            def _same_wo_line(line):
                return set(line._match_wo_boq_lines(caps["boq_lines"]).ids) == set(matched_boq_lines.ids)

            this_pr_qty = sum(current_req_lines.filtered(_same_wo_line).mapped("quantity"))
            other_prs_qty = sum(other_pr_lines.filtered(_same_wo_line).mapped("quantity"))
            line_delivered_qty = caps.get("line_delivered_qty", 0.0) if rec.requisition_id.approval != "approved" else 0.0
            effective_consumed_qty = max(other_prs_qty, line_delivered_qty)
            total_requested_qty = this_pr_qty + effective_consumed_qty
            if float_compare(total_requested_qty, caps["line_allowed_qty"], precision_digits=qty_digits) > 0:
                raise ValidationError(_(
                    "Quantity for '%(product)s' (%(wo_line)s) exceeds the Work Order '%(wo)s' quantity "
                    "for cost center '%(cc)s'.\nAllowed: %(allowed)s, This PR: %(this_pr)s, "
                    "Already requested in other PRs: %(other)s, Already delivered: %(delivered)s, Remaining: %(remaining)s."
                ) % {
                    "product": rec.description.display_name,
                    "wo_line": wo_line_label,
                    "wo": caps["work_order"].display_name,
                    "cc": rec.cost_center_id.display_name,
                    "allowed": round(caps["line_allowed_qty"], qty_digits),
                    "this_pr": round(this_pr_qty, qty_digits),
                    "other": round(other_prs_qty, qty_digits),
                    "delivered": round(caps.get("line_delivered_qty", 0.0), qty_digits),
                    "remaining": round(max(caps["line_allowed_qty"] - effective_consumed_qty, 0.0), qty_digits),
                })

            if float_compare(total_requested_amount, caps["allowed_amount"], precision_digits=2) > 0:
                raise ValidationError(_(
                    "Requested amount for '%(product)s' exceeds Work Order amount for cost center '%(cc)s'. Allowed: %(allowed)s, Requested (including other PRs): %(requested)s."
                ) % {
                                          "product": rec.description.display_name,
                                          "cc": rec.cost_center_id.display_name,
                                          "allowed": caps["allowed_amount"],
                                          "requested": total_requested_amount,
                                      })

    @api.constrains("cost_center_id", "description", "quantity", "unit_price", "requisition_id")
    def _check_trading_sale_order_product_limits(self):
        for rec in self:
            if not rec.cost_center_id or not rec.description or not rec.requisition_id:
                continue

            caps = rec._get_trading_sale_product_caps()
            if not caps:
                continue

            if not caps["allowed_qty"]:
                raise ValidationError(_(
                    "Product '%(product)s' is not available in Sale Order '%(so)s' for cost center '%(cc)s'."
                ) % {
                    "product": rec.description.display_name,
                    "so": caps["sale_order"].display_name,
                    "cc": rec.cost_center_id.display_name,
                })

            current_req_lines = rec.requisition_id.line_ids.filtered(
                lambda l: l.cost_center_id.id == rec.cost_center_id.id
                and l.description.id == rec.description.id
            )
            current_req_qty = sum(current_req_lines.mapped("quantity"))
            current_req_amount = sum(current_req_lines.mapped("total_price"))

            other_pr_lines = self.env["purchase.requisition.line"].sudo().search([
                ("id", "not in", rec.requisition_id.line_ids.ids),
                ("cost_center_id", "=", rec.cost_center_id.id),
                ("description", "=", rec.description.id),
                ("requisition_id.expense_bucket_id", "=", rec.requisition_id.expense_bucket_id.id),
                ("requisition_id.approval", "in", ("pending", "approved")),
            ])
            other_prs_qty = sum(other_pr_lines.mapped("quantity"))
            delivered_qty = caps.get("delivered_qty", 0.0) if rec.requisition_id.approval != "approved" else 0.0
            effective_consumed_qty = max(other_prs_qty, delivered_qty)
            total_requested_qty = current_req_qty + effective_consumed_qty
            total_requested_amount = current_req_amount + sum(other_pr_lines.mapped("total_price"))

            if float_compare(total_requested_qty, caps["allowed_qty"], precision_digits=6) > 0:
                raise ValidationError(_(
                    "Requested quantity for '%(product)s' exceeds Sale Order '%(so)s' quantity for cost center '%(cc)s'. Allowed: %(allowed)s, Requested (including other PRs / delivered): %(requested)s."
                ) % {
                    "product": rec.description.display_name,
                    "so": caps["sale_order"].display_name,
                    "cc": rec.cost_center_id.display_name,
                    "allowed": caps["allowed_qty"],
                    "requested": total_requested_qty,
                })

            if float_compare(rec.unit_price, caps["allowed_unit_price"], precision_digits=6) > 0:
                raise ValidationError(_(
                    "Unit cost for '%(product)s' cannot exceed Sale Order '%(so)s' unit price for cost center '%(cc)s'. Allowed max: %(allowed)s, Entered: %(entered)s."
                ) % {
                    "product": rec.description.display_name,
                    "so": caps["sale_order"].display_name,
                    "cc": rec.cost_center_id.display_name,
                    "allowed": caps["allowed_unit_price"],
                    "entered": rec.unit_price,
                })

            if float_compare(total_requested_amount, caps["allowed_amount"], precision_digits=2) > 0:
                raise ValidationError(_(
                    "Requested amount for '%(product)s' exceeds Sale Order '%(so)s' amount for cost center '%(cc)s'. Allowed: %(allowed)s, Requested (including other PRs): %(requested)s."
                ) % {
                    "product": rec.description.display_name,
                    "so": caps["sale_order"].display_name,
                    "cc": rec.cost_center_id.display_name,
                    "allowed": caps["allowed_amount"],
                    "requested": total_requested_amount,
                })


class AccountCashPayment(models.Model):
    _inherit = "pr.account.cash.payment"

    purchase_requisition_id = fields.Many2one(
        "purchase.requisition",
        string="Cash PR",
        readonly=True,
        copy=False,
    )

    def _check_purchase_requisition_voucher_budget(self, line_field):
        for voucher in self.filtered("purchase_requisition_id"):
            if voucher.state != "draft":
                continue
            amount_by_cost_center = (
                voucher.purchase_requisition_id._get_voucher_budget_amounts(
                    voucher[line_field]
                )
            )
            for item in amount_by_cost_center.values():
                if item["amount"] <= 0.0:
                    raise UserError(_("Cash PR voucher lines must have a positive amount."))
            pr = voucher.purchase_requisition_id
            reserved = pr._amount_by_cost_center() if (pr.pr_type == "cash" and pr.approval == "approved") else None
            pr._check_amounts_against_selected_budget(
                amount_by_cost_center,
                reserved_by_cost_center=reserved,
            )

    def action_submit(self):
        self._check_purchase_requisition_voucher_budget("cash_payment_line_ids")
        return super().action_submit()

    def action_post(self):
        res = super().action_post()
        self.mapped("purchase_requisition_id").filtered(lambda pr: pr.pr_type == "cash").write({
            "status": "completed",
        })
        return res


class AccountBankPayment(models.Model):
    _inherit = "pr.account.bank.payment"

    purchase_requisition_id = fields.Many2one(
        "purchase.requisition",
        string="Cash PR",
        readonly=True,
        copy=False,
    )

    def _check_purchase_requisition_voucher_budget(self, line_field):
        for voucher in self.filtered("purchase_requisition_id"):
            if voucher.state != "draft":
                continue
            amount_by_cost_center = (
                voucher.purchase_requisition_id._get_voucher_budget_amounts(
                    voucher[line_field]
                )
            )
            for item in amount_by_cost_center.values():
                if item["amount"] <= 0.0:
                    raise UserError(_("Cash PR voucher lines must have a positive amount."))
            pr = voucher.purchase_requisition_id
            reserved = pr._amount_by_cost_center() if (pr.pr_type == "cash" and pr.approval == "approved") else None
            pr._check_amounts_against_selected_budget(
                amount_by_cost_center,
                reserved_by_cost_center=reserved,
            )

    def action_submit(self):
        self._check_purchase_requisition_voucher_budget("bank_payment_line_ids")
        return super().action_submit()

    def action_post(self):
        res = super().action_post()
        self.mapped("purchase_requisition_id").filtered(lambda pr: pr.pr_type == "cash").write({
            "status": "completed",
        })
        return res


class AccountCashPaymentLine(models.Model):
    _inherit = "pr.account.cash.payment.line"

    budget_cost_center_id = fields.Many2one(
        "account.analytic.account",
        string="PR Budget Cost Center",
        readonly=True,
        copy=False,
        help="Original Cash PR cost center used exclusively for budget validation.",
    )


class AccountBankPaymentLine(models.Model):
    _inherit = "pr.account.bank.payment.line"

    budget_cost_center_id = fields.Many2one(
        "account.analytic.account",
        string="PR Budget Cost Center",
        readonly=True,
        copy=False,
        help="Original Cash PR cost center used exclusively for budget validation.",
    )


class PurchaseQuotation(models.Model):
    _inherit = "purchase.order"

    project_id = fields.Many2one("project.project", string="Project")
    budget_type = fields.Selection(
        [("opex", "Opex"), ("capex", "Capex")], string="Budget Type"
    )

    budget_code = fields.Char(string="Budget Code")

    def _check_requisition_qty_and_price_limits(self, enforce_qty_and_price=True):
        """Validate PR product membership, and optionally per-PR-line budget limits."""
        for order in self:
            requisition = order.requisition_id
            product_lines = order.order_line.filtered(lambda l: not l.display_type and l.product_id)
            if not requisition and not product_lines.filtered("custom_requisition_line_id"):
                continue

            purchased_amounts = (
                requisition._get_purchased_requisition_line_amounts(exclude_order_ids=order.ids)
                if (enforce_qty_and_price and requisition)
                else {}
            )
            company_currency = order.company_id.currency_id or self.env.company.currency_id
            amount_by_req_line = {}
            for line in product_lines:
                req_line = line._resolve_source_requisition_line()
                if not req_line:
                    if requisition:
                        raise ValidationError(
                            _("Product '%(product)s' is not included in source Purchase Requisition %(pr)s.")
                            % {"product": line.product_id.display_name, "pr": requisition.name}
                        )
                    continue
                if not enforce_qty_and_price:
                    continue
                line_amount = line.price_subtotal or 0.0
                if order.currency_id and company_currency and order.currency_id != company_currency:
                    line_amount = order.currency_id._convert(
                        line_amount,
                        company_currency,
                        order.company_id or self.env.company,
                        order.date_order or fields.Date.context_today(order),
                    )
                amount_by_req_line.setdefault(req_line, 0.0)
                amount_by_req_line[req_line] += line_amount

            if not enforce_qty_and_price:
                continue

            currency_rounding = company_currency.rounding if company_currency else 0.01
            for req_line, order_amount in amount_by_req_line.items():
                pr_line_budget = (req_line.quantity or 0.0) * (req_line.unit_price or 0.0)
                already_ordered = purchased_amounts.get(req_line.id, 0.0)
                remaining_budget = max(pr_line_budget - already_ordered, 0.0)
                if float_compare(order_amount, remaining_budget, precision_rounding=currency_rounding) > 0:
                    product_label = (
                        req_line.description.display_name
                        if req_line.description
                        else req_line.budgetary_description or ""
                    )
                    raise ValidationError(
                        _("Line total (%(amount)s) for '%(product)s' cannot exceed the remaining PR line budget (%(rem)s).")
                        % {
                            "amount": company_currency.round(order_amount) if company_currency else round(order_amount, 2),
                            "product": product_label,
                            "rem": company_currency.round(remaining_budget) if company_currency else round(remaining_budget, 2),
                        }
                    )


class PurchaseOrderCustomLine(models.Model):
    _name = "purchase.order.custom.line"
    _description = "Custom Purchase Order Line"

    order_id = fields.Many2one(
        "purchase.order", string="Purchase Order", ondelete="cascade"
    )
    name = fields.Char(string="Description")
    quantity = fields.Float(string="Quantity", digits="Product Unit of Measure")
    unit = fields.Char(string="Unit")
    type = fields.Selection(
        [
            ('material', 'Material'),
            ('service', 'Service')
        ],
        string="Type",
        default='material',
        required=True
    )
    price_unit = fields.Float(string="Unit Price", digits="Product Price")
    cost_center_id = fields.Many2one("account.analytic.account", string="Cost Center", required=True)
    subtotal = fields.Float(string="Subtotal", compute="_compute_subtotal", store=True, digits="Product Price")

    @api.depends("quantity", "price_unit")
    def _compute_subtotal(self):
        for line in self:
            line.subtotal = line.quantity * line.price_unit

    @api.constrains("quantity", "price_unit")
    def _check_non_negative_subtotal_inputs(self):
        for line in self:
            if line.quantity < 0:
                raise ValidationError("Quantity cannot be negative.")
            if line.price_unit < 0:
                raise ValidationError("Unit Price cannot be negative.")


class PurchaseOrderLine(models.Model):
    _inherit = "purchase.order.line"

    custom_requisition_line_id = fields.Many2one(
        "purchase.requisition.line",
        string="Source PR Line",
        index=True,
        copy=False,
        ondelete="set null",
    )
    requisition_demand_qty = fields.Float(
        string="PR Demand Qty",
        compute="_compute_requisition_quantities",
        digits="Product Unit of Measure",
        help="Demand quantity requested on the source Purchase Requisition.",
    )
    requisition_po_qty = fields.Float(
        string="PO Created Qty",
        compute="_compute_requisition_quantities",
        digits="Product Unit of Measure",
        help="Quantity already ordered in Purchase Orders for this PR item.",
    )
    requisition_remaining_qty = fields.Float(
        string="Remaining Demand Qty",
        compute="_compute_requisition_quantities",
        digits="Product Unit of Measure",
        help="Remaining demand quantity that can still be ordered.",
    )

    @api.depends("custom_requisition_line_id", "custom_requisition_line_id.quantity", "product_id", "order_id.requisition_id")
    def _compute_requisition_quantities(self):
        for line in self:
            req_line = line.custom_requisition_line_id
            requisition = line.order_id.requisition_id or (req_line.requisition_id if req_line else False)
            if not req_line and requisition and line.product_id:
                req_line = requisition.line_ids.filtered(lambda rl: rl.description == line.product_id)[:1]

            if req_line:
                demand = req_line.quantity or 0.0
                purchased_map = req_line.requisition_id._get_purchased_requisition_line_quantities()
                po_qty = purchased_map.get(req_line.id, 0.0)
                line.requisition_demand_qty = demand
                line.requisition_po_qty = po_qty
                line.requisition_remaining_qty = max(demand - po_qty, 0.0)
            else:
                line.requisition_demand_qty = 0.0
                line.requisition_po_qty = 0.0
                line.requisition_remaining_qty = 0.0

    def _resolve_source_requisition_line(self):
        self.ensure_one()
        if self.custom_requisition_line_id:
            return self.custom_requisition_line_id
        requisition = self.order_id.requisition_id
        if not requisition or not self.product_id:
            return False
        matched = requisition.line_ids.filtered(lambda rl: rl.description == self.product_id)[:1]
        if not matched and requisition.pr_type == "budgetary":
            matched = requisition.line_ids.filtered(
                lambda rl: rl._get_or_create_budgetary_product() == self.product_id
            )[:1]
        return matched

    @api.constrains("product_qty", "price_unit", "product_id", "custom_requisition_line_id")
    def _check_requisition_qty_and_price_limits(self):
        orders_to_check = self.filtered(
            lambda l: not l.display_type and (l.order_id.requisition_id or l.custom_requisition_line_id)
        ).mapped("order_id")
        for order in orders_to_check:
            enforce = not order.is_rfq_record and order.state not in ("draft", "sent", "cancel", "rejected")
            order._check_requisition_qty_and_price_limits(enforce_qty_and_price=enforce)


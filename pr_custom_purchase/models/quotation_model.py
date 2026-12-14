from odoo import models, fields, api, _
from odoo.exceptions import AccessError
from odoo.exceptions import UserError, ValidationError
from odoo.osv import expression
from odoo.tools import float_compare

import logging

_logger = logging.getLogger(__name__)


class PurchaseOrder(models.Model):
    _inherit = "purchase.order"

    requisition_id = fields.Many2one("purchase.requisition", string="Source PR", readonly=True, ondelete="set null")
    source_rfq_id = fields.Many2one(
        "purchase.order",
        string="Source RFQ",
        readonly=True,
        copy=False,
        ondelete="set null",
        help="Technical link to the RFQ selected to create this Purchase Order.",
    )
    source_rfq_count = fields.Integer(
        string="Source RFQ Count",
        compute="_compute_source_rfq_count",
    )
    requisition_count = fields.Integer(
        string="PR Count",
        compute="_compute_requisition_count",
    )
    linked_pr_state = fields.Selection([
        ("missing", "Not Created"),
        ("draft", "Draft"),
        ("rfq_sent", "RFQ Sent"),
        ("pending", "Pending"),
        ("purchase", "Purchase Order"),
        ("cancel", "Cancelled"),
    ], string="PR Status", compute="_compute_linked_statuses")
    linked_po_state = fields.Selection([
        ("missing", "Not Created"),
        ("draft", "RFQ"),
        ("sent", "RFQ Sent"),
        ("pending", "Pending"),
        ("purchase", "Purchase Order"),
        ("done", "Locked"),
        ("rejected", "Rejected"),
        ("cancel", "Cancelled"),
    ], string="PO Status", compute="_compute_linked_statuses")
    current_user_has_acted = fields.Boolean("Current User Has Acted", )

    @api.depends("requisition_id")
    def _compute_requisition_count(self):
        for order in self:
            order.requisition_count = 1 if order.requisition_id else 0

    def _get_related_source_rfqs(self):
        self.ensure_one()
        if self.requisition_id:
            return self.env["purchase.order"].sudo().search([
                ("requisition_id", "=", self.requisition_id.id),
                ("name", "ilike", "RFQ"),
            ])
        if self.source_rfq_id:
            return self.source_rfq_id
        if self.origin and "RFQ" in self.origin.upper():
            return self.env["purchase.order"].sudo().search([
                ("name", "=", self.origin),
            ], limit=1)
        return self.env["purchase.order"]

    @api.depends("source_rfq_id", "origin", "requisition_id")
    def _compute_source_rfq_count(self):
        for order in self:
            order.source_rfq_count = len(order._get_related_source_rfqs())

    def action_view_source_rfq(self):
        self.ensure_one()
        source_rfqs = self._get_related_source_rfqs()
        if not source_rfqs:
            raise UserError(_("This Purchase Order is not linked to a source RFQ."))
        if len(source_rfqs) == 1:
            return {
                "type": "ir.actions.act_window",
                "name": _("Source RFQ"),
                "res_model": "purchase.order",
                "view_mode": "form",
                "res_id": source_rfqs.id,
                "target": "current",
            }
        return {
            "type": "ir.actions.act_window",
            "name": _("Related RFQs"),
            "res_model": "purchase.order",
            "view_mode": "tree,form",
            "domain": [("id", "in", source_rfqs.ids)],
            "target": "current",
        }

    def action_view_source_requisition(self):
        self.ensure_one()
        if not self.requisition_id:
            raise UserError(_("This Purchase Order is not linked to a Purchase Requisition."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Purchase Requisition"),
            "res_model": "purchase.requisition",
            "view_mode": "form",
            "res_id": self.requisition_id.id,
            "target": "current",
        }
    linked_quotation_status = fields.Selection([
        ("missing", "Not Submitted"),
        ("quote", "RFQ"),
        ("po", "Purchase Order"),
    ], string="RFQ / PO Status", compute="_compute_linked_statuses")

    is_rfq_record = fields.Boolean(
        string="Is RFQ",
        compute="_compute_is_rfq_record",
        store=False,
    )
    can_create_po_from_rfq = fields.Boolean(
        string="Can Create PO from RFQ",
        compute="_compute_can_create_po_from_rfq",
        store=False,
    )

    quotation_count = fields.Integer(
        string="Related RFQs",
        compute="_compute_quotation_count",
        store=False,
    )

    state = fields.Selection(
        [
            ("draft", "Draft"),
            ("sent", "RFQ Sent"),
            ("pending", "Pending Approval"),
            ("purchase", "Purchase Order"),
            ("done", "Locked"),
            ("rejected", "Rejected"),
            ("cancel", "Cancelled"),
        ],
        string="Status",
        tracking=True,
    )
    project_id = fields.Many2one("project.project", string="Project")
    pe_approved = fields.Boolean(string="Approved", default=False)
    pm_approved = fields.Boolean(string="Approved", default=False)
    od_approved = fields.Boolean(string="Approved", default=False)
    md_approved = fields.Boolean(string="Approved", default=False)
    approval_status = fields.Selection(
        [
            ("not_submitted", "Not Submitted"),
            ("pending_pe", "Pending Procurement Manager"),
            ("pending_pm", "Pending Project Manager"),
            ("pending_od", "Pending Operations Director"),
            ("pending_md", "Pending Managing Director"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
        ],
        string="Approval",
        compute="_compute_approval_status",
        search="_search_po_approval_status",
        store=False,
    )
    can_confirm_order = fields.Boolean(
        compute="_compute_can_confirm_order", store=False
    )
    # Computed fields for view visibility
    show_pe_approved = fields.Boolean(compute="_compute_show_approvals", store=False)
    show_pm_approved = fields.Boolean(compute="_compute_show_approvals", store=False)
    show_od_approved = fields.Boolean(compute="_compute_show_approvals", store=False)
    show_md_approved = fields.Boolean(compute="_compute_show_approvals", store=False)
    is_current_user_approver = fields.Boolean(
        string="Is Current User Approver",
        compute="_compute_is_current_user_approver",
        search="_search_is_current_user_approver",
        store=False,
    )
    subtotal = fields.Float(
        string="Subtotal", compute="_compute_amount_untaxed_custom", store=True
    )
    tax_15 = fields.Float(
        string="15% Tax", compute="_compute_amount_untaxed_custom", store=True
    )
    grand_total = fields.Float(
        string="Grand Total", compute="_compute_amount_untaxed_custom", store=True
    )
    display_total = fields.Monetary(
        string="Total",
        currency_field="currency_id",
        compute="_compute_display_total",
        store=False,
    )
    budget_consumed_amount = fields.Monetary(
        string="PO Actual Expensed",
        currency_field="currency_id",
        compute="_compute_po_budget_info",
        store=False,
        help="Posted vendor bill analytic expenses linked to this purchase order.",
    )
    budget_remaining_amount = fields.Monetary(
        string="Budget Remaining",
        currency_field="currency_id",
        compute="_compute_po_budget_info",
        search="_search_po_budget_remaining",
        store=False,
    )
    budget_count = fields.Integer(
        string="Budgets",
        compute="_compute_po_budget_info",
        store=False,
    )
    vendor_ids = fields.Many2many("res.partner", string="All Vendors")
    custom_line_ids = fields.One2many("purchase.order.custom.line", "order_id", string="Custom Lines")
    date_request = fields.Date(
        string="Date of Request", default=fields.Date.context_today
    )
    requested_by = fields.Char(string="Requested By")
    department = fields.Char(string="Department")
    supervisor = fields.Char(string="Supervisor")
    supervisor_partner_id = fields.Char(string="supervisor_partner_id")
    grn_ses_button_type = fields.Selection([("grn", "GRN"), ("ses", "SES"), ("both", "GRN/SES")],
                                           string="GRN/SES Button Type", compute="_compute_grn_ses_button_type",
                                           store=False)
    # Reason tab field (editable by specific groups via view)
    rejection_reason = fields.Text(string="Reason for Rejection")

    @api.depends("name")
    def _compute_is_rfq_record(self):
        for order in self:
            order_name = (order.name or "").upper()
            order.is_rfq_record = "RFQ" in order_name

    @api.depends("name", "state", "requisition_id", "requisition_id.pr_type")
    def _compute_can_create_po_from_rfq(self):
        for order in self:
            order.can_create_po_from_rfq = bool(
                "RFQ" in (order.name or "").upper()
                and order.state in ("draft", "sent", "pending")
                and (
                    not order.requisition_id
                    or order.requisition_id.pr_type != "budgetary"
                )
            )

    def _compute_quotation_count(self):
        for order in self:
            if not order.requisition_id:
                order.quotation_count = 0
                continue
            domain = [("requisition_id", "=", order.requisition_id.id), ("id", "!=", order.id)]
            order.quotation_count = self.env["purchase.order"].search_count(domain)

    def _compute_linked_statuses(self):
        po_priority = {
            "draft": 1,
            "sent": 2,
            "cancel": 3,
            "rejected": 4,
            "pending": 5,
            "purchase": 6,
            "done": 7,
        }
        for rec in self:
            requisition = rec.requisition_id or (
                self.env["purchase.requisition"].sudo().search([("name", "=", rec.pr_name)], limit=1)
                if rec.pr_name else False
            )
            legacy_pr = self.env["custom.pr"].sudo().search([("name", "=", rec.pr_name)], limit=1) if rec.pr_name else False
            rec.linked_pr_state = self._map_requisition_to_legacy_pr_state(requisition) if requisition else (legacy_pr.state if legacy_pr else "missing")
            linked_pos = self.env["purchase.order"].sudo().search([
                "|", ("source_rfq_id", "=", rec.id), ("origin", "=", rec.name)
            ]) if rec.name else self.env["purchase.order"]
            rec.linked_po_state = max(linked_pos,
                                      key=lambda po: po_priority.get(po.state, 0)).state if linked_pos else "missing"
            related_rfqs = self.env["purchase.order"].sudo().search([
                ("requisition_id", "=", rec.requisition_id.id),
                ("id", "!=", rec.id),
            ]) if rec.requisition_id else self.env["purchase.order"]
            if related_rfqs:
                top_state = max(related_rfqs, key=lambda r: po_priority.get(r.state, 0)).state
                rec.linked_quotation_status = (
                    "po"
                    if top_state in ("pending", "purchase", "done", "rejected")
                    else "quote"
                )
            else:
                rec.linked_quotation_status = "missing"

    def _map_requisition_to_legacy_pr_state(self, requisition):
        if not requisition:
            return "missing"
        if requisition.approval == "rejected":
            return "cancel"
        if requisition.status == "rfq":
            return "rfq_sent"
        if requisition.status in ("po", "payment", "completed"):
            return "purchase"
        return "pending"

    def _get_linked_budgets(self, analytic_ids, usage_date):
        """Prefer the budget explicitly selected on the source PR."""
        self.ensure_one()
        selected_budget = self.requisition_id.expense_bucket_id.sudo()
        if selected_budget:
            return selected_budget
        return self.env["crossovered.budget"].sudo().search([
            ("state", "in", ["validate", "done"]),
            ("date_from", "<=", usage_date),
            ("date_to", ">=", usage_date),
            ("crossovered_budget_line.analytic_account_id", "in", list(analytic_ids)),
        ]) if analytic_ids else self.env["crossovered.budget"]

    @api.depends(
        "order_line.price_subtotal",
        "order_line.analytic_distribution",
        "order_line.invoice_lines.move_id.state",
        "state",
        "requisition_id.expense_bucket_id",
    )
    def _compute_po_budget_info(self):
        for order in self:
            analytic_ids = set()
            for line in order.order_line:
                distribution = line.analytic_distribution or {}
                for analytic_key in distribution:
                    for key_part in str(analytic_key).split(","):
                        if not key_part.strip().isdigit():
                            continue
                        analytic_ids.add(int(key_part))

            usage_date = fields.Date.to_date(order.date_order or order.date_planned or fields.Date.context_today(order))
            budgets = order._get_linked_budgets(analytic_ids, usage_date)
            remaining = 0.0
            for budget in budgets:
                budget_remaining = budget.budget_remaining_amount or 0.0
                company_currency = budget.company_id.currency_id or self.env.company.currency_id
                if company_currency and order.currency_id and company_currency != order.currency_id:
                    budget_remaining = company_currency._convert(
                        budget_remaining,
                        order.currency_id,
                        budget.company_id or order.company_id,
                        order.date_order or fields.Date.context_today(order),
                )
                remaining += budget_remaining
            budget_analytic_ids = set(budgets.crossovered_budget_line.mapped("analytic_account_id").ids)
            order.budget_consumed_amount = order._get_po_actual_expensed_amount(
                analytic_ids or budget_analytic_ids
            )
            order.budget_remaining_amount = remaining
            order.budget_count = len(budgets)

    def _get_po_actual_expensed_amount(self, analytic_ids):
        self.ensure_one()
        if not analytic_ids:
            return 0.0

        AnalyticLine = self.env["account.analytic.line"].sudo()
        MoveLine = self.env["account.move.line"].sudo()
        if "move_line_id" not in AnalyticLine._fields or "purchase_line_id" not in MoveLine._fields:
            return 0.0

        company = self.company_id or self.env.company
        company_currency = company.currency_id
        order_currency = self.currency_id or company_currency
        actual_amount = 0.0

        analytics = self.env["account.analytic.account"].sudo().browse(list(analytic_ids)).exists()
        analytics_by_plan_field = {}
        for analytic in analytics:
            plan_field = analytic.plan_id._column_name()
            analytics_by_plan_field[plan_field] = (
                analytics_by_plan_field.get(plan_field, self.env["account.analytic.account"])
                | analytic
            )

        for plan_field, plan_analytics in analytics_by_plan_field.items():
            domain = [
                (plan_field, "in", plan_analytics.ids),
                ("move_line_id.move_id.state", "=", "posted"),
                ("move_line_id.purchase_line_id.order_id", "=", self.id),
            ]
            for line in AnalyticLine.search(domain):
                move = line.move_line_id.move_id
                line_amount = abs(line.amount or 0.0)
                if move.move_type == "in_refund":
                    line_amount = -line_amount
                if company_currency and order_currency and company_currency != order_currency:
                    line_amount = company_currency._convert(
                        line_amount,
                        order_currency,
                        company,
                        line.date or fields.Date.context_today(self),
                    )
                actual_amount += line_amount

        return actual_amount

    def action_view_related_budgets(self):
        self.ensure_one()
        analytic_ids = set()
        for line in self.order_line:
            for analytic_key in (line.analytic_distribution or {}):
                for key_part in str(analytic_key).split(","):
                    if key_part.strip().isdigit():
                        analytic_ids.add(int(key_part))
        usage_date = fields.Date.to_date(self.date_order or self.date_planned or fields.Date.context_today(self))
        budgets = self._get_linked_budgets(analytic_ids, usage_date)
        action = {
            "type": "ir.actions.act_window",
            "name": _("Related Budgets"),
            "res_model": "crossovered.budget",
            "view_mode": "tree,form",
            "domain": [("id", "in", budgets.ids)],
            "target": "current",
        }
        if len(budgets) == 1:
            action.update({"view_mode": "form", "res_id": budgets.id})
        return action

    def action_view_quotations(self):
        return self.action_view_rfq_quotations()

    def action_view_rfq_quotations(self):
        self.ensure_one()
        domain = [("requisition_id", "=", self.requisition_id.id), ("id", "!=", self.id)] if self.requisition_id else [
            ("id", "=", 0)]
        action = self.env.ref("purchase.purchase_rfq").read()[0]
        action.update({
            "name": _("Related RFQs"),
            "domain": domain,
            "context": {"group_by": "requisition_id"},
        })
        return action

    def action_create_po_from_rfq(self):
        """Create an editable draft PO from the selected RFQ."""
        self.ensure_one()

        if self.requisition_id.pr_type == "budgetary":
            raise UserError(_(
                "Budgetary PR RFQs are for price and availability collection only; "
                "a Purchase Order cannot be created from them."
            ))

        if self.state not in ("draft", "sent", "pending"):
            raise UserError(_("Only RFQs in Draft/Sent/Pending can be selected for Purchase Order."))

        if not self.order_line:
            raise UserError(_("This RFQ has no order lines."))

        rfq_lines = self.order_line.filtered("product_id")
        if not rfq_lines:
            raise UserError(_("This RFQ has no product lines."))

        lines_to_order = rfq_lines.filtered(lambda l: l.product_qty > 1e-6)
        if not lines_to_order:
            raise UserError(_("All lines in this RFQ have a quantity of 0 or have already been fully ordered."))

        po_name = self.env["ir.sequence"].sudo().next_by_code("purchase.order") or "PO0001"
        po_vals = {
            "name": po_name,
            "state": "draft",
            "origin": self.requisition_id.name or self.pr_name or self.origin or self.name,
            "source_rfq_id": self.id,
            "partner_id": self.partner_id.id,
            "partner_ref": self.partner_ref,
            "date_planned": self.date_planned or fields.Datetime.now(),
            "payment_term_id": self.payment_term_id.id if self.payment_term_id else False,
            "incoterm_id": self.incoterm_id.id,
            "incoterm_location": self.incoterm_location,
            "notes": self.notes,
            "currency_id": self.currency_id.id,
            "company_id": self.company_id.id,
            "pr_name": self.pr_name,
            "requisition_id": self.requisition_id.id,
            "requested_by": self.requested_by,
            "department": self.department,
            "supervisor": self.supervisor,
            "supervisor_partner_id": self.supervisor_partner_id,
            "project_id": self.project_id.id if self.project_id else False,
            "budget_type": self.requisition_id.budget_type if self.requisition_id else False,
            "budget_code": self.requisition_id.budget_details if self.requisition_id else False,
            "pe_approved": False,
            "pm_approved": False,
            "od_approved": False,
            "md_approved": False,
            "order_line": [
                (0, 0, {
                    "product_id": line.product_id.id,
                    "name": line.name,
                    "product_qty": line.product_qty,
                    "product_uom": line.product_uom.id,
                    "price_unit": line.price_unit,
                    "date_planned": line.date_planned or fields.Datetime.now(),
                    "taxes_id": [(6, 0, line.taxes_id.ids)],
                    "analytic_distribution": line.analytic_distribution,
                    "custom_requisition_line_id": line.custom_requisition_line_id.id,
                })
                for line in lines_to_order
            ],
        }
        new_po = self.env["purchase.order"].sudo().create(po_vals)

        if self.state == "draft":
            self.write({"state": "sent"})
        self.message_post(body=_("Purchase Order %s created from this RFQ.") % new_po.name)


        return {
            "type": "ir.actions.act_window",
            "name": _("Purchase Order"),
            "res_model": "purchase.order",
            "view_mode": "form",
            "res_id": new_po.id,
            "target": "current",
        }

    def action_open_rfq_comparison(self):
        self.ensure_one()
        if self.quotation_count == 0:
            raise UserError(_("No comparable RFQs are available for this requisition yet."))
        wizard = self.env['rfq.comparison.wizard'].create_for_custom_rfq(self)
        return {
            "type": "ir.actions.act_window",
            "name": _("RFQ Comparison"),
            "res_model": "rfq.comparison.wizard",
            "view_mode": "form",
            "target": "current",
            "res_id": wizard.id,
            "context": {"form_view_initial_mode": "edit"},
        }

    def _reload_action(self):
        """Return an action that reloads the current form to refresh button visibility."""
        return {
            "type": "ir.actions.act_window",
            "res_model": "purchase.order",
            "view_mode": "form",
            "res_id": self.id,
            "target": "current",
        }

    @api.depends("order_line.price_subtotal")
    def _compute_amount_untaxed_custom(self):
        for order in self:
            order.subtotal = sum(order.order_line.mapped("price_subtotal"))
            order.tax_15 = order.subtotal * 0.15
            order.grand_total = order.subtotal + order.tax_15

    # def button_confirm(self):
    #     for order in self:
    #         if order.state == "pending":
    #             order.write({"state": "purchase"})
    #         else:
    #             super(PurchaseOrder, order).button_confirm()

    def _reset_po_approval_fields(self):
        self.write({
            "pe_approved": False,
            "pm_approved": False,
            "od_approved": False,
            "md_approved": False,
            "rejection_reason": False,
        })

    def _approval_stage_group_xmlid(self, stage):
        return {
            "pe": "pr_custom_purchase.project_engineer",
            "pm": "pr_custom_purchase.project_manager",
            "od": "pr_custom_purchase.operations_director",
            "md": "pr_custom_purchase.managing_director",
        }.get(stage)

    def _approval_stage_label(self, stage):
        return {
            "pe": _("Procurement Manager"),
            "pm": _("Project Manager"),
            "od": _("Operations Director"),
            "md": _("Managing Director"),
        }.get(stage, stage and stage.upper())

    def _schedule_next_po_approval_activity(self, note=False):
        for order in self:
            pending_stage = order._get_pending_approval_stage()
            group_xml_id = order._approval_stage_group_xmlid(pending_stage)
            if not group_xml_id:
                continue
            activity_note = note or _(
                "PO %(po)s is waiting for %(stage)s approval. Please review."
            ) % {
                "po": order.name,
                "stage": order._approval_stage_label(pending_stage),
            }
            order._schedule_activity_for_group(
                group_xml_id,
                _("Review Purchase Order"),
                activity_note,
            )

    def _schedule_initial_po_approval_activities(self, note=False):
        for order in self:
            order._schedule_next_po_approval_activity(
                note or _("PO %s is waiting for approval. Please review.") % order.name
            )

    # TODO: Will check this code again whether we need this or not
    def _validate_requisition_demand_and_budget(self):
        """Validate PR demand quantity and cost center budgets when moving PO from draft."""
        for order in self:
            if order.requisition_id:
                # 1. PR Demand Quantity validation
                purchased_quantities = order.requisition_id._get_purchased_requisition_line_quantities(
                    exclude_order_ids=order.ids
                )
                qty_by_req_line = {}
                req_line_map = {}
                for line in order.order_line.filtered(lambda l: l.product_id and not l.display_type):
                    req_line = line.custom_requisition_line_id
                    if not req_line and order.requisition_id:
                        req_line = order.requisition_id.line_ids.filtered(
                            lambda rl: rl.description == line.product_id
                        )[:1]
                    if req_line:
                        qty_by_req_line[req_line.id] = qty_by_req_line.get(req_line.id, 0.0) + (line.product_qty or 0.0)
                        req_line_map[req_line.id] = (req_line, line.product_id)

                for req_line_id, po_qty in qty_by_req_line.items():
                    req_line, product = req_line_map[req_line_id]
                    already_ordered = purchased_quantities.get(req_line.id, 0.0)
                    remaining_demand = max((req_line.quantity or 0.0) - already_ordered, 0.0)
                    if float_compare(po_qty, remaining_demand, precision_digits=3) > 0:
                        raise ValidationError(
                            _("Requested quantity %(qty)s for product '%(product)s' in Purchase Order %(po)s "
                              "exceeds remaining requisition demand %(rem)s (PR Demand: %(demand)s, Already Ordered: %(ordered)s).")
                            % {
                                "qty": po_qty,
                                "product": product.display_name,
                                "po": order.name,
                                "rem": remaining_demand,
                                "demand": req_line.quantity,
                                "ordered": already_ordered,
                            }
                        )

            # 2. Budget validation against cost centers
            line_amounts = {}
            requisition_cost_center_ids = set(
                order.requisition_id.line_ids.mapped("cost_center_id").ids
            ) if order.requisition_id else set()
            for line in order.order_line.filtered(lambda l: l.product_id and not l.display_type):
                distribution = line.analytic_distribution or {}
                for analytic_key, percentage in distribution.items():
                    try:
                        share = (line.price_subtotal or 0.0) * (float(percentage) / 100.0)
                    except (TypeError, ValueError):
                        share = 0.0
                    if share <= 0.0:
                        continue
                    for key_part in str(analytic_key).split(","):
                        key_part = key_part.strip()
                        if not key_part.isdigit():
                            continue
                        cc_id = int(key_part)
                        if requisition_cost_center_ids and cc_id not in requisition_cost_center_ids:
                            continue
                        line_amounts.setdefault(cc_id, 0.0)
                        line_amounts[cc_id] += share

            if line_amounts and order.requisition_id:
                cost_centers = self.env["account.analytic.account"].sudo().browse(list(line_amounts.keys()))
                cc_map = {cc.id: cc for cc in cost_centers}
                amount_by_cost_center = {}
                for cc_id, amount in line_amounts.items():
                    cc = cc_map.get(cc_id)
                    if not cc:
                        raise ValidationError(_("Invalid cost center found in PO analytic distribution."))
                    amount_by_cost_center[cc_id] = {"cc": cc, "amount": amount}
                order.requisition_id._check_amounts_against_selected_budget(
                    amount_by_cost_center, exception_cls=ValidationError
                )
            elif line_amounts:
                cost_centers = self.env["account.analytic.account"].sudo().browse(list(line_amounts.keys()))
                cc_map = {cc.id: cc for cc in cost_centers}
                for cc_id, amount in line_amounts.items():
                    cc = cc_map.get(cc_id)
                    if not cc:
                        raise ValidationError(_("Invalid cost center found in PO analytic distribution."))
                    if float_compare(
                        cc.budget_left, amount,
                        precision_rounding=order.company_id.currency_id.rounding,
                    ) < 0:
                        raise ValidationError(
                            _("Insufficient budget for cost center %s. Remaining: %s, Required: %s")
                            % (cc.display_name, cc.budget_left, amount)
                        )

    def _get_po_amount_by_budget_cost_center(self):
        """PO amount (untaxed, company currency) by PR cost center, split the
        same way the budget Spent Amount splits it
        (account.analytic.account._get_po_budget_spent_map)."""
        self.ensure_one()
        requisition = self.requisition_id
        cost_centers = requisition.line_ids.mapped("cost_center_id")
        cc_by_id = {cc.id: cc for cc in cost_centers}
        amount_by_cost_center = {}

        def add(cc_id, amount):
            if cc_id in cc_by_id and amount:
                item = amount_by_cost_center.setdefault(cc_id, {"cc": cc_by_id[cc_id], "amount": 0.0})
                item["amount"] += amount

        company_currency = self.company_id.currency_id
        for line in self.order_line.filtered(lambda l: l.product_id and not l.display_type):
            amount = line.price_subtotal or 0.0
            if self.currency_id and company_currency and self.currency_id != company_currency:
                amount = self.currency_id._convert(
                    amount, company_currency, self.company_id,
                    self.date_order or fields.Date.context_today(self),
                )
            distribution = line.analytic_distribution or {}
            if distribution:
                for analytic_key, percentage in distribution.items():
                    try:
                        share = amount * (float(percentage or 0.0) / 100.0)
                    except (TypeError, ValueError):
                        continue
                    for key_part in str(analytic_key).split(","):
                        if key_part.strip().isdigit():
                            add(int(key_part), share)
                continue
            requisition_line_cc = line.custom_requisition_line_id.cost_center_id
            if requisition_line_cc:
                add(requisition_line_cc.id, amount)
            elif len(cost_centers) == 1:
                add(cost_centers.id, amount)
        return amount_by_cost_center

    def _check_po_budget_on_approval(self):
        """Block PO submission or final approval when its amount exceeds the
        remaining budget of the budget selected on its PR. A PO already in
        'pending' state is already included in Spent, so its own amount is
        subtracted from the required delta to avoid double-counting."""
        for order in self:
            requisition = order.requisition_id.sudo()
            if not requisition or not requisition.expense_bucket_id or requisition.pr_type == "budgetary":
                continue
            amount_by_cost_center = order.sudo()._get_po_amount_by_budget_cost_center()
            if amount_by_cost_center:
                reserved = amount_by_cost_center if order.state == "pending" else None
                requisition._check_amounts_against_selected_budget(
                    amount_by_cost_center,
                    exception_cls=ValidationError,
                    reserved_by_cost_center=reserved,
                )

    def _submit_for_po_approval(self):
        # Keep the validation on the canonical transition itself. This method is
        # reached by both the explicit Submit button and the Confirm/resubmit
        # compatibility path, so an incomplete PO must never enter the queue.
        self._require_terms_and_conditions()
        for order in self:
            if order.is_rfq_record:
                raise UserError(_("RFQs cannot be submitted for PO approval. Create/select a Purchase Order first."))
            if not order.order_line:
                raise UserError(_("Please add at least one product line before submitting for approval."))
            missing_tax_lines = order.order_line.filtered(
                lambda line: not line.display_type and not line.taxes_id
            )
            if missing_tax_lines:
                raise ValidationError(_(
                    "Select VAT/Tax on every Purchase Order line before submitting. "
                    "Use an explicit 0%% or Exempt tax where VAT does not apply. Missing on: %s"
                ) % ", ".join(missing_tax_lines.mapped("name")))
            # order._validate_requisition_demand_and_budget()
            order._check_requisition_qty_and_price_limits(enforce_qty_and_price=True)
            order._check_po_budget_on_approval()
            order.write({
                "state": "pending",
                "pe_approved": False,
                "pm_approved": False,
                "od_approved": False,
                "md_approved": False,
                "rejection_reason": False,
            })
            order._schedule_initial_po_approval_activities(
                _("PO %s has been submitted for approval from the beginning.") % order.name
            )
            order.message_post(body=_("Purchase Order submitted for approval from the first approval stage."))
        return True

    def action_submit_for_approval(self):
        for order in self:
            if order.state not in ("draft", "sent"):
                raise UserError(_("Only draft/sent Purchase Orders can be submitted for approval."))
        return self._submit_for_po_approval()

    def _confirm_fully_approved_po(self):
        for order in self:
            if not order.can_confirm_order:
                raise UserError(
                    _("All required approvals must be completed before confirming this Purchase Order."))
            # order._validate_requisition_demand_and_budget()
            order._check_requisition_qty_and_price_limits(enforce_qty_and_price=True)
            order._check_po_budget_on_approval()
            # Re-enter the native purchase confirmation flow so stock pickings/
            # receipts are generated by standard Odoo logic.
            order.write({"state": "draft"})
            super(PurchaseOrder, order).button_confirm()
            order._lock_purchase_order_after_approval()

    def button_confirm(self):
        native_orders = self.env["purchase.order"]
        for order in self:
            if order.state == "pending":
                order._confirm_fully_approved_po()
            elif order.state in ("draft", "sent"):
                order._submit_for_po_approval()
            elif order.state == "rejected":
                raise UserError(_("Reset the rejected Purchase Order to Draft before submitting it again."))
            else:
                native_orders |= order

        if native_orders:
            return super(PurchaseOrder, native_orders).button_confirm()
        return True

    def _lock_purchase_order_after_approval(self):
        for order in self:
            if order.state == "purchase":
                order.button_done()
                order.message_post(body=_("Purchase Order locked automatically after final approval."))

    def _schedule_activity_for_group(self, group_xml_id, summary, note):
        group = self.env.ref(group_xml_id, raise_if_not_found=False)
        if not group:
            return
        for user in group.users.filtered(lambda u: u.active):
            self.activity_schedule(
                "mail.mail_activity_data_todo",
                summary=summary,
                note=note,
                user_id=user.id,
            )
            if user.email:
                self.env["mail.mail"].sudo().create({
                    "email_from": "noreply@petroraq.com",
                    "email_to": user.email,
                    "subject": summary,
                    "body_html": f"<p>{note}</p>",
                }).send()


    def _auto_approve_following_stages_for_user(self, approver_user):
        self.ensure_one()
        if self.state != "pending":
            return

        def _next_stage(order):
            amount = order.subtotal
            if amount <= 10000:
                return None if order.pe_approved else "pe"
            if amount <= 100000:
                if not order.pe_approved:
                    return "pe"
                return None if order.pm_approved else "pm"
            if amount <= 500000:
                if not order.pe_approved:
                    return "pe"
                if not order.pm_approved:
                    return "pm"
                return None if order.od_approved else "od"
            if not order.pe_approved:
                return "pe"
            if not order.pm_approved:
                return "pm"
            if not order.od_approved:
                return "od"
            return None if order.md_approved else "md"

        stage_group = {
            "pe": "pr_custom_purchase.project_engineer",
            "pm": "pr_custom_purchase.project_manager",
            "od": "pr_custom_purchase.operations_director",
            "md": "pr_custom_purchase.managing_director",
        }
        stage_field = {
            "pe": "pe_approved",
            "pm": "pm_approved",
            "od": "od_approved",
            "md": "md_approved",
        }

        while True:
            stage = _next_stage(self)
            if not stage:
                break
            if not approver_user.has_group(stage_group[stage]):
                break
            self.write({stage_field[stage]: True})
            self.message_post(body=_("Auto-approved %(stage)s stage by same approver %(user)s.") % {
                "stage": stage.upper(),
                "user": approver_user.name,
            })

    # main approval logic
    def action_approve(self):
        self.ensure_one()
        amount = self.subtotal
        approved_stage = False

        if amount <= 10000:
            if not self.pe_approved:
                self.write({"pe_approved": True})
                approved_stage = "pe"
                self.message_post(body="Approved by Procurement Manager.")

        elif amount <= 100000:
            if not self.pe_approved:
                self.write({"pe_approved": True})
                approved_stage = "pe"
                self.message_post(body="Approved by Procurement Manager.")
            elif not self.pm_approved:
                self.write({"pm_approved": True})
                approved_stage = "pm"
                self.message_post(body="Approved by Project Manager.")

        elif amount <= 500000:
            if not self.pe_approved:
                self.write({"pe_approved": True})
                approved_stage = "pe"
                self.message_post(body="Approved by Procurement Manager.")
            elif not self.pm_approved:
                self.write({"pm_approved": True})
                approved_stage = "pm"
                self.message_post(body="Approved by Project Manager.")
            elif not self.od_approved:
                self.write({"od_approved": True})
                approved_stage = "od"
                self.message_post(body="Approved by Operations Director.")

        else:  # Above 500k
            if not self.pe_approved:
                self.write({"pe_approved": True})
                approved_stage = "pe"
                self.message_post(body="Approved by Procurement Manager.")
            elif not self.pm_approved:
                self.write({"pm_approved": True})
                approved_stage = "pm"
                self.message_post(body="Approved by Project Manager.")
            elif not self.od_approved:
                self.write({"od_approved": True})
                approved_stage = "od"
                self.message_post(body="Approved by Operations Director.")
            elif not self.md_approved:
                self.write({"md_approved": True})
                approved_stage = "md"
                self.message_post(body="Approved by Managing Director.")

        self._auto_approve_following_stages_for_user(self.env.user)

        if self.state == "pending" and self.can_confirm_order:
            self.button_confirm()
        elif self.state == "pending" and approved_stage:
            self._schedule_next_po_approval_activity(
                _("PO %(po)s approved by %(approver)s. Please review.") % {
                    "po": self.name,
                    "approver": self.env.user.name,
                }
            )

        return self._reload_action()

    def _get_pending_approval_stage(self):
        self.ensure_one()
        if self.state != "pending":
            return False

        amount = self.subtotal
        if amount <= 10000:
            return False if self.pe_approved else "pe"
        if amount <= 100000:
            if not self.pe_approved:
                return "pe"
            return False if self.pm_approved else "pm"
        if amount <= 500000:
            if not self.pe_approved:
                return "pe"
            if not self.pm_approved:
                return "pm"
            return False if self.od_approved else "od"
        if not self.pe_approved:
            return "pe"
        if not self.pm_approved:
            return "pm"
        if not self.od_approved:
            return "od"
        return False if self.md_approved else "md"

    @api.depends(
        "state",
        "subtotal",
        "pe_approved",
        "pm_approved",
        "od_approved",
        "md_approved",
        "rejection_reason",
    )
    def _compute_approval_status(self):
        stage_to_status = {
            "pe": "pending_pe",
            "pm": "pending_pm",
            "od": "pending_od",
            "md": "pending_md",
        }
        for order in self:
            if order.state == "rejected" or (
                order.state == "cancel" and order.rejection_reason
            ):
                order.approval_status = "rejected"
            elif order.state in ("purchase", "done"):
                order.approval_status = "approved"
            elif order.state != "pending":
                order.approval_status = "not_submitted"
            else:
                pending_stage = order._get_pending_approval_stage()
                order.approval_status = stage_to_status.get(pending_stage, "approved")

    # confirm order button visibility
    @api.depends(
        "state",
        "pe_approved",
        "pm_approved",
        "od_approved",
        "md_approved",
        "subtotal",
    )
    def _compute_can_confirm_order(self):
        for order in self:
            if order.state != "pending":
                order.can_confirm_order = False
                continue

            amt = order.subtotal
            if amt <= 10000:
                order.can_confirm_order = order.pe_approved
            elif amt <= 100000:
                order.can_confirm_order = order.pe_approved and order.pm_approved
            elif amt <= 500000:
                order.can_confirm_order = (
                        order.pe_approved and order.pm_approved and order.od_approved
                )
            else:
                order.can_confirm_order = (
                        order.pe_approved
                        and order.pm_approved
                        and order.od_approved
                        and order.md_approved
                )

    @api.depends("state", "subtotal", "pe_approved", "pm_approved", "od_approved", "md_approved")
    def _compute_show_approvals(self):
        """Show only one approval button for the next required stage."""
        user = self.env.user
        for order in self:
            order.show_pe_approved = False
            order.show_pm_approved = False
            order.show_od_approved = False
            order.show_md_approved = False

            if order.state != "pending":
                continue

            amount = order.subtotal
            if amount <= 10000:
                required_stage = "pe"
            elif amount <= 100000:
                required_stage = "pm" if order.pe_approved else "pe"
            elif amount <= 500000:
                if not order.pe_approved:
                    required_stage = "pe"
                elif not order.pm_approved:
                    required_stage = "pm"
                else:
                    required_stage = "od"
            else:
                if not order.pe_approved:
                    required_stage = "pe"
                elif not order.pm_approved:
                    required_stage = "pm"
                elif not order.od_approved:
                    required_stage = "od"
                else:
                    required_stage = "md"

            if required_stage == "pe" and user.has_group("pr_custom_purchase.project_engineer"):
                order.show_pe_approved = True
            elif required_stage == "pm" and user.has_group("pr_custom_purchase.project_manager"):
                order.show_pm_approved = True
            elif required_stage == "od" and user.has_group("pr_custom_purchase.operations_director"):
                order.show_od_approved = True
            elif required_stage == "md" and user.has_group("pr_custom_purchase.managing_director"):
                order.show_md_approved = True

    def _compute_is_current_user_approver(self):
        for order in self:
            order.is_current_user_approver = any([
                order.show_pe_approved,
                order.show_pm_approved,
                order.show_od_approved,
                order.show_md_approved,
            ])

    def _search_is_current_user_approver(self, operator, value):
        if operator not in ("=", "!=") or not isinstance(value, bool):
            raise ValidationError(_("Unsupported search operation for current approver filter."))

        user = self.env.user
        stage_domains = []

        if user.has_group("pr_custom_purchase.project_engineer"):
            stage_domains.append([("pe_approved", "=", False)])
        if user.has_group("pr_custom_purchase.project_manager"):
            stage_domains.append([
                ("subtotal", ">", 10000),
                ("pe_approved", "=", True),
                ("pm_approved", "=", False),
            ])
        if user.has_group("pr_custom_purchase.operations_director"):
            stage_domains.append([
                ("subtotal", ">", 100000),
                ("pe_approved", "=", True),
                ("pm_approved", "=", True),
                ("od_approved", "=", False),
            ])
        if user.has_group("pr_custom_purchase.managing_director"):
            stage_domains.append([
                ("subtotal", ">", 500000),
                ("pe_approved", "=", True),
                ("pm_approved", "=", True),
                ("od_approved", "=", True),
                ("md_approved", "=", False),
            ])

        if stage_domains:
            approval_domain = expression.OR(stage_domains)
            matching_domain = expression.AND([[("state", "=", "pending")], approval_domain])
        else:
            matching_domain = [("id", "=", 0)]

        if (operator == "=" and value) or (operator == "!=" and not value):
            return matching_domain
        return expression.NOT(matching_domain)

    def action_reset_to_draft(self):
        for order in self:
            if order.state == "done":
                raise UserError(_("Locked orders cannot be reset to draft."))

            order.sudo().write({
                "state": "draft",
                "pe_approved": False,
                "pm_approved": False,
                "od_approved": False,
                "md_approved": False,
                "rejection_reason": False,
            })

            order.message_post(body=_(
                "Purchase Order reset to draft and approvals cleared. "
                "Confirm again to resubmit it from the first approval stage."
            ))
        return True

    def button_draft(self):
        custom_orders = self.filtered(
            lambda order: order.state in ("pending", "rejected")
            or order.rejection_reason
            or order.pe_approved
            or order.pm_approved
            or order.od_approved
            or order.md_approved
        )
        native_orders = self - custom_orders
        if custom_orders:
            custom_orders.action_reset_to_draft()
        if native_orders:
            return super(PurchaseOrder, native_orders).button_draft()
        return True

    def action_open_reject_wizard(self):
        self.ensure_one()
        if self.state != "pending":
            raise UserError(_("Only pending Purchase Orders can be rejected."))
        self._compute_show_approvals()
        if not (self.show_pe_approved or self.show_pm_approved or self.show_od_approved or self.show_md_approved):
            raise UserError(_("You can reject only when it is your current approval stage."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Reject Purchase Order"),
            "res_model": "purchase.order.reject.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_purchase_order_id": self.id,
            },
        }

    def action_reject(self, reason=False):
        reason = (reason or self.env.context.get("reject_reason") or "").strip()
        if not reason:
            raise UserError(_("Please provide reason for rejection."))

        for order in self:
            if order.state != "pending":
                raise UserError(_("Only pending Purchase Orders can be rejected."))
            if not order.requisition_id and not order.origin:
                raise UserError(_("This Purchase Order has no source Purchase Requisition."))

            rejecting_user = self.env.user
            order.write({
                "rejection_reason": reason,
                "state": "rejected",
            })
            order.message_post(
                body=_("Purchase Order rejected by %s.<br/>Reason: %s")
                % (rejecting_user.name, reason)
            )
            _logger.info(
                "Rejecting PO %s with origin: %s by %s",
                order.name,
                order.origin,
                rejecting_user.name,
            )

            parent_rfq = order.source_rfq_id or self.env["purchase.order"].search(
                [("name", "=", order.origin)], limit=1
            )
            pr_record = order.requisition_id or parent_rfq.requisition_id
            if not pr_record:
                pr_name = order.origin or parent_rfq.origin
                pr_record = self.env["purchase.requisition"].search(
                    [("name", "=", pr_name)], limit=1
                )
            if not pr_record:
                _logger.warning(
                    "No Purchase Requisition found for rejected PO %s (source: %s)",
                    order.name,
                    order.origin,
                )
                continue

            if not pr_record.supervisor_partner_id:
                _logger.warning("PR %s has no supervisor_partner_id.", pr_record.name)
                continue

            try:
                supervisor_id_int = int(pr_record.supervisor_partner_id)
            except ValueError:
                _logger.error(
                    "Supervisor Partner ID in PR %s is not a valid integer: %s",
                    pr_record.name,
                    pr_record.supervisor_partner_id,
                )
                continue

            supervisor_partner = self.env["res.partner"].browse(supervisor_id_int)
            if supervisor_partner.exists():
                self.env["mail.activity"].create(
                    {
                        "res_model_id": self.env["ir.model"]._get_id("purchase.order"),
                        "res_id": order.id,
                        "activity_type_id": self.env.ref(
                            "mail.mail_activity_data_todo"
                        ).id,
                        "user_id": (
                            supervisor_partner.user_ids[:1].id
                            if supervisor_partner.user_ids
                            else False
                        ),
                        "note": _("Purchase Order %s was rejected by %s.<br/>Reason: %s")
                                % (order.name, rejecting_user.name, reason),
                    }
                )

                if supervisor_partner.email:
                    mail_values = {
                        "email_from": "noreply@petroraq.com",
                        "subject": _("Purchase Order %s Rejected") % order.name,
                        "body_html": _(
                            "<p>Hello %s,</p>"
                            "<p>The Purchase Order <b>%s</b> has been rejected by <b>%s</b>.</p>"
                            "<p><b>Reason:</b> %s</p>"
                            "<p>Regards,<br/>%s</p>"
                        )
                                     % (
                                         supervisor_partner.name,
                                         order.name,
                                         rejecting_user.name,
                                         reason,
                                         rejecting_user.company_id.name,
                                     ),
                        "email_to": supervisor_partner.email,
                    }
                    self.env["mail.mail"].create(mail_values).send()

    # PO send by Email in RFQ
    def action_rfq_send(self):
        """Override to include all vendors (partner_id + vendor_ids) in email wizard."""
        self.ensure_one()
        res = super(PurchaseOrder, self).action_rfq_send()

        # Collect all vendors: partner_id + vendor_ids
        all_vendors = self.vendor_ids.ids
        if self.partner_id:
            if self.partner_id.id not in all_vendors:
                all_vendors = [self.partner_id.id] + all_vendors

        # Update wizard context with all vendors
        if res and isinstance(res, dict):
            ctx = res.get("context", {})
            ctx.update({"default_partner_ids": all_vendors})
            res["context"] = ctx

        return res

    def unlink(self):
        requisitions = self.mapped("requisition_id")
        pr_names = [name for name in set(self.mapped("pr_name") + self.mapped("origin")) if name]
        if pr_names:
            requisitions |= self.env["purchase.requisition"].sudo().search([("name", "in", pr_names)])
        res = super(PurchaseOrder, self).unlink()

        for pr in requisitions.exists():
            previous_status = pr.status
            pr.sudo()._sync_status_from_orders()
            if pr.status == "pr" and previous_status != "pr":
                pr.message_post(body=_("PO deleted, status reverted to PR."))

        return res

    # def action_confirm(self):
    #     """Custom confirm: set state from pending → purchase"""
    #     for order in self:
    #         if order.state == "pending":
    #             order.state = "purchase"
    #         # Find the group
    #         group = self.env.ref("pr_custom_purchase.inventory_data_entry", raise_if_not_found=False)
    #         if group and group.users:
    #             for user in group.users.filtered(lambda u: u.active):
    #                 order.activity_schedule(
    #                     'mail.mail_activity_data_todo',  # Default TODO activity
    #                     user_id=user.id,
    #                     summary="Purchase Order Approved",
    #                     note=f"Purchase Order {order.name} has been approved."
    #                 )
    #     return True

    # def action_confirm(self):
    #     """Custom confirm: set state from pending → purchase + create/update product & update stock (Odoo 17)."""
    #     for order in self:
    #         # --- existing logic: move to purchase & schedule activities ---
    #         if order.state == "pending":
    #             order.state = "purchase"
    #         # Find the group
    #         group = self.env.ref("pr_custom_purchase.inventory_data_entry", raise_if_not_found=False)
    #         if group and group.users:
    #             for user in group.users.filtered(lambda u: u.active):
    #                 order.activity_schedule(
    #                     'mail.mail_activity_data_todo',  # Default TODO activity
    #                     user_id=user.id,
    #                     summary="Purchase Order Approved",
    #                     note=f"Purchase Order {order.name} has been approved."
    #                 )

    #         # --- gather lines to process ---
    #         if hasattr(order, "custom_line_ids") and order.custom_line_ids:
    #             lines = order.custom_line_ids
    #         else:
    #             lines = order.order_line

    #         aggregated = {}  # { product_name: { 'qty': total_qty, 'unit': custom_unit_record, 'sample_line': line } }
    #         for line in lines:
    #             # find a product name
    #             product_name = False
    #             for attr in ("name", "description", "product_name", "default_code"):
    #                 if getattr(line, attr, False):
    #                     product_name = getattr(line, attr)
    #                     break
    #             if not product_name and getattr(line, "product_id", False):
    #                 product_name = getattr(line.product_id, "name", False)

    #             # quantity
    #             qty = 0.0
    #             for qattr in ("quantity", "product_qty", "product_uom_qty", "qty"):
    #                 val = getattr(line, qattr, False)
    #                 if val:
    #                     try:
    #                         qty = float(val)
    #                         break
    #                     except Exception:
    #                         qty = 0.0

    #             custom_unit = getattr(line, "unit", False)

    #             if not product_name or qty <= 0:
    #                 continue

    #             key = str(product_name).strip()
    #             if key not in aggregated:
    #                 aggregated[key] = {"qty": qty, "unit": custom_unit, "sample_line": line}
    #             else:
    #                 aggregated[key]["qty"] += qty

    #         if not aggregated:
    #             continue

    #         env = self.env

    #         def _get_or_create_uom_from_custom_unit(cu):
    #             """Find or create a uom.uom matching custom.unit"""
    #             try:
    #                 if not cu:
    #                     return env.ref("uom.product_uom_unit")
    #                 name = cu.name if hasattr(cu, "name") else str(cu)
    #                 uom = env["uom.uom"].sudo().search([("name", "=", name)], limit=1)
    #                 if uom:
    #                     return uom
    #                 default_uom = env.ref("uom.product_uom_unit")
    #                 uom_vals = {
    #                     "name": name,
    #                     "category_id": default_uom.category_id.id,
    #                 }
    #                 return env["uom.uom"].sudo().create(uom_vals)
    #             except Exception:
    #                 return env.ref("uom.product_uom_unit")

    #         # decide stock location
    #         stock_location = env.ref("stock.stock_location_stock", raise_if_not_found=False)
    #         if not stock_location:
    #             stock_location = env["stock.location"].sudo().search([("usage", "=", "internal")], limit=1)
    #         if not stock_location:
    #             continue  # no internal stock location, skip

    #         # --- process each aggregated product ---
    #         for prod_name, info in aggregated.items():
    #             qty = info["qty"]
    #             custom_unit = info["unit"]

    #             # find or create product.template
    #             product_tmpl = env["product.template"].sudo().search([("name", "=", prod_name)], limit=1)
    #             if not product_tmpl:
    #                 uom = _get_or_create_uom_from_custom_unit(custom_unit)
    #                 try:
    #                     categ = env.ref("product.product_category_all")
    #                 except Exception:
    #                     categ = env["product.category"].sudo().search([], limit=1)

    #                 tmpl_vals = {
    #                     "name": prod_name,
    #                     "type": "product",  # storable product
    #                     "uom_id": uom.id if uom else env.ref("uom.product_uom_unit").id,
    #                     "uom_po_id": uom.id if uom else env.ref("uom.product_uom_unit").id,
    #                     "categ_id": categ.id if categ else False,
    #                     "list_price": info["sample_line"].price_unit or 0.0,
    #                     "standard_price": info["sample_line"].price_unit or 0.0,
    #                 }
    #                 product_tmpl = env["product.template"].sudo().create(tmpl_vals)

    #             product = product_tmpl.product_variant_id

    #             # update/create stock.quant
    #             quant = env["stock.quant"].sudo().search([
    #                 ("product_id", "=", product.id),
    #                 ("location_id", "=", stock_location.id),
    #             ], limit=1)

    #             if quant:
    #                 # quant.quantity += qty
    #                  quant.sudo().write({"quantity": quant.quantity + qty})
    #             else:
    #                 env["stock.quant"].sudo().create({
    #                     "product_id": product.id,
    #                     "location_id": stock_location.id,
    #                     "quantity": qty,
    #                 })

    #     return True
    def action_confirm(self):
        """Compatibility wrapper for buttons calling action_confirm on purchase orders."""
        return self.button_confirm()

    def _create_and_validate_receipt_from_custom_lines(self):
        """Deprecated custom receipt flow."""
        return True

    def create_grn_ses(self):
        raise UserError(_("GRN/SES custom flow is disabled. Use standard receipts and vendor bills."))

    @api.depends("state", "subtotal", "grand_total")
    def _compute_display_total(self):
        for order in self:
            if order.state in ("purchase", "done"):
                order.display_total = order.grand_total
            else:
                order.display_total = order.subtotal

    @api.depends("order_line.product_id.type")
    def _compute_grn_ses_button_type(self):
        for order in self:
            order.grn_ses_button_type = False


class PurchaseOrderRejectWizard(models.TransientModel):
    _name = "purchase.order.reject.wizard"
    _description = "Purchase Order Reject Wizard"

    purchase_order_id = fields.Many2one("purchase.order", required=True, readonly=True)
    reason = fields.Text(string="Reason", required=True)

    def action_confirm_reject(self):
        self.ensure_one()
        self.purchase_order_id.action_reject(reason=self.reason)
        return {"type": "ir.actions.act_window_close"}

import re

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import format_amount, html_escape
from odoo.tools.float_utils import float_compare, float_round

SECTION_TYPES = [
    ("material", "Material"),
    ("labor", "Labor"),
    ("equipment", "Equipment"),
    ("subcontract", "Sub Contract / TPS"),
]


class PetroraqEstimation(models.Model):
    _name = "petroraq.estimation"
    _description = "Estimation"
    _inherit = ["mail.thread", "mail.activity.mixin", "base.revision"]

    current_revision_id = fields.Many2one(
        comodel_name="petroraq.estimation",
        string="Current revision",
        readonly=True,
        copy=True,
    )
    old_revision_ids = fields.One2many(
        comodel_name="petroraq.estimation",
        inverse_name="current_revision_id",
        string="Old revisions",
        readonly=True,
        domain=["|", ("active", "=", False), ("active", "=", True)],
        context={"active_test": False},
    )

    _sql_constraints = [
        (
            "revision_unique",
            "unique(unrevisioned_name, revision_number, company_id)",
            "Estimation Reference and revision must be unique per Company.",
        )
    ]

    approval_state = fields.Selection(
        [
            ("draft", "Draft"),
            ("to_manager", "Manager Approve"),
            ("to_md", "MD Approve"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
        ],
        default="draft",
        tracking=True,
        copy=False,
    )
    approval_comment = fields.Text("Approval Comment", tracking=True)
    show_reject_button = fields.Boolean(compute="_compute_show_reject_button")

    name = fields.Char(
        string="Estimation",
        required=True,
        copy=False,
        readonly=True,
        default=lambda self: _("New"),
    )
    partner_id = fields.Many2one("res.partner", string="Customer", required=True, tracking=True)
    date = fields.Date(string="Date", default=fields.Date.context_today, tracking=True)
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
    )
    currency_id = fields.Many2one(
        "res.currency",
        string="Currency",
        related="company_id.currency_id",
        store=True,
        readonly=True,
    )
    line_ids = fields.One2many(
        "petroraq.estimation.line",
        "estimation_id",
        string="Estimation Lines",
    )
    display_line_ids = fields.One2many(
        "petroraq.estimation.display.line",
        "estimation_id",
        string="Estimation Display Lines",
        readonly=True,
        copy=False,
    )

    material_line_ids = fields.One2many(
        "petroraq.estimation.line",
        "estimation_id",
        string="Material Lines",
        domain=[("section_type", "=", "material")],
    )
    labor_line_ids = fields.One2many(
        "petroraq.estimation.line",
        "estimation_id",
        string="Labor Lines",
        domain=[("section_type", "=", "labor")],
    )
    equipment_line_ids = fields.One2many(
        "petroraq.estimation.line",
        "estimation_id",
        string="Equipment Lines",
        domain=[("section_type", "=", "equipment")],
    )
    subcontract_line_ids = fields.One2many(
        "petroraq.estimation.line",
        "estimation_id",
        string="Sub Contract / TPS Lines",
        domain=[("section_type", "=", "subcontract")],
    )

    sale_order_id = fields.Many2one("sale.order", string="Quotation", readonly=True, copy=False)
    sale_order_state = fields.Selection(
        related="sale_order_id.state",
        string="Quotation Status",
        readonly=True,
    )
    quotation_approval_state = fields.Selection(
        related="sale_order_id.approval_state",
        string="Quotation Approval Status",
        readonly=True,
    )
    is_locked_for_edit = fields.Boolean(
        compute="_compute_is_locked_for_edit",
        string="Locked For Edit",
    )
    work_order_id = fields.Many2one("pr.work.order", string="Work Order", readonly=True, copy=False)
    sync_work_order_id = fields.Many2one(
        "pr.work.order",
        string="Work Order To Sync",
        compute="_compute_sync_work_order_id",
    )
    sale_order_count = fields.Integer(string="Quotations", compute="_compute_linked_document_counts")
    work_order_count = fields.Integer(string="Work Orders", compute="_compute_linked_document_counts")
    has_previous_quotation = fields.Boolean(
        string="Has Previous Quotation",
        compute="_compute_has_previous_quotation",
    )
    has_previous_work_order = fields.Boolean(
        string="Has Previous Work Order",
        compute="_compute_has_previous_work_order",
    )

    material_total = fields.Monetary(
        string="Material Total",
        compute="_compute_totals",
        currency_field="currency_id",
        store=False,
    )
    labor_total = fields.Monetary(
        string="Labor Total",
        compute="_compute_totals",
        currency_field="currency_id",
        store=False,
    )
    equipment_total = fields.Monetary(
        string="Equipment Total",
        compute="_compute_totals",
        currency_field="currency_id",
        store=False,
    )
    subcontract_total = fields.Monetary(
        string="Sub Contract / TPS Total",
        compute="_compute_totals",
        currency_field="currency_id",
        store=False,
    )
    total_amount = fields.Monetary(
        string="Total",
        compute="_compute_totals",
        currency_field="currency_id",
        store=False,
    )
    overhead_percent = fields.Float(
        string="Over Head (%)",
        default=0.0,
        digits=(16, 2),

    )
    risk_percent = fields.Float(
        string="Risk (%)",
        default=0.0,
        digits=(16, 2),
    )
    profit_percent = fields.Float(
        string="Profit (%)",
        default=0.0,
        digits=(16, 2),
    )
    overhead_amount = fields.Monetary(
        string="Over Head Amount",
        compute="_compute_totals",
        currency_field="currency_id",
        store=False,
    )
    risk_amount = fields.Monetary(
        string="Risk Amount",
        compute="_compute_totals",
        currency_field="currency_id",
        store=False,
    )
    buffer_total_amount = fields.Monetary(
        string="Computed Total Amount",
        compute="_compute_totals",
        currency_field="currency_id",
        store=False,
        help="Total amount including overhead and risk (no profit).",
    )
    profit_amount = fields.Monetary(
        string="Profit Amount",
        compute="_compute_totals",
        currency_field="currency_id",
        store=False,
    )
    total_with_profit = fields.Monetary(
        string="Total With Profit",
        compute="_compute_totals",
        currency_field="currency_id",
        store=False,
    )

    @api.model
    def create(self, vals):
        if vals.get("name", _("New")) == _("New"):
            vals["name"] = self.env["ir.sequence"].next_by_code("petroraq.estimation") or _("New")
        return super().create(vals)

    def copy(self, default=None):
        default = dict(default or {})
        if "line_ids" not in default:
            line_vals = []
            for line in self.line_ids:
                data = line.copy_data()[0]
                data.pop("estimation_id", None)
                line_vals.append((0, 0, data))
            default["line_ids"] = line_vals
        return super().copy(default)

    def _ensure_unlocked(self):
        if self.env.context.get("allow_estimation_write"):
            return
        locked = self.filtered("is_locked_for_edit")
        if locked:
            raise UserError(_("This estimation is locked because a quotation has been created."))

    @api.depends("sale_order_id", "sale_order_id.approval_state")
    def _compute_is_locked_for_edit(self):
        locked_states = {"to_manager", "to_md", "approved"}
        for record in self:
            record.is_locked_for_edit = bool(
                record.sale_order_id and record.sale_order_id.approval_state in locked_states
            )

    @api.depends("work_order_id", "sale_order_id.work_order_id")
    def _compute_sync_work_order_id(self):
        for record in self:
            record.sync_work_order_id = record.work_order_id or record.sale_order_id.work_order_id

    @api.depends("sale_order_id", "work_order_id")
    def _compute_linked_document_counts(self):
        for record in self:
            record.sale_order_count = 1 if record.sale_order_id else 0
            record.work_order_count = 1 if record.work_order_id else 0

    @api.depends("old_revision_ids.sale_order_id")
    def _compute_has_previous_quotation(self):
        for record in self:
            record.has_previous_quotation = bool(record._get_previous_revision_sale_order())

    @api.depends(
        "old_revision_ids.work_order_id",
        "old_revision_ids.sale_order_id.work_order_id",
        "sale_order_id.old_revision_ids.work_order_id",
    )
    def _compute_has_previous_work_order(self):
        for record in self:
            record.has_previous_work_order = bool(record._get_previous_revision_work_order())

    def write(self, vals):
        self._ensure_unlocked()
        return super().write(vals)

    def unlink(self):
        self._ensure_unlocked()
        return super().unlink()

    @api.depends_context("uid")
    @api.depends("approval_state")
    def _compute_show_reject_button(self):
        user = self.env.user
        for record in self:
            record.show_reject_button = (
                    (record.approval_state == "to_manager" and user.has_group(
                        "petroraq_sale_workflow.group_sale_approval_manager"))
                    or
                    (record.approval_state == "to_md" and user.has_group(
                        "petroraq_sale_workflow.group_sale_approval_md"))
            )

    @api.onchange("partner_id")
    def _onchange_partner_company(self):
        for record in self:
            if record.partner_id.company_id and record.partner_id.company_id != record.company_id:
                record.company_id = record.partner_id.company_id

    @api.depends(
        "line_ids.subtotal",
        "line_ids.section_type",
        "overhead_percent",
        "risk_percent",
        "profit_percent",
        "currency_id",
        "company_id.currency_id",
    )
    def _compute_totals(self):
        for record in self:
            currency = record.currency_id or record.company_id.currency_id
            material_total = sum(record.line_ids.filtered(lambda l: l.section_type == "material").mapped("subtotal"))
            labor_total = sum(record.line_ids.filtered(lambda l: l.section_type == "labor").mapped("subtotal"))
            equipment_total = sum(record.line_ids.filtered(lambda l: l.section_type == "equipment").mapped("subtotal"))
            subcontract_total = sum(record.line_ids.filtered(lambda l: l.section_type == "subcontract").mapped("subtotal"))
            if currency:
                material_total = currency.round(material_total)
                labor_total = currency.round(labor_total)
                equipment_total = currency.round(equipment_total)
                subcontract_total = currency.round(subcontract_total)

            record.material_total = material_total
            record.labor_total = labor_total
            record.equipment_total = equipment_total
            record.subcontract_total = subcontract_total

            base_total = material_total + labor_total + equipment_total + subcontract_total
            overhead_amount = base_total * (record.overhead_percent or 0.0) / 100.0
            risk_amount = base_total * (record.risk_percent or 0.0) / 100.0
            if currency:
                base_total = currency.round(base_total)
                overhead_amount = currency.round(overhead_amount)
                risk_amount = currency.round(risk_amount)

            buffer_total = base_total + overhead_amount + risk_amount
            profit_amount = buffer_total * (record.profit_percent or 0.0) / 100.0
            if currency:
                buffer_total = currency.round(buffer_total)
                profit_amount = currency.round(profit_amount)

            record.total_amount = base_total
            record.overhead_amount = overhead_amount
            record.risk_amount = risk_amount
            record.buffer_total_amount = buffer_total
            record.profit_amount = profit_amount
            total_with_profit = buffer_total + profit_amount
            record.total_with_profit = currency.round(total_with_profit) if currency else total_with_profit

    @api.onchange("overhead_percent", "risk_percent", "profit_percent")
    def _onchange_percent_validation(self):
        for field in ("overhead_percent", "risk_percent", "profit_percent"):
            value = self[field]
            if value < 0:
                raise UserError(_("Percentage cannot be negative."))
            if value > 100:
                raise UserError(_("Percentage cannot exceed 100%."))

    @api.constrains("overhead_percent", "risk_percent", "profit_percent")
    def _check_percentages(self):
        for record in self:
            for field_name in ("overhead_percent", "risk_percent", "profit_percent"):
                value = record[field_name]
                if value < 0:
                    raise ValidationError(_("Percentage cannot be negative."))
                if value > 100:
                    raise ValidationError(_("Percentage cannot exceed 100%."))

    def action_create_sale_order(self):
        self.ensure_one()
        order = self._ensure_sale_order()
        return {
            "type": "ir.actions.act_window",
            "name": _("Quotation"),
            "res_model": "sale.order",
            "res_id": order.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_view_revisions(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Estimations"),
            "res_model": "petroraq.estimation",
            "view_mode": "tree,form",
            "domain": ["|", ("active", "=", False), ("active", "=", True)],
            "context": {
                "active_test": 0,
                "search_default_current_revision_id": self.id,
                "default_current_revision_id": self.id,
            },
            "target": "current",
        }

    def _get_new_rev_data(self, new_rev_number):
        """Use the same revision label style as the linked Quotation: EST/2026/0061-R1, ..."""
        self.ensure_one()
        base_name = self.unrevisioned_name or self.name
        base_name = re.sub(r"-R\d+$", "", base_name)
        est_records = self.with_context(active_test=False).search(
            [
                "|",
                ("name", "=like", f"{base_name}%"),
                ("unrevisioned_name", "=", base_name),
                ("company_id", "=", self.company_id.id),
            ],
        )
        existing_revs = [0]
        for rec in est_records:
            if rec.name == base_name:
                existing_revs.append(0)
            else:
                match = re.search(r"-R(\d+)$", rec.name or "")
                if match:
                    existing_revs.append(int(match.group(1)))
                elif rec.revision_number and rec.unrevisioned_name == base_name:
                    existing_revs.append(rec.revision_number)

        next_revision = max(new_rev_number, max(existing_revs) + 1)
        vals = super()._get_new_rev_data(next_revision)
        vals["name"] = "%s-R%d" % (base_name, next_revision)
        vals["unrevisioned_name"] = base_name
        return vals

    def create_revision(self):
        return super(PetroraqEstimation, self.with_context(allow_estimation_write=True)).create_revision()

    def copy_revision_with_context(self):
        # Block revising the Estimation itself as early as possible if its
        # linked Sales Order already has active (non-draft) invoices or
        # deliveries - the same rule enforced further down the chain when the
        # Quotation/SO revision is actually created.
        if self.sale_order_id:
            self.sale_order_id._check_can_be_revised()
            self.sale_order_id._cancel_draft_work_orders()
        return super(
            PetroraqEstimation, self.with_context(allow_estimation_write=True)
        ).copy_revision_with_context()

    def _ensure_sale_order(self):
        self.ensure_one()
        if not self.partner_id:
            raise UserError(_("Please set a customer before creating a quotation."))
        if self.sale_order_id:
            return self.sale_order_id

        term = self.env.ref("petroraq_sale_workflow.payment_term_immediate", raise_if_not_found=False)
        company = self.company_id
        if self.partner_id.company_id:
            company = self.partner_id.company_id
        partner = self.partner_id.with_company(company)
        addresses = partner.address_get(["invoice", "delivery"])
        order_vals = self._prepare_sale_order_vals(company, addresses, term)
        previous_order = self._get_previous_revision_sale_order()
        if previous_order:
            previous_order._cancel_draft_work_orders()
            if previous_order.state in ("sale", "done"):
                previous_order._check_can_be_revised()
                # The previous order is already a confirmed Sales Order.
                # Keep the confirmed SO active, but create a draft quotation revision
                # for this estimation revision so it can go through normal review.
                base_sq_name = False
                if previous_order.unrevisioned_name and "-SQ-" in previous_order.unrevisioned_name:
                    base_sq_name = re.sub(r"-R\d+$", "", previous_order.unrevisioned_name)
                elif previous_order.origin:
                    sq_matches = re.findall(r"[A-Za-z0-9_-]*-SQ-[A-Za-z0-9_]+", previous_order.origin)
                    if sq_matches:
                        base_sq_name = re.sub(r"-R\d+$", "", sq_matches[0])
                if not base_sq_name:
                    base_sq_name = re.sub(r"-R\d+$", "", previous_order.name.replace("-SO-", "-SQ-"))

                # The draft quotation revision must be numbered to match the SO
                # revision it will become on confirm (previous_order.revision_number
                # + 1). Searching for prior draft rows still named "-SQ-..." does
                # NOT work here: confirming a quotation renames that same row in
                # place into an "-SO-..." name (see _prepare_confirmed_so_data),
                # so no "-SQ-" row ever survives past its own confirmation - a
                # name-based search would always find zero and reset to R1.
                next_sq_rev = (previous_order.revision_number or 0) + 1
                existing_sq = self.env["sale.order"].with_context(active_test=False).search([
                    ("unrevisioned_name", "=", base_sq_name),
                    ("company_id", "=", company.id),
                ], order="revision_number desc", limit=1)
                if existing_sq and (existing_sq.revision_number or 0) >= next_sq_rev:
                    next_sq_rev = existing_sq.revision_number + 1
                new_sq_name = "%s-R%d" % (base_sq_name, next_sq_rev)

                quotation_vals = dict(
                    order_vals,
                    name=new_sq_name,
                    unrevisioned_name=base_sq_name,
                    revision_number=next_sq_rev,
                    state="draft",
                    approval_state="draft",
                    confirmation_approval_state="not_requested",
                    order_line=[(5, 0, 0)],
                    overhead_percent=0.0,
                    risk_percent=0.0,
                    profit_percent=0.0,
                    old_revision_ids=[(4, previous_order.id)],
                    work_order_id=False,
                )
                if "project_attachment_ids" in previous_order._fields and previous_order.project_attachment_ids:
                    quotation_vals["project_attachment_ids"] = [(6, 0, previous_order.project_attachment_ids.ids)]
                if previous_order.payment_term_id:
                    quotation_vals["payment_term_id"] = previous_order.payment_term_id.id
                if previous_order.po_number:
                    quotation_vals["po_number"] = previous_order.po_number
                if previous_order.po_date:
                    quotation_vals["po_date"] = previous_order.po_date
                if previous_order.note:
                    quotation_vals["note"] = previous_order.note
                order = self.env["sale.order"].with_company(company).with_context(
                    preserve_quotation_revision_name=True
                ).create(quotation_vals)
                if "customer_po_attachment_ids" in previous_order._fields and previous_order.customer_po_attachment_ids:
                    cloned_po = [
                        att.sudo().copy({"res_model": "sale.order", "res_id": order.id}).id
                        for att in previous_order.customer_po_attachment_ids
                    ]
                    order.sudo().with_context(skip_confirmation_approval_reset=True).write({
                        "customer_po_attachment_ids": [(6, 0, cloned_po)],
                    })
            else:
                order = previous_order.with_company(company).with_context(
                    revision_from_estimation=True
                ).copy_revision_with_context()
                # A quotation revision is deliberately opened as a clean draft.
                # The user can selectively populate it from the revised estimation
                # with the dedicated "Get Products From Estimation" action.
                order.write(dict(
                    order_vals,
                    order_line=[(5, 0, 0)],
                    overhead_percent=0.0,
                    risk_percent=0.0,
                    profit_percent=0.0,
                    work_order_id=False,
                ))
        else:
            order = self.env["sale.order"].with_company(company).create(order_vals)

        self.with_context(allow_estimation_write=True).sale_order_id = order.id
        # if not previous_order:
        #     order.action_sync_products_from_estimation()
        #     precision_cost = self.env["decimal.precision"].precision_get("Product Price")
        #     if float_compare(
        #         float_round(order.amount_untaxed or 0.0, precision_digits=precision_cost),
        #         float_round(self.total_with_profit or 0.0, precision_digits=precision_cost),
        #         precision_digits=precision_cost,
        #     ) != 0:
        #         raise ValidationError(_(
        #             "The quotation total must match the estimation total."
        #         ))
        if previous_order:
            order.message_post(body=_(
                "Empty quotation revision %(quotation)s was created from estimation revision %(estimation)s."
            ) % {"quotation": order.name, "estimation": self.name})
            self.message_post(body=_(
                "Empty revised quotation %s was generated. Products can be imported when required."
            ) % order.name)
            if previous_order.state in ("sale", "done"):
                previous_order.message_post(body=_(
                    "Quotation revision %(quotation)s was initiated from estimation revision %(estimation)s."
                ) % {"quotation": order.name, "estimation": self.name})
        return order

    def _prepare_sale_order_vals(self, company, addresses, term):
        order_vals = {
            "partner_id": self.partner_id.id,
            "company_id": company.id,
            "currency_id": company.currency_id.id,
            "inquiry_type": "construction",
            "payment_term_id": term.id if term else False,
            "partner_invoice_id": addresses.get("invoice"),
            "partner_shipping_id": addresses.get("delivery"),
            "estimation_id": self.id,
        }
        if "order_inquiry_id" in self._fields and self.order_inquiry_id:
            order_vals["order_inquiry_id"] = self.order_inquiry_id.id
        return order_vals

    def _get_previous_revision_sale_order(self):
        self.ensure_one()
        revisions = self.with_context(active_test=False).old_revision_ids.filtered("sale_order_id")
        if not revisions:
            return False
        previous_revision = revisions.sorted(
            key=lambda r: (r.revision_number or 0, r.id)
        )[-1]
        return previous_revision.sale_order_id

    def _get_previous_revision_work_order(self):
        self.ensure_one()
        est_revs = self.env["petroraq.estimation"].with_context(active_test=False).search([
            ("current_revision_id", "=", self.id),
        ])
        work_orders = est_revs.mapped("work_order_id") | est_revs.mapped("sale_order_id.work_order_id")
        so_ids = set(est_revs.mapped("sale_order_id").ids)
        if self.sale_order_id:
            so_revs = self.env["sale.order"].with_context(active_test=False).search([
                ("current_revision_id", "=", self.sale_order_id.id),
            ])
            work_orders |= so_revs.mapped("work_order_id")
            so_ids.add(self.sale_order_id.id)
            so_ids.update(so_revs.ids)
        if so_ids:
            work_orders |= self.env["pr.work.order"].sudo().search([
                ("sale_order_id", "in", list(so_ids)),
            ])
        if not work_orders:
            return False
        return work_orders.sorted(key=lambda w: (w.revision_number or 0, w.id))[-1]

    def _prepare_work_order_boq_lines(self, work_order):
        precision_qty = self.env["decimal.precision"].precision_get("Product Unit of Measure")
        precision_cost = self.env["decimal.precision"].precision_get("Product Price")
        section_map = {
            "material": _("Material"),
            "labor": _("Labor"),
            "equipment": _("Equipment"),
            "subcontract": _("Sub Contract / TPS"),
        }
        lines = []
        estimation_lines = self.line_ids.sorted(lambda l: (l.section_type or "", l.id))
        for section_type in SECTION_TYPES:
            section_lines = estimation_lines.filtered(lambda l: l.section_type == section_type[0])
            if not section_lines:
                continue
            section_name = section_map.get(section_type[0], section_type[1])
            lines.append({
                "work_order_id": work_order.id,
                "display_type": "line_section",
                "name": section_name,
                "section_name": section_name,
            })
            for line in section_lines:
                if not line.product_id:
                    lines.append({
                        "work_order_id": work_order.id,
                        "display_type": "line_note",
                        "name": line.name or section_name,
                        "section_name": section_name,
                    })
                    continue
                qty = line.quantity_hours if line.section_type in ("labor", "equipment") else (line.quantity or 0.0)
                qty = float_round(qty, precision_digits=precision_qty)
                unit_cost = float_round(line.unit_cost or 0.0, precision_digits=precision_cost)
                uom = line.uom_id or line.product_id.uom_id
                lines.append({
                    "work_order_id": work_order.id,
                    "display_type": "product",
                    "name": line.name or (line.product_id.display_name if line.product_id else section_name),
                    "product_id": line.product_id.id,
                    "uom_id": uom.id if uom else False,
                    "qty": qty,
                    "unit_cost": unit_cost,
                    "section_name": section_name,
                    "estimation_line_id": line.id,
                    "sale_order_line_id": False,
                })
        return lines

    def _rebuild_display_lines(self):
        section_map = {
            "material": _("Material"),
            "labor": _("Labor"),
            "equipment": _("Equipment"),
            "subcontract": _("Sub Contract / TPS"),
        }
        DisplayLine = self.env["petroraq.estimation.display.line"]
        for estimation in self:
            estimation.display_line_ids.unlink()
            sequence = 1
            estimation_lines = estimation.line_ids.sorted(lambda l: (l.section_type or "", l.id))
            for section_type, section_label in SECTION_TYPES:
                section_lines = estimation_lines.filtered(lambda l: l.section_type == section_type)
                if not section_lines:
                    continue
                section_name = section_map.get(section_type, section_label)
                DisplayLine.create({
                    "estimation_id": estimation.id,
                    "display_type": "line_section",
                    "name": section_name,
                    "sequence": sequence,
                    "section_type": section_type,
                })
                sequence += 1
                for line in section_lines:
                    display_vals = {
                        "estimation_id": estimation.id,
                        "display_type": False,
                        "name": line.name
                                or (line.product_id.display_name if line.product_id else section_name),
                        "product_id": line.product_id.id if line.product_id else False,
                        "uom_id": line.uom_id.id if line.uom_id else False,
                        "quantity": line.quantity or 0.0,
                        "quantity_hours": line.quantity_hours or 0.0,
                        "unit_cost": line.unit_cost or 0.0,
                        "sequence": sequence,
                        "section_type": section_type,
                    }
                    if not line.product_id:
                        display_vals["display_type"] = "line_note"
                    DisplayLine.create(display_vals)
                    sequence += 1

    def action_create_work_order(self):
        self.ensure_one()
        if self.work_order_id and self.work_order_id.state != "cancel":
            return {
                "type": "ir.actions.act_window",
                "name": _("Work Order"),
                "res_model": "pr.work.order",
                "res_id": self.work_order_id.id,
                "view_mode": "form",
                "target": "current",
            }
        order = self._ensure_sale_order()
        if order.state != "sale":
            raise UserError(_("You can only create a work order after the quotation is confirmed."))

        if order.work_order_id and order.work_order_id.state != "cancel":
            self.with_context(allow_estimation_write=True).work_order_id = order.work_order_id.id
            return {
                "type": "ir.actions.act_window",
                "name": _("Work Order"),
                "res_model": "pr.work.order",
                "res_id": order.work_order_id.id,
                "view_mode": "form",
                "target": "current",
            }

        Project = self.env["project.project"]
        WorkOrder = self.env["pr.work.order"]

        project = order.project_id
        if not project:
            project_vals = {
                "name": order.order_inquiry_id.description if order.order_inquiry_id else (order.name or self.name),
                "partner_id": order.partner_id.id,
                "company_id": order.company_id.id,
            }
            if order.analytic_account_id:
                project_vals["analytic_account_id"] = order.analytic_account_id.id

            project = Project.create(project_vals)

        work_order_vals = {
            "company_id": order.company_id.id,
            "sale_order_id": order.id,
            "partner_id": order.partner_id.id,
            "project_id": project.id,
            "contract_amount": order.final_grand_total,
        }
        if order.analytic_account_id:
            work_order_vals["analytic_account_id"] = order.analytic_account_id.id

        work_order = WorkOrder.create(work_order_vals)

        for picking in order.picking_ids:
            picking.move_ids_without_package.write({
                "work_order_id": work_order.id,
            })

        section_map = {
            "material": _("Material"),
            "labor": _("Labor"),
            "equipment": _("Equipment"),
            "subcontract": _("Sub Contract / TPS"),
        }
        sections = [
            section_map.get(section_type[0], section_type[1])
            for section_type in SECTION_TYPES
            if self.line_ids.filtered(lambda l: l.section_type == section_type[0])
        ]

        section_amounts = {
            section_map.get(section_type[0], section_type[1]): sum(
                self.line_ids.filtered(lambda l: l.section_type == section_type[0]).mapped("subtotal")
            )
            for section_type in SECTION_TYPES
            if self.line_ids.filtered(lambda l: l.section_type == section_type[0])
        }

        wo_cost_center_model = self.env["pr.work.order.cost.center"]
        analytic_model = self.env["account.analytic.account"]
        analytic_plan = self.env.ref("pr_account.pr_account_analytic_plan_our_project")

        for section_name in sections:
            analytic_vals = {
                "name": work_order._format_section_cost_center_name(section_name),
                "company_id": order.company_id.id,
                "plan_id": analytic_plan.id,
                "partner_id": order.partner_id.id,
            }
            if "budget_type" in analytic_model._fields:
                analytic_vals["budget_type"] = "capex"
            if "budget_allowance" in analytic_model._fields:
                analytic_vals["budget_allowance"] = section_amounts.get(section_name, 0.0)

            analytic = analytic_model.create(analytic_vals)

            wo_cost_center_model.create({
                "work_order_id": work_order.id,
                "section_name": section_name,
                "analytic_account_id": analytic.id,
                "partner_id": order.partner_id.id,
                "department_id": False,
                "section_id": False,
            })

        for line_vals in self._prepare_work_order_boq_lines(work_order):
            work_order.boq_line_ids.create(line_vals)

        for boq in work_order.boq_line_ids:
            if boq.display_type == 'line_section':
                self.env['project.task'].create({
                    'name': boq.name,
                    'project_id': project.id,
                    'work_order_id': work_order.id,
                    'company_id': work_order.company_id.id,
                })

        order.write({
            "work_order_id": work_order.id,
            "project_id": project.id,
            "analytic_account_id": work_order.analytic_account_id.id if work_order.analytic_account_id else False,
        })

        self.with_context(allow_estimation_write=True).work_order_id = work_order.id
        return {
            "type": "ir.actions.act_window",
            "name": _("Work Order"),
            "res_model": "pr.work.order",
            "res_id": work_order.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_sync_work_order(self):
        self.ensure_one()
        if not self.env.user.has_group("pr_work_order.custom_group_work_order_user"):
            raise UserError(_("Only users in the Work Order / Estimation group can sync Work Orders."))
        work_order = self.sync_work_order_id
        if not work_order:
            raise UserError(_("No Work Order is linked to this estimation/quotation yet."))
        self._sync_work_order_from_estimation(work_order)
        return {
            "type": "ir.actions.act_window",
            "name": _("Work Order"),
            "res_model": "pr.work.order",
            "res_id": work_order.id,
            "view_mode": "form",
            "target": "current",
        }

    def _sync_work_order_from_estimation(self, work_order):
        self.ensure_one()
        work_order.ensure_one()
        if work_order.state in ("done", "cancel"):
            raise UserError(_("Completed or cancelled Work Orders cannot be synced."))

        order = self.sale_order_id or work_order.sale_order_id
        if not order:
            raise UserError(_("Please create/open the quotation before syncing the Work Order."))

        work_order_vals = {
            "sale_order_id": order.id,
            "company_id": order.company_id.id,
            "partner_id": order.partner_id.id,
            "contract_amount": order.final_grand_total or order.amount_total,
            "overhead_percent": self.overhead_percent or 0.0,
            "risk_percent": self.risk_percent or 0.0,
            "profit_percent": self.profit_percent or 0.0,
        }
        if order.project_id:
            work_order_vals["project_id"] = order.project_id.id
        if order.analytic_account_id:
            work_order_vals["analytic_account_id"] = order.analytic_account_id.id
        work_order.with_context(skip_estimation_sync=True).write(work_order_vals)

        self._sync_work_order_cost_centers(work_order, order)
        self._sync_work_order_boq_lines(work_order)
        self._sync_work_order_tasks(work_order)
        work_order._ensure_project_expense_bucket(sync_budget=True)
        work_order.write({"last_source_sync_date": fields.Datetime.now()})

        if order.work_order_id != work_order:
            order.sudo().write({"work_order_id": work_order.id})
        if self.work_order_id != work_order:
            self.with_context(allow_estimation_write=True).work_order_id = work_order.id

        work_order.message_post(body=_("Work Order and budget were synced from estimation %s.") % self.name)
        return work_order

    def _get_estimation_section_name(self, section_type):
        section_map = {
            "material": _("Material"),
            "labor": _("Labor"),
            "equipment": _("Equipment"),
            "subcontract": _("Sub Contract / TPS"),
        }
        return section_map.get(section_type, dict(SECTION_TYPES).get(section_type, section_type))

    def _get_estimation_section_amounts(self):
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        amounts = {}
        for section_type, _label in SECTION_TYPES:
            section_name = self._get_estimation_section_name(section_type)
            sec_sum = sum(self.line_ids.filtered(lambda l: l.section_type == section_type).mapped("subtotal"))
            amounts[section_name] = currency.round(sec_sum) if currency else sec_sum
        return amounts

    def _sync_work_order_cost_centers(self, work_order, order):
        self.ensure_one()
        analytic_model = self.env["account.analytic.account"].sudo()
        wo_cost_center_model = self.env["pr.work.order.cost.center"].sudo()
        analytic_plan = self.env.ref("pr_account.pr_account_analytic_plan_our_project", raise_if_not_found=False)
        section_amounts = self._get_estimation_section_amounts()
        existing_by_section = {
            line.section_name: line
            for line in work_order.cost_center_ids.filtered("section_name")
        }

        for section_name, amount in section_amounts.items():
            if not self.line_ids.filtered(lambda line: self._get_estimation_section_name(line.section_type) == section_name):
                continue
            cost_center = existing_by_section.get(section_name)
            if not cost_center:
                analytic_vals = {
                    "name": work_order._format_section_cost_center_name(section_name),
                    "company_id": order.company_id.id,
                    "partner_id": order.partner_id.id,
                }
                if analytic_plan and "plan_id" in analytic_model._fields:
                    analytic_vals["plan_id"] = analytic_plan.id
                if "budget_type" in analytic_model._fields:
                    analytic_vals["budget_type"] = "capex"
                if "budget_allowance" in analytic_model._fields:
                    analytic_vals["budget_allowance"] = amount
                analytic = analytic_model.create(analytic_vals)
                wo_cost_center_model.create({
                    "work_order_id": work_order.id,
                    "section_name": section_name,
                    "analytic_account_id": analytic.id,
                    "partner_id": order.partner_id.id,
                    "department_id": False,
                    "section_id": False,
                })
                continue

            vals = {"partner_id": order.partner_id.id}
            if cost_center.analytic_account_id:
                analytic_vals = {"partner_id": order.partner_id.id}
                if "budget_allowance" in cost_center.analytic_account_id._fields:
                    analytic_vals["budget_allowance"] = amount
                cost_center.analytic_account_id.sudo().write(analytic_vals)
            cost_center.write(vals)

    def _match_existing_boq_line(self, existing_lines, used_lines, target):
        used_line_ids = set(used_lines.ids)
        source_line = target.get("estimation_line_id")
        if source_line:
            match = existing_lines.filtered(
                lambda line: line.estimation_line_id.id == source_line and line.id not in used_line_ids
            )[:1]
            if match:
                return match

        def _same_line(line):
            if line.id in used_line_ids:
                return False
            if line.display_type != target.get("display_type"):
                return False
            if (line.section_name or "") != (target.get("section_name") or ""):
                return False
            if target.get("display_type") == "product":
                return line.product_id.id == target.get("product_id")
            return (line.name or "") == (target.get("name") or "")

        return existing_lines.filtered(_same_line)[:1]

    def _boq_line_has_commitments(self, boq_line, work_order):
        if self.env["stock.move"].sudo().search_count([("work_order_boq_line_id", "=", boq_line.id)]):
            return True
        if not boq_line.product_id:
            return False
        cost_center = work_order.cost_center_ids.filtered(lambda line: line.section_name == boq_line.section_name)[:1]
        analytic = cost_center.analytic_account_id
        if not analytic:
            return False

        legacy_pr_line_count = self.env["custom.pr.line"].sudo().search_count([
            ("cost_center_id", "=", analytic.id),
            ("description", "=", boq_line.product_id.id),
            ("pr_id.approval", "!=", "rejected"),
        ])
        requisition_line_count = self.env["purchase.requisition.line"].sudo().search_count([
            ("cost_center_id", "=", analytic.id),
            ("description", "=", boq_line.product_id.id),
            ("requisition_id.approval", "!=", "rejected"),
        ])
        if legacy_pr_line_count or requisition_line_count:
            return True

        po_lines = self.env["purchase.order.line"].sudo().search([
            ("order_id.state", "in", ["pending", "purchase", "done"]),
            ("product_id", "=", boq_line.product_id.id),
            ("analytic_distribution", "!=", False),
        ])
        for po_line in po_lines:
            distribution = po_line.analytic_distribution or {}
            if str(analytic.id) in {str(key_part).strip() for key in distribution for key_part in str(key).split(",")}:
                return True
        return False

    def _sync_work_order_boq_lines(self, work_order):
        self.ensure_one()
        target_lines = self._prepare_work_order_boq_lines(work_order)
        existing_lines = work_order.boq_line_ids.sorted(lambda line: (line.sequence, line.id))
        used_lines = self.env["pr.work.order.boq"]
        sequence = 10

        for target in target_lines:
            target = dict(target)
            target.pop("work_order_id", None)
            target["sequence"] = sequence
            sequence += 10
            match = self._match_existing_boq_line(existing_lines, used_lines, target)
            if match:
                match.with_context(skip_estimation_sync=True).write(target)
                used_lines |= match
            else:
                used_lines |= work_order.boq_line_ids.with_context(skip_estimation_sync=True).create(
                    dict(target, work_order_id=work_order.id)
                )

        obsolete_lines = existing_lines - used_lines
        for line in obsolete_lines:
            if line.display_type == "product" and self._boq_line_has_commitments(line, work_order):
                line.write({"qty": 0.0, "unit_cost": 0.0, "sequence": sequence})
                sequence += 10
            elif line.display_type == "product":
                line.unlink()
            else:
                line.write({"sequence": sequence})
                sequence += 10

    def _sync_work_order_tasks(self, work_order):
        self.ensure_one()
        project = work_order.project_id
        if not project:
            return
        existing_task_names = set(work_order.task_ids.mapped("name"))
        section_names = [
            self._get_estimation_section_name(section_type)
            for section_type, _label in SECTION_TYPES
            if self.line_ids.filtered(lambda line: line.section_type == section_type)
        ]
        for section_name in section_names:
            if section_name in existing_task_names:
                continue
            self.env["project.task"].create({
                "name": section_name,
                "project_id": project.id,
                "work_order_id": work_order.id,
                "company_id": work_order.company_id.id,
            })

    def action_confirm_estimation(self):
        for record in self:
            if not record.line_ids:
                raise UserError(_("Please add at least one estimation line."))
            record.approval_state = "to_manager"
            record.approval_comment = False

    def action_manager_approve(self):
        for record in self:
            if record.approval_state != "to_manager":
                raise UserError(_("This estimation is not awaiting manager approval."))
            record.approval_state = "to_md"

    def action_md_approve(self):
        for record in self:
            if record.approval_state != "to_md":
                raise UserError(_("This estimation is not awaiting MD approval."))
            record.approval_state = "approved"

    def action_reject(self):
        for record in self:
            if record.approval_state not in ("to_manager", "to_md", "draft"):
                raise UserError(_("Only waiting approvals can be rejected."))
            record.approval_state = "rejected"

    def action_reset_to_draft(self):
        for record in self:
            if record.approval_state == "rejected":
                record.approval_state = "draft"


class PRWorkOrder(models.Model):
    _inherit = "pr.work.order"

    source_estimation_id = fields.Many2one(
        "petroraq.estimation",
        string="Source Estimation",
        compute="_compute_source_estimation_id",
    )
    has_estimation_source = fields.Boolean(compute="_compute_source_estimation_id")
    last_source_sync_date = fields.Datetime(string="Last Estimation Sync", readonly=True, copy=False)

    @api.depends("sale_order_id.estimation_id")
    def _compute_source_estimation_id(self):
        for work_order in self:
            estimation = work_order.sale_order_id.estimation_id
            work_order.source_estimation_id = estimation
            work_order.has_estimation_source = bool(estimation)

    def action_sync_from_estimation(self):
        self.ensure_one()
        if not self.env.user.has_group("pr_work_order.custom_group_work_order_user"):
            raise UserError(_("Only users in the Work Order / Estimation group can sync Work Orders."))
        if not self.source_estimation_id:
            raise UserError(_("No source estimation is linked to this Work Order quotation."))
        self.source_estimation_id._sync_work_order_from_estimation(self)
        return {
            "type": "ir.actions.act_window",
            "name": _("Work Order"),
            "res_model": "pr.work.order",
            "res_id": self.id,
            "view_mode": "form",
            "target": "current",
        }



class WorkOrderBOQ(models.Model):
    _inherit = "pr.work.order.boq"

    estimation_line_id = fields.Many2one(
        "petroraq.estimation.line",
        string="Estimation Line",
        readonly=True,
        copy=False,
        ondelete="set null",
    )

    @api.constrains("qty", "unit_cost")
    def _check_against_estimation_line(self):
        """A BOQ line synced from an Estimation line may only be edited down,
        never up: qty/unit_cost can be <= the source Estimation line's own
        values, never greater."""
        if self.env.context.get("skip_estimation_sync"):
            return
        precision_qty = self.env["decimal.precision"].precision_get("Product Unit of Measure")
        precision_cost = self.env["decimal.precision"].precision_get("Product Price")
        for line in self:
            estimation_line = line.estimation_line_id
            if not estimation_line:
                continue

            max_qty = (
                estimation_line.quantity_hours
                if estimation_line.section_type in ("labor", "equipment")
                else (estimation_line.quantity or 0.0)
            )
            max_qty = float_round(max_qty, precision_digits=precision_qty)
            line_qty = float_round(line.qty or 0.0, precision_digits=precision_qty)
            if float_compare(line_qty, max_qty, precision_digits=precision_qty) > 0:
                raise ValidationError(_(
                    "BOQ line \"%(line)s\": Qty (%(qty)s) cannot exceed the source Estimation "
                    "line's quantity (%(max_qty)s)."
                ) % {
                    "line": line.name or line.display_name,
                    "qty": line_qty,
                    "max_qty": max_qty,
                })

            max_cost = float_round(estimation_line.unit_cost or 0.0, precision_digits=precision_cost)
            line_cost = float_round(line.unit_cost or 0.0, precision_digits=precision_cost)
            if float_compare(line_cost, max_cost, precision_digits=precision_cost) > 0:
                raise ValidationError(_(
                    "BOQ line \"%(line)s\": Unit Cost (%(cost)s) cannot exceed the source "
                    "Estimation line's unit cost (%(max_cost)s)."
                ) % {
                    "line": line.name or line.display_name,
                    "cost": line_cost,
                    "max_cost": max_cost,
                })


class PetroraqEstimationLine(models.Model):
    _name = "petroraq.estimation.line"
    _description = "Estimation Line"
    _order = "section_type, id"

    estimation_id = fields.Many2one(
        "petroraq.estimation",
        string="Estimation",
        required=True,
        ondelete="cascade",
    )

    section_type = fields.Selection(
        SECTION_TYPES,
        string="Section",
        required=True,
        default=lambda self: self.env.context.get("default_section_type"),
    )

    product_id = fields.Many2one("product.product", string="Product")
    product_internal_reference = fields.Many2one(
        "product.internal.reference.lookup",
        string="Product Code",
        compute="_compute_product_internal_reference",
        inverse="_inverse_product_internal_reference",
        readonly=False,
    )
    name = fields.Char(string="Description")

    # For Labor/Equipment the business wants:
    # (count) * (days) * (8 hours/day) = qty (hours)
    resource_count = fields.Float(string="Count", default=1.0, digits="Product Unit of Measure")
    days = fields.Float(string="Days", default=1.0, digits="Product Unit of Measure")
    hours_per_day = fields.Float(string="Hours/Day", default=8.0, digits="Product Unit of Measure")

    quantity_hours = fields.Float(
        string="Total Hours",
        compute="_compute_quantity_hours",
        store=False,
        readonly=True,
        digits="Product Unit of Measure",
    )

    quantity = fields.Float(
        string="Quantity",
        default=1.0,
        digits="Product Unit of Measure",
        help="Used for Material/Subcontract. For Labor/Equipment the quantity is computed as Total Hours.",
    )

    qty_available = fields.Float(
        string="On Hand",
        related="product_id.qty_available",
        readonly=True,
        digits="Product Unit of Measure",
    )
    virtual_available = fields.Float(
        string="Forecast",
        related="product_id.virtual_available",
        readonly=True,
        digits="Product Unit of Measure",
    )
    free_qty = fields.Float(
        string="Free to Use",
        related="product_id.free_qty",
        readonly=True,
        digits="Product Unit of Measure",
    )

    uom_id = fields.Many2one("uom.uom", string="Unit of Measure")

    currency_id = fields.Many2one(
        "res.currency",
        compute="_compute_currency_id",
        store=True,
        readonly=True,
    )

    unit_cost = fields.Float(string="Unit Cost", digits="Product Price")

    subtotal = fields.Monetary(
        string="Subtotal",
        compute="_compute_subtotal",
        currency_field="currency_id",
        store=False,
    )

    @api.depends("estimation_id.currency_id")
    def _compute_currency_id(self):
        for line in self:
            line.currency_id = line.estimation_id.currency_id if line.estimation_id else False

    @api.depends("product_id")
    def _compute_product_internal_reference(self):
        ProductRef = self.env["product.internal.reference.lookup"]
        for line in self:
            line.product_internal_reference = ProductRef.browse(line.product_id.id) if line.product_id else False

    def _inverse_product_internal_reference(self):
        for line in self:
            line.product_id = line.product_internal_reference.product_id

    @api.onchange("product_internal_reference")
    def _onchange_product_internal_reference(self):
        for line in self:
            line.product_id = line.product_internal_reference.product_id
            if line.product_id:
                line._onchange_product_id()
            else:
                line.product_internal_reference = False

    @api.onchange("product_id")
    def _onchange_product_id(self):
        for line in self:
            if not line.product_id:
                continue
            line.name = line.product_id.display_name
            # For Labor/Equipment we always calculate in hours.
            if line.section_type in ("labor", "equipment"):
                hour_uom = self.env.ref("uom.product_uom_hour", raise_if_not_found=False)
                line.uom_id = hour_uom.id if hour_uom else line.product_id.uom_id
            else:
                line.uom_id = line.product_id.uom_id
            line.unit_cost = line.product_id.standard_price

    @api.onchange("section_type")
    def _onchange_section_type(self):
        """Keep labor/equipment aligned with the business rule: 8h/day fixed and UoM is Hours."""
        for line in self:
            if line.section_type in ("labor", "equipment"):
                line.hours_per_day = 8.0
                hour_uom = self.env.ref("uom.product_uom_hour", raise_if_not_found=False)
                if hour_uom:
                    line.uom_id = hour_uom.id

    @api.depends("section_type", "resource_count", "days", "hours_per_day")
    def _compute_quantity_hours(self):
        precision_qty = self.env["decimal.precision"].precision_get("Product Unit of Measure")
        for line in self:
            if line.section_type in ("labor", "equipment"):
                raw_hours = (line.resource_count or 0.0) * (line.days or 0.0) * (line.hours_per_day or 0.0)
                line.quantity_hours = float_round(raw_hours, precision_digits=precision_qty)
            else:
                line.quantity_hours = 0.0

    @api.depends(
        "section_type",
        "quantity",
        "quantity_hours",
        "unit_cost",
        "currency_id",
    )
    def _compute_subtotal(self):
        for line in self:
            currency = line.currency_id or line.estimation_id.currency_id or line.company_id.currency_id
            qty = line.quantity_hours if line.section_type in ("labor", "equipment") else (line.quantity or 0.0)
            raw = qty * (line.unit_cost or 0.0)
            line.subtotal = currency.round(raw) if currency else raw

    @api.model_create_multi
    def create(self, vals_list):
        estimations = self.env["petroraq.estimation"]
        for vals in vals_list:
            if vals.get("estimation_id"):
                estimations |= self.env["petroraq.estimation"].browse(vals["estimation_id"])
        estimations._ensure_unlocked()

        records = super().create(vals_list)
        records.mapped("estimation_id")._rebuild_display_lines()
        return records

    def write(self, vals):
        self.mapped("estimation_id")._ensure_unlocked()
        estimations = self.mapped("estimation_id")
        res = super().write(vals)
        (estimations | self.mapped("estimation_id"))._rebuild_display_lines()
        return res

    def unlink(self):
        self.mapped("estimation_id")._ensure_unlocked()
        estimations = self.mapped("estimation_id")
        res = super().unlink()
        estimations._rebuild_display_lines()
        return res


class PetroraqEstimationDisplayLine(models.Model):
    _name = "petroraq.estimation.display.line"
    _description = "Estimation Display Line"
    _order = "sequence, id"

    estimation_id = fields.Many2one(
        "petroraq.estimation",
        string="Estimation",
        required=True,
        ondelete="cascade",
    )
    sequence = fields.Integer(default=10)
    display_type = fields.Selection(
        [
            ("line_section", "Section"),
            ("line_note", "Note"),
        ],
        default=False,
    )
    section_type = fields.Selection(SECTION_TYPES, string="Section")
    product_id = fields.Many2one("product.product", string="Product")
    name = fields.Char(string="Description")
    quantity = fields.Float(string="Quantity", digits="Product Unit of Measure")
    quantity_hours = fields.Float(string="Total Hours", digits="Product Unit of Measure")
    uom_id = fields.Many2one("uom.uom", string="Unit of Measure")
    currency_id = fields.Many2one(
        "res.currency",
        related="estimation_id.currency_id",
        store=True,
        readonly=True,
    )
    unit_cost = fields.Float(string="Unit Cost", digits="Product Price")
    subtotal = fields.Monetary(
        string="Subtotal",
        compute="_compute_subtotal",
        currency_field="currency_id",
        store=False,
    )
    section_subtotal_amount = fields.Monetary(
        string="Section Subtotal",
        compute="_compute_section_subtotal_amount",
        currency_field="currency_id",
        store=False,
        help="Subtotal of the lines within this section.",
    )
    section_subtotal_display = fields.Html(
        string="Section Subtotal Display",
        compute="_compute_section_subtotal_amount",
        sanitize=False,
        help="Formatted subtotal snippet for section headers.",
    )

    @api.depends(
        "section_type",
        "quantity",
        "quantity_hours",
        "unit_cost",
        "currency_id",
    )
    def _compute_subtotal(self):
        for line in self:
            currency = line.currency_id or line.estimation_id.currency_id or line.company_id.currency_id
            qty = line.quantity_hours if line.section_type in ("labor", "equipment") else (line.quantity or 0.0)
            raw = qty * (line.unit_cost or 0.0)
            line.subtotal = currency.round(raw) if currency else raw

    @api.depends(
        "display_type",
        "sequence",
        "section_type",
        "quantity",
        "quantity_hours",
        "unit_cost",
        "estimation_id.display_line_ids.display_type",
        "estimation_id.display_line_ids.sequence",
        "estimation_id.display_line_ids.section_type",
        "estimation_id.display_line_ids.quantity",
        "estimation_id.display_line_ids.quantity_hours",
        "estimation_id.display_line_ids.unit_cost",
        "estimation_id.currency_id",
    )
    def _compute_section_subtotal_amount(self):
        label = _("Sub Total")
        for line in self:
            line.section_subtotal_amount = 0.0
            line.section_subtotal_display = False

        for estimation in self.mapped("estimation_id"):
            currency = estimation.currency_id or estimation.company_id.currency_id
            subtotal = 0.0
            current_section = None
            ordered_lines = estimation.display_line_ids.sorted(key=lambda l: (l.sequence or 0, l.id or 0))

            for line in ordered_lines:
                if line.display_type == "line_section":
                    if current_section:
                        current_section._set_section_subtotal_values(
                            currency.round(subtotal) if currency else subtotal, label
                        )
                    current_section = line
                    subtotal = 0.0
                    line.section_subtotal_amount = 0.0
                    line.section_subtotal_display = False
                    continue

                if line.display_type:
                    continue

                qty = line.quantity_hours if line.section_type in ("labor", "equipment") else (line.quantity or 0.0)
                raw = qty * (line.unit_cost or 0.0)
                line_sub = currency.round(raw) if currency else raw
                subtotal += line_sub

            if current_section:
                current_section._set_section_subtotal_values(
                    currency.round(subtotal) if currency else subtotal, label
                )

    def _set_section_subtotal_values(self, amount, label):
        self.ensure_one()
        currency = self.currency_id or self.estimation_id.currency_id
        amount_display = format_amount(self.env, amount or 0.0, currency) if currency else f"{(amount or 0.0):.2f}"

        self.section_subtotal_amount = amount
        self.section_subtotal_display = (
            f"<span class='o_section_subtotal_chip_label'>{html_escape(label)}</span>"
            f"<span class='o_section_subtotal_chip_value'>{html_escape(amount_display)}</span>"
        )

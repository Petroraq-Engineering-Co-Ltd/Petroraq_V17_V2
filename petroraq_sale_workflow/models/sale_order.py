import re

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import format_amount, format_date, html_escape, is_html_empty
from odoo.tools.float_utils import float_round, float_compare


class SaleOrder(models.Model):
    _inherit = "sale.order"

    work_order_id = fields.Many2one(
        "pr.work.order",
        string="Work Order",
        readonly=True,
        copy=False,
    )

    def _get_new_rev_data(self, new_rev_number):
        """Use the company quotation revision label: BASE-R1, BASE-R2, ..."""
        self.ensure_one()
        base_name = self.unrevisioned_name or self.name
        base_name = re.sub(r"-R\d+$", "", base_name)
        sq_records = self.with_context(active_test=False).search(
            [
                "|",
                ("name", "=like", f"{base_name}%"),
                ("unrevisioned_name", "=", base_name),
                ("company_id", "=", self.company_id.id),
            ],
        )
        existing_revs = [0]
        for rec in sq_records:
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

    def copy_revision_with_context(self):
        if not self.env.context.get("revision_from_estimation"):
            raise UserError(_(
                "Quotations can only be revised from a revised Estimation."
            ))
        self._cancel_draft_work_orders()
        new_rev = super(
            SaleOrder,
            self.with_context(preserve_quotation_revision_name=True),
        ).copy_revision_with_context()
        new_rev.work_order_id = False
        return new_rev

    def _creation_message(self):
        # EXTENDS mail mail.thread
        self.ensure_one()
        if self.state in ("draft", "sent"):
            return _("Quotation created")
        return super()._creation_message()

    def _notify_get_reply_to(self, default=None):
        """Route customer replies to the SO email's visible sender."""
        reply_to_by_record = super()._notify_get_reply_to(default=default)
        sender = default or self.env.user.email_formatted
        if sender:
            for order in self:
                reply_to_by_record[order.id] = sender
        return reply_to_by_record

    def _notify_approval_users(self, users, subject, body_html, summary):
        self.ensure_one()
        activity_type = self.env.ref("mail.mail_activity_data_todo", raise_if_not_found=False)
        for user in users.filtered(lambda u: u.active):
            if activity_type:
                self.activity_schedule(
                    activity_type_id=activity_type.id,
                    user_id=user.id,
                    summary=summary,
                    note=body_html,
                )
            if user.email:
                self.env["mail.mail"].sudo().create({
                    "email_from": "noreply@petroraq.com",
                    "email_to": user.email,
                    "subject": subject,
                    "body_html": body_html,
                }).send()


    def _get_group_users(self, group_xml_id):
        group = self.env.ref(group_xml_id, raise_if_not_found=False)
        return group.users.filtered(lambda u: u.active) if group else self.env["res.users"]

    def _get_effective_md_users(self):
        """MD approvers excluding users already included in manager approval stage."""
        self.ensure_one()
        manager_users = self._get_group_users("petroraq_sale_workflow.group_sale_approval_manager")
        md_users = self._get_group_users("petroraq_sale_workflow.group_sale_approval_md")
        submitter_user = self.create_uid
        manager_effective = manager_users - submitter_user
        md_effective = md_users - submitter_user
        return md_effective - manager_effective

    def _notify_manager_approval(self):
        self.ensure_one()
        group = self.env.ref("petroraq_sale_workflow.group_sale_approval_manager", raise_if_not_found=False)
        if not group:
            return
        base_url = self.env['ir.config_parameter'].sudo().get_param('web.base.url')
        record_url = f"{base_url}/web#id={self.id}&model=sale.order&view_type=form"
        body_html = _(
            """<p>Dear Approver,</p>
            <p>Quotation <b>%s</b> is waiting for your manager approval.</p>
            <p><a href=\"%s\">Open Quotation</a></p>"""
        ) % (self.name, record_url)
        manager_users = group.users.filtered(lambda u: u.active) - self.create_uid
        if not manager_users:
            return
        self._notify_approval_users(
            manager_users,
            _("Quotation %s waiting for manager approval") % self.name,
            body_html,
            _("Quotation requires manager approval"),
        )

    def _notify_md_approval(self):
        self.ensure_one()
        md_users = self._get_effective_md_users()
        if not md_users:
            return
        base_url = self.env['ir.config_parameter'].sudo().get_param('web.base.url')
        record_url = f"{base_url}/web#id={self.id}&model=sale.order&view_type=form"
        body_html = _(
            """<p>Dear Approver,</p>
            <p>Quotation <b>%s</b> is waiting for your MD approval.</p>
            <p><a href=\"%s\">Open Quotation</a></p>"""
        ) % (self.name, record_url)
        self._notify_approval_users(
            md_users,
            _("Quotation %s waiting for MD approval") % self.name,
            body_html,
            _("Quotation requires MD approval"),
        )

    approval_state = fields.Selection([
        ("draft", "Draft"),
        ("to_manager", "Manager Approve"),
        ("to_md", "MD Approve"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ], default="draft", tracking=True, copy=False)
    confirmation_approval_state = fields.Selection([
        ("not_requested", "Not Requested"),
        ("pending", "Waiting Approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ], string="Sales Order Confirmation Approval", default="not_requested",
        tracking=True, copy=False, required=True)
    show_sales_order_status = fields.Boolean(compute="_compute_sales_order_ui_status")
    sales_order_ui_status = fields.Selection([
        ("draft", "Draft"),
        ("pending", "Under Review"),
        ("approved", "Accepted"),
        ("rejected", "Rejected"),
        ("cancel", "Cancelled"),
    ], string="Sales Order Status", compute="_compute_sales_order_ui_status")

    @api.depends("state", "approval_state", "confirmation_approval_state")
    def _compute_sales_order_ui_status(self):
        for order in self:
            order.show_sales_order_status = (
                order.state in ("sale", "done")
                or order.approval_state == "approved"
                or order.confirmation_approval_state != "not_requested"
            )
            if order.state == "cancel":
                order.sales_order_ui_status = "cancel"
            elif order.state in ("sale", "done"):
                order.sales_order_ui_status = "approved"
            elif order.confirmation_approval_state in ("pending", "approved", "rejected"):
                order.sales_order_ui_status = order.confirmation_approval_state
            else:
                order.sales_order_ui_status = "draft"

    confirmation_requested_by_id = fields.Many2one(
        "res.users", string="Confirmation Requested By", readonly=True, copy=False)
    confirmation_requested_date = fields.Datetime(
        string="Confirmation Requested On", readonly=True, copy=False)
    confirmation_approved_by_id = fields.Many2one(
        "res.users", string="Confirmation Approved By", readonly=True, copy=False)
    confirmation_approved_date = fields.Datetime(
        string="Confirmation Approved On", readonly=True, copy=False)
    confirmation_rejection_reason = fields.Text(
        string="Confirmation Rejection Reason", readonly=True, tracking=True, copy=False)
    customer_po_attachment_ids = fields.Many2many(
        "ir.attachment",
        "sale_order_customer_po_attachment_rel",
        "sale_order_id",
        "attachment_id",
        string="Customer PO Attachments",
        copy=False,
        help="Customer purchase order documents required before confirmation approval.",
    )
    estimation_id = fields.Many2one(
        "petroraq.estimation",
        string="Estimation",
        readonly=True,
        copy=False,
    )
    estimation_line_ids = fields.One2many(
        "petroraq.estimation.line",
        related="estimation_id.line_ids",
        string="Estimation Lines",
        readonly=True,
    )
    project_attachment_ids = fields.Many2many(
        "ir.attachment",
        "sale_order_project_attachment_rel",
        "sale_order_id",
        "attachment_id",
        string="Project Attachments",
        help="Attachments required for project-type quotations.",
    )
    estimation_display_line_ids = fields.One2many(
        "petroraq.estimation.display.line",
        compute="_compute_estimation_display_line_ids",
        string="Estimation Lines",
        readonly=True,
    )

    can_create_remaining_delivery = fields.Boolean(
        compute="_compute_can_create_remaining_delivery",
    )

    @api.constrains("inquiry_type", "project_attachment_ids")
    def _check_project_attachments(self):
        for order in self:
            if order.inquiry_type == "construction" and not order.project_attachment_ids:
                raise ValidationError(
                    _("Please upload at least one attachment for project-type quotations.")
                )

    @api.depends(
        "state",
        "order_line.display_type",
        "order_line.product_id",
        "order_line.product_uom_qty",
        "order_line.qty_delivered",
        "order_line.product_uom",
        "picking_ids.state",
    )
    def _compute_can_create_remaining_delivery(self):
        Picking = self.env["stock.picking"]
        for order in self:
            if order.state not in ("sale", "done"):
                order.can_create_remaining_delivery = False
                continue

            # find any open picking linked to this SO via sale_id
            open_pick = Picking.search_count([
                ("sale_id", "=", order.id),
                ("state", "not in", ("done", "cancel")),
            ]) > 0
            if open_pick:
                order.can_create_remaining_delivery = False
                continue

            remaining_found = False
            for line in order.order_line:
                if line.display_type:
                    continue
                if not line.product_id or line.product_id.type not in ("product", "consu"):
                    continue
                if float_compare(
                        line.product_uom_qty,
                        line.qty_delivered,
                        precision_rounding=line.product_uom.rounding,
                ) > 0:
                    remaining_found = True
                    break

            order.can_create_remaining_delivery = remaining_found

    def _copy_sale_attachments_to_moves(self, moves):
        """Copy quotation/SO attachments to customer invoices created from it."""
        Attachment = self.env["ir.attachment"].sudo()
        moves = moves.exists()
        for order in self:
            if not moves:
                continue

            source_attachments = Attachment.search([
                ("res_model", "=", "sale.order"),
                ("res_id", "=", order.id),
                ("res_field", "=", False),
            ])
            if "project_attachment_ids" in order._fields:
                source_attachments |= Attachment.browse(order.project_attachment_ids.ids)
            completed_deliveries = order.picking_ids.filtered(
                lambda picking: picking.picking_type_code == "outgoing"
                and picking.state == "done"
            )
            delivery_attachments = completed_deliveries.mapped("delivery_note_attachment_ids")
            source_attachments = source_attachments.filtered(lambda attachment: not attachment.res_field)
            source_attachments |= delivery_attachments
            if "customer_po_attachment_ids" in order._fields:
                source_attachments |= Attachment.browse(order.customer_po_attachment_ids.ids)
            if not source_attachments:
                continue

            for move in moves:
                existing_attachments = Attachment.search([
                    ("res_model", "=", "account.move"),
                    ("res_id", "=", move.id),
                    ("res_field", "=", False),
                ])
                for attachment in source_attachments:
                    duplicate = existing_attachments.filtered(
                        lambda existing: existing.name == attachment.name
                        and existing.type == attachment.type
                        and existing.checksum == attachment.checksum
                        and existing.url == attachment.url
                    )
                    if duplicate:
                        continue

                    copy_vals = {
                        "res_model": "account.move",
                        "res_id": move.id,
                        "res_field": False,
                    }
                    if move.company_id:
                        copy_vals["company_id"] = move.company_id.id
                    copied = attachment.copy(copy_vals)
                    existing_attachments |= copied

    def _check_delivery_note_attachments_before_invoice(self):
        """Require proof of delivery before creating product sales invoices."""
        for order in self:
            delivery_invoice_lines = order.order_line.filtered(
                lambda line: not line.display_type
                and line.product_id
                and line.product_id.type in ("product", "consu")
                and line.product_id.invoice_policy == "delivery"
                and float_compare(
                    line.qty_to_invoice,
                    0.0,
                    precision_rounding=line.product_uom.rounding,
                ) > 0
            )
            if not delivery_invoice_lines:
                # Milestone, ordered-quantity, and service invoicing do not
                # require a stock delivery note.
                continue

            completed_deliveries = order.picking_ids.filtered(
                lambda picking: picking.picking_type_code == "outgoing"
                and picking.state == "done"
                and any(
                    move.sale_line_id in delivery_invoice_lines and not move.scrapped
                    for move in picking.move_ids
                )
            )
            if not completed_deliveries:
                raise UserError(_(
                    "A completed delivery with an attached delivery note is required before "
                    "creating a sales invoice for %(order)s.",
                    order=order.display_name,
                ))

            deliveries_without_attachment = completed_deliveries.filtered(
                lambda picking: not picking.delivery_note_attachment_ids
            )
            if deliveries_without_attachment:
                raise UserError(_(
                    "Attach the delivery note to the following completed delivery before "
                    "creating the sales invoice: %(deliveries)s",
                    deliveries=", ".join(deliveries_without_attachment.mapped("display_name")),
                ))

    def _create_invoices(self, *args, **kwargs):
        self._check_delivery_note_attachments_before_invoice()
        invoices = super()._create_invoices(*args, **kwargs)
        for order in self:
            order_invoices = invoices.filtered(
                lambda move: order.id in move.invoice_line_ids.sale_line_ids.order_id.ids
            )
            order._copy_sale_attachments_to_moves(order_invoices)
        return invoices

    @api.depends(
        "estimation_id",
        "estimation_id.line_ids",
        "estimation_id.display_line_ids",
    )
    def _compute_estimation_display_line_ids(self):
        for order in self:
            if not order.estimation_id:
                order.estimation_display_line_ids = False
                continue
            if not order.estimation_id.display_line_ids and order.estimation_id.line_ids:
                order.estimation_id._rebuild_display_lines()
            order.estimation_display_line_ids = order.estimation_id.display_line_ids

    def _prepare_sale_order_lines_from_estimation(self):
        self.ensure_one()
        estimation = self.estimation_id
        currency = self.currency_id or self.company_id.currency_id
        precision_qty = self.env["decimal.precision"].precision_get("Product Unit of Measure")
        precision_cost = self.env["decimal.precision"].precision_get("Product Price")
        section_map = {
            "material": _("Material"),
            "labor": _("Labor"),
            "equipment": _("Equipment"),
            "subcontract": _("Sub Contract / TPS"),
        }
        commands = [(5, 0, 0)]
        sequence = 10
        synced_untaxed_total = 0.0
        adjustable_product_lines = []

        existing_so = self._find_existing_confirmed_sale_order()
        old_lines_by_product = {}
        if existing_so:
            for old_l in existing_so.order_line.sorted(lambda l: (l.sequence, l.id)):
                if not old_l.display_type and not old_l.is_downpayment and old_l.product_id:
                    old_lines_by_product.setdefault(old_l.product_id.id, []).append(old_l.id)

        estimation_lines = estimation.line_ids.sorted(lambda line: (line.section_type or "", line.id))
        for section_type, section_label in [
            ("material", _("Material")),
            ("labor", _("Labor")),
            ("equipment", _("Equipment")),
            ("subcontract", _("Sub Contract / TPS")),
        ]:
            section_lines = estimation_lines.filtered(lambda line: line.section_type == section_type)
            if not section_lines:
                continue

            section_name = section_map.get(section_type, section_label)
            commands.append((0, 0, {
                "sequence": sequence,
                "display_type": "line_section",
                "name": section_name,
            }))
            sequence += 10

            for estimation_line in section_lines:
                line_name = estimation_line.name or (
                    estimation_line.product_id.display_name if estimation_line.product_id else section_name
                )
                if not estimation_line.product_id:
                    commands.append((0, 0, {
                        "sequence": sequence,
                        "display_type": "line_note",
                        "name": line_name,
                    }))
                    sequence += 10
                    continue

                qty = (
                    estimation_line.quantity_hours
                    if estimation_line.section_type in ("labor", "equipment")
                    else estimation_line.quantity
                ) or 0.0
                qty = float_round(qty, precision_digits=precision_qty)
                unit_cost = float_round(estimation_line.unit_cost or 0.0, precision_digits=precision_cost)
                price_unit = self._costing_line_breakdown(
                    base_unit=unit_cost,
                    qty=qty,
                    currency=currency,
                )["final_u"]
                line_vals = {
                    "sequence": sequence,
                    "product_id": estimation_line.product_id.id,
                    "name": line_name,
                    "product_uom_qty": qty,
                    "cost_price_unit": unit_cost,
                    "price_unit": price_unit,
                }
                if old_lines_by_product.get(estimation_line.product_id.id):
                    line_vals["previous_revision_line_id"] = old_lines_by_product[estimation_line.product_id.id].pop(0)
                commands.append((0, 0, line_vals))
                line_subtotal = currency.round(price_unit * qty) if currency else (price_unit * qty)
                synced_untaxed_total += line_subtotal
                if qty:
                    adjustable_product_lines.append((line_vals, qty))
                sequence += 10

        target_total = currency.round(estimation.total_with_profit or 0.0) if currency else (estimation.total_with_profit or 0.0)
        synced_untaxed_total = currency.round(synced_untaxed_total) if currency else synced_untaxed_total
        diff = currency.round(target_total - synced_untaxed_total) if currency else (target_total - synced_untaxed_total)
        rounding_tolerance = currency.rounding if currency else 0.01

        if adjustable_product_lines and float_compare(abs(diff), 0.0, precision_rounding=rounding_tolerance) > 0:
            # 1. Prefer a line with qty == 1.0 so price_unit cleanly absorbs diff without division rounding error
            line_with_unit_qty = next(
                (item for item in reversed(adjustable_product_lines) if float_compare(item[1], 1.0, precision_digits=precision_qty) == 0),
                None,
            )
            if line_with_unit_qty:
                line_vals, qty = line_with_unit_qty
                line_vals["price_unit"] = float_round(
                    (line_vals["price_unit"] or 0.0) + diff,
                    precision_digits=precision_cost,
                )
            else:
                # 2. Try to find any line whose qty evenly divides diff within currency rounding
                absorbed = False
                for item_vals, item_qty in reversed(adjustable_product_lines):
                    if item_qty:
                        step = float_round(diff / item_qty, precision_digits=precision_cost)
                        absorbed_subtotal = currency.round(step * item_qty) if currency else (step * item_qty)
                        if float_compare(absorbed_subtotal, diff, precision_rounding=rounding_tolerance) == 0:
                            item_vals["price_unit"] = float_round(
                                (item_vals["price_unit"] or 0.0) + step,
                                precision_digits=precision_cost,
                            )
                            absorbed = True
                            break
                if not absorbed:
                    # 3. Otherwise adjust the last line
                    line_vals, qty = adjustable_product_lines[-1]
                    line_vals["price_unit"] = float_round(
                        (line_vals["price_unit"] or 0.0) + (diff / qty),
                        precision_digits=precision_cost,
                    )

        return commands

    def action_sync_products_from_estimation(self):
        for order in self:
            if order.state != "draft" or order.approval_state != "draft":
                raise UserError(_("Products can only be synced on unapproved draft quotations."))
            if not order.estimation_id:
                raise UserError(_("No estimation is linked to this quotation."))
            if not order.estimation_id.line_ids:
                raise UserError(_("The linked estimation has no products to sync."))

            estimation = order.estimation_id
            order.write({
                "overhead_percent": estimation.overhead_percent or 0.0,
                "risk_percent": estimation.risk_percent or 0.0,
                "profit_percent": estimation.profit_percent or 0.0,
            })
            lines = order.with_context(skip_costing_reprice=True)._prepare_sale_order_lines_from_estimation()
            order.with_context(skip_costing_reprice=True, skip_sync_price_unit=True).write({
                "order_line": lines,
            })
            order.message_post(body=_("Quotation products were synced from estimation %s.") % estimation.name)

        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Products Synced"),
                "message": _("Quotation products were synced from the linked estimation."),
                "type": "success",
                "sticky": False,
                "next": {"type": "ir.actions.client", "tag": "reload"},
            },
        }

    def action_create_remaining_delivery(self):
        self.ensure_one()

        if self.state in ("cancel",):
            raise UserError(_("Cancelled sale order."))
        # Find remaining qty per deliverable line
        remaining_lines = []
        for line in self.order_line:
            if line.display_type:
                continue
            if not line.product_id or line.product_id.type not in ("product", "consu"):
                continue

            remaining = line.product_uom_qty - line.qty_delivered
            if float_compare(remaining, 0.0, precision_rounding=line.product_uom.rounding) <= 0:
                continue

            remaining_lines.append((line, remaining))

        if not remaining_lines:
            raise UserError(_("Nothing remaining to deliver."))

        warehouse = self.warehouse_id
        if not warehouse:
            raise UserError(_("No warehouse set on this Sale Order."))

        picking_type = warehouse.out_type_id
        if not picking_type:
            raise UserError(_("No Delivery Picking Type (outgoing) found for this warehouse."))

        # Create new delivery picking linked to this sale order
        picking = self.env["stock.picking"].create({
            "partner_id": self.partner_shipping_id.id,
            "picking_type_id": picking_type.id,
            "location_id": picking_type.default_location_src_id.id,
            "location_dest_id": self.partner_shipping_id.property_stock_customer.id,
            "sale_id": self.id,
            "origin": _("%s (Remaining Delivery)") % (self.name,),
            "company_id": self.company_id.id,
        })

        # Create moves for remaining qty
        move_vals = []
        for line, remaining in remaining_lines:
            move_vals.append({
                "name": line.name or line.product_id.display_name,
                "description_picking": line._get_delivery_description_picking(picking_type),
                "product_id": line.product_id.id,
                "product_uom_qty": remaining,
                "product_uom": line.product_uom.id,
                "location_id": picking.location_id.id,
                "location_dest_id": picking.location_dest_id.id,
                "picking_id": picking.id,
                "picking_type_id": picking_type.id,
                "company_id": self.company_id.id,
                "sale_line_id": line.id,
                # keep procurement group consistent if you use it
                "group_id": self.procurement_group_id.id,
            })

        self.env["stock.move"].create(move_vals)

        picking.action_confirm()
        picking.action_assign()

        return {
            "type": "ir.actions.act_window",
            "name": _("Delivery"),
            "res_model": "stock.picking",
            "res_id": picking.id,
            "view_mode": "form",
            "target": "current",
        }

    approval_comment = fields.Text("Approval Comment", tracking=True)
    show_reject_button = fields.Boolean(compute="_compute_show_reject_button")
    dp_percent = fields.Float(string="Down Payment %", copy=False, digits=(16, 6))
    po_date = fields.Date(string="PO Date", copy=False)
    po_number = fields.Char(string="PO Number", copy=False)

    @api.constrains("po_date")
    def _check_customer_po_date_not_future(self):
        for order in self.filtered("po_date"):
            if order.po_date > fields.Date.context_today(order):
                raise ValidationError(_(
                    "Customer PO Date cannot be in the future."
                ))

    proforma_dp = fields.Integer(
        string="Down payment Percentage",
        store=True,
        help="The amount of Advance payment required upon the order confirmation."
    )
    inquiry_type = fields.Selection(
        [('construction', 'Project'), ('trading', 'Trading')],
        string="Inquiry Type",
        default="trading",
    )
    payment_term_domain = fields.Char(
        compute="_compute_payment_term_domain",
        store=False, )
    overhead_percent = fields.Float(
        string="Over Head (%)",
        default=0.0,
        digits=(16, 2),
        help="Percentage applied on the total amount to cover overhead costs."
    )
    risk_percent = fields.Float(
        string="Risk (%)",
        default=0.0,
        digits=(16, 2),
        help="Percentage applied on the total amount to cover risk."
    )
    profit_percent = fields.Float(
        string="Profit (%)",
        default=0.0,
        digits=(16, 2),
        help="Percentage applied on the grand total to compute profit."
    )

    @api.onchange('overhead_percent', 'risk_percent', 'profit_percent')
    def _onchange_percent_validation(self):
        for field in ('overhead_percent', 'risk_percent', 'profit_percent'):
            value = self[field]
            if value < 0:
                raise UserError(_("Percentage cannot be negative."))
            if value > 100:
                raise UserError(_("Percentage cannot exceed 100%."))

    @api.constrains('overhead_percent', 'risk_percent', 'profit_percent')
    def _check_percentages(self):
        for rec in self:
            for field_name in ('overhead_percent', 'risk_percent', 'profit_percent'):
                value = rec[field_name]
                if value < 0:
                    raise ValidationError(
                        _("Percentages cannot be negative.")
                    )
                if value > 100:
                    raise ValidationError(
                        _("Percentages cannot exceed 100%.")
                    )

    overhead_amount = fields.Monetary(
        string="Over Head Amount",
        compute="_compute_costing_totals",
        currency_field="currency_id",
        store=False,
        help="Calculated overhead amount based on the total amount."
    )
    risk_amount = fields.Monetary(
        string="Risk Amount",
        compute="_compute_costing_totals",
        currency_field="currency_id",
        store=False,
        help="Calculated risk amount based on the total amount."
    )
    buffer_total_amount = fields.Monetary(
        string="Computed Total Amount",
        compute="_compute_costing_totals",
        currency_field="currency_id",
        store=False,
        help="Total amount including overhead and risk percentages (no profit, no VAT)."
    )
    profit_amount = fields.Monetary(
        string="Profit Amount",
        compute="_compute_costing_totals",
        currency_field="currency_id",
        store=True,
        help="Calculated profit amount (no VAT)."
    )
    profit_grand_total = fields.Monetary(
        string="Net Total",
        compute="_compute_costing_totals",
        currency_field="currency_id",
        store=True,
        help="Grand total including profit (no VAT)."
    )
    final_grand_total = fields.Monetary(
        string="Grand Taxed Total",
        compute="_compute_costing_totals",
        currency_field="currency_id",
        store=True,
        help="Grand total including profit and VAT."
    )
    section_subtotal_summary = fields.Html(
        string="Section Subtotals",
        compute="_compute_section_subtotal_summary",
        sanitize=False,
        help="Displays a summary of section subtotals and their grand total."
    )
    discount_amount_total = fields.Monetary(
        string="Discount",
        currency_field="currency_id",
        compute="_compute_discount_breakdown",
        store=True,
    )
    amount_before_discount = fields.Monetary(
        string="Amount Before Discount",
        currency_field="currency_id",
        compute="_compute_discount_breakdown",
        store=True,
    )
    amount_to_invoice_untaxed = fields.Monetary(
        string="Amount To Invoice",
        currency_field="currency_id",
        compute="_compute_amount_to_invoice_untaxed",
        store=True,
        compute_sudo=True,
    )
    base_cost_total = fields.Monetary(
        string="Base Cost Total",
        currency_field="currency_id",
        compute="_compute_costing_totals",
        store=False,
    )

    @api.depends(
        "amount_untaxed",
        "currency_id",
        "invoice_ids.state",
        "invoice_ids.payment_state",
        "invoice_ids.date",
        "invoice_ids.currency_id",
        "invoice_ids.direction_sign",
        "invoice_ids.line_ids.price_subtotal",
        "invoice_ids.line_ids.display_type",
        "invoice_ids.line_ids.sale_line_ids",
    )
    def _compute_amount_to_invoice_untaxed(self):
        for order in self:
            currency = order.currency_id or order.company_id.currency_id
            invoiced_untaxed = 0.0
            invoices = order.invoice_ids.filtered(
                lambda move: move.state == "posted" or move.payment_state == "invoicing_legacy"
            )

            for invoice in invoices:
                invoice_lines = invoice.line_ids.filtered(
                    lambda line: (
                        line.display_type not in ("line_note", "line_section")
                        and order in line.sale_line_ids.order_id
                    )
                )
                subtotal = sum(invoice_lines.mapped("price_subtotal"))
                invoiced_untaxed += invoice.currency_id._convert(
                    subtotal * -invoice.direction_sign,
                    currency,
                    invoice.company_id,
                    invoice.date or fields.Date.context_today(order),
                )

            order.amount_to_invoice_untaxed = currency.round((order.amount_untaxed or 0.0) - invoiced_untaxed)

    @api.depends("order_line.price_subtotal", "order_line.price_tax", "order_line.price_total")
    def _compute_amounts(self):
        super()._compute_amounts()
        for order in self:
            currency = order.currency_id or order.company_id.currency_id
            if currency:
                order.amount_untaxed = currency.round(order.amount_untaxed)
                order.amount_tax = currency.round(order.amount_tax)
                order.amount_total = currency.round(order.amount_total)

    @api.depends("invoice_ids.state", "currency_id", "amount_total")
    def _compute_amount_to_invoice(self):
        super()._compute_amount_to_invoice()
        for order in self:
            currency = order.currency_id or order.company_id.currency_id
            if currency and order.amount_to_invoice:
                order.amount_to_invoice = currency.round(order.amount_to_invoice)

    @api.depends(
        "order_line.price_unit",
        "order_line.product_uom_qty",
        "order_line.discount",
        "order_line.price_subtotal",
        "order_line.display_type",
        "currency_id",
    )
    def _compute_discount_breakdown(self):
        for order in self:
            currency = order.currency_id or order.company_id.currency_id

            disc_from_percent = 0.0
            disc_from_negative_lines = 0.0

            for line in order.order_line.filtered(lambda l: not l.display_type):
                qty = line.product_uom_qty or 0.0
                unit = line.price_unit or 0.0
                disc = line.discount or 0.0

                if disc:
                    disc_from_percent += currency.round((unit * qty) * (disc / 100.0))

                if (line.price_subtotal or 0.0) < 0:
                    disc_from_negative_lines += currency.round(-(line.price_subtotal or 0.0))

            discount_total = currency.round(disc_from_percent + disc_from_negative_lines)

            order.discount_amount_total = discount_total
            order.amount_before_discount = currency.round((order.amount_untaxed or 0.0) + discount_total)

    @api.onchange("inquiry_type")
    def _onchange_inquiry_type_payment_term(self):
        for order in self:
            term = order.payment_term_id
            if not order.inquiry_type:
                continue

            if order.inquiry_type == "trading":
                if term and not term.is_trading_term:
                    order.payment_term_id = False
                if not order.payment_term_id:
                    order.payment_term_id = self.env.ref(
                        "petroraq_sale_workflow.payment_term_trading_advance",
                        raise_if_not_found=False
                    )
            else:
                if term and term.is_trading_term:
                    order.payment_term_id = False
                if not order.payment_term_id:
                    order.payment_term_id = self.env.ref(
                        "petroraq_sale_workflow.payment_term_immediate",
                        raise_if_not_found=False
                    )

    @api.depends("inquiry_type")
    def _compute_payment_term_domain(self):
        for order in self:
            if order.inquiry_type == "trading":
                order.payment_term_domain = "[('petroraq_selectable','=',True),('is_trading_term','=',True)]"
            else:
                order.payment_term_domain = "[('petroraq_selectable','=',True),('is_trading_term','=',False)]"

    @api.model
    def default_get(self, fields_list):
        defaults = super().default_get(fields_list)
        inquiry = defaults.get("inquiry_type", "trading")
        if "payment_term_id" in fields_list and not defaults.get("payment_term_id"):
            xmlid = (
                "petroraq_sale_workflow.payment_term_trading_advance"
                if inquiry == "trading"
                else "petroraq_sale_workflow.payment_term_immediate"
            )
            term = self.env.ref(xmlid, raise_if_not_found=False)
            if term:
                defaults["payment_term_id"] = term.id

        return defaults

    @api.constrains("payment_term_id", "inquiry_type")
    def _check_payment_term_selectable(self):
        for order in self:
            term = order.payment_term_id
            if not term:
                raise ValidationError(_("Please select a payment term before saving the quotation."))

            if not getattr(term, "petroraq_selectable", False):
                raise ValidationError(
                    _("The selected payment term is not allowed. Please choose one of the Petroraq payment terms.")
                )

            if order.inquiry_type == "trading":
                if not term.is_trading_term:
                    raise ValidationError(_("For Trading inquiries, only Advance and Credit payment terms are allowed."))
            else:
                if term.is_trading_term:
                    raise ValidationError(_("Advance/Credit payment terms are only allowed for Trading inquiries."))

    @api.constrains("proforma_dp")
    def _check_proforma_dp(self):
        for order in self:
            if order.proforma_dp > 100 or order.proforma_dp < 0:
                raise ValidationError(_("Down payment percentage must be between 0 and 100"))

    def _iter_costing_lines(self):
        """Only normal product lines (no sections/notes, no downpayment)."""
        self.ensure_one()
        return self.order_line.filtered(lambda l: not l.display_type and not l.is_downpayment)

    def _costing_line_breakdown(self, base_unit, qty, currency=None):
        """
        Line-total based costing using currency rounding for monetary totals:
          cost_line = round(cost_unit * qty)
          risk_line = round(cost_line * risk%)
          oh_line   = round(cost_line * oh%)
          buffer_line = cost_line + risk_line + oh_line
          profit_line = round(buffer_line * profit%)
          sale_line = buffer_line + profit_line
          unit_sale = round(sale_line / qty)
        """
        self.ensure_one()
        qty = qty or 0.0
        currency = currency or self.currency_id or self.company_id.currency_id
        precision_cost = self.env["decimal.precision"].precision_get("Product Price")

        base_u = float_round(base_unit or 0.0, precision_digits=precision_cost)
        raw_cost = (base_unit or 0.0) * qty if qty else 0.0
        cost_line = currency.round(raw_cost) if currency else raw_cost

        raw_oh = cost_line * (self.overhead_percent or 0.0) / 100.0
        oh_line = currency.round(raw_oh) if currency else raw_oh

        raw_risk = cost_line * (self.risk_percent or 0.0) / 100.0
        risk_line = currency.round(raw_risk) if currency else raw_risk

        buffer_line = currency.round(cost_line + oh_line + risk_line) if currency else (cost_line + oh_line + risk_line)

        raw_profit = buffer_line * (self.profit_percent or 0.0) / 100.0
        profit_line = currency.round(raw_profit) if currency else raw_profit

        sale_line = currency.round(buffer_line + profit_line) if currency else (buffer_line + profit_line)

        # Divide then round so price_unit retains Product Price decimal precision
        unit_sale = float_round(sale_line / qty, precision_digits=precision_cost) if qty else 0.0

        return {
            "base_u": base_u,
            "oh_u": float_round(oh_line / qty, precision_digits=precision_cost) if qty else 0.0,
            "risk_u": float_round(risk_line / qty, precision_digits=precision_cost) if qty else 0.0,
            "profit_u": float_round(profit_line / qty, precision_digits=precision_cost) if qty else 0.0,
            "final_u": unit_sale,

            "base_line": cost_line,
            "oh_line": oh_line,
            "risk_line": risk_line,
            "profit_line": profit_line,
            "total_line": sale_line,
            "buffer_line": buffer_line,
        }

    def _costing_compute_totals(self):
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        precision_cost = self.env["decimal.precision"].precision_get("Product Price")
        rounding_method = self.company_id.tax_calculation_rounding_method  # 'round_globally' / 'round_per_line'
        vat_rate = 0.15

        base_total = oh_total = risk_total = profit_total = gross_sale = 0.0
        vat_total = 0.0

        for line in self._iter_costing_lines():
            b = self._costing_line_breakdown(
                base_unit=line.cost_price_unit or 0.0,
                qty=line.product_uom_qty or 0.0,
                currency=currency,
            )

            base_total += b["base_line"]
            oh_total += b["oh_line"]
            risk_total += b["risk_line"]
            profit_total += b["profit_line"]

            line_gross = b["total_line"]  # sale_line (truth)
            gross_sale += line_gross

            if rounding_method == "round_per_line":
                disc = (line.discount or 0.0) / 100.0
                line_net = currency.round(line_gross * (1.0 - disc)) if currency else (line_gross * (1.0 - disc))
                vat_total += currency.round(line_net * vat_rate) if currency else (line_net * vat_rate)

        if currency:
            base_total = currency.round(base_total)
            oh_total = currency.round(oh_total)
            risk_total = currency.round(risk_total)
            buffer_total_no_vat = currency.round(base_total + oh_total + risk_total)
            profit_total = currency.round(profit_total)
            gross_sale = currency.round(gross_sale)
        else:
            buffer_total_no_vat = base_total + oh_total + risk_total

        discount_total = 0.0
        for line in self._iter_costing_lines():
            line_gross = self._costing_line_breakdown(
                base_unit=line.cost_price_unit or 0.0,
                qty=line.product_uom_qty or 0.0,
                currency=currency,
            )["total_line"]
            disc = (line.discount or 0.0) / 100.0
            if disc:
                line_disc = line_gross * disc
                discount_total += currency.round(line_disc) if currency else line_disc

        for line in self.order_line.filtered(lambda l: not l.display_type and not l.is_downpayment):
            if (line.price_subtotal or 0.0) < 0:
                discount_total += currency.round(-(line.price_subtotal or 0.0)) if currency else -(line.price_subtotal or 0.0)

        if currency:
            discount_total = currency.round(discount_total)
            net_sale = currency.round(gross_sale - discount_total)
        else:
            net_sale = gross_sale - discount_total

        if rounding_method != "round_per_line":
            vat_total = currency.round(net_sale * vat_rate) if currency else (net_sale * vat_rate)

        final_total = currency.round(net_sale + vat_total) if currency else (net_sale + vat_total)
        return {
            "currency": currency,
            "base_total": base_total,
            "oh_total": oh_total,
            "risk_total": risk_total,
            "buffer_total_no_vat": buffer_total_no_vat,
            "profit_total": profit_total,
            "grand_no_vat": gross_sale,
            "discount_total": discount_total,
            "net_sale": net_sale,
            "vat_total": vat_total,
            "final_total": final_total,
        }

    @api.depends(
        "order_line.display_type",
        "order_line.is_downpayment",
        "order_line.cost_price_unit",
        "order_line.product_uom_qty",
        "order_line.discount",
        "overhead_percent",
        "risk_percent",
        "profit_percent",
        "currency_id",
    )
    def _compute_costing_totals(self):
        for order in self:
            vals = order._costing_compute_totals()
            order.overhead_amount = vals["oh_total"]
            order.risk_amount = vals["risk_total"]
            order.buffer_total_amount = vals["buffer_total_no_vat"]
            order.profit_amount = vals["profit_total"]
            order.profit_grand_total = vals["grand_no_vat"]
            order.base_cost_total = vals["base_total"]
            order.final_grand_total = vals["final_total"]

    def _costing_final_unit(self, base):
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        b = self._costing_line_breakdown(base_unit=base or 0.0, qty=1.0, currency=currency)
        return b["final_u"]

    def _costing_total_no_vat_without_profit(self):
        self.ensure_one()
        return self._costing_compute_totals()["buffer_total_no_vat"]

    def _costing_total_no_vat(self):
        self.ensure_one()
        return self._costing_compute_totals()["grand_no_vat"]

    @api.depends(
        "amount_total",
        "currency_id",
        "buffer_total_amount",
        "profit_grand_total",
        "amount_untaxed",
    )
    def _compute_section_subtotal_summary(self):
        total_label = _("Total Amount")
        for order in self:
            currency = order.currency_id or order.company_id.currency_id
            total_value = (
                order.profit_grand_total
                if order.profit_grand_total or order.profit_grand_total == 0.0
                else order.buffer_total_amount or order.amount_untaxed
            )
            if currency:
                total_display = format_amount(order.env, total_value or 0.0, currency)
            else:
                total_display = f"{(total_value or 0.0):.2f}"
            order.section_subtotal_summary = (
                "<div class='o_section_total_summary'>"
                f"<span class='o_section_total_label'>{html_escape(total_label)}</span>"
                f"<span class='o_section_total_value'>{html_escape(total_display)}</span>"
                "</div>"
            )

    @api.onchange("overhead_percent", "risk_percent", "profit_percent", "order_line.cost_price_unit",
                  "order_line.product_uom_qty")
    def _onchange_reprice_lines_from_cost(self):
        for order in self:
            for line in order.order_line.filtered(
                    lambda l: not l.display_type and not l.is_downpayment and l.product_id):
                b = order._costing_line_breakdown(
                    base_unit=line.cost_price_unit or 0.0,
                    qty=line.product_uom_qty or 0.0,
                    currency=order.currency_id or order.company_id.currency_id,
                )
                line.price_unit = b["final_u"]

    def _sync_customer_po_attachments_res_field(self):
        """Isolate Customer PO Attachments from the chatter attachment box by
        binding them to res_field='customer_po_attachment_ids'."""
        for order in self:
            if not order.customer_po_attachment_ids:
                continue
            to_isolate = order.customer_po_attachment_ids.sudo().filtered(
                lambda att: att.res_field != "customer_po_attachment_ids"
                or att.res_model != "sale.order"
                or att.res_id != order.id
            )
            if to_isolate:
                to_isolate.write({
                    "res_model": "sale.order",
                    "res_id": order.id,
                    "res_field": "customer_po_attachment_ids",
                })

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        orders._sync_customer_po_attachments_res_field()
        return orders

    def write(self, vals):
        vals = dict(vals)
        confirmation_sensitive_fields = {
            "partner_id", "partner_invoice_id", "partner_shipping_id",
            "payment_term_id", "po_number", "po_date",
            "customer_po_attachment_ids", "order_line",
        }
        if (
            not self.env.context.get("skip_confirmation_approval_reset")
            and confirmation_sensitive_fields.intersection(vals)
            and any(order.confirmation_approval_state in ("pending", "approved", "rejected") for order in self)
        ):
            vals.update({
                "confirmation_approval_state": "not_requested",
                "confirmation_requested_by_id": False,
                "confirmation_requested_date": False,
                "confirmation_approved_by_id": False,
                "confirmation_approved_date": False,
                "confirmation_rejection_reason": False,
            })
        res = super().write(vals)
        if "customer_po_attachment_ids" in vals or "confirmation_approval_state" in vals or "state" in vals:
            self._sync_customer_po_attachments_res_field()

        if any(k in vals for k in ("overhead_percent", "risk_percent", "profit_percent")):
            if not self.env.context.get("skip_costing_reprice"):
                for order in self:
                    currency = order.currency_id or order.company_id.currency_id
                    lines = order.order_line.filtered(
                        lambda l: not l.display_type and not l.is_downpayment and l.product_id
                    )
                    for line in lines:
                        b = order._costing_line_breakdown(
                            base_unit=line.cost_price_unit or 0.0,
                            qty=line.product_uom_qty or 0.0,
                            currency=currency,
                        )
                        line.price_unit = b["final_u"]
        return res

    @api.depends_context("uid")
    @api.depends("approval_state")
    def _compute_show_reject_button(self):
        user = self.env.user
        for order in self:
            order.show_reject_button = (
                    (order.approval_state == "to_manager" and user.has_group(
                        "petroraq_sale_workflow.group_sale_approval_manager"))
                    or
                    (order.approval_state == "to_md" and user.has_group(
                        "petroraq_sale_workflow.group_sale_approval_md"))
            )

    def action_manager_approve(self):
        for order in self:
            if order.approval_state != "to_manager":
                raise UserError(_("This quotation is not awaiting manager approval."))
            md_users = order._get_effective_md_users()
            order.locked = True
            if md_users:
                order.approval_state = "to_md"
                order._notify_md_approval()
            else:
                order.approval_state = "approved"
            if self.env.context.get("auto_manager_approve"):
                order.message_post(body=_("Quotation manager approval skipped (no eligible manager approver)."))
            else:
                order.message_post(body=_("Quotation manager-approved by %s.") % self.env.user.display_name)

    def _reset_confirmation_approval(self):
        orders = self.filtered(
            lambda order: order.confirmation_approval_state != "not_requested"
        )
        if orders:
            orders.with_context(skip_confirmation_approval_reset=True).write({
                "confirmation_approval_state": "not_requested",
                "confirmation_requested_by_id": False,
                "confirmation_requested_date": False,
                "confirmation_approved_by_id": False,
                "confirmation_approved_date": False,
                "confirmation_rejection_reason": False,
            })
            for order in orders:
                order.message_post(body=_(
                    "Sales Order confirmation approval reset because commercial or PO data changed."
                ))
        return True

    def action_confirm_quotation(self):
        for order in self:
            if not order.order_line:
                raise UserError(_("Please add at least one line item to the quotation."))
            if is_html_empty(order.note):
                raise ValidationError(_(
                    "Please enter the Terms & Conditions before submitting the quotation."
                ))
            missing_tax_lines = order.order_line.filtered(
                lambda line: not line.display_type and not line.tax_id
            )
            if missing_tax_lines:
                raise ValidationError(_(
                    "Select VAT/Tax on every quotation line before submitting. "
                    "Use an explicit 0%% or Exempt tax where VAT does not apply. Missing on: %s"
                ) % ", ".join(missing_tax_lines.mapped("name")))
            if order.estimation_id:
                currency = order.currency_id or order.company_id.currency_id
                estimation_total = currency.round(order.estimation_id.total_with_profit or 0.0) if currency else (order.estimation_id.total_with_profit or 0.0)
                quotation_total = currency.round(order.amount_untaxed or 0.0) if currency else (order.amount_untaxed or 0.0)
                diff = abs(currency.round(estimation_total - quotation_total) if currency else (estimation_total - quotation_total))
                rounding_tolerance = currency.rounding if currency else 0.01
                if float_compare(diff, rounding_tolerance, precision_rounding=rounding_tolerance) > 0:
                    raise UserError(_("The quotation total must match the estimation total before submission."))
            existing_so = order._find_existing_confirmed_sale_order()
            if existing_so:
                order._validate_revision_execution_floors(existing_so)

        self.write({
            "approval_state": "to_manager",
            "approval_comment": False,
        })
        for order in self:
            order.message_post(body=_("Quotation submitted for approval by %s.") % self.env.user.display_name)
            manager_group = order.env.ref("petroraq_sale_workflow.group_sale_approval_manager", raise_if_not_found=False)
            manager_users = manager_group.users.filtered(lambda u: u.active) - order.create_uid if manager_group else order.env["res.users"]
            if manager_users:
                order._notify_manager_approval()
            else:
                order.with_context(auto_manager_approve=True).action_manager_approve()
        return True

    def action_md_approve(self):
        for order in self:
            if order.approval_state != "to_md":
                raise UserError(_("This quotation is not awaiting MD approval."))
            order.approval_state = "approved"
            order.message_post(body=_("Quotation MD-approved (final approval) by %s.") % self.env.user.display_name)
        return True

    def _check_confirmation_request_requirements(self):
        for order in self:
            if order.state not in ("draft", "sent"):
                raise UserError(_("Only an unconfirmed quotation can be submitted for confirmation approval."))
            if order.approval_state != "approved":
                raise UserError(_("The quotation must receive final quotation approval first."))
            if not order.po_number or not order.po_number.strip():
                raise ValidationError(_("Please enter the customer PO Number."))
            if not order.po_date:
                raise ValidationError(_("Please enter the customer PO Date."))
            if not order.customer_po_attachment_ids:
                raise ValidationError(_("Please upload at least one Customer PO attachment."))

    def _notify_confirmation_approval(self):
        self.ensure_one()
        users = self._get_group_users(
            "petroraq_sale_workflow.group_sale_confirmation_approver"
        ) - self.env.user
        if not users:
            return
        base_url = self.env["ir.config_parameter"].sudo().get_param("web.base.url")
        record_url = f"{base_url}/web#id={self.id}&model=sale.order&view_type=form"
        body_html = _(
            "<p>Sales Order confirmation for <b>%(order)s</b> is waiting for approval.</p>"
            "<p>Customer PO: %(po)s</p><p><a href=\"%(url)s\">Open Quotation</a></p>"
        ) % {"order": self.name, "po": self.po_number, "url": record_url}
        self._notify_approval_users(
            users,
            _("Sales Order confirmation approval: %s") % self.name,
            body_html,
            _("Sales Order confirmation requires approval"),
        )

    def action_request_confirmation_approval(self):
        for order in self:
            if order.confirmation_approval_state == "pending":
                raise UserError(_("This Sales Order confirmation is already waiting for approval."))
            if order.confirmation_approval_state == "approved":
                raise UserError(_("This Sales Order confirmation has already been approved."))
        self._check_confirmation_request_requirements()
        self.with_context(skip_confirmation_approval_reset=True).write({
            "confirmation_approval_state": "pending",
            "confirmation_requested_by_id": self.env.user.id,
            "confirmation_requested_date": fields.Datetime.now(),
            "confirmation_approved_by_id": False,
            "confirmation_approved_date": False,
            "confirmation_rejection_reason": False,
        })
        for order in self:
            order._notify_confirmation_approval()
            order.message_post(body=_("Sales Order confirmation approval requested."))
        return True

    def action_approve_confirmation(self):
        if not self.env.user.has_group(
            "petroraq_sale_workflow.group_sale_confirmation_approver"
        ):
            raise UserError(_("Only a Sales Order Confirmation Approver can approve this request."))
        for order in self:
            if order.confirmation_approval_state != "pending":
                raise UserError(_("This Sales Order confirmation is not waiting for approval."))
            order._check_confirmation_request_requirements()
            order.with_context(skip_confirmation_approval_reset=True).write({
                "confirmation_approval_state": "approved",
                "confirmation_approved_by_id": self.env.user.id,
                "confirmation_approved_date": fields.Datetime.now(),
                "confirmation_rejection_reason": False,
            })
            order.message_post(body=_("Sales Order confirmation approved by %s.") % self.env.user.display_name)
        return True

    def action_open_confirmation_reject_wizard(self):
        self.ensure_one()
        if self.confirmation_approval_state != "pending":
            raise UserError(_("This Sales Order confirmation is not waiting for approval."))
        return {
            "type": "ir.actions.act_window",
            "res_model": "sale.order.reject.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_order_id": self.id,
                "default_rejection_type": "confirmation",
            },
        }

    def action_reject(self):
        for order in self:
            if order.approval_state not in ("to_manager", "to_md", "draft"):
                raise UserError(_("Only waiting approvals can be rejected."))
            order.approval_state = "rejected"
            order.state = "cancel"
            order.message_post(body=_("Quotation rejected by %s.") % self.env.user.display_name)
        return True

    def action_open_reject_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": "sale.order.reject.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_order_id": self.id},
        }

    def action_draft(self):
        res = super().action_draft()
        for order in self:
            order.locked = False
            order.approval_state = "draft"
        return res

    def _action_cancel(self):
        res = super()._action_cancel()
        for order in self:
            order.locked = False
            order.approval_state = "rejected"
        return res

    def action_reset_to_draft(self):
        for order in self:
            if order.approval_state == "rejected":
                order.locked = False
                order.approval_state = "draft"

    def _find_existing_confirmed_sale_order(self):
        """Find the latest confirmed Sales Order associated with this quotation/revision chain."""
        self.ensure_one()

        # 1. Look in old_revision_ids (if this quotation was created as a revision)
        old_orders = self.with_context(active_test=False).old_revision_ids.filtered(
            lambda o: o.id != self.id and (o.state in ("sale", "done") or (o.name and "-SO-" in o.name))
        )
        if old_orders:
            return old_orders.sorted(lambda o: (o.revision_number or 0, o.id))[-1]

        # 2. Look in estimation revision hierarchy (if linked to an estimation)
        if self.estimation_id:
            unrevisioned_est = self.estimation_id.unrevisioned_name or self.estimation_id.name
            estimations = self.env["petroraq.estimation"].with_context(active_test=False).search([
                ("unrevisioned_name", "=", unrevisioned_est),
                ("company_id", "=", self.company_id.id),
            ])
            est_orders = estimations.mapped("sale_order_id").filtered(
                lambda o: o.id != self.id and (o.state in ("sale", "done") or (o.name and "-SO-" in o.name))
            )
            if est_orders:
                return est_orders.sorted(lambda o: (o.revision_number or 0, o.id))[-1]

        # 3. Look in order inquiry (if linked to an inquiry)
        if "order_inquiry_id" in self._fields and self.order_inquiry_id:
            inq_orders = self.order_inquiry_id.sale_order_ids.filtered(
                lambda o: o.id != self.id and (o.state in ("sale", "done") or (o.name and "-SO-" in o.name))
            )
            if inq_orders:
                return inq_orders.sorted(lambda o: (o.revision_number or 0, o.id))[-1]

        return self.env["sale.order"]

    def _check_can_be_revised(self):
        """Allow revising a confirmed Sales Order even with partial deliveries,
        posted/downpayment invoices, or active Work Orders, while blocking:
        1) Orders that are already 100% delivered AND 100% invoiced.
        2) Parallel conflicting revisions when an open draft quotation revision
           already exists (unless bypassed during confirmation of that revision).
        """
        self.ensure_one()
        precision_qty = self.env["decimal.precision"].precision_get("Product Unit of Measure")
        product_lines = self.order_line.filtered(
            lambda l: not l.display_type and not l.is_downpayment and l.product_id
        )
        if product_lines and all(
            float_compare(l.qty_delivered or 0.0, l.product_uom_qty or 0.0, precision_digits=precision_qty) >= 0
            and float_compare(l.qty_invoiced or 0.0, l.product_uom_qty or 0.0, precision_digits=precision_qty) >= 0
            for l in product_lines
        ):
            raise UserError(_(
                "%(order)s cannot be revised: it is already 100%% delivered and invoiced."
            ) % {"order": self.display_name})

        if not self.env.context.get("skip_open_revision_check"):
            open_revs = self.env["sale.order"].with_context(active_test=False).search([
                ("id", "!=", self.id),
                ("old_revision_ids", "in", [self.id]),
                ("state", "in", ("draft", "sent")),
                ("active", "=", True),
            ])
            if open_revs:
                raise UserError(_(
                    "%(order)s already has an open quotation revision in progress: %(rev)s."
                ) % {
                    "order": self.display_name,
                    "rev": ", ".join(open_revs.mapped("name")),
                })

    def _get_committed_pr_qty_by_product(self):
        """Return {product_id: qty} already requested in pending/approved PRs
        for this order's Trading budget or active Work Order budget."""
        self.ensure_one()
        buckets = self.env["crossovered.budget"]
        if "trading_expense_bucket_id" in self._fields and self.trading_expense_bucket_id:
            buckets |= self.trading_expense_bucket_id
        if "work_order_id" in self._fields and self.work_order_id and self.work_order_id.state != "cancel":
            if self.work_order_id.expense_bucket_id:
                buckets |= self.work_order_id.expense_bucket_id
        if not buckets or "purchase.requisition.line" not in self.env:
            return {}
        pr_lines = self.env["purchase.requisition.line"].sudo().search([
            ("requisition_id.expense_bucket_id", "in", buckets.ids),
            ("requisition_id.approval", "in", ("pending", "approved")),
            ("description", "!=", False),
        ])
        committed = {}
        for line in pr_lines:
            pid = line.description.id
            committed[pid] = committed.get(pid, 0.0) + (line.quantity or 0.0)
        return committed

    def _validate_revision_execution_floors(self, existing_so):
        """Ensure revised quotation lines are not deleted or reduced below
        already-delivered, already-invoiced, or committed PR quantities."""
        self.ensure_one()
        if not existing_so:
            return
        precision_qty = self.env["decimal.precision"].precision_get("Product Unit of Measure")
        committed_pr_by_product = existing_so._get_committed_pr_qty_by_product()

        old_product_lines = existing_so.order_line.filtered(
            lambda l: not l.display_type and not l.is_downpayment and l.product_id
        )
        new_product_lines = self.order_line.filtered(
            lambda l: not l.display_type and not l.is_downpayment and l.product_id
        )

        Milestone = self.env["project.milestone"].sudo()
        # 1. Per-line floor check when previous_revision_line_id is linked
        for old_line in old_product_lines:
            reached_ms_qty = sum(Milestone.search([
                ("sale_line_id", "=", old_line.id),
                ("is_reached", "=", True),
            ]).mapped("product_uom_qty"))
            delivered_qty = max(old_line.qty_delivered or 0.0, reached_ms_qty)
            line_floor = max(delivered_qty, old_line.qty_invoiced or 0.0)
            if float_compare(line_floor, 0.0, precision_digits=precision_qty) <= 0:
                continue
            matched_new = new_product_lines.filtered(lambda l: l.previous_revision_line_id.id == old_line.id)
            if matched_new:
                new_qty = sum(matched_new.mapped("product_uom_qty"))
                if float_compare(new_qty, line_floor, precision_digits=precision_qty) < 0:
                    raise ValidationError(_(
                        "Cannot reduce '%(product)s' quantity to %(new_qty)s: "
                        "%(delivered)s already delivered and %(invoiced)s already invoiced."
                    ) % {
                        "product": old_line.product_id.display_name,
                        "new_qty": new_qty,
                        "delivered": delivered_qty,
                        "invoiced": old_line.qty_invoiced or 0.0,
                    })

        # 2. Aggregate per-product floor check (covers deletions & PR commitments)
        old_by_product = {}
        for old_line in old_product_lines:
            pid = old_line.product_id.id
            reached_ms_qty = sum(Milestone.search([
                ("sale_line_id", "=", old_line.id),
                ("is_reached", "=", True),
            ]).mapped("product_uom_qty"))
            delivered_qty = max(old_line.qty_delivered or 0.0, reached_ms_qty)
            entry = old_by_product.setdefault(pid, {"product": old_line.product_id, "delivered": 0.0, "invoiced": 0.0})
            entry["delivered"] += delivered_qty
            entry["invoiced"] += old_line.qty_invoiced or 0.0

        new_qty_by_product = {}
        for new_line in new_product_lines:
            pid = new_line.product_id.id
            new_qty_by_product[pid] = new_qty_by_product.get(pid, 0.0) + (new_line.product_uom_qty or 0.0)

        for pid, info in old_by_product.items():
            pr_qty = committed_pr_by_product.get(pid, 0.0)
            floor_qty = max(info["delivered"], info["invoiced"], pr_qty)
            if float_compare(floor_qty, 0.0, precision_digits=precision_qty) <= 0:
                continue
            new_qty = new_qty_by_product.get(pid, 0.0)
            if float_compare(new_qty, floor_qty, precision_digits=precision_qty) < 0:
                raise ValidationError(_(
                    "Cannot delete or reduce '%(product)s' below %(floor)s "
                    "(Delivered: %(delivered)s, Invoiced: %(invoiced)s, Committed PR: %(pr)s). "
                    "Revised quantity: %(new_qty)s."
                ) % {
                    "product": info["product"].display_name,
                    "floor": floor_qty,
                    "delivered": info["delivered"],
                    "invoiced": info["invoiced"],
                    "pr": pr_qty,
                    "new_qty": new_qty,
                })

    def _cancel_draft_work_orders(self):
        """When an SO revision is created or confirmed, any work order associated
        with this SO that is still in draft state must be moved to cancelled state."""
        WorkOrder = self.env["pr.work.order"].sudo()
        for order in self:
            wo_ids = set()
            if order.work_order_id:
                wo_ids.add(order.work_order_id.id)
            if order.estimation_id and order.estimation_id.work_order_id:
                wo_ids.add(order.estimation_id.work_order_id.id)

            domain = [
                ("state", "=", "draft"),
                "|",
                ("sale_order_id", "=", order.id),
                ("id", "in", list(wo_ids) or [0]),
            ]
            draft_wos = WorkOrder.search(domain)
            for wo in draft_wos:
                wo.write({"state": "cancel"})
                if hasattr(wo, "_sync_work_order_budget_state"):
                    wo._sync_work_order_budget_state("cancel")
                wo.message_post(body=_(
                    "Work Order cancelled automatically because a new revision of Sales Order %s was created."
                ) % order.name)

            if order.work_order_id and order.work_order_id.state == "cancel":
                order.work_order_id = False
            if (
                order.estimation_id
                and order.estimation_id.work_order_id
                and order.estimation_id.work_order_id.state == "cancel"
            ):
                order.estimation_id.with_context(allow_estimation_write=True).work_order_id = False

    def _create_direct_quotation_revision(self):
        """Create a draft quotation revision directly from a confirmed SO that has
        no linked Estimation (e.g. direct Trading Sale Order), keeping the
        confirmed SO active until the revision is approved and confirmed."""
        self.ensure_one()
        company = self.company_id or self.env.company
        base_sq_name = False
        if self.unrevisioned_name and "-SQ-" in self.unrevisioned_name:
            base_sq_name = re.sub(r"-R\d+$", "", self.unrevisioned_name)
        elif self.origin:
            sq_matches = re.findall(r"[A-Za-z0-9_-]*-SQ-[A-Za-z0-9_]+", self.origin)
            if sq_matches:
                base_sq_name = re.sub(r"-R\d+$", "", sq_matches[0])
        if not base_sq_name:
            base_sq_name = re.sub(r"-R\d+$", "", (self.name or "").replace("-SO-", "-SQ-"))

        next_sq_rev = (self.revision_number or 0) + 1
        existing_sq = self.env["sale.order"].with_context(active_test=False).search([
            ("unrevisioned_name", "=", base_sq_name),
            ("company_id", "=", company.id),
        ], order="revision_number desc", limit=1)
        if existing_sq and (existing_sq.revision_number or 0) >= next_sq_rev:
            next_sq_rev = existing_sq.revision_number + 1
        new_sq_name = "%s-R%d" % (base_sq_name, next_sq_rev)

        line_commands = []
        for line in self.order_line.sorted(lambda l: (l.sequence, l.id)):
            if line.is_downpayment:
                continue
            line_vals = {
                "sequence": line.sequence,
                "display_type": line.display_type,
                "name": line.name,
                "product_id": line.product_id.id if line.product_id else False,
                "product_uom_qty": line.product_uom_qty,
                "product_uom": line.product_uom.id if line.product_uom else False,
                "price_unit": line.price_unit,
                "discount": line.discount,
                "tax_id": [(6, 0, line.tax_id.ids)],
                "analytic_distribution": line.analytic_distribution,
                "previous_revision_line_id": line.id,
            }
            if "cost_price_unit" in line._fields:
                line_vals["use_manual_cost_price_unit"] = line.use_manual_cost_price_unit
                line_vals["manual_cost_price_unit"] = line.manual_cost_price_unit
                line_vals["cost_price_unit"] = line.cost_price_unit
            line_commands.append((0, 0, line_vals))

        quotation_vals = {
            "name": new_sq_name,
            "unrevisioned_name": base_sq_name,
            "revision_number": next_sq_rev,
            "partner_id": self.partner_id.id,
            "partner_invoice_id": self.partner_invoice_id.id,
            "partner_shipping_id": self.partner_shipping_id.id,
            "company_id": company.id,
            "currency_id": self.currency_id.id,
            "inquiry_type": self.inquiry_type,
            "payment_term_id": self.payment_term_id.id if self.payment_term_id else False,
            "overhead_percent": self.overhead_percent,
            "risk_percent": self.risk_percent,
            "profit_percent": self.profit_percent,
            "note": self.note,
            "po_number": self.po_number,
            "po_date": self.po_date,
            "state": "draft",
            "approval_state": "draft",
            "confirmation_approval_state": "not_requested",
            "old_revision_ids": [(4, self.id)],
            "work_order_id": False,
            "order_line": line_commands,
        }
        if "order_inquiry_id" in self._fields and self.order_inquiry_id:
            quotation_vals["order_inquiry_id"] = self.order_inquiry_id.id
        if "project_attachment_ids" in self._fields and self.project_attachment_ids:
            quotation_vals["project_attachment_ids"] = [(6, 0, self.project_attachment_ids.ids)]
        new_quotation = self.env["sale.order"].with_company(company).with_context(
            preserve_quotation_revision_name=True,
            skip_sync_price_unit=True,
        ).create(quotation_vals)

        if "customer_po_attachment_ids" in self._fields and self.customer_po_attachment_ids:
            cloned_po = [
                att.sudo().copy({"res_model": "sale.order", "res_id": new_quotation.id}).id
                for att in self.customer_po_attachment_ids
            ]
            new_quotation.sudo().with_context(skip_confirmation_approval_reset=True).write({
                "customer_po_attachment_ids": [(6, 0, cloned_po)],
            })

        new_quotation.message_post(body=_(
            "Created as direct quotation revision %(new)s from confirmed Sales Order %(old)s."
        ) % {"new": new_quotation.name, "old": self.name})
        self.message_post(body=_(
            "Quotation revision %(new)s was initiated directly from this Sales Order."
        ) % {"new": new_quotation.name})

        return {
            "type": "ir.actions.act_window",
            "name": _("Quotation Revision"),
            "res_model": "sale.order",
            "res_id": new_quotation.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_revise_so(self):
        """Initiate a revision for this confirmed Sales Order.

        If linked to an Estimation, revises the Estimation (EST-R1 -> SQ-R1 -> SO-R1).
        Otherwise (e.g. direct Trading SO), creates a draft quotation revision directly.
        """
        self.ensure_one()
        if self.state != "sale":
            raise UserError(_("Only a confirmed Sales Order can be revised."))
        self._check_can_be_revised()
        self._cancel_draft_work_orders()

        if self.estimation_id:
            return self.estimation_id.create_revision()
        return self._create_direct_quotation_revision()

    def _prepare_confirmed_so_data(self):
        self.ensure_one()
        existing_so = self._find_existing_confirmed_sale_order()
        if not existing_so:
            return super()._prepare_confirmed_so_data()

        existing_so._check_can_be_revised()
        existing_so._cancel_draft_work_orders()

        # An existing confirmed Sales Order was found: create a revision of it instead of a new sequence!
        so_name = existing_so.name or ""
        if "-SO-" in so_name:
            base_so_name = re.sub(r"-R\d+$", "", so_name)
        elif existing_so.unrevisioned_name and "-SO-" in existing_so.unrevisioned_name:
            base_so_name = re.sub(r"-R\d+$", "", existing_so.unrevisioned_name)
        else:
            base_so_name = re.sub(r"-R\d+$", "", so_name.replace("-SQ-", "-SO-"))

        so_records = self.env["sale.order"].with_context(active_test=False).search([
            "|",
            ("name", "=like", f"{base_so_name}%"),
            ("unrevisioned_name", "=", base_so_name),
            ("company_id", "=", self.company_id.id),
        ]).filtered(lambda o: "-SQ-" not in (o.name or ""))

        existing_so_revs = [0]
        for rec in so_records:
            if rec.name == base_so_name:
                existing_so_revs.append(0)
            else:
                match = re.search(r"-R(\d+)$", rec.name or "")
                if match:
                    existing_so_revs.append(int(match.group(1)))
                elif rec.revision_number and rec.unrevisioned_name == base_so_name:
                    existing_so_revs.append(rec.revision_number)

        next_revision = max(existing_so_revs) + 1
        new_so_name = "%s-R%d" % (base_so_name, next_revision)
        quo = (self.origin + ", " if self.origin else "") + self.name

        # Ensure existing_so unrevisioned_name matches base_so_name for consistency
        existing_so_write = {
            "active": False,
            "current_revision_id": self.id,
            "state": "cancel",
        }
        if existing_so.unrevisioned_name != base_so_name:
            existing_so_write["unrevisioned_name"] = base_so_name
        preserved_project_sale_line = existing_so.project_id.sale_line_id if existing_so.project_id else False
        existing_so.with_context(skip_remove_trading_bucket=True).write(existing_so_write)
        if preserved_project_sale_line and preserved_project_sale_line.order_id == self:
            existing_so.project_id.sudo().write({"sale_line_id": preserved_project_sale_line.id})

        existing_so.with_context(active_test=False).old_revision_ids.write({
            "current_revision_id": self.id,
        })
        existing_so.message_post(
            body=_("Superseded by new revision %(new)s.") % {"new": new_so_name}
        )

        transfer_vals = {}
        if not self.project_id and existing_so.project_id:
            transfer_vals["project_id"] = existing_so.project_id.id
        if not self.analytic_account_id and existing_so.analytic_account_id:
            transfer_vals["analytic_account_id"] = existing_so.analytic_account_id.id

        if "trading_expense_bucket_id" in self._fields and existing_so.trading_expense_bucket_id and not self.trading_expense_bucket_id:
            transfer_vals["trading_expense_bucket_id"] = existing_so.trading_expense_bucket_id.id
            existing_so.trading_expense_bucket_id.sudo().write({"sale_order_id": self.id})

        vals = {
            "origin": quo,
            "name": new_so_name,
            "unrevisioned_name": base_so_name,
            "revision_number": next_revision,
            "old_revision_ids": [(4, existing_so.id)],
            "work_order_id": False,
        }
        vals.update(transfer_vals)
        return vals

    def _build_revision_line_map(self, existing_so):
        """Map old_line -> new_line deterministically using previous_revision_line_id,
        falling back to ordered product_id matching."""
        self.ensure_one()
        line_map = {}
        old_lines = existing_so.order_line.filtered(
            lambda l: not l.display_type and not l.is_downpayment and l.product_id
        ).sorted(lambda l: (l.sequence, l.id))
        new_lines = self.order_line.filtered(
            lambda l: not l.display_type and not l.is_downpayment and l.product_id
        ).sorted(lambda l: (l.sequence, l.id))

        used_new_ids = set()
        for new_line in new_lines:
            if new_line.previous_revision_line_id and new_line.previous_revision_line_id in old_lines:
                old_line = new_line.previous_revision_line_id
                if old_line not in line_map:
                    line_map[old_line] = new_line
                    used_new_ids.add(new_line.id)

        remaining_new_by_product = {}
        for new_line in new_lines:
            if new_line.id not in used_new_ids:
                remaining_new_by_product.setdefault(new_line.product_id.id, []).append(new_line)

        for old_line in old_lines:
            if old_line in line_map:
                continue
            candidates = remaining_new_by_product.get(old_line.product_id.id) or []
            if candidates:
                line_map[old_line] = candidates.pop(0)
            else:
                # Fallback if product was consolidated onto an already-mapped new line
                same_prod_new = new_lines.filtered(lambda l: l.product_id.id == old_line.product_id.id)[:1]
                if same_prod_new:
                    line_map[old_line] = same_prod_new
        return line_map

    def _carry_over_execution_from_previous_so(self, existing_so):
        """Cancel open backorders on existing_so and re-link done deliveries and
        invoices onto this revision BEFORE super().action_confirm() runs stock rules,
        so Odoo generates deliveries strictly for the remaining delta quantity."""
        self.ensure_one()
        line_map = self._build_revision_line_map(existing_so)

        # 1. Cancel open/undone pickings on the superseded SO
        open_pickings = existing_so.picking_ids.filtered(lambda p: p.state not in ("done", "cancel"))
        if open_pickings:
            open_pickings.sudo().action_cancel()

        # 2. Re-link done pickings & moves to this revision
        done_pickings = existing_so.picking_ids.filtered(lambda p: p.state == "done")
        for picking in done_pickings:
            picking.sudo().write({"sale_id": self.id})
            for move in picking.move_ids:
                if move.sale_line_id and move.sale_line_id in line_map:
                    move.sudo().write({"sale_line_id": line_map[move.sale_line_id].id})

        # 3. Re-link regular invoice lines
        for old_line, new_line in line_map.items():
            if old_line.invoice_lines:
                old_line.invoice_lines.sudo().write({
                    "sale_line_ids": [(3, old_line.id), (4, new_line.id)],
                })

        # 4. Carry over downpayment lines & their invoice links
        dp_old_lines = existing_so.order_line.filtered(lambda l: l.is_downpayment and l.invoice_lines)
        for old_dp in dp_old_lines:
            dp_vals = {
                "order_id": self.id,
                "sequence": old_dp.sequence,
                "display_type": old_dp.display_type,
                "name": old_dp.name,
                "product_id": old_dp.product_id.id if old_dp.product_id else False,
                "product_uom_qty": 0.0,
                "product_uom": old_dp.product_uom.id if old_dp.product_uom else False,
                "price_unit": old_dp.price_unit,
                "tax_id": [(6, 0, old_dp.tax_id.ids)],
                "is_downpayment": True,
                "previous_revision_line_id": old_dp.id,
            }
            new_dp = self.env["sale.order.line"].with_context(
                skip_sync_price_unit=True,
                skip_confirmation_approval_reset=True,
            ).sudo().create(dp_vals)
            old_dp.invoice_lines.sudo().write({
                "sale_line_ids": [(3, old_dp.id), (4, new_dp.id)],
            })
            if "dp_source_sale_line_id" in old_dp.invoice_lines._fields:
                dp_src_lines = old_dp.invoice_lines.filtered(lambda invl: invl.dp_source_sale_line_id == old_dp)
                if dp_src_lines:
                    dp_src_lines.sudo().write({"dp_source_sale_line_id": new_dp.id})

        # 5. Carry over Project and Milestones BEFORE super().action_confirm()
        # so sale_project._timesheet_service_generation() reuses them instead
        # of creating duplicates. (Project.sale_line_id and Tasks are re-linked
        # right after confirm so _ensure_sale_order_linked() does not confirm/recurse
        # on a draft SO.)
        self._carry_over_project_and_milestones(existing_so, line_map)

        self.order_line.invalidate_recordset([
            "qty_delivered", "qty_invoiced", "move_ids", "invoice_lines",
            "reached_milestones_ids", "project_id", "task_id",
        ])
        self.invalidate_recordset(["project_ids", "project_count", "milestone_count"])

    def _carry_over_project_and_milestones(self, existing_so, line_map):
        """Re-link Milestones and line project_id/task_id from existing_so
        to this revision BEFORE sale_project._timesheet_service_generation runs,
        preserving delivered milestone quantities when line quantities change."""
        self.ensure_one()
        precision_qty = self.env["decimal.precision"].precision_get("Product Unit of Measure")
        Milestone = self.env["project.milestone"].sudo()

        if existing_so.project_id and not self.project_id:
            self.sudo().write({"project_id": existing_so.project_id.id})

        for old_line, new_line in line_map.items():
            line_vals = {}
            if old_line.project_id:
                line_vals["project_id"] = old_line.project_id.id
            if old_line.task_id:
                line_vals["task_id"] = old_line.task_id.id
            if line_vals:
                new_line.sudo().write(line_vals)

            # Copy milestones to new_line (preserving old_line's milestones on the previous SO)
            milestones = Milestone.search([("sale_line_id", "=", old_line.id)])
            qty_changed = (
                float_compare(new_line.product_uom_qty, old_line.product_uom_qty, precision_digits=precision_qty) != 0
            )
            for milestone in milestones:
                old_delivered_qty = milestone.product_uom_qty
                copy_vals = {
                    "sale_line_id": new_line.id,
                    "deadline": milestone.deadline,
                    "is_reached": milestone.is_reached,
                    "quantity_percentage": (
                        min(1.0, max(0.0, old_delivered_qty / new_line.product_uom_qty))
                        if qty_changed and new_line.product_uom_qty > 0
                        else milestone.quantity_percentage
                    ),
                }
                new_milestone = milestone.copy(copy_vals)
                if milestone.task_ids:
                    milestone.task_ids.sudo().write({"milestone_id": new_milestone.id})

    def _relink_tasks_after_confirm(self, existing_so):
        """Re-link project.project.sale_line_id and project.task records from
        existing_so to this confirmed revision (runs after super().action_confirm()
        when state != 'draft' so _ensure_sale_order_linked() does not recurse)."""
        self.ensure_one()
        line_map = self._build_revision_line_map(existing_so)
        Project = self.env["project.project"].sudo()
        Task = self.env["project.task"].sudo()
        for old_line, new_line in line_map.items():
            linked_projects = Project.search([("sale_line_id", "=", old_line.id)])
            if old_line.project_id and (not old_line.project_id.sale_line_id or old_line.project_id.sale_line_id == old_line):
                linked_projects |= old_line.project_id.sudo()
            if linked_projects:
                linked_projects.write({"sale_line_id": new_line.id})

            linked_tasks = Task.search([("sale_line_id", "=", old_line.id)])
            if old_line.task_id:
                linked_tasks |= old_line.task_id.sudo()
            if linked_tasks:
                linked_tasks.write({
                    "sale_line_id": new_line.id,
                    "sale_order_id": self.id,
                })
        if existing_so.project_id and not existing_so.project_id.sale_line_id:
            first_service_line = next(
                (new_l for new_l in line_map.values() if new_l.is_service),
                False,
            )
            if first_service_line:
                existing_so.project_id.sudo().write({"sale_line_id": first_service_line.id})
        remaining_tasks = Task.search([("sale_order_id", "=", existing_so.id)])
        if remaining_tasks:
            remaining_tasks.write({"sale_order_id": self.id})
        self.invalidate_recordset(["tasks_ids", "tasks_count", "project_ids", "project_count"])

    def action_confirm(self):
        for order in self:
            if not order.order_line:
                raise UserError(_("Please add at least one line item to the quotation."))
            if order.approval_state != "approved":
                raise UserError(_("You cannot confirm the order before final approval."))
            if order.confirmation_approval_state != "approved":
                raise UserError(_("You cannot confirm the Sales Order before confirmation approval."))
            if not order.po_number or not order.po_number.strip():
                raise ValidationError(_("Please enter the customer PO Number before confirming the quotation."))
            if not order.po_date:
                raise ValidationError(_("Please enter the customer PO Date before confirming the quotation."))
            if not order.customer_po_attachment_ids:
                raise ValidationError(_("Please upload the Customer PO attachment before confirming the quotation."))
            if is_html_empty(order.note):
                raise ValidationError(_("Please enter the Terms & Conditions before confirming the Sales Order."))

        existing_so_by_order = {order.id: order._find_existing_confirmed_sale_order() for order in self}
        previous_wo_by_order = {}
        for order in self:
            existing_so = existing_so_by_order.get(order.id)
            if existing_so:
                order._validate_revision_execution_floors(existing_so)
                if "work_order_id" in existing_so._fields and existing_so.work_order_id:
                    previous_wo_by_order[order.id] = existing_so.work_order_id
                order._carry_over_execution_from_previous_so(existing_so)

        locked_orders = self.filtered("locked")
        if locked_orders:
            locked_orders.action_unlock()

        try:
            res = super(SaleOrder, self.with_context(
                skip_confirmation_approval_reset=True,
                skip_open_revision_check=True,
            )).action_confirm()
        finally:
            if locked_orders:
                locked_orders.action_lock()

        for order in self:
            existing_so = existing_so_by_order.get(order.id)
            if existing_so:
                order._relink_tasks_after_confirm(existing_so)
                order.message_post(
                    body=_("Confirmed as revision %(new)s of Sales Order %(old)s.") % {
                        "new": order.name,
                        "old": existing_so.name,
                    }
                )
                prev_wo = previous_wo_by_order.get(order.id)
                if prev_wo and prev_wo.state not in ("draft", "cancel", "done") and hasattr(prev_wo, "_create_revision_for_sale_order"):
                    prev_wo._create_revision_for_sale_order(order)
                elif order.work_order_id:
                    try:
                        if order.estimation_id:
                            order.estimation_id._sync_work_order_from_estimation(order.work_order_id)
                        else:
                            order._sync_work_order_from_quotation(order.work_order_id)
                    except Exception:
                        pass

        return res

    def action_confirm_after_approval(self):
        """Explicit UI entry point; action_confirm remains the server-side guard."""
        return self.action_confirm()

    def _get_quotation_section_amounts(self):
        self.ensure_one()
        amounts = {}
        current_section = False
        for line in self.order_line.sorted(lambda order_line: (order_line.sequence, order_line.id)):
            if line.display_type == "line_section":
                current_section = line.name
                amounts.setdefault(current_section, 0.0)
                continue
            if line.display_type or line.is_downpayment or not line.product_id:
                continue
            section_name = current_section or _("General")
            amounts.setdefault(section_name, 0.0)
            amounts[section_name] += (line.cost_price_unit or 0.0) * (
                line.product_uom_qty or 0.0
            )
        return amounts

    def _sync_work_order_cost_centers_from_quotation(self, work_order):
        self.ensure_one()
        analytic_model = self.env["account.analytic.account"].sudo()
        wo_cost_center_model = self.env["pr.work.order.cost.center"].sudo()
        analytic_plan = self.env.ref("pr_account.pr_account_analytic_plan_our_project", raise_if_not_found=False)
        existing_by_section = {
            line.section_name: line
            for line in work_order.cost_center_ids.filtered("section_name")
        }

        for section_name, amount in self._get_quotation_section_amounts().items():
            cost_center = existing_by_section.get(section_name)
            if not cost_center:
                analytic_vals = {
                    "name": work_order._format_section_cost_center_name(section_name),
                    "company_id": self.company_id.id,
                    "partner_id": self.partner_id.id,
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
                    "partner_id": self.partner_id.id,
                    "department_id": False,
                    "section_id": False,
                })
                continue

            vals = {"partner_id": self.partner_id.id}
            if cost_center.analytic_account_id:
                analytic_vals = {"partner_id": self.partner_id.id}
                if "budget_allowance" in cost_center.analytic_account_id._fields:
                    analytic_vals["budget_allowance"] = amount
                cost_center.analytic_account_id.sudo().write(analytic_vals)
            cost_center.write(vals)

    def _prepare_work_order_boq_lines_from_quotation(self):
        self.ensure_one()
        lines = []
        current_section = False
        for line in self.order_line.sorted(lambda order_line: (order_line.sequence, order_line.id)):
            if line.display_type == "line_section":
                current_section = line.name
                lines.append({
                    "display_type": "line_section",
                    "name": line.name,
                    "product_id": False,
                    "uom_id": False,
                    "qty": 0.0,
                    "unit_cost": 0.0,
                    "section_name": current_section,
                    "sale_order_line_id": line.id,
                    "estimation_line_id": False,
                })
                continue
            if line.display_type == "line_note":
                lines.append({
                    "display_type": "line_note",
                    "name": line.name,
                    "product_id": False,
                    "uom_id": False,
                    "qty": 0.0,
                    "unit_cost": 0.0,
                    "section_name": current_section,
                    "sale_order_line_id": line.id,
                    "estimation_line_id": False,
                })
                continue
            if line.is_downpayment or not line.product_id:
                continue
            section_name = current_section or _("General")
            precision_qty = self.env["decimal.precision"].precision_get("Product Unit of Measure")
            precision_cost = self.env["decimal.precision"].precision_get("Product Price")
            lines.append({
                "display_type": "product",
                "name": line.name or line.product_id.display_name,
                "product_id": line.product_id.id,
                "uom_id": (line.product_uom or line.product_id.uom_id).id,
                "qty": float_round(line.product_uom_qty or 0.0, precision_digits=precision_qty),
                "unit_cost": float_round(line.cost_price_unit or 0.0, precision_digits=precision_cost),
                "section_name": section_name,
                "sale_order_line_id": line.id,
                "estimation_line_id": False,
            })
        return lines

    def _match_existing_quotation_boq_line(self, existing_lines, used_lines, target):
        used_line_ids = set(used_lines.ids)
        source_line = target.get("sale_order_line_id")
        if source_line:
            match = existing_lines.filtered(
                lambda line: line.sale_order_line_id.id == source_line and line.id not in used_line_ids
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

    def _quotation_boq_line_has_commitments(self, boq_line, work_order):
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
            analytic_ids = {
                str(key_part).strip()
                for key in distribution
                for key_part in str(key).split(",")
            }
            if str(analytic.id) in analytic_ids:
                return True
        return False

    def _sync_work_order_boq_lines_from_quotation(self, work_order):
        self.ensure_one()
        target_lines = self._prepare_work_order_boq_lines_from_quotation()
        existing_lines = work_order.boq_line_ids.sorted(lambda line: (line.sequence, line.id))
        used_lines = self.env["pr.work.order.boq"]
        sequence = 10

        for target in target_lines:
            target = dict(target, sequence=sequence)
            sequence += 10
            match = self._match_existing_quotation_boq_line(existing_lines, used_lines, target)
            if match:
                match.with_context(skip_estimation_sync=True).write(target)
                used_lines |= match
            else:
                used_lines |= self.env["pr.work.order.boq"].with_context(skip_estimation_sync=True).create(
                    dict(target, work_order_id=work_order.id)
                )

        obsolete_lines = existing_lines - used_lines
        for line in obsolete_lines:
            if line.display_type == "product" and self._quotation_boq_line_has_commitments(line, work_order):
                line.write({"qty": 0.0, "unit_cost": 0.0, "sequence": sequence})
                sequence += 10
            elif line.display_type == "product":
                line.unlink()
            else:
                line.write({"sequence": sequence})
                sequence += 10

    def _sync_work_order_tasks_from_quotation(self, work_order):
        self.ensure_one()
        project = work_order.project_id
        if not project:
            return
        existing_task_names = set(work_order.task_ids.mapped("name"))
        section_names = list(self._get_quotation_section_amounts())
        for section_name in section_names:
            if section_name in existing_task_names:
                continue
            self.env["project.task"].create({
                "name": section_name,
                "project_id": project.id,
                "work_order_id": work_order.id,
                "company_id": work_order.company_id.id,
            })

    def _sync_work_order_from_quotation(self, work_order):
        self.ensure_one()
        work_order.ensure_one()
        if work_order.state in ("done", "cancel"):
            raise UserError(_("Completed or cancelled Work Orders cannot be synced."))

        work_order_vals = {
            "sale_order_id": self.id,
            "company_id": self.company_id.id,
            "partner_id": self.partner_id.id,
            "contract_amount": self.final_grand_total or self.amount_total,
            "overhead_percent": self.overhead_percent or 0.0,
            "risk_percent": self.risk_percent or 0.0,
            "profit_percent": self.profit_percent or 0.0,
        }
        if self.project_id:
            work_order_vals["project_id"] = self.project_id.id
        if self.analytic_account_id:
            work_order_vals["analytic_account_id"] = self.analytic_account_id.id
        work_order.with_context(skip_estimation_sync=True).write(work_order_vals)

        self._sync_work_order_cost_centers_from_quotation(work_order)
        self._sync_work_order_boq_lines_from_quotation(work_order)
        self._sync_work_order_tasks_from_quotation(work_order)
        work_order._ensure_project_expense_bucket(sync_budget=True)
        if "last_source_sync_date" in work_order._fields:
            work_order.write({"last_source_sync_date": fields.Datetime.now()})
        work_order.message_post(body=_("Work Order and budget were synced from quotation %s.") % self.name)
        return work_order

    def action_sync_work_order_budget(self):
        self.ensure_one()
        if not self.env.user.has_group("pr_work_order.custom_group_work_order_user"):
            raise UserError(_("Only users in the Work Order / Estimation group can sync Work Orders."))
        if not self.work_order_id:
            raise UserError(_("No Work Order is linked to this quotation."))
        if self.estimation_id:
            self.estimation_id._sync_work_order_from_estimation(self.work_order_id)
        else:
            self._sync_work_order_from_quotation(self.work_order_id)
        return {
            "type": "ir.actions.act_window",
            "name": _("Work Order"),
            "res_model": "pr.work.order",
            "res_id": self.work_order_id.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_quotation_send(self):
        self.ensure_one()

        if self.approval_state != "approved":
            raise UserError(_("You can only send the quotation to the customer after final approval."))

        self.order_line._validate_analytic_distribution()

        lang = self.env.context.get("lang")

        if self.env.context.get("proforma"):
            mail_template = self.env.ref(
                "petroraq_sale_workflow.petroraq_custom_proforma_email",
                raise_if_not_found=False,
            )
        else:
            mail_template = self.env.ref(
                "petroraq_sale_workflow.petroraq_custom_sale_email",
                raise_if_not_found=False,
            ) or self._find_mail_template()

        if mail_template and mail_template.lang:
            lang = mail_template._render_lang(self.ids)[self.id]

        partner_ids = []
        if self.partner_id:
            partner_ids.append(self.partner_id.id)

        if self.order_inquiry_id and self.order_inquiry_id.contact_partner_id:
            partner_ids.append(self.order_inquiry_id.contact_partner_id.id)

        ctx = {
            "default_model": "sale.order",
            "default_res_ids": self.ids,
            "default_template_id": mail_template.id if mail_template else None,
            "default_composition_mode": "comment",
            "mark_so_as_sent": True,
            "default_email_layout_xmlid": "mail.mail_notification_layout_with_responsible_signature",
            "proforma": self.env.context.get("proforma", False),
            "force_email": True,
            "model_description": self.with_context(lang=lang).type_name,
            "default_partner_ids": [(6, 0, list(set(partner_ids)))],
        }

        return {
            "type": "ir.actions.act_window",
            "view_mode": "form",
            "res_model": "mail.compose.message",
            "views": [(False, "form")],
            "target": "new",
            "context": ctx,
        }

    @api.model
    def translate_sale_name(self, name):
        if not name:
            return ""
        numerals_map = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
        return str(name).translate(numerals_map)

    @api.model
    def convert_phone_to_eastern_arabic_numerals(self, value):
        if not value:
            return ""
        numerals_map = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
        return str(value).translate(numerals_map)

    @api.model
    def format_sale_report_date(self, value):
        if not value:
            return ""
        return format_date(self.env, fields.Date.to_date(value))


class WorkOrderBOQ(models.Model):
    _inherit = "pr.work.order.boq"

    sale_order_line_id = fields.Many2one(
        "sale.order.line",
        string="Quotation Line",
        readonly=True,
        copy=False,
        ondelete="set null",
    )

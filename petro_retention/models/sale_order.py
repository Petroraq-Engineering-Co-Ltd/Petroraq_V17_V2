from odoo import Command, api, fields, models, _
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = "sale.order"

    retention_base = fields.Selection(
        selection=[
            ("untaxed", "Untaxed Amount"),
            ("taxed", "Taxed Amount"),
        ],
        string="Retention Base",
        default="untaxed",
        required=True,
        copy=False,
        help="Choose whether retention is calculated without tax ('Untaxed Amount') or with tax ('Taxed Amount').",
    )

    retention_percent = fields.Float(
        string="Retention (%)",
        digits=(16, 4),
        default=0.0,
        copy=False,
        help="Retention percentage withheld from each invoice (based on invoice base).",
    )

    retention_amount_total = fields.Monetary(
        string="Retention Amount",
        currency_field="currency_id",
        compute="_compute_retention_totals",
        compute_sudo=True,
        inverse="_inverse_retention_amount_total",
        store=True,
        copy=False,
        help="Total retention to be withheld across all invoices (computed from %). You can edit it; % will be recalculated.",
    )

    retention_withheld_total = fields.Monetary(
        string="Retention Withheld",
        currency_field="currency_id",
        compute="_compute_retention_totals",
        compute_sudo=True,
        store=False,
        copy=False,
        help="Total retention amount already deducted across posted customer invoices for this order.",
    )

    retention_remaining = fields.Monetary(
        string="Retention Remaining",
        currency_field="currency_id",
        compute="_compute_retention_totals",
        compute_sudo=True,
        store=False,
        copy=False,
        help="Remaining retention amount still to be deducted on future invoices for this order (Retention Amount minus Retention Withheld).",
    )

    retention_invoice_ids = fields.One2many(
        "account.move",
        "retention_sale_order_id",
        string="Retention Invoices",
        copy=False,
    )

    retention_invoiced_amount = fields.Monetary(
        string="Retention Invoiced",
        currency_field="currency_id",
        compute="_compute_retention_totals",
        compute_sudo=True,
        store=False,
        copy=False,
        help="Total retention amount already billed via separate retention invoices for this order.",
    )

    retention_to_invoice = fields.Monetary(
        string="Retention To Invoice",
        currency_field="currency_id",
        compute="_compute_retention_totals",
        compute_sudo=True,
        store=False,
        copy=False,
        help="Remaining retention amount available to bill on a separate retention invoice.",
    )

    # -------------------------
    # Helpers
    # -------------------------
    def _retention_base_amount(self):
        """Return the order base amount (untaxed or taxed total) for retention."""
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        if self.retention_base == "untaxed":
            return currency.round(self.amount_untaxed or 0.0)
        return currency.round(self.amount_total or 0.0)

    def _retention_total_amount(self):
        """Total retention based on the selected retention base."""
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        base = self._retention_base_amount()
        return currency.round(base * (self.retention_percent or 0.0) / 100.0)

    def _retention_withheld_amount(self):
        """Net withheld from posted regular invoices/refunds using the tracked invoice retention amount."""
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        invoices = self.invoice_ids.filtered(
            lambda m: m.state == "posted"
            and not m.is_retention_invoice
            and m.move_type in ("out_invoice", "out_refund")
        )
        if not invoices:
            return 0.0

        withheld = 0.0
        for move in invoices:
            amount = currency.round(move.retention_deduct_amount or 0.0)
            if move.move_type == "out_refund":
                withheld -= amount
            else:
                withheld += amount
        return max(0.0, currency.round(withheld))

    def _retention_invoiced_amount_calc(self):
        """Net retention already billed on non-cancelled standalone retention invoices."""
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        ret_invoices = self.retention_invoice_ids.filtered(
            lambda m: m.state != "cancel" and m.move_type in ("out_invoice", "out_refund")
        )
        if not ret_invoices:
            return 0.0

        invoiced = 0.0
        for move in ret_invoices:
            amount = currency.round(move.amount_total or 0.0)
            if move.move_type == "out_refund":
                invoiced -= amount
            else:
                invoiced += amount
        return max(0.0, currency.round(invoiced))

    def _retention_remaining_amount(self):
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        total = currency.round(self.retention_amount_total or 0.0)
        withheld = currency.round(self._retention_withheld_amount())
        return max(0.0, currency.round(total - withheld))

    def _get_retention_product(self):
        """Return the configured retention product, falling back to the module default."""
        param_val = self.env["ir.config_parameter"].sudo().get_param(
            "petro_retention.retention_product_id"
        )
        product = self.env["product.product"]
        if param_val:
            try:
                product = product.browse(int(param_val)).exists()
            except (TypeError, ValueError):
                product = self.env["product.product"]
        if not product:
            product = self.env.ref(
                "petro_retention.product_retention_deduction",
                raise_if_not_found=False,
            )
        if not product:
            raise UserError(
                _("Retention Product is not configured. Please set it in Sales Settings.")
            )
        return product

    def _get_retention_untaxed_tax(self):
        """Return the configured 0% sale tax for untaxed retention lines, or an active company fallback."""
        self.ensure_one()
        tax_model = self.env["account.tax"]
        param_val = self.env["ir.config_parameter"].sudo().get_param(
            "petro_retention.retention_untaxed_tax_id"
        )
        tax = tax_model
        if param_val:
            try:
                candidate = tax_model.browse(int(param_val)).exists()
                if (
                    candidate
                    and candidate.active
                    and candidate.type_tax_use == "sale"
                    and candidate.amount == 0.0
                    and candidate.company_id == self.company_id
                ):
                    tax = candidate
            except (TypeError, ValueError):
                tax = tax_model
        if not tax:
            domain = [
                ("company_id", "=", self.company_id.id),
                ("type_tax_use", "=", "sale"),
                ("amount", "=", 0.0),
                ("active", "=", True),
            ]
            candidates = tax_model.search(domain, order="id asc")
            if candidates and "l10n_sa_exemption_reason_code" in tax_model._fields:
                sa_tax = candidates.filtered("l10n_sa_exemption_reason_code")[:1]
                tax = sa_tax or candidates[:1]
            else:
                tax = candidates[:1]
        return tax

    def _prepare_retention_line_vals(
        self,
        retention_product,
        source_lines,
        target_amount,
        quantity_sign=1.0,
        is_retention_line=False,
        name=None,
    ):
        """Build invoice line dicts for either a negative deduction or a positive retention invoice."""
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        target_amount = currency.round(target_amount or 0.0)
        if currency.is_zero(target_amount):
            return []

        line_name = name or _("Retention (%g%%) - %s", self.retention_percent, self.name)
        if self.retention_base == "untaxed":
            untaxed_tax = self._get_retention_untaxed_tax()
            return [
                {
                    "product_id": retention_product.id,
                    "name": line_name,
                    "quantity": 1.0,
                    "price_unit": quantity_sign * target_amount,
                    "tax_ids": [Command.set(untaxed_tax.ids)] if untaxed_tax else [Command.clear()],
                    "is_retention_line": is_retention_line,
                }
            ]

        total_source = currency.round(sum(source_lines.mapped("price_total")) or 0.0)
        if total_source <= 0.0:
            return [
                {
                    "product_id": retention_product.id,
                    "name": line_name,
                    "quantity": 1.0,
                    "price_unit": quantity_sign * target_amount,
                    "tax_ids": [Command.clear()],
                    "is_retention_line": is_retention_line,
                }
            ]

        tax_field = "tax_ids" if "tax_ids" in source_lines._fields else "tax_id"
        grouped = {}
        for line in source_lines:
            tax_key = tuple(sorted(line[tax_field].ids))
            grouped.setdefault(tax_key, self.env[source_lines._name])
            grouped[tax_key] |= line

        result = []
        remaining_target = target_amount
        group_items = list(grouped.items())
        for idx, (tax_key, group_lines) in enumerate(group_items):
            if idx == len(group_items) - 1:
                group_target_total = remaining_target
            else:
                group_total = currency.round(sum(group_lines.mapped("price_total")) or 0.0)
                group_target_total = currency.round(target_amount * (group_total / total_source))
                remaining_target = currency.round(remaining_target - group_target_total)

            if currency.is_zero(group_target_total):
                continue

            group_total = currency.round(sum(group_lines.mapped("price_total")) or 0.0)
            group_untaxed = currency.round(sum(group_lines.mapped("price_subtotal")) or 0.0)
            if group_total > 0.0 and group_untaxed > 0.0:
                price_unit = currency.round(group_target_total * (group_untaxed / group_total))
            else:
                price_unit = group_target_total

            result.append(
                {
                    "product_id": retention_product.id,
                    "name": line_name,
                    "quantity": 1.0,
                    "price_unit": quantity_sign * price_unit,
                    "tax_ids": [Command.set(list(tax_key))] if tax_key else [Command.clear()],
                    "is_retention_line": is_retention_line,
                }
            )
        return result

    # -------------------------
    # Computes / inverse
    # -------------------------
    @api.depends(
        "amount_untaxed",
        "amount_total",
        "retention_base",
        "retention_percent",
        "invoice_ids.state",
        "invoice_ids.move_type",
        "invoice_ids.is_retention_invoice",
        "invoice_ids.retention_deduct_amount",
        "retention_invoice_ids.state",
        "retention_invoice_ids.move_type",
        "retention_invoice_ids.amount_total",
    )
    def _compute_retention_totals(self):
        for order in self:
            total = order._retention_total_amount()
            withheld = order._retention_withheld_amount()
            invoiced = order._retention_invoiced_amount_calc()
            currency = order.currency_id or order.company_id.currency_id
            order.retention_amount_total = total
            order.retention_withheld_total = withheld
            order.retention_remaining = max(0.0, currency.round(total - withheld))
            order.retention_invoiced_amount = invoiced
            order.retention_to_invoice = max(0.0, currency.round(total - invoiced))

    @api.depends("retention_invoice_ids")
    def _get_invoiced(self):
        super()._get_invoiced()
        for order in self:
            if order.retention_invoice_ids:
                all_invoices = order.invoice_ids | order.retention_invoice_ids
                order.invoice_ids = all_invoices
                order.invoice_count = len(all_invoices)

    def _inverse_retention_amount_total(self):
        """If user enters Retention Amount, compute the % from the selected retention base."""
        for order in self:
            currency = order.currency_id or order.company_id.currency_id
            base = order._retention_base_amount()
            if currency.is_zero(base):
                order.retention_percent = 0.0
                continue
            amt = currency.round(order.retention_amount_total or 0.0)
            order.retention_percent = (amt / base) * 100.0

    @api.onchange("retention_amount_total")
    def _onchange_retention_amount_total(self):
        """Keep Retention (%) in sync in the form view when Retention Amount is edited."""
        self._inverse_retention_amount_total()
        for order in self:
            order.retention_remaining = order._retention_remaining_amount()

    # -------------------------
    # Invoice hook & standalone retention invoice
    # -------------------------
    def _check_can_create_retention_invoice(self):
        """Validate that the SO is fully invoiced and all regular invoices are posted and paid."""
        self.ensure_one()
        if self.state != "sale":
            raise UserError(_("You can only create a retention invoice for a confirmed Sale Order."))
        if (self.retention_percent or 0.0) <= 0.0:
            raise UserError(_("Please set a Retention (%) greater than 0 before creating a retention invoice."))
        if self.invoice_status != "invoiced":
            raise UserError(
                _("You cannot create a retention invoice until the Sale Order is fully invoiced.")
            )

        regular_invoices = self.invoice_ids.filtered(
            lambda m: not m.is_retention_invoice
            and m.state != "cancel"
            and m.move_type in ("out_invoice", "out_refund")
        )
        posted_out_invoices = regular_invoices.filtered(
            lambda m: m.state == "posted" and m.move_type == "out_invoice"
        )
        if not posted_out_invoices:
            raise UserError(
                _("You cannot create a retention invoice until at least one customer invoice is posted and paid.")
            )

        unposted_invoices = regular_invoices.filtered(lambda m: m.state != "posted")
        if unposted_invoices:
            raise UserError(
                _(
                    "All regular invoices must be posted before creating a retention invoice. Unposted: %s",
                    ", ".join(unposted_invoices.mapped("name")),
                )
            )

        unpaid_invoices = regular_invoices.filtered(lambda m: m.payment_state != "paid")
        if unpaid_invoices:
            raise UserError(
                _(
                    "All regular invoices must be paid before creating a retention invoice. Unpaid: %s",
                    ", ".join(unpaid_invoices.mapped("name")),
                )
            )

    def action_create_retention_invoice(self):
        """Create a standalone customer invoice for the un-invoiced retention amount."""
        self._check_can_create_retention_invoice()

        currency = self.currency_id or self.company_id.currency_id
        to_invoice = currency.round(self.retention_to_invoice or 0.0)
        if currency.is_zero(to_invoice) or to_invoice <= 0.0:
            raise UserError(_("There is no remaining retention amount to invoice for this Sale Order."))

        retention_product = self._get_retention_product()
        so_lines = self.order_line.filtered(
            lambda l: l.display_type in (False, "product")
            and not getattr(l, "is_downpayment", False)
            and not getattr(l, "is_retention", False)
        )
        line_vals = self._prepare_retention_line_vals(
            retention_product,
            so_lines,
            to_invoice,
            quantity_sign=1.0,
            is_retention_line=False,
            name=_("Retention (%g%%) - %s", self.retention_percent, self.name),
        )
        if not line_vals:
            raise UserError(_("Unable to prepare retention invoice lines for this Sale Order."))

        move_vals = {
            "move_type": "out_invoice",
            "is_retention_invoice": True,
            "retention_sale_order_id": self.id,
            "partner_id": self.partner_invoice_id.id,
            "currency_id": self.currency_id.id,
            "company_id": self.company_id.id,
            "invoice_origin": self.name,
            "fiscal_position_id": self.fiscal_position_id.id,
            "invoice_payment_term_id": self.payment_term_id.id,
            "invoice_user_id": self.user_id.id,
            "invoice_line_ids": [Command.create(vals) for vals in line_vals],
        }
        move = self.env["account.move"].create(move_vals)
        return {
            "type": "ir.actions.act_window",
            "name": _("Retention Invoice"),
            "res_model": "account.move",
            "res_id": move.id,
            "view_mode": "form",
            "target": "current",
        }

    def _create_invoices(self, grouped=False, final=False, date=None):
        moves = super()._create_invoices(grouped=grouped, final=final, date=date)
        if not moves:
            return moves

        remaining_map = {}
        for order in self:
            currency = order.currency_id or order.company_id.currency_id
            remaining_map[order.id] = currency.round(order._retention_remaining_amount())

        retention_product = False
        for move in moves:
            if move.is_retention_invoice:
                continue
            invoice_lines = move.invoice_line_ids.filtered(
                lambda l: l.display_type in (False, "product")
                and not getattr(l, "is_downpayment", False)
                and not l.is_retention_line
                and not ("dp_source_sale_line_id" in l._fields and l.dp_source_sale_line_id)
            )
            deduction_line_vals = []
            for order in move.invoice_line_ids.mapped("sale_line_ids.order_id"):
                currency = order.currency_id or order.company_id.currency_id
                retention_pct = order.retention_percent or 0.0
                if retention_pct <= 0:
                    continue

                remaining = currency.round(remaining_map.get(order.id, 0.0))
                if currency.is_zero(remaining):
                    continue

                order_lines = invoice_lines.filtered(
                    lambda l: order in l.sale_line_ids.order_id
                )
                amount_field = "price_subtotal" if order.retention_base == "untaxed" else "price_total"
                invoice_base = currency.round(sum(order_lines.mapped(amount_field)) or 0.0)
                if invoice_base <= 0:
                    continue

                target = min(remaining, currency.round(invoice_base * retention_pct / 100.0))
                if currency.is_zero(target):
                    continue

                if not retention_product:
                    retention_product = order._get_retention_product()

                deduction_line_vals.extend(
                    order._prepare_retention_line_vals(
                        retention_product,
                        order_lines,
                        target,
                        quantity_sign=-1.0,
                        is_retention_line=True,
                        name=_("Retention Deduction (%g%%) - %s", order.retention_percent, order.name),
                    )
                )
                remaining_map[order.id] = currency.round(remaining - target)

            if deduction_line_vals:
                move.with_context(check_move_validity=False).write(
                    {"invoice_line_ids": [Command.create(vals) for vals in deduction_line_vals]}
                )

        return moves
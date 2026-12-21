from odoo import api, fields, models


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
        help="Choose whether retention is calculated with tax ('Untaxed Amount') or without tax ('Taxed Amount').",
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

    # -------------------------
    # Helpers
    # -------------------------
    def _retention_base_amount(self):
        """Return the order base amount (untaxed or taxed total) for retention."""
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        if self.retention_base == "taxed":
            return currency.round(self.amount_untaxed or 0.0)
        return currency.round(self.amount_total or 0.0)

    def _retention_total_amount(self):
        """Total retention based on the selected retention base."""
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        base = self._retention_base_amount()
        return currency.round(base * (self.retention_percent or 0.0) / 100.0)

    def _retention_withheld_amount(self):
        """Net withheld from posted invoices/refunds using the tracked invoice retention amount."""
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        invoices = self.invoice_ids.filtered(
            lambda m: m.state == "posted" and m.move_type in ("out_invoice", "out_refund")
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

    def _retention_remaining_amount(self):
        self.ensure_one()
        currency = self.currency_id or self.company_id.currency_id
        total = currency.round(self.retention_amount_total or 0.0)
        withheld = currency.round(self._retention_withheld_amount())
        return max(0.0, currency.round(total - withheld))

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
        "invoice_ids.retention_deduct_amount",
    )
    def _compute_retention_totals(self):
        for order in self:
            order.retention_amount_total = order._retention_total_amount()
            order.retention_withheld_total = order._retention_withheld_amount()
            order.retention_remaining = order._retention_remaining_amount()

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
    # Invoice hook (DP-style)
    # -------------------------
    def _create_invoices(self, grouped=False, final=False, date=None):
        moves = super()._create_invoices(grouped=grouped, final=final, date=date)
        if not moves:
            return moves

        remaining_map = {}
        for order in self:
            currency = order.currency_id or order.company_id.currency_id
            remaining_map[order.id] = currency.round(order._retention_remaining_amount())

        for move in moves:
            retention_total = 0.0
            invoice_lines = move.invoice_line_ids.filtered(
                lambda l: l.display_type in (False, "product")
                and not getattr(l, "is_downpayment", False)
                and not l.is_retention_line
                and not ("dp_source_sale_line_id" in l._fields and l.dp_source_sale_line_id)
            )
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
                amount_field = "price_subtotal" if order.retention_base == "taxed" else "price_total"
                invoice_base = currency.round(sum(order_lines.mapped(amount_field)) or 0.0)
                if invoice_base <= 0:
                    continue

                target = min(remaining, currency.round(invoice_base * retention_pct / 100.0))
                if currency.is_zero(target):
                    continue

                retention_total += target
                remaining_map[order.id] = currency.round(remaining - target)

            move.retention_deduct_amount = retention_total

        return moves
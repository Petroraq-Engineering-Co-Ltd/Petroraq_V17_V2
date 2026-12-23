from odoo import api, fields, models, _
from odoo.exceptions import UserError


class AccountMove(models.Model):
    _inherit = "account.move"

    retention_deduct_amount = fields.Monetary(
        string="Retention Deduction",
        currency_field="currency_id",
        compute="_compute_retention_deduct_amount",
        store=True,
        readonly=True,
        copy=False,
    )
    retention_untaxed_amount = fields.Monetary(
        string="Retention (Excl. VAT)",
        currency_field="currency_id",
        compute="_compute_retention_deduct_amount",
        store=True,
        readonly=True,
        copy=False,
    )
    retention_tax_amount = fields.Monetary(
        string="Retention VAT",
        currency_field="currency_id",
        compute="_compute_retention_deduct_amount",
        store=True,
        readonly=True,
        copy=False,
    )
    amount_due_after_retention = fields.Monetary(
        string="Amount Due (Excl. Retention)",
        currency_field="currency_id",
        compute="_compute_amount_due_after_retention",
        store=True,
        readonly=True,
        copy=False,
        help="Remaining amount due excluding the retention deduction.",
    )
    has_retention_line = fields.Boolean(
        string="Has Retention Line",
        compute="_compute_has_retention_line",
        store=True,
        copy=False,
    )
    is_retention_invoice = fields.Boolean(
        string="Is Retention Invoice",
        default=False,
        copy=False,
        help="True when this invoice is a standalone invoice billing the order's retention amount.",
    )
    retention_sale_order_id = fields.Many2one(
        "sale.order",
        string="Retention Sale Order",
        copy=False,
        index=True,
        ondelete="set null",
        help="Sale Order for which this standalone retention invoice was created.",
    )

    @api.depends("invoice_line_ids.is_retention_line")
    def _compute_has_retention_line(self):
        for move in self:
            move.has_retention_line = bool(
                move.invoice_line_ids.filtered("is_retention_line")
            )

    @api.depends(
        "is_retention_invoice",
        "invoice_line_ids.price_subtotal",
        "invoice_line_ids.price_total",
        "invoice_line_ids.display_type",
        "invoice_line_ids.is_retention_line",
        "invoice_line_ids.sale_line_ids.order_id.retention_base",
        "invoice_line_ids.sale_line_ids.order_id.retention_percent",
        "invoice_line_ids.sale_line_ids.order_id.retention_amount_total",
        "invoice_line_ids.sale_line_ids.is_downpayment",
    )
    def _compute_retention_deduct_amount(self):
        for move in self:
            if move.move_type != "out_invoice" or move.is_retention_invoice:
                move.retention_deduct_amount = 0.0
                move.retention_untaxed_amount = 0.0
                move.retention_tax_amount = 0.0
                continue

            currency = move.currency_id or move.company_id.currency_id
            retention_lines = move.invoice_line_ids.filtered(
                lambda l: l.display_type in (False, "product") and l.is_retention_line
            )
            if retention_lines:
                untaxed = currency.round(-sum(retention_lines.mapped("price_subtotal")) or 0.0)
                total = currency.round(-sum(retention_lines.mapped("price_total")) or 0.0)
                move.retention_deduct_amount = max(0.0, total)
                move.retention_untaxed_amount = max(0.0, untaxed)
                move.retention_tax_amount = max(0.0, currency.round(total - untaxed))
                continue

            # Exclude sections/notes/tax/payment_term lines, down payments, DP deduction lines, and retention lines.
            valid_lines = move.invoice_line_ids.filtered(
                lambda l: l.display_type in (False, "product")
                and not getattr(l, "is_downpayment", False)
                and not l.is_retention_line
                and not ("dp_source_sale_line_id" in l._fields and l.dp_source_sale_line_id)
            )
            sale_orders = valid_lines.mapped("sale_line_ids.order_id").filtered(
                lambda so: (so.retention_percent or 0.0) > 0.0
            )
            if not sale_orders:
                move.retention_deduct_amount = 0.0
                move.retention_untaxed_amount = 0.0
                move.retention_tax_amount = 0.0
                continue

            retention_total = 0.0
            retention_untaxed_total = 0.0
            retention_tax_total = 0.0
            for so in sale_orders:
                order_lines = valid_lines.filtered(lambda l: so in l.sale_line_ids.order_id)
                untaxed_base = currency.round(sum(order_lines.mapped("price_subtotal")) or 0.0)
                total_base = currency.round(sum(order_lines.mapped("price_total")) or 0.0)
                base = untaxed_base if so.retention_base == "untaxed" else total_base
                if base <= 0.0:
                    continue

                other_posted = so.invoice_ids.filtered(
                    lambda m: m != move
                    and not m.is_retention_invoice
                    and m.state == "posted"
                    and m.move_type in ("out_invoice", "out_refund")
                )
                other_withheld = 0.0
                for other in other_posted:
                    amt = currency.round(other.retention_deduct_amount or 0.0)
                    if other.move_type == "out_refund":
                        other_withheld -= amt
                    else:
                        other_withheld += amt
                other_withheld = max(0.0, currency.round(other_withheld))

                remaining = max(
                    0.0,
                    currency.round((so.retention_amount_total or 0.0) - other_withheld),
                )
                target = min(remaining, currency.round(base * (so.retention_percent / 100.0)))
                if not currency.is_zero(target):
                    retention_total += target
                    if so.retention_base == "untaxed" or currency.is_zero(total_base - untaxed_base) or total_base <= 0.0:
                        target_untaxed = target
                        target_tax = 0.0
                    else:
                        target_untaxed = currency.round(target * (untaxed_base / total_base))
                        target_tax = currency.round(target - target_untaxed)
                    retention_untaxed_total += target_untaxed
                    retention_tax_total += target_tax

            move.retention_deduct_amount = currency.round(retention_total)
            move.retention_untaxed_amount = currency.round(retention_untaxed_total)
            move.retention_tax_amount = currency.round(retention_tax_total)

    @api.depends("move_type", "state", "amount_total", "amount_residual", "retention_deduct_amount", "has_retention_line", "is_retention_invoice")
    def _compute_amount_due_after_retention(self):
        for move in self:
            if move.move_type != "out_invoice":
                move.amount_due_after_retention = 0.0
                continue
            currency = move.currency_id or move.company_id.currency_id
            base_due = move.amount_total if move.state == "draft" else move.amount_residual
            if move.has_retention_line or move.is_retention_invoice:
                move.amount_due_after_retention = max(0.0, currency.round(base_due or 0.0))
                continue
            retention = move.retention_deduct_amount or 0.0
            move.amount_due_after_retention = max(
                0.0,
                currency.round((base_due or 0.0) - retention),
            )

    def unlink(self):
        return super(AccountMove, self.with_context(allow_retention_line_unlink=True)).unlink()


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    _RETENTION_READONLY_FIELDS = {
        "product_id",
        "name",
        "account_id",
        "analytic_distribution",
        "quantity",
        "product_uom_id",
        "price_unit",
        "discount",
        "tax_ids",
    }

    is_retention_line = fields.Boolean(
        string="Is Retention Deduction Line",
        default=False,
        copy=False,
    )

    def write(self, vals):
        if (
            not self.env.context.get("allow_retention_line_write")
            and self._RETENTION_READONLY_FIELDS.intersection(vals.keys())
            and self.filtered("is_retention_line")
        ):
            raise UserError(_("Retention deduction lines are read-only and cannot be modified."))
        return super().write(vals)

    def unlink(self):
        if not self.env.context.get("allow_retention_line_unlink") and self.filtered("is_retention_line"):
            raise UserError(_("Retention deduction lines are read-only and cannot be deleted."))
        return super().unlink()

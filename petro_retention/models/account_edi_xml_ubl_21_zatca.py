from odoo import models


class AccountEdiXmlUBL21Zatca(models.AbstractModel):
    _inherit = "account.edi.xml.ubl_21.zatca"

    def _get_invoice_tax_totals_vals_list(self, invoice, taxes_vals):
        """Preserve negative taxable_amount (BT-116) when allowances exceed lines in a tax category."""
        res = super()._get_invoice_tax_totals_vals_list(invoice, taxes_vals)
        if not res or invoice.move_type not in ("out_invoice", "out_refund"):
            return res

        sign = 1 if invoice.move_type == "out_invoice" else -1
        currency = invoice.currency_id
        tax_details = list(taxes_vals.get("tax_details", {}).values())
        subtotals = res[0].get("tax_subtotal_vals", [])
        if len(tax_details) != len(subtotals):
            return res

        for detail, subtotal in zip(tax_details, subtotals):
            signed_base = currency.round(sign * (detail.get("base_amount_currency") or 0.0))
            if signed_base < 0:
                subtotal["taxable_amount"] = signed_base
                signed_tax = currency.round(sign * (detail.get("tax_amount_currency") or 0.0))
                subtotal["tax_amount"] = signed_tax
        return res

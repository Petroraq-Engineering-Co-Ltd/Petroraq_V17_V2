from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Recompute stored retention_deduct_amount on existing invoices and SO totals."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    orders = env["sale.order"].search([("retention_percent", "!=", 0.0)])
    if not orders:
        return

    orders._compute_retention_totals()
    invoices = orders.mapped("invoice_ids").filtered(
        lambda m: m.move_type == "out_invoice"
    )
    if invoices:
        invoices._compute_retention_deduct_amount()
        orders._compute_retention_totals()

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Recompute stored retention_amount_total for existing sale orders."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    orders = env["sale.order"].search([("retention_percent", "!=", 0.0)])
    if orders:
        orders._compute_retention_totals()

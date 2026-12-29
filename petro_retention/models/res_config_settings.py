from odoo import api, fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    retention_product_id = fields.Many2one(
        "product.product",
        string="Retention Product",
        config_parameter="petro_retention.retention_product_id",
        help="Product used to create the negative retention deduction line on invoices.",
    )
    retention_untaxed_tax_id = fields.Many2one(
        "account.tax",
        string="Retention 0% Tax",
        config_parameter="petro_retention.retention_untaxed_tax_id",
        domain="[('type_tax_use', '=', 'sale'), ('amount', '=', 0.0)]",
        help="0% sale tax applied to retention lines when Retention Base is Untaxed Amount.",
    )

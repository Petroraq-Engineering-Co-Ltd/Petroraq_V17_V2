from odoo import fields, models


class ResourceCalendar(models.Model):
    _inherit = "resource.calendar"

    allow_one_hour_relaxation = fields.Boolean(
        string="1-Hour Relaxation",
        default=True,
        help="Allow a 1-hour flexible arrival/departure relaxation window for "
             "employees on this working schedule.",
    )

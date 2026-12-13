# -*- coding: utf-8 -*-
from odoo import _, models
from odoo.exceptions import UserError


class IrAttachment(models.Model):
    _inherit = "ir.attachment"

    def unlink(self):
        if self and not self.env.context.get("allow_po_attachment_unlink"):
            locked_orders = self.env["sale.order"].with_context(active_test=False).sudo().search([
                ("customer_po_attachment_ids", "in", self.ids),
                "|",
                ("confirmation_approval_state", "in", ["pending", "approved"]),
                ("state", "in", ["sale", "done"]),
            ])
            if locked_orders:
                raise UserError(_(
                    "You cannot delete Customer PO Attachments linked to submitted or confirmed Sales Order(s): %s"
                ) % ", ".join(locked_orders.mapped("display_name")))
        return super().unlink()

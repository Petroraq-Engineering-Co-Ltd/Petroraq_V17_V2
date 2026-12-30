# -*- coding: utf-8 -*-

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class ProjectMilestone(models.Model):
    _inherit = "project.milestone"

    def action_open_delivery_slip_wizard(self):
        """Open the Milestone Delivery Slip wizard for the selected milestone(s)."""
        if not self:
            raise UserError(_("Please select at least one milestone to print."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Print Milestone Delivery Slip"),
            "res_model": "project.milestone.delivery.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "active_model": "project.milestone",
                "active_ids": self.ids,
                "active_id": self.ids[0],
            },
        }


class ProjectMilestoneDeliveryWizard(models.TransientModel):
    _name = "project.milestone.delivery.wizard"
    _description = "Milestone Delivery Slip Print Wizard"

    company_id = fields.Many2one(
        "res.company",
        string="Company",
        readonly=True,
        default=lambda self: self.env.company,
    )
    sale_order_id = fields.Many2one("sale.order", string="Sales Order", readonly=True)
    partner_id = fields.Many2one("res.partner", string="Customer", readonly=True)
    partner_shipping_id = fields.Many2one("res.partner", string="Ship To", readonly=True)
    po_number = fields.Char(string="PO Number", readonly=True)
    po_date = fields.Date(string="PO Date", readonly=True)
    contact_person_name = fields.Char(string="Contact Person", readonly=True)
    contact_person_phone = fields.Char(string="Contact Phone", readonly=True)
    report_date = fields.Date(string="Date", readonly=True, default=fields.Date.context_today)
    line_ids = fields.One2many(
        "project.milestone.delivery.wizard.line",
        "wizard_id",
        string="Milestones",
    )

    @api.model
    def _get_default_contact(self, sale_order):
        """Return (name, phone) from the Sale Order partner/contact."""
        if not sale_order:
            return "", ""
        partner = sale_order.partner_id
        shipping = sale_order.partner_shipping_id
        contact = shipping if shipping and shipping.type == "contact" else partner
        if not contact:
            return "", ""
        phone = contact.mobile or contact.phone or ""
        return contact.name or "", phone

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        active_ids = self.env.context.get("active_ids") or []
        if not active_ids and self.env.context.get("active_id"):
            active_ids = [self.env.context["active_id"]]

        milestones = self.env["project.milestone"].browse(active_ids).exists()
        if not milestones:
            return res

        # Sort consistently by Sale Order Line sequence then Milestone ID
        milestones = milestones.sorted(
            key=lambda m: (
                m.sale_line_id.sequence if "sale_line_id" in m._fields and m.sale_line_id else 0,
                m.id,
            )
        )

        sale_order = False
        for m in milestones:
            if "sale_line_id" in m._fields and m.sale_line_id and m.sale_line_id.order_id:
                sale_order = m.sale_line_id.order_id
                break

        deadlines = [m.deadline for m in milestones if m.deadline]
        report_date = max(deadlines) if deadlines else fields.Date.context_today(self)

        if sale_order:
            contact_name, contact_phone = self._get_default_contact(sale_order)
            company = sale_order.company_id or self.env.company
            res.update({
                "company_id": company.id,
                "sale_order_id": sale_order.id,
                "partner_id": (sale_order.partner_id.commercial_partner_id or sale_order.partner_id).id,
                "partner_shipping_id": (sale_order.partner_shipping_id or sale_order.partner_id).id,
                "po_number": sale_order.po_number if "po_number" in sale_order._fields else False,
                "po_date": sale_order.po_date if "po_date" in sale_order._fields else False,
                "contact_person_name": contact_name,
                "contact_person_phone": contact_phone,
                "report_date": report_date,
            })
        else:
            res.update({"report_date": report_date})

        line_commands = []
        for m in milestones:
            sale_line = m.sale_line_id if "sale_line_id" in m._fields else False
            product = sale_line.product_id if sale_line else False
            uom = sale_line.product_uom if sale_line else False
            description = (sale_line.name if sale_line and sale_line.name else False) or m.name or ""
            qty_pct = (m.quantity_percentage or 0.0) * 100.0 if "quantity_percentage" in m._fields else 0.0
            delivered_qty = m.product_uom_qty if "product_uom_qty" in m._fields else 0.0

            line_commands.append((0, 0, {
                "milestone_id": m.id,
                "sale_line_id": sale_line.id if sale_line else False,
                "product_code": product.default_code if product else "",
                "description": description,
                "uom_name": uom.name if uom else "",
                "quantity_percentage": qty_pct,
                "delivered_qty": delivered_qty,
            }))

        if "line_ids" in fields_list:
            res["line_ids"] = line_commands

        return res

    def action_print_delivery_slip(self):
        """Render the Milestone Delivery Slip PDF with the temporarily edited descriptions."""
        self.ensure_one()
        if not self.line_ids:
            raise UserError(_("No milestone lines found to print."))
        return self.env.ref(
            "petroraq_sale_workflow.action_report_milestone_delivery_slip"
        ).report_action(self)


class ProjectMilestoneDeliveryWizardLine(models.TransientModel):
    _name = "project.milestone.delivery.wizard.line"
    _description = "Milestone Delivery Slip Wizard Line"
    _order = "id asc"

    wizard_id = fields.Many2one(
        "project.milestone.delivery.wizard",
        string="Wizard",
        ondelete="cascade",
        required=True,
    )
    milestone_id = fields.Many2one("project.milestone", string="Milestone", readonly=True)
    sale_line_id = fields.Many2one("sale.order.line", string="Sale Order Line", readonly=True)
    product_code = fields.Char(string="Product Code", readonly=True)
    description = fields.Text(string="Description", required=True)
    uom_name = fields.Char(string="UoM", readonly=True)
    quantity_percentage = fields.Float(string="Milestone %", readonly=True, digits=(16, 2))
    delivered_qty = fields.Float(string="Delivered", readonly=True, digits=(16, 8))

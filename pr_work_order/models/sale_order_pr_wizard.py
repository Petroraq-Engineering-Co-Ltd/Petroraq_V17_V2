from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class SaleOrderCreatePRWizard(models.TransientModel):
    _name = "pr.sale.order.create.pr.wizard"
    _description = "Create PR from Trading Sale Order"

    sale_order_id = fields.Many2one("sale.order", required=True, readonly=True)
    priority = fields.Selection(
        [("low", "Low"), ("medium", "Medium"), ("high", "High"), ("urgent", "Urgent")],
        string="Priority",
        required=True,
        default="medium",
    )
    notes = fields.Text(string="Notes")
    line_ids = fields.One2many(
        "pr.sale.order.create.pr.wizard.line",
        "wizard_id",
        string="Products",
    )

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        sale_order_id = self.env.context.get("default_sale_order_id")
        if not sale_order_id:
            return values

        order = self.env["sale.order"].sudo().browse(sale_order_id)
        if order.inquiry_type != "trading":
            return values

        if not order.trading_expense_bucket_id:
            order._ensure_trading_expense_bucket()
            order.invalidate_recordset(["trading_expense_bucket_id"])

        bucket = order.trading_expense_bucket_id
        if not bucket:
            return values

        scratch_pr = self.env["purchase.requisition"].new({
            "expense_bucket_id": bucket.id,
        })
        source_lines = scratch_pr._prepare_source_product_line_values()
        if not source_lines:
            return values

        # Build quick lookup for ordered / delivered / already-requested qty per product
        so_ordered = {}
        so_delivered = {}
        for so_line in order.order_line.filtered(lambda l: not l.display_type and l.product_id):
            pid = so_line.product_id.id
            so_ordered[pid] = so_ordered.get(pid, 0.0) + (so_line.product_uom_qty or 0.0)
            so_delivered[pid] = so_delivered.get(pid, 0.0) + (so_line.qty_delivered or 0.0)

        requested_by_key = {}
        existing_pr_lines = self.env["purchase.requisition.line"].sudo().search([
            ("requisition_id.expense_bucket_id", "=", bucket.id),
            ("requisition_id.approval", "in", ("pending", "approved")),
        ])
        for pr_line in existing_pr_lines:
            key = (pr_line.cost_center_id.id, pr_line.description.id)
            requested_by_key[key] = requested_by_key.get(key, 0.0) + (pr_line.quantity or 0.0)

        wizard_lines = []
        for line in source_lines:
            pid = line["description"]
            cc_id = line["cost_center_id"]
            product = self.env["product.product"].browse(pid)
            unit = self._get_source_line_uom(line)
            wizard_lines.append((
                0,
                0,
                {
                    "selected": False,
                    "product_id": pid,
                    "product_name": product.display_name,
                    "line_description": line.get("line_description") or product.display_name,
                    "cost_center_id": cc_id,
                    "ordered_qty": so_ordered.get(pid, 0.0),
                    "delivered_qty": so_delivered.get(pid, 0.0),
                    "already_requested_qty": requested_by_key.get((cc_id, pid), 0.0),
                    "quantity": line["quantity"],
                    "unit_id": unit.id if unit else product.uom_id.id,
                    "unit_price": line["unit_price"],
                },
            ))
        values["line_ids"] = wizard_lines
        return values

    def _get_source_line_uom(self, source_line):
        product = self.env["product.product"].browse(source_line["description"])
        unit_value = source_line.get("unit")
        if isinstance(unit_value, int):
            unit = self.env["uom.uom"].browse(unit_value)
            if unit.exists():
                return unit
        if unit_value:
            unit = self.env["uom.uom"].search([("name", "=", unit_value)], limit=1)
            if unit:
                return unit
        return product.uom_id

    def action_select_all_products(self):
        self.ensure_one()
        self.line_ids.write({"selected": True})
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_clear_all_products(self):
        self.ensure_one()
        self.line_ids.write({"selected": False})
        return {
            "type": "ir.actions.act_window",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_create_pr(self):
        self.ensure_one()
        if not self.env.user.has_group("pr_custom_purchase.group_custom_pr_end_user"):
            raise UserError(_("Only End Users can create PR from Sale Order."))

        order = self.sale_order_id
        if order.inquiry_type != "trading" or order.state not in ("sale", "done"):
            raise UserError(_("PR can only be created from a confirmed Trading Sale Order."))

        selected_lines = self.line_ids.filtered("selected")
        if not selected_lines:
            raise ValidationError(_("Please select at least one product to create PR."))

        if not order.trading_expense_bucket_id:
            order._ensure_trading_expense_bucket()
            order.invalidate_recordset(["trading_expense_bucket_id"])
        bucket = order.trading_expense_bucket_id
        if not bucket:
            raise ValidationError(_("Missing trading budget on Sale Order."))

        commands = []
        for line in selected_lines:
            if not line.product_id:
                raise ValidationError(_("Selected line has no product."))
            if not line.cost_center_id:
                raise ValidationError(_("Please set a Cost Center for product '%s'.") % line.product_id.display_name)
            if (line.quantity or 0.0) <= 0.0:
                raise ValidationError(_("Quantity must be greater than zero for '%s'.") % line.product_id.display_name)
            commands.append((
                0,
                0,
                {
                    "description": line.product_id.id,
                    "line_description": line.line_description or line.product_id.display_name,
                    "cost_center_id": line.cost_center_id.id,
                    "quantity": line.quantity,
                    "type": "service" if line.product_id.detailed_type == "service" else "material",
                    "unit": line.unit_id.name if line.unit_id else line.product_id.uom_id.name,
                    "unit_price": line.unit_price,
                },
            ))

        requisition = self.env["purchase.requisition"].create({
            "pr_type": "pr",
            "priority": self.priority,
            "expense_type": bucket.expense_type or "capex",
            "expense_bucket_id": bucket.id,
            "expense_scope": bucket.scope,
            "notes": self.notes,
            "line_ids": commands,
        })

        return {
            "type": "ir.actions.act_window",
            "name": _("Purchase Requisition"),
            "res_model": "purchase.requisition",
            "res_id": requisition.id,
            "view_mode": "form",
            "target": "current",
        }


class SaleOrderCreatePRWizardLine(models.TransientModel):
    _name = "pr.sale.order.create.pr.wizard.line"
    _description = "Create PR from Trading Sale Order Line"

    wizard_id = fields.Many2one("pr.sale.order.create.pr.wizard", required=True, ondelete="cascade")
    selected = fields.Boolean(string="Select")
    product_id = fields.Many2one("product.product", string="Product", readonly=True)
    product_name = fields.Char(string="Product", readonly=True)
    line_description = fields.Text(string="Description")
    cost_center_id = fields.Many2one("account.analytic.account", string="Cost Center", readonly=True)
    ordered_qty = fields.Float(string="Ordered Qty", readonly=True, digits="Product Unit of Measure")
    delivered_qty = fields.Float(string="Delivered Qty", readonly=True, digits="Product Unit of Measure")
    already_requested_qty = fields.Float(string="Requested PR Qty", readonly=True, digits="Product Unit of Measure")
    quantity = fields.Float(string="Remaining / PR Qty", digits="Product Unit of Measure")
    unit_id = fields.Many2one("uom.uom", string="Unit", readonly=True)
    unit_price = fields.Float(string="Unit Cost", digits="Product Price")

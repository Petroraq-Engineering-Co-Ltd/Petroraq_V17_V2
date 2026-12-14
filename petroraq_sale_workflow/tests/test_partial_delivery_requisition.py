from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase


class TestPartialDeliveryRequisition(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.partner = cls.env["res.partner"].create({
            "name": "Partial Delivery PR Customer",
            "customer_rank": 1,
        })
        cls.product = cls.env["product.product"].create({
            "name": "Partial Delivery PR Product",
            "detailed_type": "product",
            "list_price": 100.0,
            "standard_price": 60.0,
        })
        cls.tax = cls.env["account.tax"].create({
            "name": "Zero Tax Test",
            "type_tax_use": "sale",
            "amount_type": "percent",
            "amount": 0.0,
        })
        cls.end_user_group = cls.env.ref("pr_custom_purchase.group_custom_pr_end_user")
        cls.env.user.write({"groups_id": [(4, cls.end_user_group.id)]})

    def _create_confirmed_trading_so(self, qty=10.0):
        attachment = self.env["ir.attachment"].create({
            "name": "po.pdf",
            "datas": "JVBERi0xLjQK",
            "mimetype": "application/pdf",
        })
        credit_term = self.env.ref("petroraq_sale_workflow.payment_term_trading_credit")
        order = self.env["sale.order"].with_context(skip_confirmation_approval_reset=True).create({
            "partner_id": self.partner.id,
            "inquiry_type": "trading",
            "payment_term_id": credit_term.id,
            "po_number": "PO-PARTIAL-001",
            "po_date": fields.Date.today(),
            "customer_po_attachment_ids": [(6, 0, [attachment.id])],
            "note": "<p>Standard Terms</p>",
            "approval_state": "approved",
            "confirmation_approval_state": "approved",
            "order_line": [(0, 0, {
                "product_id": self.product.id,
                "name": self.product.display_name,
                "product_uom_qty": qty,
                "price_unit": 100.0,
                "cost_price_unit": 60.0,
                "tax_id": [(6, 0, [self.tax.id])],
            })],
        })
        order.with_context(skip_confirmation_approval_reset=True).write({
            "approval_state": "approved",
            "confirmation_approval_state": "approved",
        })
        order.action_confirm()
        order._ensure_trading_expense_bucket()
        bucket = order.trading_expense_bucket_id.sudo()
        if bucket.state != "validate":
            bucket.write({"state": "validate"})
        return order

    def _deliver_partial(self, order, qty):
        picking = order.picking_ids.filtered(lambda p: p.state not in ("done", "cancel"))[:1]
        self.assertTrue(picking)
        for move in picking.move_ids:
            move.quantity = qty
        picking.with_context(skip_backorder=True).button_validate()

    def test_trading_so_partial_stock_delivery_reduces_pr_cap_and_wizard(self):
        order = self._create_confirmed_trading_so(qty=10.0)
        self._deliver_partial(order, 4.0)
        self.assertEqual(order.order_line[0].qty_delivered, 4.0)

        # Open Trading SO Create PR wizard
        wizard = self.env["pr.sale.order.create.pr.wizard"].with_context(
            default_sale_order_id=order.id
        ).create({"sale_order_id": order.id})
        self.assertEqual(len(wizard.line_ids), 1)
        self.assertEqual(wizard.line_ids[0].ordered_qty, 10.0)
        self.assertEqual(wizard.line_ids[0].delivered_qty, 4.0)
        self.assertEqual(wizard.line_ids[0].quantity, 6.0)

        # Trying to request 7 must fail hard validation cap
        wizard.line_ids[0].write({"selected": True, "quantity": 7.0})
        with self.assertRaises(ValidationError):
            wizard.action_create_pr()

        # Requesting 6 succeeds
        wizard.line_ids[0].write({"selected": True, "quantity": 6.0})
        action = wizard.action_create_pr()
        pr = self.env["purchase.requisition"].browse(action["res_id"])
        self.assertEqual(pr.line_ids[0].quantity, 6.0)

    def test_trading_so_pr_plus_delivery_no_double_subtraction(self):
        order = self._create_confirmed_trading_so(qty=10.0)
        bucket = order.trading_expense_bucket_id
        cc = bucket.crossovered_budget_line[:1].analytic_account_id

        # PR1 approved for 4 units, then 4 units delivered
        pr1 = self.env["purchase.requisition"].create({
            "pr_type": "pr",
            "expense_bucket_id": bucket.id,
            "expense_scope": bucket.scope,
            "line_ids": [(0, 0, {
                "description": self.product.id,
                "cost_center_id": cc.id,
                "quantity": 4.0,
                "unit": self.product.uom_id.name,
                "unit_price": 60.0,
            })],
        })
        pr1.write({"approval": "approved"})
        self._deliver_partial(order, 4.0)

        # Preload for PR2 must be 10 - max(4, 4) = 6 (NOT 10 - 4 - 4 = 2)
        scratch = self.env["purchase.requisition"].new({"expense_bucket_id": bucket.id})
        vals = scratch._prepare_source_product_line_values()
        self.assertEqual(len(vals), 1)
        self.assertEqual(vals[0]["quantity"], 6.0)

        # Requesting 7 on PR2 must fail
        with self.assertRaises(ValidationError):
            self.env["purchase.requisition"].create({
                "pr_type": "pr",
                "expense_bucket_id": bucket.id,
                "expense_scope": bucket.scope,
                "line_ids": [(0, 0, {
                    "description": self.product.id,
                    "cost_center_id": cc.id,
                    "quantity": 7.0,
                    "unit": self.product.uom_id.name,
                    "unit_price": 60.0,
                })],
            })

    def test_work_order_partial_delivery_cap_and_pending_revision_freeze(self):
        attachment = self.env["ir.attachment"].create({
            "name": "po_wo.pdf",
            "datas": "JVBERi0xLjQK",
            "mimetype": "application/pdf",
        })
        construction_term = self.env.ref("petroraq_sale_workflow.payment_term_15_days")
        order = self.env["sale.order"].with_context(skip_confirmation_approval_reset=True).create({
            "partner_id": self.partner.id,
            "inquiry_type": "construction",
            "payment_term_id": construction_term.id,
            "po_number": "PO-WO-001",
            "po_date": fields.Date.today(),
            "customer_po_attachment_ids": [(6, 0, [attachment.id])],
            "project_attachment_ids": [(6, 0, [attachment.id])],
            "note": "<p>Standard Terms</p>",
            "order_line": [
                (0, 0, {"display_type": "line_section", "name": "Material", "sequence": 1}),
                (0, 0, {
                    "sequence": 10,
                    "product_id": self.product.id,
                    "name": self.product.display_name,
                    "product_uom_qty": 10.0,
                    "price_unit": 100.0,
                    "cost_price_unit": 60.0,
                    "tax_id": [(6, 0, [self.tax.id])],
                }),
            ],
        })
        order.with_context(skip_confirmation_approval_reset=True).write({
            "approval_state": "approved",
            "confirmation_approval_state": "approved",
        })
        order.action_confirm()
        wo_action = order.action_create_work_order()
        wo = self.env["pr.work.order"].browse(wo_action["res_id"])
        wo.write({"state": "approved"})
        wo._ensure_project_expense_bucket(sync_budget=True)
        wo.expense_bucket_id.sudo().write({"state": "validate"})

        self._deliver_partial(order, 4.0)

        # WO Create PR wizard preload should be 6
        wizard = self.env["pr.work.order.create.pr.wizard"].with_context(
            default_work_order_id=wo.id
        ).create({"work_order_id": wo.id})
        self.assertEqual(wizard.line_ids[0].quantity, 6.0)

        # Spawn a draft WO revision: creating new PR on WO bucket must be frozen
        wo_r1 = wo._create_revision_for_sale_order(order)
        self.assertEqual(wo_r1.state, "draft")
        cc = wo.cost_center_ids[:1].analytic_account_id
        with self.assertRaises(UserError):
            self.env["purchase.requisition"].create({
                "pr_type": "pr",
                "expense_bucket_id": wo.expense_bucket_id.id,
                "expense_scope": "project",
                "line_ids": [(0, 0, {
                    "description": self.product.id,
                    "cost_center_id": cc.id,
                    "quantity": 2.0,
                    "unit": self.product.uom_id.name,
                    "unit_price": 60.0,
                })],
            })

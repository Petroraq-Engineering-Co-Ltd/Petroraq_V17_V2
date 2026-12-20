from odoo.exceptions import ValidationError
from odoo.tests.common import TransactionCase


class TestRfqPrLimits(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vendor = cls.env["res.partner"].create({
            "name": "RFQ Limit Vendor",
            "supplier_rank": 1,
        })
        cls.uom = cls.env.ref("uom.product_uom_unit")
        cls.purchase_tax = cls.env["account.tax"].create({
            "name": "RFQ Limit VAT 15%",
            "amount": 15.0,
            "amount_type": "percent",
            "type_tax_use": "purchase",
            "company_id": cls.env.company.id,
        })
        cls.cost_center_plan = cls.env["account.analytic.plan"].create({
            "name": "RFQ Limit Cost Centers",
        })
        cls.cost_center = cls.env["account.analytic.account"].create({
            "name": "RFQ Limit Cost Center",
            "plan_id": cls.cost_center_plan.id,
        })
        cls.product = cls.env["product.product"].create({
            "name": "RFQ Limit Product",
            "detailed_type": "consu",
            "uom_id": cls.uom.id,
            "uom_po_id": cls.uom.id,
            "standard_price": 50.0,
        })
        cls.extra_product = cls.env["product.product"].create({
            "name": "RFQ Unrequested Product",
            "detailed_type": "consu",
            "uom_id": cls.uom.id,
            "uom_po_id": cls.uom.id,
            "standard_price": 20.0,
        })

    def _create_requisition(self, pr_type="pr", line_vals=None):
        vals = line_vals or {
            "description": self.product.id,
            "cost_center_id": self.cost_center.id,
            "quantity": 10.0,
            "unit_price": 50.0,
        }
        return self.env["purchase.requisition"].create({
            "name": "RFQ-LIMIT-PR",
            "pr_type": pr_type,
            "approval": "approved",
            "line_ids": [(0, 0, vals)],
        })

    def _create_rfq(self, requisition, product, qty, price_unit, req_line=False):
        line_vals = {
            "product_id": product.id,
            "name": product.display_name,
            "product_qty": qty,
            "product_uom": self.uom.id,
            "price_unit": price_unit,
            "taxes_id": [(6, 0, self.purchase_tax.ids)],
            "date_planned": "2026-07-09 00:00:00",
        }
        if req_line:
            line_vals["custom_requisition_line_id"] = req_line.id
        return self.env["purchase.order"].create({
            "name": "RFQ-LIMIT-TEST",
            "partner_id": self.vendor.id,
            "state": "draft",
            "notes": "<p>Standard Terms</p>",
            "requisition_id": requisition.id,
            "order_line": [(0, 0, line_vals)],
        })

    def _create_draft_po(self, requisition, product, qty, price_unit, req_line=False, name="PO-LIMIT-TEST"):
        line_vals = {
            "product_id": product.id,
            "name": product.display_name,
            "product_qty": qty,
            "product_uom": self.uom.id,
            "price_unit": price_unit,
            "taxes_id": [(6, 0, self.purchase_tax.ids)],
            "date_planned": "2026-07-09 00:00:00",
        }
        if req_line:
            line_vals["custom_requisition_line_id"] = req_line.id
        return self.env["purchase.order"].create({
            "name": name,
            "partner_id": self.vendor.id,
            "state": "draft",
            "notes": "<p>Standard Terms</p>",
            "requisition_id": requisition.id,
            "order_line": [(0, 0, line_vals)],
        })

    def test_rfq_within_pr_qty_and_price_succeeds(self):
        requisition = self._create_requisition()
        req_line = requisition.line_ids[:1]
        rfq = self._create_rfq(requisition, self.product, qty=8.0, price_unit=45.0, req_line=req_line)
        self.assertEqual(rfq.order_line.product_qty, 8.0)
        self.assertEqual(rfq.order_line.price_unit, 45.0)

    def test_rfq_allows_qty_and_price_greater_than_pr(self):
        requisition = self._create_requisition()
        req_line = requisition.line_ids[:1]
        rfq = self._create_rfq(requisition, self.product, qty=12.0, price_unit=75.0, req_line=req_line)
        self.assertEqual(rfq.order_line.product_qty, 12.0)
        self.assertEqual(rfq.order_line.price_unit, 75.0)
        rfq.order_line.write({"product_qty": 15.0, "price_unit": 80.0})
        self.assertEqual(rfq.order_line.product_qty, 15.0)
        self.assertEqual(rfq.order_line.price_unit, 80.0)

    def test_rfq_rejects_unrequested_product(self):
        requisition = self._create_requisition()
        with self.assertRaisesRegex(ValidationError, "not included in source Purchase Requisition"):
            self._create_rfq(requisition, self.extra_product, qty=1.0, price_unit=10.0)

    def test_budgetary_pr_rfq_allows_higher_qty_and_price(self):
        requisition = self._create_requisition(
            pr_type="budgetary",
            line_vals={
                "budgetary_description": "Budgetary Item",
                "budgetary_product_type": "product",
                "uom_id": self.uom.id,
                "cost_center_id": self.cost_center.id,
                "quantity": 5.0,
                "unit_price": 100.0,
            },
        )
        req_line = requisition.line_ids[:1]
        budgetary_product = req_line._get_or_create_budgetary_product()
        rfq = self._create_rfq(requisition, budgetary_product, qty=8.0, price_unit=125.0, req_line=req_line)
        self.assertEqual(rfq.order_line.product_qty, 8.0)
        self.assertEqual(rfq.order_line.price_unit, 125.0)

    def test_draft_po_from_rfq_allows_higher_price_until_submit(self):
        requisition = self._create_requisition()  # qty=10, unit_price=50 -> budget=500
        req_line = requisition.line_ids[:1]
        rfq = self._create_rfq(requisition, self.product, qty=12.0, price_unit=60.0, req_line=req_line)
        action = rfq.action_create_po_from_rfq()
        po = self.env["purchase.order"].browse(action["res_id"])
        self.assertEqual(po.state, "draft")
        self.assertEqual(po.order_line.price_unit, 60.0)
        self.assertEqual(po.order_line.product_qty, 12.0)

        # 12 * 60 = 720 > 500 PR line budget -> blocked on submit
        with self.assertRaisesRegex(ValidationError, "remaining PR line budget"):
            po.action_submit_for_approval()

        # Higher qty (20) with lower price (25) = 500 <= 500 -> allowed
        po.order_line.write({"product_qty": 20.0, "price_unit": 25.0})
        po.action_submit_for_approval()
        self.assertEqual(po.state, "pending")

        # Higher unit price (100) with lower qty (5) = 500 <= 500 -> allowed on a new PO
        po2 = self._create_draft_po(requisition, self.product, qty=5.0, price_unit=100.0, req_line=req_line, name="PO-HIGH-PRICE")
        po.write({"state": "cancel"})
        po2.action_submit_for_approval()
        self.assertEqual(po2.state, "pending")

    def test_existing_po_reduces_remaining_pr_qty_on_po_submit(self):
        requisition = self._create_requisition()  # qty=10, unit_price=50 -> budget=500
        req_line = requisition.line_ids[:1]
        self.env["purchase.order"].create({
            "name": "PO-EXISTING",
            "partner_id": self.vendor.id,
            "state": "purchase",
            "requisition_id": requisition.id,
            "order_line": [(0, 0, {
                "product_id": self.product.id,
                "name": self.product.display_name,
                "product_qty": 6.0,
                "product_uom": self.uom.id,
                "price_unit": 50.0,  # 300 ordered -> 200 remaining budget
                "date_planned": "2026-07-09 00:00:00",
                "custom_requisition_line_id": req_line.id,
            })],
        })
        rfq = self._create_rfq(requisition, self.product, qty=5.0, price_unit=55.0, req_line=req_line)
        self.assertEqual(rfq.order_line.product_qty, 5.0)

        po = self._create_draft_po(requisition, self.product, qty=5.0, price_unit=50.0, req_line=req_line)
        # 5 * 50 = 250 > 200 remaining budget -> blocked
        with self.assertRaisesRegex(ValidationError, "remaining PR line budget"):
            po.action_submit_for_approval()

        # 8 * 25 = 200 <= 200 remaining budget (even though qty 8 > remaining qty 4) -> allowed
        po.order_line.write({"product_qty": 8.0, "price_unit": 25.0})
        po.action_submit_for_approval()
        self.assertEqual(po.state, "pending")

    def test_confirm_pending_po_rechecks_remaining_pr_qty(self):
        requisition = self._create_requisition()  # qty=10, unit_price=50 -> budget=500
        req_line = requisition.line_ids[:1]
        po = self._create_draft_po(requisition, self.product, qty=6.0, price_unit=50.0, req_line=req_line, name="PO-PENDING-1")
        po.action_submit_for_approval()
        po.write({
            "pe_approved": True,
            "pm_approved": True,
            "od_approved": True,
            "md_approved": True,
        })
        self.env["purchase.order"].create({
            "name": "PO-CONFIRMED-OTHER",
            "partner_id": self.vendor.id,
            "state": "purchase",
            "requisition_id": requisition.id,
            "order_line": [(0, 0, {
                "product_id": self.product.id,
                "name": self.product.display_name,
                "product_qty": 4.0,
                "product_uom": self.uom.id,
                "price_unit": 50.0,  # 200 ordered
                "date_planned": "2026-07-09 00:00:00",
                "custom_requisition_line_id": req_line.id,
            })],
        })
        # Reduce PR line qty to 8 -> budget becomes 400; 200 already ordered -> 200 remaining < 300 on pending PO
        req_line.write({"quantity": 8.0})
        with self.assertRaisesRegex(ValidationError, "remaining PR line budget"):
            po.button_confirm()

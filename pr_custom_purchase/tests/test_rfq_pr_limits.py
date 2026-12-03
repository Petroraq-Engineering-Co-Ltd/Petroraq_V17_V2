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
            "date_planned": "2026-07-09 00:00:00",
        }
        if req_line:
            line_vals["custom_requisition_line_id"] = req_line.id
        return self.env["purchase.order"].create({
            "name": "RFQ-LIMIT-TEST",
            "partner_id": self.vendor.id,
            "state": "draft",
            "requisition_id": requisition.id,
            "order_line": [(0, 0, line_vals)],
        })

    def test_rfq_within_pr_qty_and_price_succeeds(self):
        requisition = self._create_requisition()
        req_line = requisition.line_ids[:1]
        rfq = self._create_rfq(requisition, self.product, qty=8.0, price_unit=45.0, req_line=req_line)
        self.assertEqual(rfq.order_line.product_qty, 8.0)
        self.assertEqual(rfq.order_line.price_unit, 45.0)

    def test_rfq_rejects_qty_greater_than_pr_remaining(self):
        requisition = self._create_requisition()
        req_line = requisition.line_ids[:1]
        rfq = self._create_rfq(requisition, self.product, qty=10.0, price_unit=50.0, req_line=req_line)
        with self.assertRaisesRegex(ValidationError, "remaining PR quantity"):
            rfq.order_line.write({"product_qty": 11.0})

    def test_rfq_rejects_price_greater_than_pr_unit_price(self):
        requisition = self._create_requisition()
        req_line = requisition.line_ids[:1]
        rfq = self._create_rfq(requisition, self.product, qty=10.0, price_unit=50.0, req_line=req_line)
        with self.assertRaisesRegex(ValidationError, "PR unit price"):
            rfq.order_line.write({"price_unit": 51.0})

    def test_rfq_rejects_unrequested_product(self):
        requisition = self._create_requisition()
        with self.assertRaisesRegex(ValidationError, "not included in source Purchase Requisition"):
            self._create_rfq(requisition, self.extra_product, qty=1.0, price_unit=10.0)

    def test_budgetary_pr_enforces_qty_and_price_limits(self):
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
        with self.assertRaisesRegex(ValidationError, "PR unit price"):
            self._create_rfq(requisition, budgetary_product, qty=5.0, price_unit=101.0, req_line=req_line)
        with self.assertRaisesRegex(ValidationError, "remaining PR quantity"):
            self._create_rfq(requisition, budgetary_product, qty=6.0, price_unit=100.0, req_line=req_line)

    def test_existing_po_reduces_remaining_pr_qty_for_new_rfq(self):
        requisition = self._create_requisition()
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
                "price_unit": 50.0,
                "date_planned": "2026-07-09 00:00:00",
                "custom_requisition_line_id": req_line.id,
            })],
        })
        with self.assertRaisesRegex(ValidationError, "remaining PR quantity"):
            self._create_rfq(requisition, self.product, qty=5.0, price_unit=50.0, req_line=req_line)
        rfq_ok = self._create_rfq(requisition, self.product, qty=4.0, price_unit=50.0, req_line=req_line)
        self.assertEqual(rfq_ok.order_line.product_qty, 4.0)

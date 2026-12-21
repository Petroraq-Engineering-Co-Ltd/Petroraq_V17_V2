from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestPetroRetention(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.partner = cls.env["res.partner"].create({"name": "Retention Test Customer"})
        cls.product = cls.env["product.product"].create(
            {
                "name": "Construction Service",
                "type": "service",
                "list_price": 1000.0,
                "taxes_id": [(6, 0, [])],
            }
        )

    def _create_sale_order(self, price_unit=1000.0, qty=1.0):
        vals = {
            "partner_id": self.partner.id,
            "order_line": [
                (
                    0,
                    0,
                    {
                        "product_id": self.product.id,
                        "product_uom_qty": qty,
                        "price_unit": price_unit,
                    },
                )
            ],
        }
        payment_term_model = self.env["account.payment.term"]
        if "petroraq_selectable" in payment_term_model._fields:
            term = payment_term_model.search(
                [("petroraq_selectable", "=", True), ("is_trading_term", "=", False)],
                limit=1,
            )
            if term:
                vals["payment_term_id"] = term.id
        return self.env["sale.order"].create(vals)

    def test_retention_percent_computes_amount_and_updates_on_change(self):
        order = self._create_sale_order(price_unit=2000.0, qty=1.0)
        order.retention_percent = 10.0
        self.assertAlmostEqual(order.retention_amount_total, 200.0)
        self.assertAlmostEqual(order.retention_remaining, 200.0)

        # Changing percent from non-zero to another non-zero value recalculates amount
        order.retention_percent = 5.0
        self.assertAlmostEqual(order.retention_amount_total, 100.0)
        self.assertAlmostEqual(order.retention_remaining, 100.0)

        # Changing order line amount recalculates retention amount
        order.order_line[0].price_unit = 4000.0
        self.assertAlmostEqual(order.retention_amount_total, 200.0)

        # Resetting percent to 0 clears retention amount
        order.retention_percent = 0.0
        self.assertAlmostEqual(order.retention_amount_total, 0.0)

    def test_retention_onchange_bidirectional(self):
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.retention_percent = 12.5
        self.assertAlmostEqual(order.retention_amount_total, 125.0)
        self.assertAlmostEqual(order.retention_remaining, 125.0)

        order.retention_amount_total = 250.0
        order._onchange_retention_amount_total()
        self.assertAlmostEqual(order.retention_percent, 25.0)
        self.assertAlmostEqual(order.retention_remaining, 250.0)

    def test_retention_withheld_on_posted_invoice(self):
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.retention_percent = 10.0

        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner.id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "quantity": 1.0,
                            "price_unit": 1000.0,
                            "sale_line_ids": [(6, 0, order.order_line.ids)],
                            "tax_ids": [(6, 0, [])],
                        },
                    )
                ],
            }
        )
        self.assertAlmostEqual(move.retention_deduct_amount, 100.0)

        move.write({"state": "posted"})
        self.assertAlmostEqual(order.retention_withheld_total, 100.0)
        self.assertAlmostEqual(order.retention_remaining, 0.0)

    def test_retention_capped_across_multiple_invoices(self):
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.retention_percent = 10.0  # retention_amount_total = 100.0

        inv1 = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner.id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "quantity": 1.0,
                            "price_unit": 700.0,
                            "sale_line_ids": [(6, 0, order.order_line.ids)],
                            "tax_ids": [(6, 0, [])],
                        },
                    )
                ],
            }
        )
        self.assertAlmostEqual(inv1.retention_deduct_amount, 70.0)
        inv1.write({"state": "posted"})
        self.assertAlmostEqual(order.retention_withheld_total, 70.0)
        self.assertAlmostEqual(order.retention_remaining, 30.0)

        inv2 = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner.id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "quantity": 1.0,
                            "price_unit": 500.0,
                            "sale_line_ids": [(6, 0, order.order_line.ids)],
                            "tax_ids": [(6, 0, [])],
                        },
                    )
                ],
            }
        )
        # 10% of 500 = 50, but remaining on SO is 30 -> capped at 30
        self.assertAlmostEqual(inv2.retention_deduct_amount, 30.0)
        inv2.write({"state": "posted"})
        self.assertAlmostEqual(order.retention_withheld_total, 100.0)
        self.assertAlmostEqual(order.retention_remaining, 0.0)

    def test_retention_base_taxed_vs_untaxed(self):
        tax = self.env["account.tax"].create(
            {
                "name": "Retention Test VAT 15%",
                "amount": 15.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
            }
        )
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.order_line[0].tax_id = [(6, 0, [tax.id])]
        self.assertAlmostEqual(order.amount_untaxed, 1000.0)
        self.assertAlmostEqual(order.amount_total, 1150.0)

        # Default is untaxed -> calculates retention with tax (amount_total = 1150.0)
        self.assertEqual(order.retention_base, "untaxed")
        order.retention_percent = 10.0
        self.assertAlmostEqual(order.retention_amount_total, 115.0)

        inv_untaxed = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner.id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "quantity": 1.0,
                            "price_unit": 1000.0,
                            "sale_line_ids": [(6, 0, order.order_line.ids)],
                            "tax_ids": [(6, 0, [tax.id])],
                        },
                    )
                ],
            }
        )
        self.assertAlmostEqual(inv_untaxed.retention_deduct_amount, 115.0)
        self.assertAlmostEqual(inv_untaxed.retention_untaxed_amount, 100.0)
        self.assertAlmostEqual(inv_untaxed.retention_tax_amount, 15.0)

        # Switch to taxed -> calculates retention without tax (amount_untaxed = 1000.0)
        order.retention_base = "taxed"
        self.assertAlmostEqual(order.retention_amount_total, 100.0)
        self.assertAlmostEqual(order.retention_remaining, 100.0)

        # Inverse/onchange uses amount_untaxed when retention_base == 'taxed'
        order.retention_amount_total = 200.0
        order._onchange_retention_amount_total()
        self.assertAlmostEqual(order.retention_percent, 20.0)

        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner.id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "quantity": 1.0,
                            "price_unit": 1000.0,
                            "sale_line_ids": [(6, 0, order.order_line.ids)],
                            "tax_ids": [(6, 0, [tax.id])],
                        },
                    )
                ],
            }
        )
        self.assertAlmostEqual(move.retention_deduct_amount, 200.0)
        self.assertAlmostEqual(move.retention_untaxed_amount, 200.0)
        self.assertAlmostEqual(move.retention_tax_amount, 0.0)
        move.write({"state": "posted"})
        self.assertAlmostEqual(order.retention_withheld_total, 200.0)
        self.assertAlmostEqual(order.retention_remaining, 0.0)

    def test_amount_due_after_retention(self):
        tax = self.env["account.tax"].create(
            {
                "name": "Retention Due Test VAT 15%",
                "amount": 15.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
            }
        )
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.order_line[0].tax_id = [(6, 0, [tax.id])]
        order.retention_base = "untaxed"
        order.retention_percent = 10.0  # 115.0 retention on 1150.0 total

        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner.id,
                "invoice_line_ids": [
                    (
                        0,
                        0,
                        {
                            "product_id": self.product.id,
                            "quantity": 1.0,
                            "price_unit": 1000.0,
                            "sale_line_ids": [(6, 0, order.order_line.ids)],
                            "tax_ids": [(6, 0, [tax.id])],
                        },
                    )
                ],
            }
        )
        # Draft: uses amount_total (1150.0) - retention (115.0) = 1035.0
        self.assertAlmostEqual(move.retention_deduct_amount, 115.0)
        self.assertAlmostEqual(move.amount_due_after_retention, 1035.0)

        # Posted with partial residual (e.g. 500 paid -> 650 residual): 650 - 115 = 535.0
        move.write({"state": "posted", "amount_residual": 650.0})
        self.assertAlmostEqual(move.amount_due_after_retention, 535.0)

        # Posted when residual <= retention (e.g. 115 residual): clamped to 0.0
        move.write({"amount_residual": 115.0})
        self.assertAlmostEqual(move.amount_due_after_retention, 0.0)

    def test_untaxed_retention_without_invoice_line(self):
        tax_15 = self.env["account.tax"].create(
            {
                "name": "Retention Line VAT 15%",
                "amount": 15.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
            }
        )
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.order_line[0].tax_id = [(6, 0, [tax_15.id])]
        order.retention_base = "untaxed"
        order.retention_percent = 8.0
        order.action_confirm()

        move = order._create_invoices()
        self.assertFalse(move.has_retention_line)
        self.assertAlmostEqual(move.amount_untaxed, 1000.0)
        self.assertAlmostEqual(move.amount_tax, 150.0)
        self.assertAlmostEqual(move.amount_total, 1150.0)
        self.assertAlmostEqual(move.retention_untaxed_amount, 80.0)
        self.assertAlmostEqual(move.retention_tax_amount, 12.0)
        self.assertAlmostEqual(move.retention_deduct_amount, 92.0)
        self.assertAlmostEqual(move.amount_due_after_retention, 1058.0)

        # Paying 1058.0 leaves 92.0 retention in amount_residual (Partially Paid) while amount_due_after_retention == 0.0
        move.write({"state": "posted", "amount_residual": 92.0})
        self.assertAlmostEqual(move.amount_due_after_retention, 0.0)

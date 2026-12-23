from odoo.exceptions import UserError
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

        # Default is untaxed -> calculates retention without tax (amount_untaxed = 1000.0)
        self.assertEqual(order.retention_base, "untaxed")
        order.retention_percent = 10.0
        self.assertAlmostEqual(order.retention_amount_total, 100.0)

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
        self.assertAlmostEqual(inv_untaxed.retention_deduct_amount, 100.0)
        self.assertAlmostEqual(inv_untaxed.retention_untaxed_amount, 100.0)
        self.assertAlmostEqual(inv_untaxed.retention_tax_amount, 0.0)

        # Switch to taxed -> calculates retention with tax (amount_total = 1150.0)
        order.retention_base = "taxed"
        self.assertAlmostEqual(order.retention_amount_total, 115.0)
        self.assertAlmostEqual(order.retention_remaining, 115.0)

        # Inverse/onchange uses amount_total when retention_base == 'taxed'
        order.retention_amount_total = 230.0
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
        self.assertAlmostEqual(move.retention_deduct_amount, 230.0)
        self.assertAlmostEqual(move.retention_untaxed_amount, 200.0)
        self.assertAlmostEqual(move.retention_tax_amount, 30.0)
        move.write({"state": "posted"})
        self.assertAlmostEqual(order.retention_withheld_total, 230.0)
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
        order.retention_base = "taxed"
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
        move.write({"state": "posted"})
        move.write({"amount_residual": 650.0})
        self.assertAlmostEqual(move.amount_due_after_retention, 535.0)

        # Posted when residual <= retention (e.g. 115 residual): clamped to 0.0
        move.write({"amount_residual": 115.0})
        self.assertAlmostEqual(move.amount_due_after_retention, 0.0)

    def test_untaxed_retention_with_invoice_line(self):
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
        order.retention_base = "taxed"
        order.retention_percent = 8.0
        order.write({"state": "sale"})

        move = order._create_invoices()
        self.assertTrue(move.has_retention_line)
        self.assertAlmostEqual(move.amount_untaxed, 920.0)
        self.assertAlmostEqual(move.amount_tax, 138.0)
        self.assertAlmostEqual(move.amount_total, 1058.0)
        self.assertAlmostEqual(move.retention_untaxed_amount, 80.0)
        self.assertAlmostEqual(move.retention_tax_amount, 12.0)
        self.assertAlmostEqual(move.retention_deduct_amount, 92.0)
        self.assertAlmostEqual(move.amount_due_after_retention, 1058.0)

        move.write({"state": "posted"})
        move.write({"amount_residual": 0.0})
        self.assertAlmostEqual(move.amount_due_after_retention, 0.0)

    def _get_direct_payment_journal(self):
        journal = self.env["account.journal"].search(
            [("company_id", "=", self.env.company.id), ("type", "=", "cash")],
            limit=1,
        )
        if not journal:
            cash_account = self.env["account.account"].create(
                {
                    "name": "Retention Test Cash",
                    "code": "101999",
                    "account_type": "asset_cash",
                    "company_id": self.env.company.id,
                }
            )
            journal = self.env["account.journal"].create(
                {
                    "name": "Retention Test Cash Journal",
                    "type": "cash",
                    "code": "RTCJ",
                    "default_account_id": cash_account.id,
                    "company_id": self.env.company.id,
                }
            )
        for line in journal.inbound_payment_method_line_ids:
            line.payment_account_id = journal.default_account_id
        return journal

    def _mark_invoice_paid(self, move):
        if move.state == "draft":
            if "edi_format_ids" in move.journal_id._fields and move.journal_id.edi_format_ids:
                move.journal_id.edi_format_ids = [(5, 0, 0)]
            move.action_post()
        journal = self._get_direct_payment_journal()
        self.env["account.payment.register"].with_context(
            active_model="account.move",
            active_ids=move.ids,
        ).create(
            {
                "journal_id": journal.id,
                "payment_date": move.invoice_date or move.date,
            }
        ).action_create_payments()

    def test_create_separate_retention_invoice_untaxed_base(self):
        tax_15 = self.env["account.tax"].create(
            {
                "name": "Separate Retention VAT 15%",
                "amount": 15.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
            }
        )
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.order_line[0].tax_id = [(6, 0, [tax_15.id])]
        order.retention_base = "untaxed"
        order.retention_percent = 10.0  # 100.0 total (no VAT)
        order.write({"state": "sale"})

        reg_inv = order._create_invoices()
        self.assertTrue(reg_inv.has_retention_line)
        self.assertFalse(reg_inv.is_retention_invoice)
        self.assertAlmostEqual(reg_inv.amount_untaxed, 900.0)
        self.assertAlmostEqual(reg_inv.amount_tax, 150.0)
        self.assertAlmostEqual(reg_inv.amount_total, 1050.0)
        self.assertAlmostEqual(reg_inv.retention_deduct_amount, 100.0)
        self._mark_invoice_paid(reg_inv)

        action = order.action_create_retention_invoice()
        ret_inv = self.env["account.move"].browse(action["res_id"])
        self.assertTrue(ret_inv.is_retention_invoice)
        self.assertFalse(ret_inv.has_retention_line)
        self.assertEqual(ret_inv.retention_sale_order_id, order)
        self.assertAlmostEqual(ret_inv.retention_deduct_amount, 0.0)
        self.assertAlmostEqual(ret_inv.amount_untaxed, 100.0)
        self.assertAlmostEqual(ret_inv.amount_tax, 0.0)
        self.assertAlmostEqual(ret_inv.amount_total, 100.0)
        self.assertAlmostEqual(ret_inv.amount_due_after_retention, 100.0)

        self.assertIn(ret_inv, order.invoice_ids)
        self.assertAlmostEqual(order.retention_invoiced_amount, 100.0)
        self.assertAlmostEqual(order.retention_to_invoice, 0.0)

        with self.assertRaises(UserError):
            order.action_create_retention_invoice()

        # Combined billing equals 100% of SO
        self.assertAlmostEqual(reg_inv.amount_untaxed + ret_inv.amount_untaxed, 1000.0)
        self.assertAlmostEqual(reg_inv.amount_tax + ret_inv.amount_tax, 150.0)
        self.assertAlmostEqual(reg_inv.amount_total + ret_inv.amount_total, 1150.0)

    def test_create_separate_retention_invoice_taxed_base(self):
        tax_15 = self.env["account.tax"].create(
            {
                "name": "Separate Retention Taxed VAT 15%",
                "amount": 15.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
            }
        )
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.order_line[0].tax_id = [(6, 0, [tax_15.id])]
        order.retention_base = "taxed"
        order.retention_percent = 10.0  # 115.0 total (100 + 15 VAT)
        order.write({"state": "sale"})

        reg_inv = order._create_invoices()
        self.assertTrue(reg_inv.has_retention_line)
        self.assertAlmostEqual(reg_inv.amount_untaxed, 900.0)
        self.assertAlmostEqual(reg_inv.amount_tax, 135.0)
        self.assertAlmostEqual(reg_inv.amount_total, 1035.0)
        self.assertAlmostEqual(reg_inv.retention_deduct_amount, 115.0)
        self._mark_invoice_paid(reg_inv)

        action = order.action_create_retention_invoice()
        ret_inv = self.env["account.move"].browse(action["res_id"])
        self.assertTrue(ret_inv.is_retention_invoice)
        self.assertAlmostEqual(ret_inv.amount_untaxed, 100.0)
        self.assertAlmostEqual(ret_inv.amount_tax, 15.0)
        self.assertAlmostEqual(ret_inv.amount_total, 115.0)

        # Combined billing equals 100% of SO
        self.assertAlmostEqual(reg_inv.amount_untaxed + ret_inv.amount_untaxed, 1000.0)
        self.assertAlmostEqual(reg_inv.amount_tax + ret_inv.amount_tax, 150.0)
        self.assertAlmostEqual(reg_inv.amount_total + ret_inv.amount_total, 1150.0)

    def test_cancel_retention_invoice_allows_recreation(self):
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.retention_percent = 10.0
        order.write({"state": "sale"})

        reg_inv = order._create_invoices()
        self._mark_invoice_paid(reg_inv)

        action1 = order.action_create_retention_invoice()
        ret_inv1 = self.env["account.move"].browse(action1["res_id"])
        self.assertAlmostEqual(order.retention_to_invoice, 0.0)

        ret_inv1.button_cancel()
        self.assertAlmostEqual(order.retention_invoiced_amount, 0.0)
        self.assertAlmostEqual(order.retention_to_invoice, 100.0)

        action2 = order.action_create_retention_invoice()
        ret_inv2 = self.env["account.move"].browse(action2["res_id"])
        self.assertNotEqual(ret_inv1.id, ret_inv2.id)
        self.assertAlmostEqual(ret_inv2.amount_total, 100.0)

    def test_retention_invoice_requires_fully_invoiced_posted_and_paid(self):
        order = self._create_sale_order(price_unit=1000.0, qty=2.0)
        order.retention_percent = 10.0
        order.write({"state": "sale"})

        # 1. Not invoiced at all -> blocked
        with self.assertRaises(UserError):
            order.action_create_retention_invoice()

        # 2. Partially invoiced -> blocked even if partial invoice is posted and paid
        order.order_line[0].product_uom_qty = 2.0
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
                            "price_unit": 1000.0,
                            "sale_line_ids": [(6, 0, order.order_line.ids)],
                            "tax_ids": [(6, 0, [])],
                        },
                    )
                ],
            }
        )
        self._mark_invoice_paid(inv1)
        self.assertNotEqual(order.invoice_status, "invoiced")
        with self.assertRaises(UserError):
            order.action_create_retention_invoice()

        # 3. Remaining quantity invoiced in draft -> blocked because unposted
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
                            "price_unit": 1000.0,
                            "sale_line_ids": [(6, 0, order.order_line.ids)],
                            "tax_ids": [(6, 0, [])],
                        },
                    )
                ],
            }
        )
        self.assertEqual(order.invoice_status, "invoiced")
        with self.assertRaises(UserError):
            order.action_create_retention_invoice()

        # 4. Posted but not paid ('not_paid') -> blocked
        if "edi_format_ids" in inv2.journal_id._fields and inv2.journal_id.edi_format_ids:
            inv2.journal_id.edi_format_ids = [(5, 0, 0)]
        inv2.action_post()
        self.assertEqual(inv2.payment_state, "not_paid")
        with self.assertRaises(UserError):
            order.action_create_retention_invoice()

        # 5. Cancelled invoice does not block once valid invoices are posted and paid
        cancelled_inv = self.env["account.move"].create(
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
        cancelled_inv.button_cancel()
        self._mark_invoice_paid(inv2)
        self.assertEqual(inv2.payment_state, "paid")

        action = order.action_create_retention_invoice()
        ret_inv = self.env["account.move"].browse(action["res_id"])
        self.assertTrue(ret_inv.is_retention_invoice)
        self.assertAlmostEqual(ret_inv.amount_total, 200.0)

    def test_retention_invoice_blocks_in_payment_invoice(self):
        bank_journal = self.env["account.journal"].search(
            [("company_id", "=", self.env.company.id), ("type", "=", "bank")],
            limit=1,
        )
        if not bank_journal or not self.env.company.account_journal_payment_debit_account_id:
            return

        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.retention_percent = 10.0
        order.write({"state": "sale"})

        inv = order._create_invoices()
        if "edi_format_ids" in inv.journal_id._fields and inv.journal_id.edi_format_ids:
            inv.journal_id.edi_format_ids = [(5, 0, 0)]
        inv.action_post()
        for line in bank_journal.inbound_payment_method_line_ids:
            line.payment_account_id = self.env.company.account_journal_payment_debit_account_id
        self.env["account.payment.register"].with_context(
            active_model="account.move",
            active_ids=inv.ids,
        ).create(
            {
                "journal_id": bank_journal.id,
                "payment_date": inv.invoice_date or inv.date,
            }
        ).action_create_payments()
        self.assertEqual(inv.payment_state, "in_payment")
        with self.assertRaises(UserError):
            order.action_create_retention_invoice()

    def test_untaxed_retention_applies_zero_percent_tax(self):
        zero_tax = self.env["account.tax"].create(
            {
                "name": "Retention Zero VAT 0%",
                "amount": 0.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
            }
        )
        vat_15 = self.env["account.tax"].create(
            {
                "name": "Retention Untaxed Test VAT 15%",
                "amount": 15.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
            }
        )
        self.env["ir.config_parameter"].sudo().set_param(
            "petro_retention.retention_untaxed_tax_id", str(zero_tax.id)
        )

        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.order_line[0].tax_id = [(6, 0, [vat_15.id])]
        order.retention_base = "untaxed"
        order.retention_percent = 10.0
        order.write({"state": "sale"})

        reg_inv = order._create_invoices()
        ret_line = reg_inv.invoice_line_ids.filtered("is_retention_line")
        self.assertEqual(len(ret_line), 1)
        self.assertEqual(ret_line.quantity, 1.0)
        self.assertAlmostEqual(ret_line.price_unit, -100.0)
        self.assertEqual(ret_line.tax_ids, zero_tax)
        self.assertAlmostEqual(reg_inv.amount_tax, 150.0)
        self.assertAlmostEqual(reg_inv.amount_total, 1050.0)

        self._mark_invoice_paid(reg_inv)
        action = order.action_create_retention_invoice()
        ret_inv = self.env["account.move"].browse(action["res_id"])
        self.assertEqual(ret_inv.invoice_line_ids.tax_ids, zero_tax)
        self.assertAlmostEqual(ret_inv.amount_tax, 0.0)
        self.assertAlmostEqual(ret_inv.amount_total, 100.0)

    def test_retention_deduction_line_is_readonly(self):
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.retention_base = "untaxed"
        order.retention_percent = 10.0
        order.write({"state": "sale"})

        reg_inv = order._create_invoices()
        ret_line = reg_inv.invoice_line_ids.filtered("is_retention_line")
        self.assertTrue(ret_line)

        with self.assertRaises(UserError):
            ret_line.write({"price_unit": 500.0})
        with self.assertRaises(UserError):
            ret_line.write({"quantity": -2.0})
        with self.assertRaises(UserError):
            ret_line.write({"tax_ids": [(5, 0, 0)]})
        with self.assertRaises(UserError):
            ret_line.unlink()

        # Deleting the draft invoice itself must still succeed
        reg_inv.unlink()
        self.assertFalse(reg_inv.exists())

    def test_zatca_tax_subtotal_preserves_negative_allowance_base(self):
        zero_tax = self.env["account.tax"].create(
            {
                "name": "ZATCA Zero 0%",
                "amount": 0.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
            }
        )
        vat_15 = self.env["account.tax"].create(
            {
                "name": "ZATCA VAT 15%",
                "amount": 15.0,
                "amount_type": "percent",
                "type_tax_use": "sale",
            }
        )
        self.env["ir.config_parameter"].sudo().set_param(
            "petro_retention.retention_untaxed_tax_id", str(zero_tax.id)
        )
        order = self._create_sale_order(price_unit=1000.0, qty=1.0)
        order.order_line[0].tax_id = [(6, 0, [vat_15.id])]
        order.retention_base = "untaxed"
        order.retention_percent = 20.0
        order.write({"state": "sale"})

        inv = order._create_invoices()
        if "edi_format_ids" in inv.journal_id._fields and inv.journal_id.edi_format_ids:
            inv.journal_id.edi_format_ids = [(5, 0, 0)]
        inv.action_post()

        edi = self.env["account.edi.xml.ubl_21.zatca"]
        taxes_vals = inv._prepare_invoice_aggregated_taxes(
            filter_tax_values_to_apply=lambda l, t: not self.env["account.tax"].browse(t["id"]).l10n_sa_is_retention
        )
        # Ensure _tax_category_vals_ exists as in _export_invoice_vals
        for val in taxes_vals["tax_details"].values():
            val.setdefault("_tax_category_vals_", {"percent": val["tax"].amount if val.get("tax") else 0.0})

        totals = edi._get_invoice_tax_totals_vals_list(inv, taxes_vals)
        by_percent = {s["percent"]: s for s in totals[0]["tax_subtotal_vals"]}
        self.assertAlmostEqual(by_percent[15.0]["taxable_amount"], 1000.0)
        self.assertAlmostEqual(by_percent[15.0]["tax_amount"], 150.0)
        self.assertAlmostEqual(by_percent[0.0]["taxable_amount"], -200.0)
        self.assertAlmostEqual(by_percent[0.0]["tax_amount"], 0.0)

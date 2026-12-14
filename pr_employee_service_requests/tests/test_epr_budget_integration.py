from datetime import date

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase


class TestEprBudgetIntegration(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = date.today()
        cls.plan = cls.env["account.analytic.plan"].create({
            "name": "EPR Budget Test Plan",
        })
        cls.cost_center = cls.env["account.analytic.account"].create({
            "name": "EPR Budget Test Cost Center",
            "plan_id": cls.plan.id,
        })
        cls.budget = cls.env["crossovered.budget"].create({
            "name": "EPR Budget Test Bucket",
            "date_from": cls.today,
            "date_to": date(2099, 12, 31),
            "state": "validate",
            "user_id": cls.env.user.id,
            "expense_type": "opex",
        })
        cls.budget_line = cls.env["crossovered.budget.lines"].create({
            "crossovered_budget_id": cls.budget.id,
            "analytic_account_id": cls.cost_center.id,
            "date_from": cls.budget.date_from,
            "date_to": cls.budget.date_to,
            "planned_amount": 5000.0,
        })
        cls.expense_account = cls.env["account.account"].create({
            "name": "EPR Test Expense Account",
            "code": "PREPRTESTEXP",
            "account_type": "expense",
            "company_id": cls.env.company.id,
        })
        cls.bank_account = cls.env["account.account"].create({
            "name": "EPR Test Bank Account",
            "code": "PREPRTESTBNK",
            "account_type": "asset_cash",
            "company_id": cls.env.company.id,
        })
        cls.employee = cls.env["hr.employee"].create({
            "name": "EPR Budget Test Employee",
            "identification_id": "TEST-EPR-BUDGET-001",
        })
        cls.accounts_user = cls._create_user("epr.budget.acc", ["account.group_account_manager"])
        cls.finance_user = cls._create_user(
            "epr.budget.fin",
            ["account.group_account_manager", "pr_account.custom_group_accounting_manager"],
        )

    @classmethod
    def _create_user(cls, login, group_xmlids):
        group_ids = [cls.env.ref(xmlid).id for xmlid in group_xmlids]
        group_ids.append(cls.env.ref("base.group_user").id)
        return cls.env["res.users"].create({
            "name": login,
            "login": login,
            "email": f"{login}@example.com",
            "company_id": cls.env.company.id,
            "company_ids": [(4, cls.env.company.id)],
            "groups_id": [(6, 0, group_ids)],
        })

    def _create_epr(self, amount=1000.0):
        return self.env["pr.employee.payment.request"].create({
            "employee_id": self.employee.id,
            "request_date": self.today,
            "expense_bucket_id": self.budget.id,
            "cost_center_id": self.cost_center.id,
            "transfer_type": "bank",
            "pay_from_account_id": self.bank_account.id,
            "line_ids": [(0, 0, {
                "description": "EPR Test Expense",
                "amount": amount,
                "expense_account_id": self.expense_account.id,
            })],
        })

    def test_epr_and_voucher_update_spent_and_expensed_amounts(self):
        epr = self._create_epr(amount=1200.0)
        self.assertEqual(epr.state, "requested")

        self.budget.invalidate_recordset()
        self.budget_line.invalidate_recordset()
        self.assertEqual(self.budget.po_spent_amount, 1200.0)
        self.assertEqual(self.budget.budget_remaining_amount, 3800.0)
        self.assertEqual(self.budget.expensed_amount, 0.0)
        self.assertEqual(self.budget_line.po_spent_amount, 1200.0)
        self.assertEqual(self.budget_line.budget_remaining_amount, 3800.0)
        self.assertEqual(self.budget_line.budget_expensed_amount, 0.0)

        # Unscoped _get_po_budget_spent_map should also include the EPR once.
        unscoped_spent = self.cost_center.sudo()._get_po_budget_spent_map(
            date_from=self.budget.date_from,
            date_to=self.budget.date_to,
            budget=False,
        )
        self.assertEqual(unscoped_spent.get(self.cost_center.id, 0.0), 1200.0)

        # Creating and submitting the voucher must not double-count or fail self-check.
        epr.with_user(self.accounts_user).action_create_payment_voucher()
        self.assertEqual(epr.state, "voucher_created")
        voucher = epr.bank_payment_id
        self.assertTrue(voucher)
        self.assertEqual(voucher.bank_payment_line_ids.mapped("budget_cost_center_id"), self.cost_center)

        voucher.with_user(self.accounts_user).action_submit()
        voucher.with_user(self.accounts_user).action_approve_remaining_lines()
        voucher.with_user(self.accounts_user).action_finance_approve()

        self.budget.invalidate_recordset()
        self.assertEqual(self.budget.po_spent_amount, 1200.0)
        self.assertEqual(self.budget.expensed_amount, 0.0)

        unscoped_spent_after_submit = self.cost_center.sudo()._get_po_budget_spent_map(
            date_from=self.budget.date_from,
            date_to=self.budget.date_to,
            budget=False,
        )
        self.assertEqual(unscoped_spent_after_submit.get(self.cost_center.id, 0.0), 1200.0)

        voucher.action_post()
        self.assertEqual(voucher.state, "posted")

        self.budget.invalidate_recordset()
        self.budget_line.invalidate_recordset()
        self.assertEqual(self.budget.po_spent_amount, 1200.0)
        self.assertEqual(self.budget.budget_remaining_amount, 3800.0)
        self.assertEqual(self.budget.expensed_amount, -1200.0)
        self.assertEqual(self.budget_line.po_spent_amount, 1200.0)
        self.assertEqual(self.budget_line.budget_expensed_amount, -1200.0)

        if "budget.report" in self.env:
            report = self.env["budget.report"].create({
                "date_from": self.budget.date_from,
                "date_to": self.budget.date_to,
                "budget_ids": [(6, 0, [self.budget.id])],
            })
            breakdown = report._get_analytic_spend_breakdown(
                self.budget,
                self.cost_center,
                self.budget.date_from,
                self.budget.date_to,
            )
            self.assertEqual(breakdown["bank_spent"], 1200.0)

    def test_epr_budget_self_exclusion_when_near_limit(self):
        epr = self._create_epr(amount=4500.0)
        # Remaining is 500.0; creating & submitting a 4500.0 voucher must still succeed.
        epr.with_user(self.accounts_user).action_create_payment_voucher()
        epr.bank_payment_id.with_user(self.accounts_user).action_submit()

        # Exceeding remaining (e.g. 5000.1 > 5000.0 total available) must still fail.
        with self.assertRaises(UserError):
            epr._check_selected_budget_or_raise(amount=5000.1)

    def test_cancelled_epr_releases_spent_amount(self):
        epr = self._create_epr(amount=900.0)
        self.budget.invalidate_recordset()
        self.assertEqual(self.budget.po_spent_amount, 900.0)
        self.assertEqual(self.budget.epr_count, 1)
        self.assertEqual(self.budget.employee_payment_request_ids, epr)

        epr.action_cancel()
        self.budget.invalidate_recordset()
        self.assertEqual(self.budget.po_spent_amount, 0.0)
        self.assertEqual(self.budget.budget_remaining_amount, 5000.0)
        self.assertEqual(self.budget.epr_count, 0)
        self.assertFalse(self.budget.employee_payment_request_ids)

    def test_budget_epr_smart_button_and_notebook_relation(self):
        epr_1 = self._create_epr(amount=500.0)
        self.budget.invalidate_recordset()
        self.assertEqual(self.budget.epr_count, 1)
        single_action = self.budget.action_view_budget_eprs()
        self.assertEqual(single_action["res_model"], "pr.employee.payment.request")
        self.assertEqual(single_action["view_mode"], "form")
        self.assertEqual(single_action["res_id"], epr_1.id)

        epr_2 = self._create_epr(amount=300.0)
        self.budget.invalidate_recordset()
        self.assertEqual(self.budget.epr_count, 2)
        self.assertEqual(set(self.budget.employee_payment_request_ids.ids), {epr_1.id, epr_2.id})
        multi_action = self.budget.action_view_budget_eprs()
        self.assertEqual(multi_action["view_mode"], "tree,form")
        self.assertEqual(multi_action["domain"], [("id", "in", self.budget.employee_payment_request_ids.ids)])

    def test_epr_posted_voucher_expensed_amount_excludes_vat(self):
        vat_tax = self.env["account.tax"].search([
            ("company_id", "=", self.env.company.id),
            ("type_tax_use", "=", "purchase"),
            ("amount", "=", 15.0),
            ("price_include", "=", False),
        ], limit=1)
        if not vat_tax:
            tax_account = self.env["account.account"].create({
                "name": "EPR Test VAT Receivable",
                "code": "PREPRTESTVAT",
                "account_type": "asset_current",
                "company_id": self.env.company.id,
            })
            vat_tax = self.env["account.tax"].create({
                "name": "EPR Test 15% VAT",
                "type_tax_use": "purchase",
                "amount": 15.0,
                "company_id": self.env.company.id,
                "invoice_repartition_line_ids": [
                    (0, 0, {"repartition_type": "base"}),
                    (0, 0, {"repartition_type": "tax", "account_id": tax_account.id}),
                ],
                "refund_repartition_line_ids": [
                    (0, 0, {"repartition_type": "base"}),
                    (0, 0, {"repartition_type": "tax", "account_id": tax_account.id}),
                ],
            })

        epr = self._create_epr(amount=1000.0)
        epr.with_user(self.accounts_user).action_create_payment_voucher()
        voucher = epr.bank_payment_id
        voucher.bank_payment_line_ids.write({"tax_id": vat_tax.id})
        self.assertAlmostEqual(voucher.bank_payment_line_ids.amount_tax, 150.0)
        self.assertAlmostEqual(voucher.bank_payment_line_ids.total_amount, 1150.0)

        voucher.with_user(self.accounts_user).action_submit()
        voucher.with_user(self.accounts_user).action_approve_remaining_lines()
        voucher.with_user(self.accounts_user).action_finance_approve()
        voucher.action_post()

        self.budget.invalidate_recordset()
        self.budget_line.invalidate_recordset()
        self.assertAlmostEqual(self.budget.po_spent_amount, 1000.0)
        self.assertAlmostEqual(self.budget.expensed_amount, -1000.0)
        self.assertAlmostEqual(self.budget_line.budget_expensed_amount, -1000.0)

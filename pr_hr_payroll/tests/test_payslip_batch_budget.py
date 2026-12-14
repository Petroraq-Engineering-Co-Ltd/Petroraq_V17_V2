from datetime import date

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase


class TestPayslipBatchBudget(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.env["ir.config_parameter"].sudo().set_param(
            "pr_hr_payroll.enforce_strict_attendance", False
        )

        cls.analytic_plan = cls.env["account.analytic.plan"].create({
            "name": "Batch Budget Test Plan",
        })
        cls.analytic_account = cls.env["account.analytic.account"].create({
            "name": "Batch Budget Test Cost Center",
            "plan_id": cls.analytic_plan.id,
        })
        cls.expense_account = cls._get_or_create_account("5999.01.00.01", "Test Payroll Expense", "expense")
        cls.payable_account = cls._get_or_create_account("2999.01.00.01", "Test Payroll Payable", "liability_payable")
        cls._get_or_create_account("1001.02.00.07", "ANB Bank-470015", "asset_cash")
        cls._get_or_create_account("5001.03.01.02", "Bank Charges", "expense")
        cls._get_or_create_account("1999.01.00.01", "VAT Receivable Test", "asset_current")

        cls.budget_post = cls.env["account.budget.post"].create({
            "name": "Test Payroll Budget Post",
            "account_ids": [(4, cls.expense_account.id)],
        })

        cls.employee = cls.env["hr.employee"].create({
            "name": "Batch Budget Test Employee",
            "code": "BBT001",
            "employee_cost_center_id": cls.analytic_account.id,
            "employee_account_id": cls.payable_account.id,
        })
        cls.structure_type = cls.env["hr.payroll.structure.type"].create({
            "name": "Batch Budget Test Structure Type",
        })
        cls.structure = cls.env["hr.payroll.structure"].create({
            "name": "Batch Budget Test Structure",
            "type_id": cls.structure_type.id,
        })
        cls.structure_type.default_struct_id = cls.structure.id

        basic_cat = cls.env.ref("hr_payroll.BASIC")
        gross_cat = cls.env.ref("hr_payroll.GROSS")
        net_cat = cls.env.ref("hr_payroll.NET")

        cls.rule_basic = cls.env["hr.salary.rule"].create({
            "name": "Test Basic",
            "code": "BASIC",
            "category_id": basic_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 1,
            "amount_select": "code",
            "amount_python_compute": "result = contract.wage",
            "account_id": cls.expense_account.id,
        })
        cls.rule_gross = cls.env["hr.salary.rule"].create({
            "name": "Test Gross",
            "code": "GROSS",
            "category_id": gross_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 100,
            "amount_select": "code",
            "amount_python_compute": "result = categories['BASIC']",
            "account_id": cls.expense_account.id,
        })
        cls.rule_net = cls.env["hr.salary.rule"].create({
            "name": "Test Net",
            "code": "NET",
            "category_id": net_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 200,
            "amount_select": "code",
            "amount_python_compute": "result = categories['GROSS']",
            "account_id": cls.payable_account.id,
        })

        cls.contract = cls.env["hr.contract"].create({
            "name": "Batch Budget Test Contract",
            "employee_id": cls.employee.id,
            "date_start": date(2099, 1, 1),
            "joining_date": date(2099, 1, 1),
            "wage": 1000.0,
            "structure_type_id": cls.structure_type.id,
            "state": "open",
        })

    @classmethod
    def _get_or_create_account(cls, code, name, account_type):
        Account = cls.env["account.account"].with_context(active_test=False)
        account = Account.search([("code", "=", code)], limit=1)
        if not account:
            account = Account.create({
                "code": code,
                "name": name,
                "account_type": account_type,
            })
        return account

    def _create_budget(self, planned_amount=5000.0, date_from=date(2099, 1, 1), date_to=date(2099, 12, 31)):
        return self.env["crossovered.budget"].create({
            "name": "Test Payroll Budget",
            "expense_type": "opex",
            "date_from": date_from,
            "date_to": date_to,
            "state": "validate",
            "approval_state": "approved",
            "crossovered_budget_line": [(0, 0, {
                "general_budget_id": self.budget_post.id,
                "analytic_account_id": self.analytic_account.id,
                "date_from": date_from,
                "date_to": date_to,
                "planned_amount": planned_amount,
            })],
        })

    def _create_batch_with_slip(self, budget=False):
        batch = self.env["hr.payslip.run"].create({
            "name": "Test Batch June 2099",
            "date_start": date(2099, 6, 1),
            "date_end": date(2099, 6, 30),
            "budget_id": budget.id if budget else False,
        })
        slip = self.env["hr.payslip"].create({
            "name": "Test Payslip June 2099",
            "employee_id": self.employee.id,
            "contract_id": self.contract.id,
            "struct_id": self.structure.id,
            "payslip_run_id": batch.id,
            "date_from": batch.date_start,
            "date_to": batch.date_end,
        })
        slip.compute_sheet()
        slip.action_payslip_done()
        return batch

    def test_requires_budget_and_blocks_overbudget(self):
        batch_no_budget = self._create_batch_with_slip()
        with self.assertRaises(ValidationError):
            batch_no_budget.action_submit_to_hr()

        small_budget = self._create_budget(planned_amount=500.0)
        batch_no_budget.budget_id = small_budget.id
        self.assertAlmostEqual(batch_no_budget.budget_deduction_amount, 1003.0)
        with self.assertRaises(ValidationError):
            batch_no_budget.action_submit_to_hr()

    def test_blocks_out_of_period_budget(self):
        expired_budget = self._create_budget(
            planned_amount=5000.0,
            date_from=date(2098, 1, 1),
            date_to=date(2098, 12, 31),
        )
        batch = self._create_batch_with_slip(budget=expired_budget)
        with self.assertRaises(UserError):
            batch.action_submit_to_hr()

    def test_submit_reserves_approve_creates_single_je_no_double_counting(self):
        budget = self._create_budget(planned_amount=5000.0)
        batch = self._create_batch_with_slip(budget=budget)
        expected_deduction = 1003.0  # 1000.0 GROSS + 3.00 bank charge (excluding VAT)
        self.assertAlmostEqual(batch.budget_deduction_amount, expected_deduction)

        # Submit reserves in po_spent_amount without posting JE yet (on both header and line)
        batch.action_submit_to_hr()
        budget.invalidate_recordset()
        budget_line = budget.crossovered_budget_line[:1]
        self.assertEqual(batch.approval_state, "submitted")
        self.assertAlmostEqual(budget.po_spent_amount, expected_deduction)
        self.assertAlmostEqual(budget.budget_remaining_amount, 5000.0 - expected_deduction)
        self.assertAlmostEqual(budget.expensed_amount, 0.0)
        self.assertAlmostEqual(budget_line.po_spent_amount, expected_deduction)
        self.assertAlmostEqual(budget_line.budget_remaining_amount, 5000.0 - expected_deduction)
        self.assertAlmostEqual(budget_line.budget_expensed_amount, 0.0)

        # Approve creates exactly one JE and updates expensed_amount once (no double counting)
        batch.action_hr_approve_batch()
        budget.invalidate_recordset()
        self.assertEqual(batch.approval_state, "approved")
        self.assertTrue(batch.salary_journal_entry_id)
        self.assertEqual(batch.salary_journal_entry_id.state, "posted")
        self.assertAlmostEqual(budget.po_spent_amount, expected_deduction)
        self.assertAlmostEqual(budget.budget_remaining_amount, 5000.0 - expected_deduction)
        self.assertAlmostEqual(budget.expensed_amount, -expected_deduction)
        self.assertAlmostEqual(budget_line.po_spent_amount, expected_deduction)
        self.assertAlmostEqual(budget_line.budget_remaining_amount, 5000.0 - expected_deduction)
        self.assertAlmostEqual(budget_line.budget_expensed_amount, -expected_deduction)
        self.assertAlmostEqual(
            budget._get_remaining_by_cost_center()[self.analytic_account.id],
            5000.0 - expected_deduction,
        )
        self.assertEqual(budget.payslip_batch_count, 1)

    def test_reject_releases_budget_reservation(self):
        budget = self._create_budget(planned_amount=5000.0)
        batch = self._create_batch_with_slip(budget=budget)
        batch.action_submit_to_hr()
        budget.invalidate_recordset()
        self.assertAlmostEqual(budget.po_spent_amount, 1003.0)

        wizard = self.env["payslip.run.reject.wizard"].create({
            "payslip_run_id": batch.id,
            "reason": "Test rejection",
        })
        wizard.action_reject_confirm()
        budget.invalidate_recordset()
        self.assertEqual(batch.approval_state, "draft")
        self.assertAlmostEqual(budget.po_spent_amount, 0.0)
        self.assertAlmostEqual(budget.budget_remaining_amount, 5000.0)

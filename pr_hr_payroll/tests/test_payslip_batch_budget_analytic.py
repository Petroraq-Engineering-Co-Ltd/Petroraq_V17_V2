from datetime import date

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install")
class TestPayslipBatchBudgetAnalytic(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.env["ir.config_parameter"].sudo().set_param(
            "pr_hr_payroll.enforce_strict_attendance", False
        )

        cls.analytic_plan = cls.env["account.analytic.plan"].create({
            "name": "Batch Budget Analytic Plan",
        })
        cls.hr_analytic = cls.env["account.analytic.account"].create({
            "name": "HR Cost Center",
            "plan_id": cls.analytic_plan.id,
        })
        cls.project_analytic = cls.env["account.analytic.account"].create({
            "name": "Project Cost Center",
            "plan_id": cls.analytic_plan.id,
        })

        cls.expense_account = cls._get_or_create_account("5998.01.00.01", "Test Payroll Expense", "expense")
        cls.payable_account = cls._get_or_create_account("2998.01.00.01", "Test Payroll Payable", "liability_payable")
        cls._get_or_create_account("1001.02.00.07", "ANB Bank-470015", "asset_cash")
        cls._get_or_create_account("5001.03.01.02", "Bank Charges", "expense")
        vat_acc = cls._get_or_create_account("1998.01.00.01", "VAT Receivable Test", "asset_current")
        if "vat_receivable_subcategory" in vat_acc._fields:
            vat_acc.vat_receivable_subcategory = "vat_receivable"

        cls.budget_post = cls.env["account.budget.post"].create({
            "name": "Test HR Budget Post",
            "account_ids": [(4, cls.expense_account.id)],
        })

        cls.structure_type = cls.env["hr.payroll.structure.type"].create({
            "name": "Batch Analytic Structure Type",
        })
        cls.structure = cls.env["hr.payroll.structure"].create({
            "name": "Batch Analytic Structure",
            "type_id": cls.structure_type.id,
        })
        cls.structure_type.default_struct_id = cls.structure.id

        basic_cat = cls.env.ref("hr_payroll.BASIC")
        gross_cat = cls.env.ref("hr_payroll.GROSS")
        net_cat = cls.env.ref("hr_payroll.NET")

        cls.env["hr.salary.rule"].create({
            "name": "Test Basic",
            "code": "BASIC",
            "category_id": basic_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 1,
            "amount_select": "code",
            "amount_python_compute": "result = contract.wage",
            "account_id": cls.expense_account.id,
        })
        cls.env["hr.salary.rule"].create({
            "name": "Test Gross",
            "code": "GROSS",
            "category_id": gross_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 100,
            "amount_select": "code",
            "amount_python_compute": "result = categories['BASIC']",
            "account_id": cls.expense_account.id,
        })
        cls.env["hr.salary.rule"].create({
            "name": "Test Net",
            "code": "NET",
            "category_id": net_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 200,
            "amount_select": "code",
            "amount_python_compute": "result = categories['GROSS']",
            "account_id": cls.payable_account.id,
        })

        cls.emp_hr = cls.env["hr.employee"].create({
            "name": "HR Employee",
            "code": "HRE001",
            "employee_cost_center_id": cls.hr_analytic.id,
            "employee_account_id": cls.payable_account.id,
        })
        cls.emp_proj = cls.env["hr.employee"].create({
            "name": "Project Employee",
            "code": "PRE001",
            "employee_cost_center_id": cls.project_analytic.id,
            "employee_account_id": cls.payable_account.id,
        })

        cls.env["hr.contract"].create({
            "name": "HR Emp Contract",
            "employee_id": cls.emp_hr.id,
            "date_start": date(2099, 1, 1),
            "joining_date": date(2099, 1, 1),
            "wage": 1000.0,
            "structure_type_id": cls.structure_type.id,
            "state": "open",
        })
        cls.env["hr.contract"].create({
            "name": "Proj Emp Contract",
            "employee_id": cls.emp_proj.id,
            "date_start": date(2099, 1, 1),
            "joining_date": date(2099, 1, 1),
            "wage": 2000.0,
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

    def _create_hr_budget(self, planned_amount=10000.0):
        return self.env["crossovered.budget"].create({
            "name": "HR Budget",
            "expense_type": "opex",
            "date_from": date(2099, 1, 1),
            "date_to": date(2099, 12, 31),
            "state": "validate",
            "approval_state": "approved",
            "crossovered_budget_line": [(0, 0, {
                "general_budget_id": self.budget_post.id,
                "analytic_account_id": self.hr_analytic.id,
                "date_from": date(2099, 1, 1),
                "date_to": date(2099, 12, 31),
                "planned_amount": planned_amount,
            })],
        })

    def _create_and_validate_batch(self, employees, budget):
        batch = self.env["hr.payslip.run"].create({
            "name": "Test Batch",
            "date_start": date(2099, 1, 1),
            "date_end": date(2099, 1, 31),
            "budget_id": budget.id,
        })
        for emp in employees:
            slip = self.env["hr.payslip"].create({
                "name": f"Slip {emp.name}",
                "employee_id": emp.id,
                "date_from": date(2099, 1, 1),
                "date_to": date(2099, 1, 31),
                "payslip_run_id": batch.id,
                "struct_id": self.structure.id,
            })
            slip.compute_sheet()
            slip.action_payslip_done()
        batch.action_validate()
        return batch

    def test_01_full_overlap_creates_no_extra_analytic_line(self):
        budget = self._create_hr_budget()
        batch = self._create_and_validate_batch(self.emp_hr, budget)
        self.assertFalse(batch.budget_analytic_line_ids)

    def test_02_no_overlap_creates_single_full_analytic_line(self):
        budget = self._create_hr_budget()
        batch = self._create_and_validate_batch(self.emp_proj, budget)
        self.assertEqual(len(batch.budget_analytic_line_ids), 1)
        self.assertAlmostEqual(-batch.budget_analytic_line_ids.amount, batch.budget_deduction_amount, places=2)

    def test_03_partial_overlap_creates_single_net_analytic_line(self):
        budget = self._create_hr_budget()
        batch = self._create_and_validate_batch(self.emp_hr | self.emp_proj, budget)
        self.assertEqual(len(batch.budget_analytic_line_ids), 1)
        plan_field = self.hr_analytic.plan_id._column_name()
        je_hr_lines = self.env["account.analytic.line"].sudo().search([
            ("move_line_id", "in", batch.salary_journal_entry_id.line_ids.ids),
            (plan_field, "=", self.hr_analytic.id),
        ])
        je_hr_amount = sum(-l.amount for l in je_hr_lines)
        expected_net = batch.budget_deduction_amount - je_hr_amount
        self.assertAlmostEqual(-batch.budget_analytic_line_ids.amount, expected_net, places=2)

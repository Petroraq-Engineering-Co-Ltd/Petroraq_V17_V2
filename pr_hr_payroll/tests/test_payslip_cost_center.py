from datetime import date

from odoo.tests.common import TransactionCase


class TestPayslipCostCenter(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["ir.config_parameter"].sudo().set_param(
            "pr_hr_payroll.enforce_strict_attendance", False
        )

        cls.analytic_plan = cls.env["account.analytic.plan"].create({
            "name": "Payslip Cost Center Test Plan",
        })
        cls.analytic_account = cls.env["account.analytic.account"].create({
            "name": "Payslip Cost Center Test Employee CC",
            "plan_id": cls.analytic_plan.id,
        })

        cls.expense_account = cls._get_or_create_account("5998.01.00.01", "Test Salary Expense", "expense")
        cls.depreciation_account = cls._get_or_create_account("5998.02.00.01", "Test Depreciation Expense", "expense_depreciation")
        cls.direct_cost_account = cls._get_or_create_account("5998.03.00.01", "Test Direct Cost Expense", "expense_direct_cost")
        cls.liability_account = cls._get_or_create_account("2998.01.00.01", "Test Salary Liability", "liability_current")
        cls.payable_account = cls._get_or_create_account("2998.02.00.01", "Test Employee Payable", "liability_payable")
        cls.asset_account = cls._get_or_create_account("1998.01.00.01", "Test Employee Advance Asset", "asset_current")

        cls._get_or_create_account("1001.02.00.07", "ANB Bank-470015", "asset_cash")
        cls._get_or_create_account("5001.03.01.02", "Bank Charges", "expense")
        cls._get_or_create_account("1999.01.00.01", "VAT Receivable Test", "asset_current")

        cls.budget_post = cls.env["account.budget.post"].create({
            "name": "Test Cost Center Budget Post",
            "account_ids": [(4, cls.expense_account.id)],
        })

        cls.employee = cls.env["hr.employee"].create({
            "name": "Cost Center Test Employee",
            "code": "CCT001",
            "employee_cost_center_id": cls.analytic_account.id,
            "employee_account_id": cls.payable_account.id,
        })
        cls.structure_type = cls.env["hr.payroll.structure.type"].create({
            "name": "Cost Center Test Structure Type",
        })
        cls.structure = cls.env["hr.payroll.structure"].create({
            "name": "Cost Center Test Structure",
            "type_id": cls.structure_type.id,
        })
        cls.structure_type.default_struct_id = cls.structure.id

        basic_cat = cls.env.ref("hr_payroll.BASIC")
        alw_cat = cls.env.ref("hr_payroll.ALW")
        ded_cat = cls.env.ref("hr_payroll.DED")
        gross_cat = cls.env.ref("hr_payroll.GROSS")
        net_cat = cls.env.ref("hr_payroll.NET")

        cls.rule_basic = cls.env["hr.salary.rule"].create({
            "name": "Test Basic Salary",
            "code": "BASIC",
            "category_id": basic_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 1,
            "amount_select": "code",
            "amount_python_compute": "result = contract.wage",
            "account_id": cls.expense_account.id,
        })
        cls.rule_depr = cls.env["hr.salary.rule"].create({
            "name": "Test Depreciation Rule",
            "code": "DEPR_RULE",
            "category_id": alw_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 10,
            "amount_select": "code",
            "amount_python_compute": "result = 100.0",
            "account_id": cls.depreciation_account.id,
        })
        cls.rule_direct_cost = cls.env["hr.salary.rule"].create({
            "name": "Test Direct Cost Rule",
            "code": "DIRECT_COST",
            "category_id": alw_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 20,
            "amount_select": "code",
            "amount_python_compute": "result = 200.0",
            "account_id": cls.direct_cost_account.id,
        })
        cls.rule_liability = cls.env["hr.salary.rule"].create({
            "name": "Test Liability Rule",
            "code": "LIAB_DED",
            "category_id": ded_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 30,
            "amount_select": "code",
            "amount_python_compute": "result = -50.0",
            "account_id": cls.liability_account.id,
        })
        cls.rule_asset = cls.env["hr.salary.rule"].create({
            "name": "Test Asset Rule",
            "code": "ASSET_DED",
            "category_id": ded_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 40,
            "amount_select": "code",
            "amount_python_compute": "result = -25.0",
            "account_id": cls.asset_account.id,
        })
        cls.rule_excluded_expense = cls.env["hr.salary.rule"].create({
            "name": "Advance Allowance",
            "code": "ADVALL",
            "category_id": alw_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 50,
            "amount_select": "code",
            "amount_python_compute": "result = 75.0",
            "account_id": cls.expense_account.id,
        })
        cls.rule_gross = cls.env["hr.salary.rule"].create({
            "name": "Test Gross",
            "code": "GROSS",
            "category_id": gross_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 100,
            "amount_select": "code",
            "amount_python_compute": "result = categories['BASIC'] + categories['ALW']",
            "account_id": cls.expense_account.id,
        })
        cls.rule_net = cls.env["hr.salary.rule"].create({
            "name": "Test Net",
            "code": "NET",
            "category_id": net_cat.id,
            "struct_id": cls.structure.id,
            "sequence": 200,
            "amount_select": "code",
            "amount_python_compute": "result = categories['GROSS'] + categories['DED']",
            "account_id": cls.payable_account.id,
        })

        cls.contract = cls.env["hr.contract"].create({
            "name": "Cost Center Test Contract",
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

    def test_cost_center_applied_only_to_expense_accounts(self):
        budget = self.env["crossovered.budget"].create({
            "name": "Test Cost Center Budget",
            "expense_type": "opex",
            "date_from": date(2099, 1, 1),
            "date_to": date(2099, 12, 31),
            "state": "validate",
            "approval_state": "approved",
            "crossovered_budget_line": [(0, 0, {
                "general_budget_id": self.budget_post.id,
                "analytic_account_id": self.analytic_account.id,
                "date_from": date(2099, 1, 1),
                "date_to": date(2099, 12, 31),
                "planned_amount": 10000.0,
            })],
        })
        batch = self.env["hr.payslip.run"].create({
            "name": "Cost Center Test Batch July 2099",
            "date_start": date(2099, 7, 1),
            "date_end": date(2099, 7, 31),
            "budget_id": budget.id,
        })
        slip = self.env["hr.payslip"].create({
            "name": "Cost Center Test Payslip July 2099",
            "employee_id": self.employee.id,
            "contract_id": self.contract.id,
            "struct_id": self.structure.id,
            "payslip_run_id": batch.id,
            "date_from": batch.date_start,
            "date_to": batch.date_end,
        })
        slip.compute_sheet()
        slip.action_payslip_done()

        batch.action_submit_to_hr()
        batch.action_hr_approve_batch()

        move = batch.salary_journal_entry_id
        self.assertTrue(move)
        expected_dist = {str(self.analytic_account.id): 100.0}

        # Expense account (not excluded): receives cost center
        basic_lines = move.line_ids.filtered(lambda l: "Test Basic Salary" in (l.name or ""))
        self.assertEqual(len(basic_lines), 1)
        self.assertEqual(basic_lines.analytic_distribution, expected_dist)
        if "cs_employee_id" in basic_lines._fields:
            self.assertEqual(basic_lines.cs_employee_id, self.analytic_account)

        # Expense account matching excluded code/term (ADVALL): no cost center
        adv_lines = move.line_ids.filtered(lambda l: "Advance Allowance" in (l.name or ""))
        self.assertEqual(len(adv_lines), 1)
        self.assertFalse(adv_lines.analytic_distribution)
        if "cs_employee_id" in adv_lines._fields:
            self.assertFalse(adv_lines.cs_employee_id)

        # Non-'expense' account types: no cost center
        for label in (
            "Test Depreciation Rule",
            "Test Direct Cost Rule",
            "Test Liability Rule",
            "Test Asset Rule",
        ):
            matching_lines = move.line_ids.filtered(lambda l, lbl=label: lbl in (l.name or ""))
            self.assertEqual(len(matching_lines), 1, f"Expected 1 line for {label}")
            self.assertFalse(matching_lines.analytic_distribution, f"Unexpected analytic_distribution on {label}")
            if "cs_employee_id" in matching_lines._fields:
                self.assertFalse(matching_lines.cs_employee_id, f"Unexpected cs_employee_id on {label}")

        # Batch-level lines: Bank Charges (expense) gets cost center; VAT & ANB balancing do not
        bank_charge_lines = move.line_ids.filtered(lambda l: l.account_id.code == "5001.03.01.02")
        self.assertTrue(bank_charge_lines)
        for line in bank_charge_lines:
            self.assertEqual(line.analytic_distribution, expected_dist)

        vat_lines = move.line_ids.filtered(lambda l: "VAT on payroll bank charges" in (l.name or ""))
        self.assertTrue(vat_lines)
        for line in vat_lines:
            self.assertFalse(line.analytic_distribution)

        anb_lines = move.line_ids.filtered(lambda l: l.account_id.code == "1001.02.00.07")
        self.assertTrue(anb_lines)
        for line in anb_lines:
            self.assertFalse(line.analytic_distribution)

# -*- coding: utf-8 -*-

from datetime import date
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestProjectExpenseReport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.project_plan = cls.env["account.analytic.plan"].create({
            "name": "Test Project Plan",
            "analytic_plan_type": "project",
        })
        cls.project_a = cls.env["account.analytic.account"].with_context(
            skip_cost_center_code_check=True
        ).create({
            "name": "Project Alpha",
            "code": "2026-9001",
            "plan_id": cls.project_plan.id,
        })
        cls.project_b = cls.env["account.analytic.account"].with_context(
            skip_cost_center_code_check=True
        ).create({
            "name": "Project Beta",
            "code": "2026-9002",
            "plan_id": cls.project_plan.id,
        })

        cls.cogs_account = cls.env["account.account"].create({
            "name": "Direct Materials Expense",
            "code": "500199",
            "account_type": "expense_direct_cost",
            "main_head": "expense",
            "expense_category": "cogs",
            "cogs_subcategory": "direct_raw_materials",
        })
        cls.opex_account = cls.env["account.account"].create({
            "name": "Subcontracting Expense",
            "code": "600199",
            "account_type": "expense",
            "main_head": "expense",
            "expense_category": "operating_expenses",
            "operating_expenses_subcategory": "rent_utilities",
        })
        cls.payable_account = cls.env["account.account"].search(
            [("account_type", "=", "liability_payable"), ("company_id", "=", cls.company.id)],
            limit=1,
        )
        cls.purchase_journal = cls.env["account.journal"].search(
            [("type", "=", "purchase"), ("company_id", "=", cls.company.id)],
            limit=1,
        )
        cls.misc_journal = cls.env["account.journal"].search(
            [("type", "=", "general"), ("company_id", "=", cls.company.id)],
            limit=1,
        )
        cls.vendor = cls.env["res.partner"].create({"name": "Test Material Supplier"})

        # Prior-period bill (before 2026-12-01) -> contributes to Opening Balance
        cls.opening_bill = cls.env["account.move"].create({
            "move_type": "in_invoice",
            "partner_id": cls.vendor.id,
            "journal_id": cls.purchase_journal.id,
            "invoice_date": date(2026, 11, 20),
            "date": date(2026, 11, 20),
            "invoice_line_ids": [
                (0, 0, {
                    "name": "Opening Timber",
                    "account_id": cls.cogs_account.id,
                    "price_unit": 250.0,
                    "quantity": 1.0,
                    "analytic_distribution": {str(cls.project_a.id): 100.0},
                }),
            ],
        })
        cls.opening_bill.action_post()

        # Posted Vendor Bill split 60% Project A / 40% Project B (analytic fallback)
        cls.vendor_bill = cls.env["account.move"].create({
            "move_type": "in_invoice",
            "partner_id": cls.vendor.id,
            "journal_id": cls.purchase_journal.id,
            "invoice_date": date(2026, 12, 10),
            "date": date(2026, 12, 10),
            "invoice_line_ids": [
                (0, 0, {
                    "name": "Steel Pipes",
                    "account_id": cls.cogs_account.id,
                    "price_unit": 1000.0,
                    "quantity": 1.0,
                    "analytic_distribution": {
                        str(cls.project_a.id): 60.0,
                        str(cls.project_b.id): 40.0,
                    },
                }),
            ],
        })
        cls.vendor_bill.action_post()

        # Posted Journal Entry using cs_project_id fallback on Project A
        cls.misc_move = cls.env["account.move"].create({
            "move_type": "entry",
            "journal_id": cls.misc_journal.id,
            "date": date(2026, 12, 12),
            "line_ids": [
                (0, 0, {
                    "name": "Subcontractor Allocation",
                    "account_id": cls.opex_account.id,
                    "debit": 500.0,
                    "credit": 0.0,
                    "cs_project_id": cls.project_a.id,
                }),
                (0, 0, {
                    "name": "Payable Offset",
                    "account_id": cls.payable_account.id,
                    "partner_id": cls.vendor.id,
                    "debit": 0.0,
                    "credit": 500.0,
                }),
            ],
        })
        cls.misc_move.action_post()

    def _run_wizard(self, **kwargs):
        vals = {
            "date_start": date(2026, 12, 1),
            "date_end": date(2026, 12, 31),
            "company_id": self.company.id,
        }
        vals.update(kwargs)
        wizard = self.env["project.expense.report.wizard"].create(vals)
        action = wizard.action_view_report()
        result = self.env["project.expense.report.result"].browse(action["res_id"])
        return wizard, result, result.line_ids

    def test_opening_balance_and_running_balance(self):
        _, result, lines = self._run_wizard()
        self.assertAlmostEqual(result.opening_balance, 250.0)
        self.assertAlmostEqual(result.period_expense, 1500.0)
        self.assertAlmostEqual(result.closing_balance, 1750.0)

        proj_a_lines = lines.filtered(lambda l: l.project_id == self.project_a)
        opening_a = proj_a_lines.filtered("is_opening")
        self.assertEqual(len(opening_a), 1)
        self.assertAlmostEqual(opening_a.balance, 250.0)

        # Period lines for Project A: +600 (running 850) then +500 (running 1350)
        period_a = proj_a_lines.filtered(lambda l: not l.is_opening)
        self.assertAlmostEqual(period_a[0].balance, 850.0)
        self.assertAlmostEqual(period_a[1].balance, 1350.0)

        pivot_action = result.action_open_pivot_analysis()
        self.assertEqual(pivot_action["res_model"], "project.expense.report.line")
        self.assertIn(("is_opening", "=", False), pivot_action["domain"])

    def test_single_project_and_filter_summary(self):
        _, result, lines = self._run_wizard(
            project_ids=[(6, 0, [self.project_a.id])],
            expense_category="cogs",
            source_type="vendor_bill",
        )
        self.assertIn("Cost of Goods Sold - COGS", result.header_filters_summary)
        self.assertIn("Vendor Bill / Refund", result.header_filters_summary)
        self.assertAlmostEqual(result.opening_balance, 250.0)
        self.assertAlmostEqual(result.period_expense, 600.0)
        self.assertAlmostEqual(result.closing_balance, 850.0)

        period_lines = lines.filtered(lambda l: not l.is_opening)
        self.assertEqual(len(period_lines), 1)
        action = period_lines.action_open_source_move()
        self.assertEqual(action["res_model"], "account.move")
        self.assertEqual(action["res_id"], self.vendor_bill.id)

    def test_work_order_primary_matching(self):
        const_proj = self.env["project.project"].create({"name": "Construction Site X"})
        wo = self.env["pr.work.order"].create({
            "project_id": const_proj.id,
        })
        wo_cc = self.env["pr.work.order.cost.center"].create({
            "work_order_id": wo.id,
            "section_name": "Civil Materials",
            "estimated_cost": 5000.0,
        })
        wo_bill = self.env["account.move"].create({
            "move_type": "in_invoice",
            "partner_id": self.vendor.id,
            "journal_id": self.purchase_journal.id,
            "work_order_id": wo.id,
            "invoice_date": date(2026, 12, 15),
            "date": date(2026, 12, 15),
            "invoice_line_ids": [
                (0, 0, {
                    "name": "Cement Bags",
                    "account_id": self.cogs_account.id,
                    "wo_cost_center_id": wo_cc.id,
                    "price_unit": 750.0,
                    "quantity": 1.0,
                    "analytic_distribution": False,
                }),
            ],
        })
        wo_bill.action_post()

        wizard, result, lines = self._run_wizard(
            include_analytic_fallback=False,
            work_order_ids=[(6, 0, [wo.id])],
            wo_cost_center_ids=[(6, 0, [wo_cc.id])],
        )
        self.assertIn(str(wo.id), wizard.wo_cost_center_domain)
        self.assertIn(wo.display_name, result.header_work_orders)
        self.assertIn("Civil Materials", result.header_wo_cost_centers)

        period_lines = lines.filtered(lambda l: not l.is_opening)
        self.assertEqual(len(period_lines), 1)
        self.assertEqual(period_lines.work_order_id, wo)
        self.assertEqual(period_lines.wo_cost_center_id, wo_cc)
        self.assertEqual(period_lines.construction_project_id, const_proj)
        self.assertAlmostEqual(period_lines.amount, 750.0)

        wo_action = period_lines.action_open_work_order()
        self.assertEqual(wo_action["res_model"], "pr.work.order")
        self.assertEqual(wo_action["res_id"], wo.id)

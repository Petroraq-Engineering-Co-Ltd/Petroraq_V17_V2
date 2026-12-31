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
        # All matching lines appear flat with no synthetic opening line
        _, result, lines = self._run_wizard()
        self.assertEqual(len(lines), 3)
        self.assertAlmostEqual(sum(lines.mapped("amount")), 1500.0)

        # Without dates, prior-period November bill is also included individually
        _, result_all, lines_all = self._run_wizard(date_start=False, date_end=False)
        self.assertEqual(result_all.header_date_range, "All Dates")
        self.assertEqual(len(lines_all), 4)
        self.assertAlmostEqual(sum(lines_all.mapped("amount")), 1750.0)

        pivot_action = result.action_open_pivot_analysis()
        self.assertEqual(pivot_action["res_model"], "project.expense.report.line")
        self.assertEqual(pivot_action["domain"], [("result_id", "=", result.id)])

    def test_single_project_and_filter_summary(self):
        _, result, lines = self._run_wizard(
            project_ids=[(6, 0, [self.project_a.id])],
            expense_category="cogs",
            source_type="vendor_bill",
        )
        self.assertIn("Cost of Goods Sold - COGS", result.header_filters_summary)
        self.assertIn("Vendor Bill / Refund", result.header_filters_summary)
        self.assertEqual(len(lines), 1)
        self.assertAlmostEqual(lines.amount, 600.0)

        action = lines.action_open_source_move()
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
        })
        self.env["pr.work.order.boq"].create({
            "work_order_id": wo.id,
            "section_name": "Civil Materials",
            "name": "Civil Materials BOQ",
            "qty": 1.0,
            "unit_cost": 5000.0,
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

        self.assertEqual(len(lines), 1)
        self.assertEqual(lines.work_order_id, wo)
        self.assertEqual(lines.wo_cost_center_id, wo_cc)
        self.assertEqual(lines.construction_project_id, const_proj)
        self.assertAlmostEqual(lines.amount, 750.0)

        wo_action = lines.action_open_work_order()
        self.assertEqual(wo_action["res_model"], "pr.work.order")
        self.assertEqual(wo_action["res_id"], wo.id)

    def test_work_order_budget_bill_and_deduplication(self):
        const_proj = self.env["project.project"].create({"name": "Construction Site Budget"})
        wo_analytic = self.env["account.analytic.account"].with_context(
            skip_cost_center_code_check=True
        ).create({
            "name": "WO Budget CC",
            "code": "2026-9099",
            "plan_id": self.project_plan.id,
        })
        wo = self.env["pr.work.order"].create({
            "project_id": const_proj.id,
            "analytic_account_id": wo_analytic.id,
        })
        wo_cc = self.env["pr.work.order.cost.center"].create({
            "work_order_id": wo.id,
            "section_name": "Mechanical Works",
            "analytic_account_id": wo_analytic.id,
        })
        self.env["pr.work.order.boq"].create({
            "work_order_id": wo.id,
            "section_name": "Mechanical Works",
            "name": "Mechanical Works BOQ",
            "qty": 1.0,
            "unit_cost": 5000.0,
        })
        # Reuse the auto-created Work Order budget (created by _ensure_project_expense_bucket)
        budget = wo.expense_bucket_id
        self.assertTrue(budget, "Expected Work Order to have an auto-created budget.")
        budget.write({
            "date_from": date(2026, 11, 1),
            "date_to": date(2026, 12, 31),
            "state": "validate",
        })

        # Unrelated analytic-only bill on the same analytic account (no WO, no Budget)
        unrelated_bill = self.env["account.move"].create({
            "move_type": "in_invoice",
            "partner_id": self.vendor.id,
            "journal_id": self.purchase_journal.id,
            "invoice_date": date(2026, 12, 5),
            "date": date(2026, 12, 5),
            "invoice_line_ids": [
                (0, 0, {
                    "name": "Unrelated Analytic Expense",
                    "account_id": self.cogs_account.id,
                    "price_unit": 999.0,
                    "quantity": 1.0,
                    "analytic_distribution": {str(wo_analytic.id): 100.0},
                }),
            ],
        })
        unrelated_bill.action_post()

        product = self.env["product.product"].create({
            "name": "Test Budget Valve",
            "type": "service",
            "purchase_ok": True,
        })
        pr = self.env["purchase.requisition"].create({
            "expense_bucket_id": budget.id,
            "line_ids": [
                (0, 0, {
                    "description": product.id,
                    "quantity": 1.0,
                    "unit_price": 800.0,
                }),
            ],
        })
        po = self.env["purchase.order"].create({
            "partner_id": self.vendor.id,
            "requisition_id": pr.id,
            "company_id": self.company.id,
            "order_line": [
                (0, 0, {
                    "name": "Budget Valve",
                    "product_id": product.id,
                    "product_qty": 1.0,
                    "price_unit": 800.0,
                    "date_planned": date(2026, 12, 10),
                }),
            ],
        })
        po_line = po.order_line[0]

        # Prior-period budget-linked bill (no move.work_order_id) -> Opening Balance
        prior_budget_bill = self.env["account.move"].create({
            "move_type": "in_invoice",
            "partner_id": self.vendor.id,
            "journal_id": self.purchase_journal.id,
            "invoice_date": date(2026, 11, 18),
            "date": date(2026, 11, 18),
            "invoice_line_ids": [
                (0, 0, {
                    "name": "Prior Period Budget Item",
                    "account_id": self.cogs_account.id,
                    "product_id": product.id,
                    "purchase_line_id": po_line.id,
                    "price_unit": 200.0,
                    "quantity": 1.0,
                    "analytic_distribution": {str(wo_analytic.id): 100.0},
                }),
            ],
        })
        prior_budget_bill.action_post()

        # Period budget-linked bill WITHOUT move.work_order_id
        budget_bill = self.env["account.move"].create({
            "move_type": "in_invoice",
            "partner_id": self.vendor.id,
            "journal_id": self.purchase_journal.id,
            "invoice_date": date(2026, 12, 14),
            "date": date(2026, 12, 14),
            "invoice_line_ids": [
                (0, 0, {
                    "name": "Budget Linked Valve",
                    "account_id": self.cogs_account.id,
                    "product_id": product.id,
                    "purchase_line_id": po_line.id,
                    "price_unit": 800.0,
                    "quantity": 1.0,
                    "analytic_distribution": {str(wo_analytic.id): 100.0},
                }),
            ],
        })
        budget_bill.action_post()

        # Budget-linked bill WITHOUT wo_cost_center_id or analytic_distribution -> excluded
        uncoded_budget_bill = self.env["account.move"].create({
            "move_type": "in_invoice",
            "partner_id": self.vendor.id,
            "journal_id": self.purchase_journal.id,
            "invoice_date": date(2026, 12, 13),
            "date": date(2026, 12, 13),
            "invoice_line_ids": [
                (0, 0, {
                    "name": "Uncoded Budget Item",
                    "account_id": self.cogs_account.id,
                    "product_id": product.id,
                    "purchase_line_id": po_line.id,
                    "price_unit": 444.0,
                    "quantity": 1.0,
                }),
            ],
        })
        uncoded_budget_bill.action_post()

        # Without dates, BOTH November (200) and December (800) coded bills appear individually; uncoded (444) is excluded
        wizard, result, lines = self._run_wizard(
            date_start=False,
            date_end=False,
            work_order_ids=[(6, 0, [wo.id])],
        )
        self.assertIn(str(budget.id), wizard.budget_domain)
        self.assertTrue(result.has_budget_summary)
        self.assertAlmostEqual(result.budget_planned_amount, 5000.0)
        self.assertIn(budget.display_name, result.header_budgets)
        self.assertEqual(result.header_date_range, "All Dates")
        self.assertEqual(len(lines), 2)
        self.assertAlmostEqual(sum(lines.mapped("amount")), 1000.0)
        dec_line = lines.filtered(lambda l: l.move_id == budget_bill)
        self.assertEqual(len(dec_line), 1)
        self.assertEqual(dec_line.budget_id, budget)
        self.assertEqual(dec_line.work_order_id, wo)
        self.assertEqual(dec_line.wo_cost_center_id, wo_cc)
        self.assertEqual(dec_line.cost_center_label, "Mechanical Works")
        self.assertTrue(result.groups_expanded)
        self.assertIn("<details open='open'", result.grouped_lines_html)
        self.assertIn("<summary", result.grouped_lines_html)
        self.assertIn("Mechanical Works", result.grouped_lines_html)
        self.assertIn("Subtotal - Mechanical Works", result.grouped_lines_html)
        self.assertIn("Grand Total", result.grouped_lines_html)
        result.action_toggle_cost_center_groups()
        self.assertFalse(result.groups_expanded)
        self.assertNotIn("<details open='open'", result.grouped_lines_html)
        self.assertIn("<details", result.grouped_lines_html)

        # Verify optional column visibility toggles on By Section
        self.assertIn("<th>Partner</th>", result.grouped_lines_html)
        self.assertIn("<th class='text-end'>Debit</th>", result.grouped_lines_html)
        self.assertIn("<th class='text-end'>Credit</th>", result.grouped_lines_html)
        result.write({
            "show_col_partner": False,
            "show_col_debit": False,
            "show_col_credit": False,
        })
        self.assertNotIn("<th>Partner</th>", result.grouped_lines_html)
        self.assertNotIn("<th class='text-end'>Debit</th>", result.grouped_lines_html)
        self.assertNotIn("<th class='text-end'>Credit</th>", result.grouped_lines_html)
        self.assertIn("<th>Date</th>", result.grouped_lines_html)
        self.assertIn("<th class='text-end'>Amount</th>", result.grouped_lines_html)

        grouped_action = result.action_open_grouped_list()
        self.assertEqual(grouped_action["context"].get("search_default_group_cost_center_label"), 1)
        self.assertEqual(dec_line.action_open_budget()["res_id"], budget.id)

        # Verify both Account Ledger-format Excel exports (All & By Section)
        xlsx_all_action = result.action_export_xlsx_all()
        self.assertEqual(xlsx_all_action["report_name"], "account_ledger.project_expense_all_xlsx")
        xlsx_sec_action = result.action_export_xlsx_by_section()
        self.assertEqual(xlsx_sec_action["report_name"], "account_ledger.project_expense_section_xlsx")

        Report = self.env["ir.actions.report"]
        all_bytes, all_fmt = Report._render_xlsx("account_ledger.project_expense_all_xlsx", [result.id], data={})
        self.assertEqual(all_fmt, "xlsx")
        self.assertTrue(all_bytes.startswith(b"PK"))

        sec_bytes, sec_fmt = Report._render_xlsx("account_ledger.project_expense_section_xlsx", [result.id], data={})
        self.assertEqual(sec_fmt, "xlsx")
        self.assertTrue(sec_bytes.startswith(b"PK"))

        # Deduplication: set move.work_order_id on the same budget-linked bill
        budget_bill.write({"work_order_id": wo.id})
        _, _, lines_dedup = self._run_wizard(
            work_order_ids=[(6, 0, [wo.id])],
        )
        self.assertEqual(len(lines_dedup), 1)
        self.assertAlmostEqual(lines_dedup.amount, 800.0)

        # Direct WO bill NOT linked to the budget
        direct_bill = self.env["account.move"].create({
            "move_type": "in_invoice",
            "partner_id": self.vendor.id,
            "journal_id": self.purchase_journal.id,
            "work_order_id": wo.id,
            "invoice_date": date(2026, 12, 16),
            "date": date(2026, 12, 16),
            "invoice_line_ids": [
                (0, 0, {
                    "name": "Direct WO Only Expense",
                    "account_id": self.cogs_account.id,
                    "wo_cost_center_id": wo_cc.id,
                    "price_unit": 300.0,
                    "quantity": 1.0,
                }),
            ],
        })
        direct_bill.action_post()

        # Without explicit budget_ids: both budget_bill (800) and direct_bill (300) appear
        _, _, lines_all = self._run_wizard(work_order_ids=[(6, 0, [wo.id])])
        self.assertAlmostEqual(sum(lines_all.mapped("amount")), 1100.0)

        # With explicit budget_ids: only budget_bill (800) appears
        _, _, lines_narrow = self._run_wizard(
            work_order_ids=[(6, 0, [wo.id])],
            budget_ids=[(6, 0, [budget.id])],
        )
        self.assertAlmostEqual(sum(lines_narrow.mapped("amount")), 800.0)

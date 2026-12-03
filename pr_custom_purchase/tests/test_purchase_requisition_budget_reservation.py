from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase


class TestPurchaseRequisitionBudgetReservation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vendor = cls.env["res.partner"].create({
            "name": "Budget Reservation Vendor",
            "supplier_rank": 1,
        })
        cls.uom = cls.env.ref("uom.product_uom_unit")
        cls.cost_center_plan = cls.env["account.analytic.plan"].create({
            "name": "Budget Reservation Cost Centers",
        })
        cls.project_plan = cls.env["account.analytic.plan"].create({
            "name": "Budget Reservation Projects",
        })
        cls.cost_center = cls.env["account.analytic.account"].create({
            "name": "Budget Reservation Cost Center",
            "plan_id": cls.cost_center_plan.id,
        })
        cls.second_cost_center = cls.env["account.analytic.account"].create({
            "name": "Budget Reservation Second Cost Center",
            "plan_id": cls.cost_center_plan.id,
        })
        cls.project_analytic = cls.env["account.analytic.account"].create({
            "name": "Budget Reservation Project",
            "plan_id": cls.project_plan.id,
        })
        cls.product = cls.env["product.product"].create({
            "name": "Budget Reservation Product",
            "detailed_type": "consu",
            "uom_id": cls.uom.id,
            "uom_po_id": cls.uom.id,
            "standard_price": 10.0,
        })

    def _create_requisition(self, line_commands):
        return self.env["purchase.requisition"].create({
            "name": "BUDGET-RESERVATION-PR",
            "approval": "approved",
            "line_ids": line_commands,
        })

    def _create_po(self, requisition, line_vals):
        return self.env["purchase.order"].create({
            "name": "BUDGET-RESERVATION-PO",
            "partner_id": self.vendor.id,
            "state": "pending",
            "requisition_id": requisition.id,
            "order_line": [(0, 0, line_vals)],
        })

    def _po_line_vals(self, quantity, unit_price, cost_center, requisition_line=False, analytic=True):
        vals = {
            "product_id": self.product.id,
            "name": self.product.display_name,
            "product_qty": quantity,
            "product_uom": self.uom.id,
            "price_unit": unit_price,
            "date_planned": "2026-07-09 00:00:00",
        }
        if analytic:
            vals["analytic_distribution"] = {str(cost_center.id): 100.0}
        if requisition_line:
            vals["custom_requisition_line_id"] = requisition_line.id
        return vals

    def test_budget_check_accepts_floating_point_roundoff(self):
        requisition = self.env["purchase.requisition"].new({})
        amounts = {self.cost_center.id: {
            "cc": self.cost_center,
            "amount": 122908.45000000001,
        }}
        with patch.object(
            type(requisition), "_get_selected_budget_remaining_by_cost_center",
            return_value={self.cost_center.id: 122908.45},
        ):
            requisition._check_amounts_against_selected_budget(amounts)

    def test_budget_check_rejects_real_currency_overrun(self):
        requisition = self.env["purchase.requisition"].new({})
        amounts = {self.cost_center.id: {
            "cc": self.cost_center,
            "amount": 122908.45 + self.env.company.currency_id.rounding,
        }}
        with patch.object(
            type(requisition), "_get_selected_budget_remaining_by_cost_center",
            return_value={self.cost_center.id: 122908.45},
        ):
            for exception_cls in (UserError, ValidationError):
                with self.subTest(exception_cls=exception_cls), self.assertRaises(exception_cls):
                    requisition._check_amounts_against_selected_budget(
                        amounts, exception_cls=exception_cls,
                    )

    def test_budget_button_and_revision_without_pr_company_field(self):
        requisition = self.env["purchase.requisition"].new({})
        amounts = {self.cost_center.id: {
            "cc": self.cost_center, "amount": 122908.45000000001,
        }}
        with patch.object(type(requisition), "_amount_by_cost_center", return_value=amounts), \
             patch.object(type(requisition), "_get_selected_budget_remaining_by_cost_center",
                          return_value={self.cost_center.id: 122908.45}), \
             patch.object(type(requisition), "_get_selected_budget_requisition", return_value=True):
            requisition._compute_show_request_budget_increase_button()
            self.assertFalse(requisition.show_request_budget_increase_button)
            with self.assertRaisesRegex(ValidationError, "within budget"):
                requisition.action_request_budget_increase()
            amounts[self.cost_center.id]["amount"] += self.env.company.currency_id.rounding
            requisition._compute_show_request_budget_increase_button()
            self.assertTrue(requisition.show_request_budget_increase_button)

    def test_approved_pr_without_po_is_not_spent(self):
        self._create_requisition([(0, 0, {
            "description": self.product.id,
            "cost_center_id": self.cost_center.id,
            "quantity": 10.0,
            "unit_price": 10.0,
        })])
        spent = self.cost_center._get_po_budget_spent_map()
        self.assertEqual(spent[self.cost_center.id], 0.0)

    def test_po_without_analytic_counts_by_linked_pr_cost_center(self):
        requisition = self._create_requisition([(0, 0, {
            "description": self.product.id,
            "cost_center_id": self.cost_center.id,
            "quantity": 10.0,
            "unit_price": 10.0,
        })])
        requisition_line = requisition.line_ids

        po = self._create_po(
            requisition,
            self._po_line_vals(
                quantity=5.0,
                unit_price=10.0,
                cost_center=self.cost_center,
                requisition_line=requisition_line,
                analytic=False,
            ),
        )
        po.state = "purchase"

        spent = self.cost_center._get_po_budget_spent_map()
        self.assertEqual(spent[self.cost_center.id], 50.0)
        amounts = po._get_po_amount_by_budget_cost_center()
        self.assertEqual(amounts[self.cost_center.id]["amount"], 50.0)

    def _pr_with_po(self, po_state):
        requisition = self._create_requisition([(0, 0, {
            "description": self.product.id,
            "cost_center_id": self.cost_center.id,
            "quantity": 10.0,
            "unit_price": 10.0,
        })])
        po = self._create_po(
            requisition,
            self._po_line_vals(
                quantity=4.0,
                unit_price=10.0,
                cost_center=self.cost_center,
                requisition_line=requisition.line_ids,
            ),
        )
        po.state = po_state
        return requisition, po

    def test_only_approved_po_is_spent(self):
        expected = {
            "draft": 0.0,
            "sent": 0.0,
            "rejected": 0.0,
            "cancel": 0.0,
            "pending": 40.0,
            "purchase": 40.0,
            "done": 40.0,
        }
        for state, amount in expected.items():
            with self.subTest(state=state):
                _requisition, po = self._pr_with_po(state)
                spent = self.cost_center._get_po_budget_spent_map()
                self.assertEqual(spent[self.cost_center.id], amount)
                # keep the next sub-test independent of this PO
                po.state = "cancel"

    def test_po_approval_blocked_above_remaining_budget(self):
        requisition, po = self._pr_with_po("pending")
        requisition.expense_bucket_id = self.env["crossovered.budget"].create({
            "name": "Budget Reservation Budget",
            "date_from": "2026-01-01",
            "date_to": "2026-12-31",
        })
        requisition_cls = type(requisition)
        for remaining, blocked in ((39.0, True), (40.0, False)):
            with self.subTest(remaining=remaining), \
                 patch.object(requisition_cls, "_check_selected_budget_active"), \
                 patch.object(requisition_cls, "_get_selected_budget_remaining_by_cost_center",
                              return_value={self.cost_center.id: remaining}):
                if blocked:
                    with self.assertRaisesRegex(ValidationError, "Insufficient budget"):
                        po._check_po_budget_on_approval()
                else:
                    po._check_po_budget_on_approval()

    def test_comma_analytic_distribution_matches_same_product_pr_line(self):
        requisition = self._create_requisition([
            (0, 0, {
                "description": self.product.id,
                "cost_center_id": self.cost_center.id,
                "quantity": 10.0,
                "unit_price": 10.0,
            }),
            (0, 0, {
                "description": self.product.id,
                "cost_center_id": self.second_cost_center.id,
                "quantity": 10.0,
                "unit_price": 10.0,
            }),
        ])
        first_line, second_line = requisition.line_ids.sorted("id")
        po_vals = self._po_line_vals(
            quantity=10.0,
            unit_price=10.0,
            cost_center=self.second_cost_center,
        )
        po_vals["analytic_distribution"] = {
            "%s,%s" % (self.second_cost_center.id, self.project_analytic.id): 100.0
        }

        self._create_po(requisition, po_vals)

        purchased_quantities = requisition._get_purchased_requisition_line_quantities()
        self.assertEqual(purchased_quantities[first_line.id], 0.0)
        self.assertEqual(purchased_quantities[second_line.id], 10.0)

    def test_multi_cost_center_pr_unlinked_po_line_not_double_counted(self):
        requisition = self._create_requisition([
            (0, 0, {
                "description": self.product.id,
                "cost_center_id": self.cost_center.id,
                "quantity": 10.0,
                "unit_price": 10.0,
            }),
            (0, 0, {
                "description": self.product.id,
                "cost_center_id": self.second_cost_center.id,
                "quantity": 10.0,
                "unit_price": 10.0,
            }),
        ])
        po = self._create_po(
            requisition,
            self._po_line_vals(
                quantity=5.0,
                unit_price=10.0,
                cost_center=self.cost_center,
                requisition_line=False,
                analytic=False,
            ),
        )
        po.state = "purchase"

        analytics = self.cost_center | self.second_cost_center
        header_spent = analytics._get_po_budget_spent_map()
        first_line_spent = self.cost_center._get_po_budget_spent_map()
        second_line_spent = self.second_cost_center._get_po_budget_spent_map()

        self.assertEqual(
            sum(header_spent.values()),
            first_line_spent[self.cost_center.id] + second_line_spent[self.second_cost_center.id],
        )
        self.assertEqual(first_line_spent[self.cost_center.id], 0.0)
        self.assertEqual(second_line_spent[self.second_cost_center.id], 0.0)

    def test_approved_cash_pr_counts_in_spent_and_voucher_does_not_double_count(self):
        cpr = self.env["purchase.requisition"].create({
            "name": "CPR-SPENT-TEST",
            "pr_type": "cash",
            "approval": "pending",
            "line_ids": [(0, 0, {
                "description": self.product.id,
                "cost_center_id": self.cost_center.id,
                "quantity": 2.0,
                "unit_price": 50.0,
            })],
        })
        self.assertEqual(self.cost_center._get_po_budget_spent_map()[self.cost_center.id], 0.0)

        cpr.approval = "approved"
        self.assertEqual(self.cost_center._get_po_budget_spent_map()[self.cost_center.id], 100.0)

        if "pr.account.cash.payment" in self.env:
            account = self.env["account.account"].search([("company_id", "=", self.env.company.id)], limit=1)
            if account:
                cpv = self.env["pr.account.cash.payment"].create({
                    "purchase_requisition_id": cpr.id,
                    "account_id": account.id,
                    "state": "posted",
                })
                self.env["pr.account.cash.payment.line"].create({
                    "cash_payment_id": cpv.id,
                    "account_id": account.id,
                    "description": "CPR test voucher",
                    "amount": 90.0,
                    "analytic_distribution": {str(self.cost_center.id): 100.0},
                })
                self.assertEqual(
                    self.cost_center._get_po_budget_spent_map()[self.cost_center.id],
                    100.0,
                )

    def test_cash_pr_voucher_budget_check_does_not_double_count_reserved_cpr(self):
        cpr = self.env["purchase.requisition"].create({
            "name": "CPR-RESERVE-CHECK-TEST",
            "pr_type": "cash",
            "approval": "approved",
            "line_ids": [(0, 0, {
                "description": self.product.id,
                "cost_center_id": self.cost_center.id,
                "quantity": 1.0,
                "unit_price": 100.0,
            })],
        })
        voucher_amounts = {
            self.cost_center.id: {"cc": self.cost_center, "amount": 100.0},
        }
        overrun_amounts = {
            self.cost_center.id: {"cc": self.cost_center, "amount": 101.0},
        }
        with patch.object(type(cpr), "_check_selected_budget_active", return_value=True):
            with patch.object(
                type(cpr),
                "_get_selected_budget_remaining_by_cost_center",
                return_value={self.cost_center.id: 0.0},
            ):
                cpr._check_amounts_against_selected_budget(
                    voucher_amounts,
                    reserved_by_cost_center=cpr._amount_by_cost_center(),
                )
                with self.assertRaises(UserError):
                    cpr._check_amounts_against_selected_budget(
                        overrun_amounts,
                        reserved_by_cost_center=cpr._amount_by_cost_center(),
                    )

    def test_po_pending_submission_and_approval_budget_check(self):
        requisition, po = self._pr_with_po("draft")
        budget_vals = {
            "name": "PO Pending Check Budget",
            "state": "validate",
            "date_from": "2026-01-01",
            "date_to": "2026-12-31",
            "crossovered_budget_line": [(0, 0, {
                "analytic_account_id": self.cost_center.id,
                "date_from": "2026-01-01",
                "date_to": "2026-12-31",
                "planned_amount": 40.0,
            })],
        }
        if "expense_type" in self.env["crossovered.budget"]._fields:
            budget_vals["expense_type"] = "capex"
        requisition.expense_bucket_id = self.env["crossovered.budget"].create(budget_vals)

        with patch.object(type(requisition), "_check_selected_budget_active", return_value=True):
            # When draft exceeds remaining (remaining = 30 < 40), submission check blocks
            with patch.object(
                type(requisition),
                "_get_selected_budget_remaining_by_cost_center",
                return_value={self.cost_center.id: 30.0},
            ):
                with self.assertRaises(ValidationError):
                    po._check_po_budget_on_approval()

            # When pending, PO's own 40.0 is already in spent (remaining = 0.0) -> final approval passes
            po.state = "pending"
            with patch.object(
                type(requisition),
                "_get_selected_budget_remaining_by_cost_center",
                return_value={self.cost_center.id: 0.0},
            ):
                po._check_po_budget_on_approval()

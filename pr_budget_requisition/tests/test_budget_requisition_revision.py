from datetime import date

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase


class TestBudgetRequisitionRevision(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.analytic_plan = cls.env["account.analytic.plan"].create({
            "name": "OPEX Revision Test Plan",
        })
        cls.cost_center = cls.env["account.analytic.account"].create({
            "name": "OPEX Revision Test Cost Center",
            "plan_id": cls.analytic_plan.id,
        })
        cls.other_cost_center = cls.env["account.analytic.account"].create({
            "name": "OPEX Revision Other Cost Center",
            "plan_id": cls.analytic_plan.id,
        })
        cls.admin_user = cls.env["res.users"].create({
            "name": "OPEX Revision Test Admin",
            "login": "opex_rev_test_admin",
            "email": "opex_rev_test_admin@example.com",
            "groups_id": [(6, 0, [
                cls.env.ref("base.group_user").id,
                cls.env.ref("purchase.group_purchase_manager").id,
                cls.env.ref("account.group_account_manager").id,
                cls.env.ref("pr_hr.group_hr_md").id,
            ])],
        })
        cls.employee = cls.env["hr.employee"].create({
            "name": "OPEX Revision Dept Manager",
            "user_id": cls.admin_user.id,
        })
        cls.department = cls.env["hr.department"].create({
            "name": "OPEX Revision Test Dept",
            "manager_id": cls.employee.id,
        })

    def _create_approved_opex_requisition(self, amount=1000.0):
        Requisition = self.env["pr.budget.requisition"].with_user(self.admin_user)
        req = Requisition.create({
            "department_id": self.department.id,
            "period_date_from": date(2099, 1, 1),
            "period_date_to": date(2099, 6, 30),
            "expense_type": "opex",
            "reason": "Initial OPEX budget request",
            "line_ids": [(0, 0, {
                "item_name": "Office Supplies",
                "cost_center_id": self.cost_center.id,
                "requested_amount": amount,
            })],
        })
        req.action_submit()
        req._complete_approval()
        return req

    def test_revision_preserves_old_record_and_creates_linked_revision(self):
        orig = self._create_approved_opex_requisition(amount=1000.0)
        budget = orig.generated_budget_id
        self.assertTrue(budget)
        self.assertEqual(orig.state, "approved")
        self.assertTrue(orig.is_latest_revision)
        self.assertFalse(budget.pr_under_revision)

        action = orig.action_request_revision()
        r1 = self.env["pr.budget.requisition"].with_user(self.admin_user).browse(action["res_id"])
        orig.invalidate_recordset()
        self.assertTrue(r1.is_latest_revision)
        self.assertFalse(orig.is_latest_revision)

        # Old approved record is preserved untouched
        self.assertNotEqual(r1.id, orig.id)
        self.assertEqual(orig.state, "approved")
        self.assertTrue(orig.active)
        self.assertEqual(orig.total_requested_amount, 1000.0)
        self.assertEqual(orig.budget_version_label, "Original - Revised")

        # New revision record is created in draft and linked to root & budget
        self.assertEqual(r1.name, f"{orig.name}-R1")
        self.assertEqual(r1.revision_of_id, orig)
        self.assertEqual(r1.revision_number, 1)
        self.assertEqual(r1.state, "draft")
        self.assertEqual(r1.generated_budget_id, budget)
        self.assertEqual(r1.total_requested_amount, 1000.0)

        # Shared backend budget is locked while R1 is pending
        budget.invalidate_recordset()
        self.assertTrue(budget.pr_under_revision)

        # Requesting revision again while R1 is pending returns R1 without creating duplicate
        dup_action = orig.action_request_revision()
        self.assertEqual(dup_action["res_id"], r1.id)
        self.assertEqual(len(orig.revision_ids), 1)

        # Update R1 amount, move Budget Start Date backward, and extend Budget End Date, then approve it
        r1.write({
            "period_date_from": date(2098, 12, 1),
            "period_date_to": date(2099, 9, 30),
        })
        r1.line_ids.write({"requested_amount": 1500.0})
        r1.action_submit()
        r1._complete_approval()

        budget.invalidate_recordset()
        self.assertEqual(r1.state, "approved")
        self.assertEqual(budget.budget_amount_total, 1500.0)
        self.assertEqual(budget.date_from, date(2098, 12, 1))
        self.assertEqual(budget.date_to, date(2099, 9, 30))
        self.assertEqual(budget.crossovered_budget_line.mapped("date_from"), [date(2098, 12, 1)])
        self.assertEqual(budget.crossovered_budget_line.mapped("date_to"), [date(2099, 9, 30)])
        self.assertFalse(budget.pr_under_revision)
        self.assertEqual(orig.total_requested_amount, 1000.0)
        self.assertEqual(orig.period_date_from, date(2099, 1, 1))
        self.assertEqual(orig.period_date_to, date(2099, 6, 30))

        # Superseded original cannot spawn another revision; only latest approved R1 can
        orig.invalidate_recordset()
        r1.invalidate_recordset()
        self.assertFalse(orig.can_request_revision)
        self.assertTrue(r1.can_request_revision)
        with self.assertRaises(UserError):
            orig.action_request_revision()

        # Start R2 from R1, then unlink draft R2 -> unlocks budget without deleting budget
        action_r2 = r1.action_request_revision()
        r2 = self.env["pr.budget.requisition"].with_user(self.admin_user).browse(action_r2["res_id"])
        self.assertEqual(r2.name, f"{orig.name}-R2")
        self.assertEqual(r2.revision_of_id, orig)
        self.assertEqual(r2.revision_number, 2)
        self.assertEqual(r1.budget_version_label, "R1 - Revised")

        budget.invalidate_recordset()
        self.assertTrue(budget.pr_under_revision)

        # Shortening Budget End Date on draft revision is also allowed when >= period_date_from
        r2.write({"period_date_to": date(2099, 8, 31)})
        self.assertEqual(r2.period_date_to, date(2099, 8, 31))

        # Moving Budget Start Date forward relative to latest approved revision (R1: 2098-12-01) is blocked
        with self.assertRaises(ValidationError):
            r2.write({"period_date_from": date(2098, 12, 15)})
        # Moving Budget Start Date backward on R2 is allowed
        r2.write({"period_date_from": date(2098, 11, 1)})
        self.assertEqual(r2.period_date_from, date(2098, 11, 1))

        # Cost center cannot be changed on existing lines or added with a non-original cost center
        self.assertEqual(r2.allowed_revision_cost_center_ids, self.cost_center)
        with self.assertRaises(UserError):
            r2.line_ids.write({"cost_center_id": self.other_cost_center.id})
        with self.assertRaises(UserError):
            r2.write({
                "line_ids": [(0, 0, {
                    "item_name": "Invalid CC Item",
                    "cost_center_id": self.other_cost_center.id,
                    "requested_amount": 100.0,
                })],
            })
        r2.write({
            "line_ids": [(0, 0, {
                "item_name": "Valid Original CC Item",
                "cost_center_id": self.cost_center.id,
                "requested_amount": 100.0,
            })],
        })
        self.assertTrue(r2.is_latest_revision)
        self.assertFalse(r1.is_latest_revision)

        # Rejecting R2 hides it from latest revisions and falls back to R1
        r2._set_rejected("Not needed")
        r1.invalidate_recordset()
        r2.invalidate_recordset()
        self.assertFalse(r2.is_latest_revision)
        self.assertTrue(r1.is_latest_revision)

        r2.unlink()
        r1.invalidate_recordset()
        self.assertTrue(r1.is_latest_revision)
        budget.invalidate_recordset()
        self.assertTrue(budget.exists())
        self.assertFalse(budget.pr_under_revision)

        # Approved requisition and validated budget dates cannot be modified directly
        for field_name, test_val in (
            ("request_date", date(2099, 2, 1)),
            ("period_date_from", date(2099, 2, 1)),
            ("period_date_to", date(2099, 10, 31)),
        ):
            with self.assertRaises(UserError):
                r1.write({field_name: test_val})
        for field_name, test_val in (
            ("date_from", date(2099, 2, 1)),
            ("date_to", date(2099, 10, 31)),
        ):
            with self.assertRaises(UserError):
                budget.write({field_name: test_val})

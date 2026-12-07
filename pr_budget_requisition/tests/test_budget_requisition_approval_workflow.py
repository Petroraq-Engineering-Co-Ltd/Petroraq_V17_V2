from datetime import date
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install")
class TestBudgetRequisitionApprovalWorkflow(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.company"].create({
            "name": "Budget Workflow Test Company",
        })
        cls.analytic_plan = cls.env["account.analytic.plan"].create({
            "name": "Budget Workflow Test Plan",
        })
        cls.cost_center = cls.env["account.analytic.account"].create({
            "name": "Budget Workflow Cost Center",
            "plan_id": cls.analytic_plan.id,
            "company_id": cls.company.id,
        })

        base_group = cls.env.ref("base.group_user")
        acc_mgr_group = cls.env.ref("account.group_account_manager")
        fin_mgr_group = cls.env.ref("pr_account.custom_group_accounting_manager")
        md_group = cls.env.ref("pr_hr.group_hr_md")
        pr_user_group = cls.env.ref("purchase.group_purchase_user")

        def _make_user(name, login, groups):
            return cls.env["res.users"].create({
                "name": name,
                "login": login,
                "email": f"{login}@example.com",
                "company_id": cls.company.id,
                "company_ids": [(6, 0, [cls.company.id])],
                "groups_id": [(6, 0, [g.id for g in groups])],
            })

        cls.requester_user = _make_user(
            "WF Requester", "wf_budget_requester", [base_group, pr_user_group]
        )
        cls.dept_manager_user = _make_user(
            "WF Dept Manager", "wf_budget_dept_mgr", [base_group, pr_user_group]
        )
        cls.accounts_user = _make_user(
            "WF Accounts", "wf_budget_accounts", [base_group, pr_user_group, acc_mgr_group]
        )
        cls.finance_manager_user = _make_user(
            "WF Finance Manager",
            "wf_budget_fin_mgr",
            [base_group, pr_user_group, acc_mgr_group, fin_mgr_group],
        )
        cls.md_user = _make_user(
            "WF MD", "wf_budget_md", [base_group, pr_user_group, md_group]
        )

        cls.dept_manager_emp = cls.env["hr.employee"].create({
            "name": "WF Dept Manager Emp",
            "user_id": cls.dept_manager_user.id,
            "company_id": cls.company.id,
        })
        cls.department = cls.env["hr.department"].create({
            "name": "WF Test Department",
            "manager_id": cls.dept_manager_emp.id,
            "company_id": cls.company.id,
        })

    def _create_requisition(self, user=None, amount=5000.0):
        user = user or self.requester_user
        Requisition = self.env["pr.budget.requisition"].with_user(user).with_company(self.company)
        return Requisition.create({
            "department_id": self.department.id,
            "company_id": self.company.id,
            "period_date_from": date(2099, 1, 1),
            "period_date_to": date(2099, 6, 30),
            "expense_type": "opex",
            "reason": "Workflow test budget request",
            "line_ids": [(0, 0, {
                "item_name": "Test Item",
                "cost_center_id": self.cost_center.id,
                "requested_amount": amount,
            })],
        })

    def test_01_standard_sequential_flow_and_finance_segregation(self):
        with patch.object(type(self.env["pr.budget.requisition"]), "_notify_users", return_value=None):
            req = self._create_requisition(self.requester_user)
            req.action_submit()
            self.assertEqual(req.state, "department_approval")

            # Dept Manager approves -> moves to accounts_approval
            req.with_user(self.dept_manager_user).action_department_approve()
            self.assertEqual(req.state, "accounts_approval")
            self.assertTrue(req.department_approved)

            # Finance Manager (with custom_group_accounting_manager) is excluded from Accounts
            req_as_fin = req.with_user(self.finance_manager_user)
            self.assertFalse(req_as_fin.can_accounts_approve)
            with self.assertRaises(UserError):
                req_as_fin.action_accounts_approve()

            # Accounts approves -> moves to md_approval
            req.with_user(self.accounts_user).action_accounts_approve()
            self.assertEqual(req.state, "md_approval")
            self.assertTrue(req.accounts_approved)

            # MD approves -> approved and backend budget generated
            req.with_user(self.md_user).action_md_approve()
            self.assertEqual(req.state, "approved")
            self.assertTrue(req.md_approved)
            self.assertTrue(req.generated_budget_id)

    def test_02_submit_by_dept_manager_auto_advances(self):
        with patch.object(type(self.env["pr.budget.requisition"]), "_notify_users", return_value=None):
            # Dept Manager submits -> clears department_approval, lands on accounts_approval
            req = self._create_requisition(self.dept_manager_user)
            req.action_submit()
            self.assertEqual(req.state, "accounts_approval")
            self.assertTrue(req.department_approved)
            self.assertEqual(req.department_approved_by_id, self.dept_manager_user)

    def test_03_submit_by_dept_manager_with_accounts_and_md_stops_at_md(self):
        acc_mgr_group = self.env.ref("account.group_account_manager")
        md_group = self.env.ref("pr_hr.group_hr_md")
        self.dept_manager_user.sudo().write({
            "groups_id": [(4, acc_mgr_group.id), (4, md_group.id)],
        })
        with patch.object(type(self.env["pr.budget.requisition"]), "_notify_users", return_value=None):
            req = self._create_requisition(self.dept_manager_user)
            req.action_submit()
            # Must stop at md_approval (never auto-approve on submit)
            self.assertEqual(req.state, "md_approval")
            self.assertTrue(req.department_approved)
            self.assertTrue(req.accounts_approved)
            self.assertFalse(req.md_approved)

    def test_04_forward_escalation_when_accounts_holds_md(self):
        md_group = self.env.ref("pr_hr.group_hr_md")
        self.accounts_user.sudo().write({"groups_id": [(4, md_group.id)]})
        with patch.object(type(self.env["pr.budget.requisition"]), "_notify_users", return_value=None):
            req = self._create_requisition(self.requester_user)
            req.action_submit()
            self.assertEqual(req.state, "department_approval")

            # Dept manager approves; Accounts candidate also has MD rights -> escalates to md_approval
            req.with_user(self.dept_manager_user).action_department_approve()
            self.assertEqual(req.state, "md_approval")
            self.assertTrue(req.accounts_approved)

    def test_05_backend_skip_level_vs_dashboard_safeguard(self):
        with patch.object(type(self.env["pr.budget.requisition"]), "_notify_users", return_value=None):
            req = self._create_requisition(self.requester_user)
            req.action_submit()
            self.assertEqual(req.state, "department_approval")

            # From Approval Dashboard: MD cannot skip-level approve at department_approval
            req_dash_md = req.with_user(self.md_user).with_context(from_approval_dashboard=True)
            self.assertFalse(req_dash_md.can_md_approve)
            with self.assertRaises(UserError):
                # Force state/permission check via direct call to safeguard
                req_dash_md._validate_dashboard_intermediate_approvals("md")

            # From Backend (no from_approval_dashboard): MD CAN skip-level approve
            req_backend_md = req.with_user(self.md_user)
            self.assertTrue(req_backend_md.can_md_approve)
            req_backend_md.action_md_approve()
            self.assertEqual(req.state, "approved")
            self.assertTrue(req.department_approved)
            self.assertTrue(req.accounts_approved)
            self.assertTrue(req.md_approved)
            self.assertTrue(req.generated_budget_id)

    def test_06_revision_by_dept_manager_skips_department_approval(self):
        with patch.object(type(self.env["pr.budget.requisition"]), "_notify_users", return_value=None):
            req = self._create_requisition(self.requester_user)
            req.action_submit()
            req.with_user(self.dept_manager_user).action_department_approve()
            req.with_user(self.accounts_user).action_accounts_approve()
            req.with_user(self.md_user).action_md_approve()
            self.assertEqual(req.state, "approved")

            # Dept Manager creates a revision -> requested_by_id must be Dept Manager, and submit skips dept approval
            action = req.with_user(self.dept_manager_user).action_request_revision()
            rev = self.env["pr.budget.requisition"].with_user(self.dept_manager_user).browse(action["res_id"])
            self.assertEqual(rev.requested_by_id, self.dept_manager_user)
            rev.action_submit()
            self.assertEqual(rev.state, "accounts_approval")
            self.assertTrue(rev.department_approved)
            self.assertEqual(rev.department_approved_by_id, self.dept_manager_user)

    def test_07_draft_by_employee_submitted_by_dept_manager_skips_department_approval(self):
        with patch.object(type(self.env["pr.budget.requisition"]), "_notify_users", return_value=None):
            req = self._create_requisition(self.requester_user)
            self.assertEqual(req.requested_by_id, self.requester_user)
            req.with_user(self.dept_manager_user).action_submit()
            self.assertEqual(req.state, "accounts_approval")
            self.assertTrue(req.department_approved)
            self.assertEqual(req.department_approved_by_id, self.dept_manager_user)

    def test_08_revision_by_dept_manager_escalates_to_md_when_accounts_holds_hr_md(self):
        hr_md_group = self.env.ref("pr_hr.group_hr_md")
        purchase_md_group = self.env.ref("pr_custom_purchase.managing_director")
        self.accounts_user.sudo().write({"groups_id": [(4, hr_md_group.id)]})
        purchase_md_only_user = self.env["res.users"].create({
            "name": "WF Purchase MD Only",
            "login": "wf_budget_purchase_md_only",
            "email": "wf_budget_purchase_md_only@example.com",
            "company_id": self.company.id,
            "company_ids": [(6, 0, [self.company.id])],
            "groups_id": [(6, 0, [
                self.env.ref("base.group_user").id,
                purchase_md_group.id,
            ])],
        })
        with patch.object(type(self.env["pr.budget.requisition"]), "_notify_users", return_value=None):
            req = self._create_requisition(self.requester_user)
            req.action_submit()
            req.with_user(self.md_user).action_md_approve()
            self.assertEqual(req.state, "approved")

            # Dept Manager creates & submits revision; Accounts user has Managing Director (HR) -> routes to md_approval
            action = req.with_user(self.dept_manager_user).action_request_revision()
            rev = self.env["pr.budget.requisition"].with_user(self.dept_manager_user).browse(action["res_id"])
            rev.action_submit()
            self.assertEqual(rev.state, "md_approval")
            self.assertTrue(rev.department_approved)
            self.assertTrue(rev.accounts_approved)

            # Purchase MD (without Managing Director (HR)) cannot approve MD stage
            self.assertFalse(rev.with_user(purchase_md_only_user).can_md_approve)
            with self.assertRaises(UserError):
                rev.with_user(purchase_md_only_user).action_md_approve()

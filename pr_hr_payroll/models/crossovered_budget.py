from odoo import _, api, fields, models


class CrossoveredBudget(models.Model):
    _inherit = "crossovered.budget"

    payslip_batch_ids = fields.One2many(
        "hr.payslip.run",
        "budget_id",
        string="Payslip Batches",
        readonly=True,
    )
    payslip_batch_count = fields.Integer(compute="_compute_payslip_batch_count")

    @api.depends("payslip_batch_ids")
    def _compute_payslip_batch_count(self):
        for rec in self:
            rec.payslip_batch_count = len(rec.payslip_batch_ids)

    def _get_payslip_batch_budget_amounts(self):
        """Return (spent_amount, expensed_amount) from linked payslip batches."""
        self.ensure_one()
        reserved_batches = self.payslip_batch_ids.filtered(
            lambda b: b.approval_state in ("submitted", "approved") or b.state in ("close", "paid")
        )
        expensed_batches = self.payslip_batch_ids.filtered(
            lambda b: b.salary_journal_entry_id and b.salary_journal_entry_id.state == "posted"
        )
        batch_spent = sum(reserved_batches.mapped("budget_deduction_amount"))
        batch_expensed = sum(expensed_batches.mapped("budget_deduction_amount"))
        return batch_spent, batch_expensed

    @api.depends(
        "payslip_batch_ids.budget_deduction_amount",
        "payslip_batch_ids.approval_state",
        "payslip_batch_ids.state",
        "payslip_batch_ids.salary_journal_entry_id.state",
    )
    def _compute_po_budget_metrics(self):
        return super()._compute_po_budget_metrics()


class CrossoveredBudgetLines(models.Model):
    _inherit = "crossovered.budget.lines"

    @api.depends(
        "crossovered_budget_id.payslip_batch_ids.budget_deduction_amount",
        "crossovered_budget_id.payslip_batch_ids.approval_state",
        "crossovered_budget_id.payslip_batch_ids.state",
        "crossovered_budget_id.payslip_batch_ids.salary_journal_entry_id.state",
    )
    def _compute_po_budget_line_metrics(self):
        return super()._compute_po_budget_line_metrics()

    def action_view_budget_payslip_batches(self):
        self.ensure_one()
        return self._budget_action_for_records(
            _("Payslip Batches"),
            "hr.payslip.run",
            self.payslip_batch_ids,
        )

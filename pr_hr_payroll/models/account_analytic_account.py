from odoo import fields, models


class AccountAnalyticAccount(models.Model):
    _inherit = "account.analytic.account"

    def _get_payroll_batch_budget_map(self, date_from=False, date_to=False, budget=False, expensed_only=False, batches=False):
        """Return payroll batch budget amounts keyed by analytic account ID."""
        analytic_ids = set(self.ids)
        amounts_by_analytic = {analytic_id: 0.0 for analytic_id in analytic_ids}
        if not analytic_ids or "hr.payslip.run" not in self.env:
            return amounts_by_analytic

        PayslipRun = self.env["hr.payslip.run"].sudo()
        if batches is not False:
            batches = batches.sudo()
        else:
            domain = [
                "|",
                ("approval_state", "in", ("submitted", "approved")),
                ("state", "in", ("close", "paid")),
            ]
            if budget:
                budget_id = budget.id if hasattr(budget, "id") else budget
                domain.append(("budget_id", "=", budget_id))
            else:
                domain.append(("budget_id", "!=", False))
            if expensed_only:
                domain.extend([
                    ("salary_journal_entry_id", "!=", False),
                    ("salary_journal_entry_id.state", "=", "posted"),
                ])

            batches = PayslipRun.search(domain)
        if not batches:
            return amounts_by_analytic

        date_from_val = fields.Date.to_date(date_from) if date_from else False
        date_to_val = fields.Date.to_date(date_to) if date_to else False
        charge_per_employee = PayslipRun.PAYROLL_BANK_CHARGE_PER_EMPLOYEE

        for batch in batches:
            if not budget and (date_from_val or date_to_val):
                batch_date = batch.date_end or batch.date_start
                if batch_date:
                    if date_from_val and batch_date < date_from_val:
                        continue
                    if date_to_val and batch_date > date_to_val:
                        continue

            pay_slips = batch.slip_ids.filtered(lambda s: not s.hold_salary)
            if not pay_slips:
                continue

            batch_budget = batch.budget_id.sudo()
            budget_analytic_ids = set(
                batch_budget.crossovered_budget_line.mapped("analytic_account_id").ids
            )
            candidate_ids = budget_analytic_ids or analytic_ids
            fallback_analytic_id = (
                next(iter(budget_analytic_ids))
                if len(budget_analytic_ids) == 1
                else False
            )
            currency = batch.company_id.currency_id or batch_budget.currency_id or self.env.company.currency_id
            seen_employee_ids = set()

            for slip in pay_slips:
                gross_lines = slip.line_ids.filtered(
                    lambda l: (l.salary_rule_id.code or "").strip().upper() == "GROSS"
                )
                if gross_lines:
                    slip_amount = sum(gross_lines.mapped("total"))
                else:
                    slip_amount = sum(
                        l.total
                        for l in slip.line_ids
                        if (l.category_id.code or "").strip().upper() in ("BASIC", "ALW") and l.total > 0
                    )

                employee = slip.employee_id.sudo()
                if employee and employee.id not in seen_employee_ids:
                    seen_employee_ids.add(employee.id)
                    slip_amount += charge_per_employee

                slip_amount = currency.round(slip_amount)
                if not slip_amount:
                    continue

                target_analytic_id = False
                if employee:
                    for cc in (
                        employee.employee_cost_center_id,
                        employee.project_cost_center_id,
                        employee.section_cost_center_id,
                        employee.department_cost_center_id,
                    ):
                        if cc and cc.id in candidate_ids:
                            target_analytic_id = cc.id
                            break
                if not target_analytic_id and fallback_analytic_id:
                    target_analytic_id = fallback_analytic_id

                if target_analytic_id and target_analytic_id in amounts_by_analytic:
                    amounts_by_analytic[target_analytic_id] = currency.round(
                        amounts_by_analytic[target_analytic_id] + slip_amount
                    )

        return amounts_by_analytic

    def _get_po_budget_spent_map(self, date_from=False, date_to=False, budget=False):
        spent_by_analytic = super()._get_po_budget_spent_map(
            date_from=date_from,
            date_to=date_to,
            budget=budget,
        )
        payroll_spent = self._get_payroll_batch_budget_map(
            date_from=date_from,
            date_to=date_to,
            budget=budget,
            expensed_only=False,
        )
        for analytic_id, amount in payroll_spent.items():
            if amount:
                spent_by_analytic[analytic_id] = spent_by_analytic.get(analytic_id, 0.0) + amount
        return spent_by_analytic

    def _get_budget_scoped_expensed_map(self, date_from=False, date_to=False, budget=False):
        expensed_by_analytic = super()._get_budget_scoped_expensed_map(
            date_from=date_from,
            date_to=date_to,
            budget=budget,
        )
        payroll_expensed = self._get_payroll_batch_budget_map(
            date_from=date_from,
            date_to=date_to,
            budget=budget,
            expensed_only=True,
        )
        for analytic_id, amount in payroll_expensed.items():
            if amount:
                expensed_by_analytic[analytic_id] = expensed_by_analytic.get(analytic_id, 0.0) - amount
        return expensed_by_analytic

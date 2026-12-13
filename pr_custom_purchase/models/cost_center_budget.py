from odoo import models, fields, api, _
from odoo.exceptions import ValidationError
from odoo.tools import float_compare


class AccountAnalyticAccount(models.Model):
    _inherit = "account.analytic.account"

    expense_bucket_id = fields.Many2one(
        "pr.expense.bucket",
        string="Expense",
        help="Expense bucket (Capex/Opex for Department/Project) this cost center belongs to.",
    )

    budget_type = fields.Selection(
        [("opex", "Opex"), ("capex", "Capex")],
        string="Budget Type",
    )
    budget_code = fields.Char(
        string="Cost Center Code",
        help="Legacy alias kept for older purchase/portal flows. It mirrors the official Cost Center Code.",
    )
    budget_allowance = fields.Float(string="Total Amount")
    budget_spent = fields.Float(string="Spent Amount", compute="_compute_budget_metrics", store=False)
    budget_left = fields.Float(string="Remaining Amount", compute="_compute_budget_metrics", store=False)
    budget_expensed = fields.Float(string="Expensed Amount", compute="_compute_budget_metrics", store=False)

    def _sync_budget_code_alias(self):
        if self.env.context.get("skip_budget_code_alias_sync"):
            return
        for rec in self.filtered(lambda account: account.code and account.budget_code != account.code):
            rec.with_context(skip_budget_code_alias_sync=True).budget_code = rec.code

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._sync_budget_code_alias()
        return records

    def write(self, vals):
        result = super().write(vals)
        if "code" in vals or "budget_code" in vals:
            self._sync_budget_code_alias()
        return result

    def _date_in_period(self, value, date_from=False, date_to=False):
        if not value:
            return True
        value_date = fields.Date.to_date(value)
        if date_from and value_date < fields.Date.to_date(date_from):
            return False
        if date_to and value_date > fields.Date.to_date(date_to):
            return False
        return True

    def _get_budget_allowance_map(self, date_from=False, date_to=False, active_on=False, expense_type=False):
        analytic_ids = set(self.ids)
        allowance_by_analytic = {analytic_id: 0.0 for analytic_id in analytic_ids}
        if not analytic_ids:
            return allowance_by_analytic

        BudgetLine = self.env["crossovered.budget.lines"].sudo()
        domain = [
            ("analytic_account_id", "in", list(analytic_ids)),
            ("crossovered_budget_id.state", "in", ["validate", "done"]),
        ]
        if expense_type:
            domain.append(("crossovered_budget_id.expense_type", "=", expense_type))
        if active_on:
            active_on = fields.Date.to_date(active_on)
            domain += [
                ("date_from", "<=", active_on),
                ("date_to", ">=", active_on),
            ]
        else:
            if date_from:
                domain.append(("date_to", ">=", fields.Date.to_date(date_from)))
            if date_to:
                domain.append(("date_from", "<=", fields.Date.to_date(date_to)))

        grouped = BudgetLine.read_group(
            domain=domain,
            fields=["analytic_account_id", "planned_amount:sum"],
            groupby=["analytic_account_id"],
            lazy=False,
        )
        for item in grouped:
            analytic = item.get("analytic_account_id")
            if analytic:
                allowance_by_analytic[analytic[0]] = item.get(
                    "planned_amount_sum",
                    item.get("planned_amount", 0.0),
                )
        return allowance_by_analytic

    def _get_budget_expensed_map(self, date_from=False, date_to=False, active_on=False, expense_type=False):
        """Return actual analytic/practical amounts for matching budget lines."""
        expensed_by_analytic = {analytic_id: 0.0 for analytic_id in self.ids}
        if not self.ids:
            return expensed_by_analytic

        domain = [
            ("analytic_account_id", "in", self.ids),
            ("crossovered_budget_id.state", "in", ["validate", "done"]),
        ]
        if expense_type:
            domain.append(("crossovered_budget_id.expense_type", "=", expense_type))
        if active_on:
            active_on = fields.Date.to_date(active_on)
            domain += [("date_from", "<=", active_on), ("date_to", ">=", active_on)]
        else:
            if date_from:
                domain.append(("date_to", ">=", fields.Date.to_date(date_from)))
            if date_to:
                domain.append(("date_from", "<=", fields.Date.to_date(date_to)))

        for line in self.env["crossovered.budget.lines"].sudo().search(domain):
            analytic_id = line.analytic_account_id.id
            expensed_by_analytic[analytic_id] += line.practical_amount or 0.0
        return expensed_by_analytic

    @api.model
    def _get_voucher_line_untaxed_amount(self, line):
        """Return a voucher line's untaxed base amount (excluding VAT)."""
        total_amount = getattr(line, "total_amount", 0.0) or 0.0
        amount_tax = getattr(line, "amount_tax", 0.0) or 0.0
        if total_amount:
            return total_amount - amount_tax
        return getattr(line, "amount", 0.0) or 0.0

    def _get_budget_scoped_expensed_map(self, date_from=False, date_to=False, budget=False):
        """Return actual expenses that originated from documents linked to a budget."""
        analytic_ids = set(self.ids)
        expensed_by_analytic = {analytic_id: 0.0 for analytic_id in analytic_ids}
        if not analytic_ids:
            return expensed_by_analytic
        if not budget:
            return self._get_budget_expensed_map(date_from=date_from, date_to=date_to)

        budget = self.env["crossovered.budget"].sudo().browse(
            budget.id if hasattr(budget, "id") else budget
        ).exists()
        budget.ensure_one()

        budget_prs = self.env["purchase.requisition"].sudo().search([
            ("expense_bucket_id", "=", budget.id),
        ])
        budget_pr_names = set(budget_prs.mapped("name"))

        def add_voucher_actuals(model_name, parent_field):
            if model_name not in self.env:
                return
            model = self.env[model_name].sudo()
            domains = [
                [
                    ("%s.state" % parent_field, "=", "posted"),
                    ("%s.purchase_requisition_id.expense_bucket_id" % parent_field, "=", budget.id),
                ],
            ]
            if budget_pr_names:
                domains.append([
                    ("%s.state" % parent_field, "=", "posted"),
                    ("%s.purchase_requisition_id" % parent_field, "=", False),
                    ("reference_number", "in", list(budget_pr_names)),
                ])

            seen_line_ids = set()
            for domain in domains:
                for line in model.search(domain):
                    if line.id in seen_line_ids:
                        continue
                    seen_line_ids.add(line.id)
                    parent = line[parent_field]
                    voucher_date = getattr(parent, "accounting_date", False) or parent.create_date
                    if not self._date_in_period(voucher_date, date_from, date_to):
                        continue

                    requisition = parent.purchase_requisition_id or budget_prs.filtered(
                        lambda pr: pr.name == line.reference_number
                    )[:1]
                    budget_cost_center = (
                        line.budget_cost_center_id
                        if "budget_cost_center_id" in line._fields
                        else False
                    )
                    if not budget_cost_center and requisition:
                        budget_cost_center = requisition._resolve_voucher_budget_cost_center(
                            line,
                            raise_if_missing=False,
                        )
                    if not budget_cost_center or budget_cost_center.id not in expensed_by_analytic:
                        continue
                    amount = self._get_voucher_line_untaxed_amount(line)
                    expensed_by_analytic[budget_cost_center.id] -= amount

        add_voucher_actuals("pr.account.cash.payment.line", "cash_payment_id")
        add_voucher_actuals("pr.account.bank.payment.line", "bank_payment_id")

        AnalyticLine = self.env["account.analytic.line"].sudo()
        MoveLine = self.env["account.move.line"].sudo()
        if "move_line_id" not in AnalyticLine._fields or "purchase_line_id" not in MoveLine._fields:
            return expensed_by_analytic

        analytics_by_plan_field = {}
        for analytic in self:
            plan_field = analytic.plan_id._column_name()
            analytics_by_plan_field[plan_field] = (
                analytics_by_plan_field.get(plan_field, self.env["account.analytic.account"])
                | analytic
            )

        for plan_field, analytics in analytics_by_plan_field.items():
            domain = [
                (plan_field, "in", analytics.ids),
                ("move_line_id.move_id.state", "=", "posted"),
                ("move_line_id.purchase_line_id.order_id.requisition_id.expense_bucket_id", "=", budget.id),
            ]
            if date_from:
                domain.append(("date", ">=", fields.Date.to_date(date_from)))
            if date_to:
                domain.append(("date", "<=", fields.Date.to_date(date_to)))

            for line in AnalyticLine.search(domain):
                analytic = line[plan_field]
                if analytic.id in expensed_by_analytic:
                    expensed_by_analytic[analytic.id] += line.amount or 0.0
        return expensed_by_analytic

    def _get_po_budget_spent_map(self, date_from=False, date_to=False, budget=False):
        """Return spent budget by analytic account.

        Spent is pending-approval and approved Purchase Orders
        (Pending Approval / Purchase Order / Done), approved Cash PRs, and
        submitted, finance-approved or posted non-Cash-PR CPV/BPV lines.
        Draft, RFQ Sent, Rejected, and Cancelled POs do not consume budget.
        A PO is checked against the remaining budget when submitted for
        approval and again on final approval (excluding its own pending
        reservation) via purchase.order._check_po_budget_on_approval.

        When a date range is supplied, only documents inside that budget
        period consume that budget. When a budget is supplied, only documents
        originating from a PR that selected that exact budget are included.
        This keeps overlapping budgets with the same department, cost center,
        and dates independent.
        """
        analytic_ids = set(self.ids)
        spent_by_analytic = {analytic_id: 0.0 for analytic_id in analytic_ids}
        if not analytic_ids:
            return spent_by_analytic

        if budget:
            budget = self.env["crossovered.budget"].sudo().browse(
                budget.id if hasattr(budget, "id") else budget
            ).exists()
            budget.ensure_one()

        def add_distributed_amount(distribution, amount):
            if not distribution:
                return
            for analytic_key, percentage in distribution.items():
                try:
                    percentage = float(percentage or 0.0)
                except (TypeError, ValueError):
                    percentage = 0.0
                if not percentage:
                    continue
                for key_part in str(analytic_key).split(","):
                    if not key_part.strip().isdigit():
                        continue
                    analytic_id = int(key_part)
                    if analytic_id in spent_by_analytic:
                        spent_by_analytic[analytic_id] += amount * (percentage / 100.0)

        PurchaseOrderLine = self.env["purchase.order.line"].sudo()
        po_domain = [
            ("order_id.state", "in", ["pending", "purchase", "done"]),
        ]
        if budget:
            po_domain.append(("order_id.requisition_id.expense_bucket_id", "=", budget.id))
        po_lines = PurchaseOrderLine.search(po_domain)
        for line in po_lines:
            order = line.order_id
            order_date = order.date_order or order.date_approve or line.create_date
            if not self._date_in_period(order_date, date_from, date_to):
                continue
            distribution = line.analytic_distribution or {}

            amount = line.price_subtotal or 0.0
            line_currency = order.currency_id or line.company_id.currency_id
            company_currency = line.company_id.currency_id
            if line_currency and company_currency and line_currency != company_currency:
                amount = line_currency._convert(
                    amount,
                    company_currency,
                    line.company_id,
                    order.date_order or fields.Date.context_today(line),
                )

            if distribution:
                add_distributed_amount(distribution, amount)
                continue

            requisition_line = line.custom_requisition_line_id
            if (
                requisition_line
                and requisition_line.cost_center_id
                and requisition_line.cost_center_id.id in spent_by_analytic
            ):
                spent_by_analytic[requisition_line.cost_center_id.id] += amount
                continue

            requisition = order.requisition_id
            requisition_cost_centers = requisition.line_ids.mapped("cost_center_id")
            if (
                len(requisition_cost_centers) == 1
                and requisition_cost_centers.id in spent_by_analytic
            ):
                spent_by_analytic[requisition_cost_centers.id] += amount

        cpr_domain = [
            ("pr_type", "=", "cash"),
            ("approval", "=", "approved"),
            ("line_ids.cost_center_id", "in", list(analytic_ids)),
        ]
        if budget:
            cpr_domain.append(("expense_bucket_id", "=", budget.id))
        approved_cprs = self.env["purchase.requisition"].sudo().search(cpr_domain)
        for cpr in approved_cprs:
            cpr_date = cpr.date_request or cpr.create_date
            if not self._date_in_period(cpr_date, date_from, date_to):
                continue
            company = getattr(cpr, "company_id", False) or self.env.company
            cpr_currency = getattr(cpr, "currency_id", False) or company.currency_id
            company_currency = company.currency_id
            for line in cpr.line_ids:
                if not line.cost_center_id or line.cost_center_id.id not in spent_by_analytic:
                    continue
                amount = line.total_price or 0.0
                if cpr_currency and company_currency and cpr_currency != company_currency:
                    amount = cpr_currency._convert(
                        amount,
                        company_currency,
                        company,
                        cpr.date_request or fields.Date.context_today(cpr),
                    )
                spent_by_analytic[line.cost_center_id.id] += amount

        voucher_sources = [
            ("pr.account.cash.payment.line", "cash_payment_id"),
            ("pr.account.bank.payment.line", "bank_payment_id"),
        ]
        for model_name, parent_field in voucher_sources:
            if model_name not in self.env:
                continue
            voucher_domain = [
                ("%s.state" % parent_field, "in", ["submit", "finance_approve", "posted"]),
                ("analytic_distribution", "!=", False),
            ]
            if budget:
                voucher_domain.append((
                    "%s.purchase_requisition_id.expense_bucket_id" % parent_field,
                    "=",
                    budget.id,
                ))
            voucher_lines = self.env[model_name].sudo().search(voucher_domain)
            for line in voucher_lines:
                parent = line[parent_field]
                voucher_date = (
                    getattr(parent, "accounting_date", False)
                    or getattr(parent, "date", False)
                    or parent.create_date
                )
                if not self._date_in_period(voucher_date, date_from, date_to):
                    continue
                requisition = getattr(parent, "purchase_requisition_id", False)
                if requisition and requisition.pr_type == "cash":
                    continue
                if getattr(parent, "employee_payment_request_id", False):
                    continue
                if requisition:
                    budget_cost_center = requisition._resolve_voucher_budget_cost_center(
                        line,
                        raise_if_missing=False,
                    )
                    if budget_cost_center:
                        add_distributed_amount(
                            {str(budget_cost_center.id): 100.0},
                            line.amount or 0.0,
                        )
                    continue
                add_distributed_amount(line.analytic_distribution or {}, line.amount or 0.0)

        return spent_by_analytic

    def _get_budget_metrics_map(self, date_from=False, date_to=False, active_on=False, expense_type=False):
        if active_on and not date_from and not date_to:
            active_on = fields.Date.to_date(active_on)
            BudgetLine = self.env["crossovered.budget.lines"].sudo()
            domain = [
                ("analytic_account_id", "in", self.ids),
                ("crossovered_budget_id.state", "in", ["validate", "done"]),
                ("date_from", "<=", active_on),
                ("date_to", ">=", active_on),
            ]
            if expense_type:
                domain.append(("crossovered_budget_id.expense_type", "=", expense_type))
            active_lines = BudgetLine.search(domain)
            metrics = {}
            for analytic in self:
                lines = active_lines.filtered(lambda line: line.analytic_account_id.id == analytic.id)
                allowance = sum(lines.mapped("planned_amount"))
                if allowance:
                    period_start = min(lines.mapped("date_from"))
                    period_end = max(lines.mapped("date_to"))
                    spent = analytic._get_po_budget_spent_map(
                        date_from=period_start,
                        date_to=period_end,
                    ).get(analytic.id, 0.0)
                else:
                    spent = 0.0
                metrics[analytic.id] = {
                    "allowance": allowance,
                    "spent": spent,
                    "remaining": allowance - spent,
                    "expensed": sum(lines.mapped("practical_amount")),
                }
            return metrics

        allowance_by_analytic = self._get_budget_allowance_map(
            date_from=date_from,
            date_to=date_to,
            active_on=active_on,
            expense_type=expense_type,
        )
        spent_by_analytic = self._get_po_budget_spent_map(date_from=date_from, date_to=date_to)
        expensed_by_analytic = self._get_budget_expensed_map(
            date_from=date_from,
            date_to=date_to,
            active_on=active_on,
            expense_type=expense_type,
        )
        metrics = {}
        for analytic in self:
            allowance = allowance_by_analytic.get(analytic.id, 0.0)
            spent = spent_by_analytic.get(analytic.id, 0.0) if allowance else 0.0
            metrics[analytic.id] = {
                "allowance": allowance,
                "spent": spent,
                "remaining": allowance - spent,
                "expensed": expensed_by_analytic.get(analytic.id, 0.0),
            }
        return metrics

    @api.depends("budget_allowance", "budget_code", "budget_type")
    def _compute_budget_metrics(self):
        today = fields.Date.context_today(self)
        metrics = self.sudo()._get_budget_metrics_map(active_on=today)
        for rec in self:
            metric = metrics.get(rec.id, {})
            effective_allowance = metric.get("allowance", 0.0)
            spent = metric.get("spent", 0.0)
            rec.budget_spent = spent
            rec.budget_left = effective_allowance - spent
            rec.budget_expensed = metric.get("expensed", 0.0)

    @api.model
    def get_cost_center_budget(self, budget_type, budget_code):
        if not budget_type or not budget_code:
            return False

        return self.sudo().search([
            ("budget_type", "=", budget_type),
            ("budget_code", "=", budget_code),
        ], limit=1)

    @api.model
    def validate_budget_or_raise(self, budget_type, budget_code, required_amount=0.0):
        rec = self.get_cost_center_budget(budget_type, budget_code)
        if not rec:
            raise ValidationError(_("No cost center found for the selected budget type/code."))

        if rec.budget_left <= 0:
            raise ValidationError(_("No budget left for cost center %s.") % (rec.budget_code or rec.display_name))

        if required_amount and float_compare(
            rec.budget_left, required_amount,
            precision_rounding=(rec.company_id or self.env.company).currency_id.rounding,
        ) < 0:
            raise ValidationError(
                _("Insufficient budget for cost center %s. Remaining: %s, Required: %s")
                % (rec.budget_code or rec.display_name, rec.budget_left, required_amount)
            )

        return rec

    @api.constrains("budget_allowance", "expense_bucket_id")
    def _check_budget_within_bucket(self):
        for rec in self:
            if not rec.expense_bucket_id:
                continue
            bucket = rec.expense_bucket_id
            total = sum(bucket.line_ids.mapped("budget_allowance"))
            if total > bucket.budget_amount:
                raise ValidationError(
                    _("Total cost center budget (%s) cannot exceed bucket budget (%s).")
                    % (total, bucket.budget_amount)
                )

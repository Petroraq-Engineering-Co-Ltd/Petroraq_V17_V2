# -*- coding: utf-8 -*-

from collections import defaultdict
import json

from odoo import api, fields, models, _
from odoo.osv import expression
from odoo.tools import format_date


EXPENSE_ACCOUNT_TYPES = ("expense", "expense_depreciation", "expense_direct_cost")

EXPENSE_CATEGORY_SELECTION = [
    ("cogs", "Cost of Goods Sold - COGS"),
    ("operating_expenses", "Operating Expenses"),
    ("financial_expenses", "Financial Expenses"),
    ("other_expenses", "Other Expenses"),
]

EXPENSE_SUBCATEGORY_SELECTION = [
    ("direct_raw_materials", "Direct Raw Materials"),
    ("direct_labor", "Direct Labor (Production Staff)"),
    ("salaries_wages", "Salaries & Wages"),
    ("rent_utilities", "Rent & Utilities"),
    ("marketing", "Marketing"),
    ("interest_expense", "Interest Expense"),
    ("general_administrative_expenses", "General Administrative Expenses"),
]

SOURCE_TYPE_SELECTION = [
    ("vendor_bill", "Vendor Bill / Refund"),
    ("payment", "Bank / Cash Payment"),
    ("payroll_hr", "HR / Payroll"),
    ("journal_entry", "Journal Entry"),
]


class ProjectExpenseReportWizard(models.TransientModel):
    _name = "project.expense.report.wizard"
    _description = "Project Expense Report Wizard"

    def _default_date_start(self):
        return fields.Date.context_today(self).replace(day=1)

    date_start = fields.Date(string="Start Date", required=True, default=_default_date_start)
    date_end = fields.Date(string="End Date", required=True, default=fields.Date.context_today)
    company_id = fields.Many2one(
        "res.company",
        string="Company",
        required=True,
        default=lambda self: self.env.company,
    )
    work_order_ids = fields.Many2many(
        "pr.work.order",
        "project_expense_wizard_wo_rel",
        "wizard_id",
        "work_order_id",
        string="Work Orders",
        help="Select one or more Work Orders. Leave empty to include all.",
    )
    wo_cost_center_domain = fields.Char(compute="_compute_wo_cost_center_domain")
    wo_cost_center_ids = fields.Many2many(
        "pr.work.order.cost.center",
        "project_expense_wizard_wo_cc_rel",
        "wizard_id",
        "cost_center_id",
        string="WO Cost Centers",
        help="Select one or more Work Order Cost Centers / Sections.",
    )
    include_analytic_fallback = fields.Boolean(
        string="Include Analytic-Only Entries",
        default=True,
        help="Also include expenses linked via Analytic Distribution / Project Cost Center when no Work Order is set on the entry.",
    )
    project_ids = fields.Many2many(
        "account.analytic.account",
        "project_expense_wizard_project_rel",
        "wizard_id",
        "project_id",
        string="Analytic Projects (Optional)",
        domain="[('analytic_plan_type', '=', 'project')]",
        help="Optional filter by Analytic Project. Leave empty to include all.",
    )
    expense_category = fields.Selection(
        EXPENSE_CATEGORY_SELECTION,
        string="Expense Category",
    )
    cogs_subcategory = fields.Selection(
        [
            ("direct_raw_materials", "Direct Raw Materials"),
            ("direct_labor", "Direct Labor (Production Staff)"),
        ],
        string="COGS Sub-Category",
    )
    operating_expenses_subcategory = fields.Selection(
        [
            ("salaries_wages", "Salaries & Wages"),
            ("rent_utilities", "Rent & Utilities"),
            ("marketing", "Marketing"),
        ],
        string="Operating Expenses Sub-Category",
    )
    account_ids = fields.Many2many(
        "account.account",
        "project_expense_wizard_account_rel",
        "wizard_id",
        "account_id",
        string="Accounts",
        domain="['&', ('deprecated', '=', False), '|', ('main_head', '=', 'expense'), ('account_type', 'in', ('expense', 'expense_depreciation', 'expense_direct_cost'))]",
    )
    partner_ids = fields.Many2many(
        "res.partner",
        "project_expense_wizard_partner_rel",
        "wizard_id",
        "partner_id",
        string="Vendors / Partners",
    )
    product_categ_ids = fields.Many2many(
        "product.category",
        "project_expense_wizard_categ_rel",
        "wizard_id",
        "categ_id",
        string="Product Categories",
    )
    source_type = fields.Selection(
        [("all", "All Sources")] + SOURCE_TYPE_SELECTION,
        string="Source Document Type",
        default="all",
        required=True,
    )
    group_by_project = fields.Boolean(string="Group by Work Order / Project", default=True)
    include_draft = fields.Boolean(string="Include Draft Entries", default=False)

    @api.depends("work_order_ids")
    def _compute_wo_cost_center_domain(self):
        for rec in self:
            if rec.work_order_ids:
                rec.wo_cost_center_domain = json.dumps(
                    [("work_order_id", "in", rec.work_order_ids.ids)]
                )
            else:
                rec.wo_cost_center_domain = "[]"

    @api.onchange("work_order_ids")
    def _onchange_work_order_ids(self):
        if self.work_order_ids and self.wo_cost_center_ids:
            self.wo_cost_center_ids = self.wo_cost_center_ids.filtered(
                lambda cc: cc.work_order_id.id in self.work_order_ids.ids
            )

    @api.onchange("expense_category")
    def _onchange_expense_category(self):
        if self.expense_category != "cogs":
            self.cogs_subcategory = False
        if self.expense_category != "operating_expenses":
            self.operating_expenses_subcategory = False

    def _get_target_project_ids(self):
        """Return set of project analytic account IDs to include."""
        if self.project_ids:
            return set(self.project_ids.ids)
        return set(
            self.env["account.analytic.account"]
            .search([("analytic_plan_type", "=", "project")])
            .ids
        )

    def _get_expense_account_ids(self):
        """Return list of expense/COGS account IDs matching wizard filters."""
        domain = [("deprecated", "=", False)]
        if self.account_ids:
            domain.append(("id", "in", self.account_ids.ids))
        else:
            domain = expression.AND([
                domain,
                [
                    "|",
                    ("main_head", "=", "expense"),
                    ("account_type", "in", list(EXPENSE_ACCOUNT_TYPES)),
                ],
            ])
        if self.expense_category:
            domain.append(("expense_category", "=", self.expense_category))
        if self.cogs_subcategory:
            domain.append(("cogs_subcategory", "=", self.cogs_subcategory))
        if self.operating_expenses_subcategory:
            domain.append(("operating_expenses_subcategory", "=", self.operating_expenses_subcategory))
        return self.env["account.account"].search(domain).ids

    @api.model
    def _classify_source_type(self, move):
        """Classify an account.move into a high-level expense source type."""
        if move.move_type in ("in_invoice", "in_refund", "in_receipt"):
            return "vendor_bill"
        if "payslip_ids" in move._fields and move.payslip_ids:
            return "payroll_hr"
        journal_name = (move.journal_id.name or "").lower()
        ref_text = (move.ref or "").lower()
        if "payroll" in journal_name or "payslip" in ref_text or "salary" in ref_text:
            return "payroll_hr"
        if move.journal_id.type in ("bank", "cash") or (
            "origin_payment_id" in move._fields and move.origin_payment_id
        ):
            return "payment"
        return "journal_entry"

    @api.model
    def _get_account_subcategory(self, account):
        """Return the active expense subcategory key for an account."""
        for field_name in (
            "cogs_subcategory",
            "operating_expenses_subcategory",
            "financial_expenses_subcategory",
            "other_expenses_subcategory",
        ):
            if field_name in account._fields and account[field_name]:
                return account[field_name]
        return False

    @api.model
    def _extract_project_allocations(self, line, target_project_ids):
        """Return list of (project_id, percentage) allocated to target analytic projects."""
        allocations = []
        allocated_ids = set()
        if line.analytic_distribution:
            for key, pct in line.analytic_distribution.items():
                if not pct:
                    continue
                for raw_id in str(key).split(","):
                    raw_id = raw_id.strip()
                    if not raw_id.isdigit():
                        continue
                    analytic_id = int(raw_id)
                    if analytic_id in target_project_ids:
                        allocations.append((analytic_id, float(pct)))
                        allocated_ids.add(analytic_id)

        if (
            "cs_project_id" in line._fields
            and line.cs_project_id
            and line.cs_project_id.id in target_project_ids
            and line.cs_project_id.id not in allocated_ids
        ):
            allocations.append((line.cs_project_id.id, 100.0))

        return allocations

    def _matches_work_order_filters(self, wo, wo_cc, target_project_ids):
        """Check whether a Work Order / Cost Center satisfies wizard filters."""
        if self.work_order_ids and wo.id not in self.work_order_ids.ids:
            return False

        if self.wo_cost_center_ids and (not wo_cc or wo_cc.id not in self.wo_cost_center_ids.ids):
            return False

        if self.project_ids:
            wo_analytic = wo.analytic_account_id.id if wo.analytic_account_id else False
            cc_analytic = wo_cc.analytic_account_id.id if wo_cc and wo_cc.analytic_account_id else False
            if wo_analytic not in target_project_ids and cc_analytic not in target_project_ids:
                return False

        return True

    def _build_move_line_domain(self, account_ids, opening=False):
        """Build domain for querying account.move.line (opening or period)."""
        states = ("posted", "draft") if self.include_draft else ("posted",)
        domain = [
            ("company_id", "=", self.company_id.id),
            ("parent_state", "in", states),
            ("account_id", "in", account_ids),
        ]
        if opening:
            domain.append(("date", "<", self.date_start))
        else:
            domain.extend([
                ("date", ">=", self.date_start),
                ("date", "<=", self.date_end),
            ])
        if self.partner_ids:
            domain.append(("partner_id", "in", self.partner_ids.ids))
        if self.product_categ_ids:
            domain.append(("product_id.categ_id", "in", self.product_categ_ids.ids))
        return domain

    def _build_report_line_vals(self, line, source_type, project_id=False, pct=100.0, wo=None, wo_cc=None):
        """Build a value dict for creating a project.expense.report.line."""
        account = line.account_id
        ratio = pct / 100.0
        debit = line.debit * ratio
        credit = line.credit * ratio

        if wo:
            project_label = wo.display_name
            if not project_id and wo.analytic_account_id:
                project_id = wo.analytic_account_id.id
        else:
            analytic = self.env["account.analytic.account"].browse(project_id)
            project_label = analytic.display_name if analytic.exists() else ""

        return {
            "wizard_id": self.id,
            "move_line_id": line.id,
            "move_id": line.move_id.id,
            "date": line.date,
            "project_id": project_id,
            "project_label": project_label,
            "work_order_id": wo.id if wo else False,
            "wo_cost_center_id": wo_cc.id if wo_cc else False,
            "construction_project_id": wo.project_id.id if wo and wo.project_id else False,
            "account_id": account.id,
            "expense_category": account.expense_category if "expense_category" in account._fields else False,
            "expense_subcategory": self._get_account_subcategory(account),
            "partner_id": line.partner_id.id or line.move_id.partner_id.id or False,
            "product_id": line.product_id.id or False,
            "product_categ_id": line.product_id.categ_id.id if line.product_id else False,
            "source_type": source_type,
            "name": line.name or line.move_id.ref or line.move_id.name,
            "ref": line.move_id.ref or line.move_id.name,
            "analytic_percentage": pct,
            "debit": debit,
            "credit": credit,
            "amount": debit - credit,
            "balance": 0.0,
            "is_opening": False,
            "currency_id": self.company_id.currency_id.id,
        }

    def _collect_matching_entries(self, account_ids, target_project_ids, opening=False):
        """Return matching line value dicts for either opening or period range."""
        move_lines = self.env["account.move.line"].search(
            self._build_move_line_domain(account_ids, opening=opening),
            order="date asc, id asc",
        )
        has_wo_filter = bool(self.work_order_ids or self.wo_cost_center_ids)

        vals_list = []
        for line in move_lines:
            source_type = self._classify_source_type(line.move_id)
            if self.source_type != "all" and source_type != self.source_type:
                continue

            wo = line.move_id.work_order_id
            if wo:
                wo_cc = line.wo_cost_center_id
                if not self._matches_work_order_filters(wo, wo_cc, target_project_ids):
                    continue
                vals_list.append(
                    self._build_report_line_vals(line, source_type, pct=100.0, wo=wo, wo_cc=wo_cc)
                )
            elif self.include_analytic_fallback and not has_wo_filter and target_project_ids:
                allocations = self._extract_project_allocations(line, target_project_ids)
                for project_id, pct in allocations:
                    vals_list.append(
                        self._build_report_line_vals(line, source_type, project_id=project_id, pct=pct)
                    )
        return vals_list

    def _prepare_report_lines(self):
        """Build opening balance and period lines with running balances per project group."""
        self.ensure_one()
        target_project_ids = self._get_target_project_ids()
        account_ids = self._get_expense_account_ids()
        if not account_ids:
            return [], 0.0, 0.0

        opening_entries = self._collect_matching_entries(account_ids, target_project_ids, opening=True)
        period_entries = self._collect_matching_entries(account_ids, target_project_ids, opening=False)

        opening_by_group = defaultdict(float)
        group_meta = {}
        period_by_group = defaultdict(list)

        for entry in opening_entries:
            key = entry["project_label"]
            opening_by_group[key] += entry["amount"]
            group_meta.setdefault(key, {
                "project_id": entry["project_id"],
                "work_order_id": entry["work_order_id"],
                "construction_project_id": entry["construction_project_id"],
            })

        for entry in period_entries:
            key = entry["project_label"]
            period_by_group[key].append(entry)
            group_meta.setdefault(key, {
                "project_id": entry["project_id"],
                "work_order_id": entry["work_order_id"],
                "construction_project_id": entry["construction_project_id"],
            })

        all_groups = sorted(set(opening_by_group.keys()) | set(period_by_group.keys()))
        final_lines = []
        total_opening = 0.0
        total_period = 0.0

        for key in all_groups:
            opening_amt = opening_by_group.get(key, 0.0)
            total_opening += opening_amt
            meta = group_meta[key]

            final_lines.append({
                "wizard_id": self.id,
                "date": self.date_start,
                "project_id": meta["project_id"],
                "project_label": key,
                "work_order_id": meta["work_order_id"],
                "construction_project_id": meta["construction_project_id"],
                "name": _("Opening Balance"),
                "debit": 0.0,
                "credit": 0.0,
                "amount": 0.0,
                "balance": opening_amt,
                "is_opening": True,
                "currency_id": self.company_id.currency_id.id,
            })

            running = opening_amt
            for entry in period_by_group.get(key, []):
                running += entry["amount"]
                total_period += entry["amount"]
                entry["balance"] = running
                final_lines.append(entry)

        return final_lines, total_opening, total_period

    def _build_header_filter_vals(self):
        """Return human-readable summary strings for all applied wizard filters."""
        self.ensure_one()
        date_range = "%s to %s" % (
            format_date(self.env, self.date_start),
            format_date(self.env, self.date_end),
        )
        work_orders = (
            ", ".join(self.work_order_ids.mapped("display_name"))
            if self.work_order_ids
            else _("All Work Orders")
        )
        wo_cost_centers = (
            ", ".join(self.wo_cost_center_ids.mapped("section_name"))
            if self.wo_cost_center_ids
            else _("All WO Cost Centers")
        )

        parts = []
        if self.expense_category:
            cat_label = dict(EXPENSE_CATEGORY_SELECTION).get(self.expense_category, self.expense_category)
            parts.append(_("Category: %s") % cat_label)
        if self.cogs_subcategory:
            sub_label = dict(EXPENSE_SUBCATEGORY_SELECTION).get(self.cogs_subcategory, self.cogs_subcategory)
            parts.append(_("Sub-Category: %s") % sub_label)
        if self.operating_expenses_subcategory:
            sub_label = dict(EXPENSE_SUBCATEGORY_SELECTION).get(
                self.operating_expenses_subcategory, self.operating_expenses_subcategory
            )
            parts.append(_("Sub-Category: %s") % sub_label)
        if self.account_ids:
            parts.append(_("Accounts: %s") % ", ".join(self.account_ids.mapped("code")))
        if self.partner_ids:
            parts.append(_("Vendors: %s") % ", ".join(self.partner_ids.mapped("name")))
        if self.product_categ_ids:
            parts.append(_("Product Categories: %s") % ", ".join(self.product_categ_ids.mapped("name")))
        if self.source_type and self.source_type != "all":
            src_label = dict(SOURCE_TYPE_SELECTION).get(self.source_type, self.source_type)
            parts.append(_("Source: %s") % src_label)
        if self.include_analytic_fallback and self.project_ids:
            parts.append(_("Analytic Projects: %s") % ", ".join(self.project_ids.mapped("name")))
        elif not self.include_analytic_fallback:
            parts.append(_("Analytic Fallback: Off"))
        if self.include_draft:
            parts.append(_("Including Draft Entries"))

        return {
            "header_company": self.company_id.name,
            "header_date_range": date_range,
            "header_work_orders": work_orders,
            "header_wo_cost_centers": wo_cost_centers,
            "header_filters_summary": " | ".join(parts) if parts else _("All Expense Accounts & Sources"),
        }

    def action_view_report(self):
        """Generate project expense result with opening balance and filter summary."""
        self.ensure_one()
        line_vals_list, total_opening, total_period = self._prepare_report_lines()
        header_vals = self._build_header_filter_vals()

        result = self.env["project.expense.report.result"].create({
            "wizard_id": self.id,
            "currency_id": self.company_id.currency_id.id,
            "opening_balance": total_opening,
            "period_expense": total_period,
            "closing_balance": total_opening + total_period,
            **header_vals,
        })

        if line_vals_list:
            for vals in line_vals_list:
                vals["result_id"] = result.id
            self.env["project.expense.report.line"].create(line_vals_list)

        return {
            "type": "ir.actions.act_window",
            "name": _("Project Expense Report"),
            "res_model": "project.expense.report.result",
            "res_id": result.id,
            "view_mode": "form",
            "target": "current",
        }


class ProjectExpenseReportResult(models.TransientModel):
    _name = "project.expense.report.result"
    _description = "Project Expense Report Result"

    wizard_id = fields.Many2one("project.expense.report.wizard", string="Wizard", ondelete="cascade")
    header_company = fields.Char(string="Company", readonly=True)
    header_date_range = fields.Char(string="Date Range", readonly=True)
    header_work_orders = fields.Char(string="Work Orders", readonly=True)
    header_wo_cost_centers = fields.Char(string="WO Cost Centers", readonly=True)
    header_filters_summary = fields.Char(string="Applied Filters", readonly=True)

    currency_id = fields.Many2one("res.currency", string="Currency", readonly=True)
    opening_balance = fields.Monetary(string="Opening Balance", currency_field="currency_id", readonly=True)
    period_expense = fields.Monetary(string="Period Net Expense", currency_field="currency_id", readonly=True)
    closing_balance = fields.Monetary(string="Closing Balance", currency_field="currency_id", readonly=True)

    line_ids = fields.One2many("project.expense.report.line", "result_id", string="Expense Lines")

    def name_get(self):
        return [(rec.id, _("Project Expense Report (%s)") % (rec.header_date_range or "")) for rec in self]

    def action_open_pivot_analysis(self):
        """Open interactive List/Pivot/Graph analysis for period lines."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Project Expense Analysis"),
            "res_model": "project.expense.report.line",
            "view_mode": "pivot,graph,tree",
            "domain": [("result_id", "=", self.id), ("is_opening", "=", False)],
            "context": {
                "search_default_group_project_label": 1 if self.wizard_id.group_by_project else 0,
            },
            "target": "current",
        }

    def action_modify_filters(self):
        """Re-open the wizard with existing filter selections."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Project Expense Report"),
            "res_model": "project.expense.report.wizard",
            "res_id": self.wizard_id.id,
            "view_mode": "form",
            "target": "new",
        }


class ProjectExpenseReportLine(models.TransientModel):
    _name = "project.expense.report.line"
    _description = "Project Expense Report Line"
    _order = "id asc"

    result_id = fields.Many2one(
        "project.expense.report.result",
        string="Result",
        ondelete="cascade",
        index=True,
    )
    wizard_id = fields.Many2one(
        "project.expense.report.wizard",
        string="Wizard",
        required=True,
        ondelete="cascade",
        index=True,
    )
    move_line_id = fields.Many2one("account.move.line", string="Journal Item", readonly=True)
    move_id = fields.Many2one("account.move", string="Journal Entry / Bill", readonly=True)
    date = fields.Date(string="Date", readonly=True)
    project_id = fields.Many2one("account.analytic.account", string="Analytic Project", readonly=True)
    project_label = fields.Char(string="Work Order / Project", readonly=True)
    work_order_id = fields.Many2one("pr.work.order", string="Work Order", readonly=True)
    wo_cost_center_id = fields.Many2one("pr.work.order.cost.center", string="WO Cost Center", readonly=True)
    construction_project_id = fields.Many2one("project.project", string="Construction Project", readonly=True)
    account_id = fields.Many2one("account.account", string="Account", readonly=True)
    expense_category = fields.Selection(
        EXPENSE_CATEGORY_SELECTION,
        string="Expense Category",
        readonly=True,
    )
    expense_subcategory = fields.Selection(
        EXPENSE_SUBCATEGORY_SELECTION,
        string="Expense Sub-Category",
        readonly=True,
    )
    partner_id = fields.Many2one("res.partner", string="Vendor / Partner", readonly=True)
    product_id = fields.Many2one("product.product", string="Product", readonly=True)
    product_categ_id = fields.Many2one("product.category", string="Product Category", readonly=True)
    source_type = fields.Selection(
        SOURCE_TYPE_SELECTION,
        string="Source Type",
        readonly=True,
    )
    name = fields.Char(string="Description", readonly=True)
    ref = fields.Char(string="Reference", readonly=True)
    analytic_percentage = fields.Float(string="Alloc %", readonly=True)
    currency_id = fields.Many2one("res.currency", string="Currency", readonly=True)
    debit = fields.Monetary(string="Debit", currency_field="currency_id", readonly=True)
    credit = fields.Monetary(string="Credit", currency_field="currency_id", readonly=True)
    amount = fields.Monetary(string="Net Expense", currency_field="currency_id", readonly=True)
    balance = fields.Monetary(string="Running Balance", currency_field="currency_id", readonly=True)
    is_opening = fields.Boolean(string="Is Opening Balance", default=False, readonly=True)

    def action_open_source_move(self):
        """Open the underlying Vendor Bill, Payment, or Journal Entry."""
        self.ensure_one()
        if not self.move_id:
            return False
        return {
            "type": "ir.actions.act_window",
            "name": self.move_id.display_name,
            "res_model": "account.move",
            "res_id": self.move_id.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_open_work_order(self):
        """Open the linked Work Order."""
        self.ensure_one()
        if not self.work_order_id:
            return False
        return {
            "type": "ir.actions.act_window",
            "name": self.work_order_id.display_name,
            "res_model": "pr.work.order",
            "res_id": self.work_order_id.id,
            "view_mode": "form",
            "target": "current",
        }

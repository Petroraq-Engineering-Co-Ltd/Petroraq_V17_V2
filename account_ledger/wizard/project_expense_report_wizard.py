# -*- coding: utf-8 -*-

from collections import defaultdict
import json
from markupsafe import escape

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

    date_start = fields.Date(string="Start Date", help="Optional. Leave empty to include all dates.")
    date_end = fields.Date(string="End Date", help="Optional. Leave empty to include all dates.")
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
    budget_domain = fields.Char(compute="_compute_budget_domain")
    budget_ids = fields.Many2many(
        "crossovered.budget",
        "project_expense_wizard_budget_rel",
        "wizard_id",
        "budget_id",
        string="Budgets",
        help="Optional. Defaults to all budgets linked to the selected Work Orders.",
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
    def _compute_budget_domain(self):
        for rec in self:
            if rec.work_order_ids:
                bucket_ids = rec.work_order_ids.mapped("expense_bucket_id").ids
                rec.budget_domain = json.dumps([
                    "|",
                    ("work_order_id", "in", rec.work_order_ids.ids),
                    ("id", "in", bucket_ids),
                ])
            else:
                rec.budget_domain = "[]"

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
        if self.work_order_ids:
            self.date_start = False
            self.date_end = False
        if self.work_order_ids and self.wo_cost_center_ids:
            self.wo_cost_center_ids = self.wo_cost_center_ids.filtered(
                lambda cc: cc.work_order_id.id in self.work_order_ids.ids
            )
        if self.work_order_ids and self.budget_ids:
            allowed_bucket_ids = set(self.work_order_ids.mapped("expense_bucket_id").ids)
            allowed_wo_ids = set(self.work_order_ids.ids)
            self.budget_ids = self.budget_ids.filtered(
                lambda b: b.id in allowed_bucket_ids or b.work_order_id.id in allowed_wo_ids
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

    def _build_move_line_domain(self, account_ids):
        """Build domain for querying account.move.line with optional date bounds."""
        states = ("posted", "draft") if self.include_draft else ("posted",)
        domain = [
            ("company_id", "=", self.company_id.id),
            ("parent_state", "in", states),
            ("account_id", "in", account_ids),
        ]
        if self.date_start:
            domain.append(("date", ">=", self.date_start))
        if self.date_end:
            domain.append(("date", "<=", self.date_end))
        if self.partner_ids:
            domain.append(("partner_id", "in", self.partner_ids.ids))
        if self.product_categ_ids:
            domain.append(("product_id.categ_id", "in", self.product_categ_ids.ids))
        return domain

    def _get_target_budgets(self):
        """Return crossovered.budget records from explicit filter or linked to selected Work Orders."""
        self.ensure_one()
        if self.budget_ids:
            return self.budget_ids
        if not self.work_order_ids:
            return self.env["crossovered.budget"]
        bucket_ids = self.work_order_ids.mapped("expense_bucket_id").ids
        return self.env["crossovered.budget"].sudo().search([
            "|",
            ("work_order_id", "in", self.work_order_ids.ids),
            ("id", "in", bucket_ids),
        ])

    @api.model
    def _resolve_cost_center_from_line(self, wo, line, budget_analytic=False):
        """Resolve a pr.work.order.cost.center from a move line or budget analytic account."""
        if "wo_cost_center_id" in line._fields and line.wo_cost_center_id:
            return line.wo_cost_center_id
        if not wo:
            return False
        if budget_analytic:
            matched = wo.cost_center_ids.filtered(
                lambda cc: cc.analytic_account_id and cc.analytic_account_id.id == budget_analytic.id
            )[:1]
            if matched:
                return matched
        if line.analytic_distribution:
            wo_cc_by_analytic = {
                cc.analytic_account_id.id: cc
                for cc in wo.cost_center_ids
                if cc.analytic_account_id
            }
            for key in line.analytic_distribution:
                for raw_id in str(key).split(","):
                    raw_id = raw_id.strip()
                    if raw_id.isdigit() and int(raw_id) in wo_cc_by_analytic:
                        return wo_cc_by_analytic[int(raw_id)]
        return False

    def _date_matches_range(self, target_date):
        """Return True if target_date falls within optional date_start/date_end bounds."""
        if not self.date_start and not self.date_end:
            return True
        if not target_date:
            return False
        d = fields.Date.to_date(target_date)
        if self.date_start and d < self.date_start:
            return False
        if self.date_end and d > self.date_end:
            return False
        return True

    def _collect_budget_move_line_map(self, target_budgets, account_ids):
        """Return dict mapping move_line_id -> metadata for actual posted entries on target_budgets."""
        meta_map = {}
        if not target_budgets or not account_ids:
            return meta_map

        account_id_set = set(account_ids)
        partner_id_set = set(self.partner_ids.ids) if self.partner_ids else None
        categ_id_set = set(self.product_categ_ids.ids) if self.product_categ_ids else None
        budget_ids = target_budgets.ids

        # 1) Vendor Bills / Refunds linked via PO -> Purchase Requisition -> Budget
        MoveLine = self.env["account.move.line"].sudo()
        if "purchase_line_id" in MoveLine._fields:
            bill_domain = [
                ("company_id", "=", self.company_id.id),
                ("parent_state", "=", "posted"),
                ("account_id", "in", account_ids),
                ("purchase_line_id.order_id.requisition_id.expense_bucket_id", "in", budget_ids),
            ]
            if self.date_start:
                bill_domain.append(("date", ">=", self.date_start))
            if self.date_end:
                bill_domain.append(("date", "<=", self.date_end))
            if partner_id_set:
                bill_domain.append(("partner_id", "in", list(partner_id_set)))
            if categ_id_set:
                bill_domain.append(("product_id.categ_id", "in", list(categ_id_set)))

            for line in MoveLine.search(bill_domain, order="date asc, id asc"):
                budget = line.purchase_line_id.order_id.requisition_id.expense_bucket_id
                wo = line.move_id.work_order_id or budget.work_order_id
                wo_cc = self._resolve_cost_center_from_line(wo, line)
                meta_map[line.id] = {
                    "line": line,
                    "budget": budget,
                    "work_order": wo,
                    "wo_cost_center": wo_cc,
                    "source_type": None,
                }

        # 2) Posted Cash / Bank Payment Vouchers linked via Purchase Requisition or reference_number
        budget_prs = self.env["purchase.requisition"].sudo().search([
            ("expense_bucket_id", "in", budget_ids),
        ])
        pr_name_to_budget = {pr.name: pr.expense_bucket_id for pr in budget_prs if pr.name}
        budget_pr_names = list(pr_name_to_budget.keys())

        voucher_specs = [
            ("pr.account.cash.payment", "cash_payment_id", "pr.account.cash.payment.line"),
            ("pr.account.bank.payment", "bank_payment_id", "pr.account.bank.payment.line"),
        ]
        for voucher_model, parent_field, line_model in voucher_specs:
            if voucher_model not in self.env or line_model not in self.env:
                continue
            Voucher = self.env[voucher_model].sudo()
            VoucherLine = self.env[line_model].sudo()

            if "journal_entry_id" not in Voucher._fields:
                continue

            vouchers = Voucher.browse()
            if "purchase_requisition_id" in Voucher._fields:
                vouchers |= Voucher.search([
                    ("state", "=", "posted"),
                    ("company_id", "=", self.company_id.id),
                    ("purchase_requisition_id.expense_bucket_id", "in", budget_ids),
                ])
                if budget_pr_names and "reference_number" in VoucherLine._fields:
                    matched_lines = VoucherLine.search([
                        ("%s.state" % parent_field, "=", "posted"),
                        ("%s.company_id" % parent_field, "=", self.company_id.id),
                        ("%s.purchase_requisition_id" % parent_field, "=", False),
                        ("reference_number", "in", budget_pr_names),
                    ])
                    vouchers |= matched_lines.mapped(parent_field)

            for voucher in vouchers:
                move = voucher.journal_entry_id
                if not move or move.state != "posted":
                    continue
                voucher_date = getattr(voucher, "accounting_date", False) or move.date
                if not self._date_matches_range(voucher_date):
                    continue

                budget = False
                if "purchase_requisition_id" in voucher._fields and voucher.purchase_requisition_id:
                    budget = voucher.purchase_requisition_id.expense_bucket_id
                v_lines = VoucherLine.search([(parent_field, "=", voucher.id)])
                if not budget and "reference_number" in VoucherLine._fields:
                    for vl in v_lines:
                        if vl.reference_number in pr_name_to_budget:
                            budget = pr_name_to_budget[vl.reference_number]
                            break
                if not budget or budget.id not in budget_ids:
                    continue

                wo = move.work_order_id or budget.work_order_id
                # Match voucher line budget_cost_center_id if present
                fallback_analytic = False
                if "budget_cost_center_id" in VoucherLine._fields:
                    cc_analytics = v_lines.mapped("budget_cost_center_id")
                    if len(cc_analytics) == 1:
                        fallback_analytic = cc_analytics[0]

                for aml in move.line_ids:
                    if aml.id in meta_map:
                        continue
                    if aml.account_id.id not in account_id_set:
                        continue
                    if partner_id_set and (aml.partner_id.id or move.partner_id.id) not in partner_id_set:
                        continue
                    if categ_id_set and (not aml.product_id or aml.product_id.categ_id.id not in categ_id_set):
                        continue
                    wo_cc = self._resolve_cost_center_from_line(wo, aml, budget_analytic=fallback_analytic)
                    meta_map[aml.id] = {
                        "line": aml,
                        "budget": budget,
                        "work_order": wo,
                        "wo_cost_center": wo_cc,
                        "source_type": "payment",
                    }

        return meta_map

    def _build_report_line_vals(self, line, source_type, project_id=False, pct=100.0, wo=None, wo_cc=None, budget=None):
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

        cost_center_label = (
            (wo_cc.section_name if wo_cc else False)
            or (self.env["account.analytic.account"].browse(project_id).display_name if project_id else False)
            or _("Unassigned")
        )

        return {
            "wizard_id": self.id,
            "move_line_id": line.id,
            "move_id": line.move_id.id,
            "date": line.date,
            "project_id": project_id,
            "project_label": project_label,
            "cost_center_label": cost_center_label,
            "work_order_id": wo.id if wo else False,
            "budget_id": budget.id if budget else False,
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
            "currency_id": self.company_id.currency_id.id,
        }

    def _collect_matching_entries(self, account_ids, target_project_ids, target_budgets=None):
        """Return matching expense line value dicts."""
        if target_budgets is None:
            target_budgets = self._get_target_budgets()

        move_lines = self.env["account.move.line"].search(
            self._build_move_line_domain(account_ids),
            order="date asc, id asc",
        )
        budget_meta_map = (
            self._collect_budget_move_line_map(target_budgets, account_ids)
            if target_budgets
            else {}
        )
        has_strict_filter = bool(self.work_order_ids or self.wo_cost_center_ids or self.budget_ids)
        explicit_budget_filter = bool(self.budget_ids)

        seen_move_line_ids = set()
        vals_list = []

        for line in move_lines:
            budget_meta = budget_meta_map.get(line.id)
            source_type = (
                (budget_meta.get("source_type") if budget_meta else None)
                or self._classify_source_type(line.move_id)
            )
            if self.source_type != "all" and source_type != self.source_type:
                continue

            if budget_meta:
                wo = budget_meta["work_order"]
                wo_cc = budget_meta["wo_cost_center"]
                budget = budget_meta["budget"]
                if wo and not wo_cc and not line.analytic_distribution:
                    continue
                if wo and not self._matches_work_order_filters(wo, wo_cc, target_project_ids):
                    continue
                if not wo and self.wo_cost_center_ids:
                    continue
                seen_move_line_ids.add(line.id)
                vals_list.append(
                    self._build_report_line_vals(
                        line, source_type, pct=100.0, wo=wo, wo_cc=wo_cc, budget=budget
                    )
                )
            elif line.move_id.work_order_id and not explicit_budget_filter:
                wo = line.move_id.work_order_id
                wo_cc = self._resolve_cost_center_from_line(wo, line)
                if not wo_cc and not line.analytic_distribution:
                    continue
                if not self._matches_work_order_filters(wo, wo_cc, target_project_ids):
                    continue
                seen_move_line_ids.add(line.id)
                vals_list.append(
                    self._build_report_line_vals(line, source_type, pct=100.0, wo=wo, wo_cc=wo_cc)
                )
            elif self.include_analytic_fallback and not has_strict_filter and target_project_ids:
                allocations = self._extract_project_allocations(line, target_project_ids)
                if allocations:
                    seen_move_line_ids.add(line.id)
                for project_id, pct in allocations:
                    vals_list.append(
                        self._build_report_line_vals(line, source_type, project_id=project_id, pct=pct)
                    )

        # Include any remaining budget voucher lines not returned by the primary AML date query
        for line_id, budget_meta in budget_meta_map.items():
            if line_id in seen_move_line_ids:
                continue
            line = budget_meta["line"]
            source_type = budget_meta.get("source_type") or self._classify_source_type(line.move_id)
            if self.source_type != "all" and source_type != self.source_type:
                continue
            wo = budget_meta["work_order"]
            wo_cc = budget_meta["wo_cost_center"]
            budget = budget_meta["budget"]
            if wo and not wo_cc and not line.analytic_distribution:
                continue
            if wo and not self._matches_work_order_filters(wo, wo_cc, target_project_ids):
                continue
            if not wo and self.wo_cost_center_ids:
                continue
            seen_move_line_ids.add(line_id)
            vals_list.append(
                self._build_report_line_vals(
                    line, source_type, pct=100.0, wo=wo, wo_cc=wo_cc, budget=budget
                )
            )

        vals_list.sort(key=lambda v: (v["date"], v["move_line_id"] or 0))
        return vals_list

    def _prepare_report_lines(self, target_budgets=None):
        """Build flat list of all matching expense lines."""
        self.ensure_one()
        target_project_ids = self._get_target_project_ids()
        if target_budgets is None:
            target_budgets = self._get_target_budgets()
        account_ids = self._get_expense_account_ids()
        if not account_ids:
            return []

        lines = self._collect_matching_entries(
            account_ids, target_project_ids, target_budgets=target_budgets
        )
        lines.sort(key=lambda v: (v["cost_center_label"], v["date"], v["move_line_id"] or 0))
        return lines

    def _build_header_filter_vals(self, target_budgets=None):
        """Return human-readable summary strings for all applied wizard filters."""
        self.ensure_one()
        if target_budgets is None:
            target_budgets = self._get_target_budgets()
        if self.date_start and self.date_end:
            date_range = "%s to %s" % (
                format_date(self.env, self.date_start),
                format_date(self.env, self.date_end),
            )
        elif self.date_start:
            date_range = _("From %s") % format_date(self.env, self.date_start)
        elif self.date_end:
            date_range = _("Up to %s") % format_date(self.env, self.date_end)
        else:
            date_range = _("All Dates")
        work_orders = (
            ", ".join(self.work_order_ids.mapped("display_name"))
            if self.work_order_ids
            else _("All Work Orders")
        )
        budgets = (
            ", ".join(target_budgets.mapped("display_name"))
            if target_budgets
            else _("None")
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
            "header_budgets": budgets,
            "header_wo_cost_centers": wo_cost_centers,
            "header_filters_summary": " | ".join(parts) if parts else _("All Expense Accounts & Sources"),
        }

    def _compute_budget_summary_vals(self, target_budgets):
        """Compute aggregate Planned / Spent / Expensed / Remaining from target budgets."""
        if not target_budgets:
            return {
                "has_budget_summary": False,
                "budget_planned_amount": 0.0,
                "budget_spent_amount": 0.0,
                "budget_expensed_amount": 0.0,
                "budget_remaining_amount": 0.0,
            }
        planned = 0.0
        spent = 0.0
        expensed = 0.0
        remaining = 0.0
        for budget in target_budgets.sudo():
            b_planned = (
                sum(budget.crossovered_budget_line.mapped("planned_amount"))
                or getattr(budget, "total_amount", 0.0)
                or 0.0
            )
            b_spent = getattr(budget, "po_spent_amount", 0.0) or 0.0
            b_expensed = getattr(budget, "expensed_amount", 0.0) or 0.0
            b_remaining = (
                budget.budget_remaining_amount
                if "budget_remaining_amount" in budget._fields
                else (b_planned - b_spent)
            )
            planned += b_planned
            spent += b_spent
            expensed += b_expensed
            remaining += b_remaining
        return {
            "has_budget_summary": True,
            "budget_planned_amount": planned,
            "budget_spent_amount": spent,
            "budget_expensed_amount": expensed,
            "budget_remaining_amount": remaining,
        }

    def action_view_report(self):
        """Generate project expense result with all matching entries, budget summary, and filter summary."""
        self.ensure_one()
        target_budgets = self._get_target_budgets()
        line_vals_list = self._prepare_report_lines(target_budgets=target_budgets)
        header_vals = self._build_header_filter_vals(target_budgets=target_budgets)
        budget_vals = self._compute_budget_summary_vals(target_budgets)

        result = self.env["project.expense.report.result"].create({
            "wizard_id": self.id,
            "currency_id": self.company_id.currency_id.id,
            **header_vals,
            **budget_vals,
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
    header_budgets = fields.Char(string="Budgets", readonly=True)
    header_wo_cost_centers = fields.Char(string="WO Cost Centers", readonly=True)
    header_filters_summary = fields.Char(string="Applied Filters", readonly=True)

    currency_id = fields.Many2one("res.currency", string="Currency", readonly=True)

    has_budget_summary = fields.Boolean(string="Has Budget Summary", readonly=True)
    budget_planned_amount = fields.Monetary(string="Budget Planned", currency_field="currency_id", readonly=True)
    budget_spent_amount = fields.Monetary(string="Budget Spent (Committed)", currency_field="currency_id", readonly=True)
    budget_expensed_amount = fields.Monetary(string="Budget Expensed (Actual)", currency_field="currency_id", readonly=True)
    budget_remaining_amount = fields.Monetary(string="Budget Remaining", currency_field="currency_id", readonly=True)

    line_ids = fields.One2many("project.expense.report.line", "result_id", string="Expense Lines")
    consolidate_xlsx_lines = fields.Boolean(
        string="Consolidate Lines by Document",
        default=False,
        help="Combine multiple lines from the same bill, order, or journal entry into one summed row.",
    )
    groups_expanded = fields.Boolean(string="Groups Expanded", default=True)
    show_col_project = fields.Boolean(string="Work Order / Project", default=True)
    show_col_budget = fields.Boolean(string="Budget", default=True)
    show_col_source = fields.Boolean(string="Source", default=True)
    show_col_entry = fields.Boolean(string="Entry", default=True)
    show_col_partner = fields.Boolean(string="Partner", default=True)
    show_col_account = fields.Boolean(string="Account", default=True)
    show_col_description = fields.Boolean(string="Description", default=True)
    show_col_debit = fields.Boolean(string="Debit", default=True)
    show_col_credit = fields.Boolean(string="Credit", default=True)
    grouped_lines_html = fields.Html(
        string="By Section",
        compute="_compute_grouped_lines_html",
        sanitize=False,
        readonly=True,
    )

    @api.depends(
        "groups_expanded",
        "show_col_project",
        "show_col_budget",
        "show_col_source",
        "show_col_entry",
        "show_col_partner",
        "show_col_account",
        "show_col_description",
        "show_col_debit",
        "show_col_credit",
        "line_ids",
        "line_ids.cost_center_label",
        "line_ids.date",
        "line_ids.debit",
        "line_ids.credit",
        "line_ids.amount",
    )
    def _compute_grouped_lines_html(self):
        source_labels = dict(SOURCE_TYPE_SELECTION)
        for rec in self:
            if not rec.line_ids:
                rec.grouped_lines_html = "<p class='text-muted'>%s</p>" % escape(
                    _("No matching expense entries found.")
                )
                continue

            grouped = defaultdict(list)
            for line in rec.line_ids:
                key = line.cost_center_label or _("Unassigned")
                grouped[key].append(line)

            # Determine active columns (Date and Amount are always visible)
            text_cols = [
                ("project", _("Work Order / Project"), rec.show_col_project),
                ("budget", _("Budget"), rec.show_col_budget),
                ("source", _("Source"), rec.show_col_source),
                ("entry", _("Entry"), rec.show_col_entry),
                ("partner", _("Partner"), rec.show_col_partner),
                ("account", _("Account"), rec.show_col_account),
                ("description", _("Description"), rec.show_col_description),
            ]
            active_text_cols = [(k, lbl) for k, lbl, show in text_cols if show]
            label_colspan = 1 + len(active_text_cols)

            header_cells = [f"<th>{escape(_('Date'))}</th>"]
            for _key, lbl in active_text_cols:
                header_cells.append(f"<th>{escape(lbl)}</th>")
            if rec.show_col_debit:
                header_cells.append(f"<th class='text-end'>{escape(_('Debit'))}</th>")
            if rec.show_col_credit:
                header_cells.append(f"<th class='text-end'>{escape(_('Credit'))}</th>")
            header_cells.append(f"<th class='text-end'>{escape(_('Amount'))}</th>")
            thead_html = f"<thead><tr>{''.join(header_cells)}</tr></thead>"

            open_attr = " open='open'" if rec.groups_expanded else ""
            blocks = []
            grand_debit = 0.0
            grand_credit = 0.0
            grand_amount = 0.0

            for cc_label in sorted(grouped.keys()):
                cc_lines = sorted(grouped[cc_label], key=lambda l: (l.date or "", l.move_line_id.id or 0))
                cc_debit = sum(l.debit or 0.0 for l in cc_lines)
                cc_credit = sum(l.credit or 0.0 for l in cc_lines)
                cc_amount = sum(l.amount or 0.0 for l in cc_lines)
                grand_debit += cc_debit
                grand_credit += cc_credit
                grand_amount += cc_amount

                count_text = _("%s entry") % len(cc_lines) if len(cc_lines) == 1 else _("%s entries") % len(cc_lines)
                html_rows = []
                for line in cc_lines:
                    col_vals = {
                        "project": line.project_label or "",
                        "budget": line.budget_id.display_name if line.budget_id else "",
                        "source": source_labels.get(line.source_type, line.source_type or ""),
                        "entry": line.move_id.display_name if line.move_id else "",
                        "partner": line.partner_id.display_name if line.partner_id else "",
                        "account": line.account_id.display_name if line.account_id else "",
                        "description": line.name or "",
                    }
                    row_cells = [f"<td>{escape(str(line.date or ''))}</td>"]
                    for key, _lbl in active_text_cols:
                        row_cells.append(f"<td>{escape(col_vals[key])}</td>")
                    if rec.show_col_debit:
                        row_cells.append(f"<td class='text-end'>{line.debit:,.2f}</td>")
                    if rec.show_col_credit:
                        row_cells.append(f"<td class='text-end'>{line.credit:,.2f}</td>")
                    row_cells.append(f"<td class='text-end'>{line.amount:,.2f}</td>")
                    html_rows.append(f"<tr>{''.join(row_cells)}</tr>")

                sub_cells = [
                    f"<td colspan='{label_colspan}' class='text-end'><b>{escape(_('Subtotal - %s') % cc_label)}</b></td>"
                ]
                if rec.show_col_debit:
                    sub_cells.append(f"<td class='text-end'><b>{cc_debit:,.2f}</b></td>")
                if rec.show_col_credit:
                    sub_cells.append(f"<td class='text-end'><b>{cc_credit:,.2f}</b></td>")
                sub_cells.append(f"<td class='text-end'><b>{cc_amount:,.2f}</b></td>")
                html_rows.append(f"<tr class='o_subtotal' style='background:#f8fafc;'>{''.join(sub_cells)}</tr>")

                summary_metrics = []
                if rec.show_col_debit:
                    summary_metrics.append(f"<span class='text-muted'>{escape(_('Debit'))}: {cc_debit:,.2f}</span>")
                if rec.show_col_credit:
                    summary_metrics.append(f"<span class='text-muted'>{escape(_('Credit'))}: {cc_credit:,.2f}</span>")
                summary_metrics.append(f"<b>{escape(_('Subtotal'))}: {cc_amount:,.2f}</b>")

                summary_html = (
                    "<summary style='cursor:pointer; padding:10px 14px; background:#e9eef6; "
                    "border-left:4px solid #173b76; display:flex; justify-content:space-between; "
                    "align-items:center; user-select:none;'>"
                    f"<span><b>{escape(cc_label)}</b> "
                    f"<span class='text-muted ms-2'>({escape(count_text)})</span></span>"
                    f"<span style='display:flex; gap:18px; font-variant-numeric:tabular-nums;'>{''.join(summary_metrics)}</span>"
                    "</summary>"
                )

                table_html = (
                    "<div class='table-responsive' style='padding:0;'>"
                    "<table class='table table-sm table-hover o_list_table mb-0'>"
                    f"{thead_html}"
                    f"<tbody>{''.join(html_rows)}</tbody>"
                    "</table></div>"
                )

                blocks.append(
                    f"<details{open_attr} style='margin-bottom:10px; border:1px solid #d1d5db; "
                    "border-radius:6px; overflow:hidden;'>"
                    f"{summary_html}{table_html}"
                    "</details>"
                )

            grand_metrics = []
            if rec.show_col_debit:
                grand_metrics.append(f"<span><b>{escape(_('Debit'))}: {grand_debit:,.2f}</b></span>")
            if rec.show_col_credit:
                grand_metrics.append(f"<span><b>{escape(_('Credit'))}: {grand_credit:,.2f}</b></span>")
            grand_metrics.append(f"<span><b>{escape(_('Total Expense'))}: {grand_amount:,.2f}</b></span>")

            grand_total_html = (
                "<div style='padding:10px 14px; background:#dbeafe; border-left:4px solid #1d4ed8; "
                "border-radius:6px; display:flex; justify-content:space-between; align-items:center;'>"
                f"<b>{escape(_('Grand Total'))}</b>"
                f"<span style='display:flex; gap:18px; font-variant-numeric:tabular-nums;'>{''.join(grand_metrics)}</span>"
                "</div>"
            )

            rec.grouped_lines_html = "".join(blocks) + grand_total_html

    def action_toggle_cost_center_groups(self):
        """Toggle all Cost Center sections between expanded and collapsed."""
        self.ensure_one()
        self.sudo().write({"groups_expanded": not self.groups_expanded})
        return {
            "type": "ir.actions.act_window",
            "name": _("Project Expense Report"),
            "res_model": "project.expense.report.result",
            "res_id": self.id,
            "view_mode": "form",
            "target": "current",
        }

    def name_get(self):
        return [(rec.id, _("Project Expense Report (%s)") % (rec.header_date_range or "")) for rec in self]

    def action_export_xlsx_all(self):
        """Open Export Excel (All) options dialog."""
        self.ensure_one()
        self.sudo().write({"consolidate_xlsx_lines": False})
        popup_view = self.env.ref(
            "account_ledger.project_expense_report_result_view_form_export_all"
        )
        return {
            "type": "ir.actions.act_window",
            "name": _("Export Excel (All)"),
            "res_model": "project.expense.report.result",
            "res_id": self.id,
            "views": [(popup_view.id, "form")],
            "view_id": popup_view.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_confirm_export_xlsx_all(self):
        """Export all matching Project Expense transactions to Excel (Account Ledger format)."""
        self.ensure_one()
        action = self.env.ref("account_ledger.project_expense_all_xlsx_report").report_action(self)
        action["close_on_report_download"] = True
        return action

    def action_export_xlsx_by_section(self):
        """Export Project Expense transactions grouped by Section to Excel (Account Ledger format)."""
        self.ensure_one()
        return self.env.ref("account_ledger.project_expense_section_xlsx_report").report_action(self)

    def action_open_grouped_list(self):
        """Open interactive list view grouped by Cost Center."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Project Expenses by Cost Center"),
            "res_model": "project.expense.report.line",
            "view_mode": "tree,pivot,graph",
            "domain": [("result_id", "=", self.id)],
            "context": {
                "search_default_group_cost_center_label": 1,
            },
            "target": "current",
        }

    def action_open_pivot_analysis(self):
        """Open interactive List/Pivot/Graph analysis for expense lines."""
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Project Expense Analysis"),
            "res_model": "project.expense.report.line",
            "view_mode": "pivot,graph,tree",
            "domain": [("result_id", "=", self.id)],
            "context": {
                "search_default_group_cost_center_label": 1,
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
    cost_center_label = fields.Char(string="Cost Center", readonly=True)
    work_order_id = fields.Many2one("pr.work.order", string="Work Order", readonly=True)
    budget_id = fields.Many2one("crossovered.budget", string="Budget", readonly=True)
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
    amount = fields.Monetary(string="Amount", currency_field="currency_id", readonly=True)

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

    def action_open_budget(self):
        """Open the linked Budget."""
        self.ensure_one()
        if not self.budget_id:
            return False
        return {
            "type": "ir.actions.act_window",
            "name": self.budget_id.display_name,
            "res_model": "crossovered.budget",
            "res_id": self.budget_id.id,
            "view_mode": "form",
            "target": "current",
        }

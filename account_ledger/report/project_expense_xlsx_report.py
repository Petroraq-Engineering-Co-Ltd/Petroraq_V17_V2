# -*- coding: utf-8 -*-

from collections import OrderedDict, defaultdict

from odoo import models, _

from .ledger_partner_utils import format_report_date


HEADERS = [
    "Transaction Ref",
    "Date",
    "Reference",
    "Description",
    "Debit",
    "Credit",
    "Balance",
]


def _build_formats(workbook):
    """Build exact Account Ledger Excel formats."""
    return {
        "title": workbook.add_format({
            "bold": True,
            "font_size": 14,
            "bg_color": "#173b76",
            "color": "#ffffff",
            "border": 1,
            "align": "center",
            "valign": "vcenter",
        }),
        "header": workbook.add_format({
            "bold": True,
            "bg_color": "#173b76",
            "color": "#ffffff",
            "border": 1,
            "align": "center",
            "valign": "vcenter",
        }),
        "header_money": workbook.add_format({
            "bold": True,
            "bg_color": "#173b76",
            "color": "#ffffff",
            "border": 1,
            "num_format": "#,##0.00",
            "align": "right",
            "valign": "vcenter",
        }),
        "section": workbook.add_format({
            "bold": True,
            "bg_color": "#e9eef6",
            "color": "#173b76",
            "border": 1,
            "align": "left",
            "valign": "vcenter",
        }),
        "subtotal": workbook.add_format({
            "bold": True,
            "bg_color": "#f8fafc",
            "color": "#000000",
            "border": 1,
            "align": "left",
            "valign": "vcenter",
        }),
        "subtotal_money": workbook.add_format({
            "bold": True,
            "bg_color": "#f8fafc",
            "color": "#000000",
            "border": 1,
            "num_format": "#,##0.00",
            "valign": "vcenter",
        }),
        "text": workbook.add_format({"border": 1}),
        "money": workbook.add_format({"num_format": "#,##0.00", "border": 1}),
    }


def _write_banner_and_headers(env, worksheet, result, formats):
    """Write the 3-row navy title banner and exact 7 column headers."""
    company = result.wizard_id.company_id or env.company
    vat = getattr(company, "vat", False) or ""
    company_line = company.name or ""
    if vat:
        company_line = f"{company_line} - VAT Number {vat}"

    title_line = f"Project Expense Report: {result.header_work_orders or _('All Work Orders')}"
    if result.header_budgets and result.header_budgets != _("None"):
        title_line += f" | Budgets: {result.header_budgets}"

    worksheet.merge_range("A1:G1", company_line, formats["title"])
    worksheet.merge_range("A2:G2", title_line, formats["title"])
    worksheet.merge_range("A3:G3", f"Period: {result.header_date_range or _('All Dates')}", formats["title"])
    worksheet.write_row("A4", HEADERS, formats["header"])

    worksheet.set_column("A:A", 18)
    worksheet.set_column("B:B", 12)
    worksheet.set_column("C:C", 30)
    worksheet.set_column("D:D", 35)
    worksheet.set_column("E:G", 15)


MAX_MERGED_DESCRIPTION_LEN = 240


def _join_unique_texts(values, max_len=None):
    """Join distinct non-empty text strings in order of appearance."""
    seen = set()
    ordered = []
    for raw in values:
        text = (raw or "").strip()
        if text and text not in seen:
            seen.add(text)
            ordered.append(text)
    joined = "; ".join(ordered)
    if max_len and len(joined) > max_len:
        return joined[: max_len - 3].rstrip("; ") + "..."
    return joined


def _build_all_xlsx_rows(env, lines, consolidate=False):
    """Build row dicts for Excel (All), optionally consolidating lines by move_id."""
    if not consolidate:
        return [
            {
                "transaction_ref": line.move_id.name if line.move_id else "",
                "date_str": format_report_date(env, line.date) if line.date else "",
                "reference": line.ref or (line.move_id.ref if line.move_id else "") or "",
                "description": line.name or "",
                "debit": line.debit or 0.0,
                "credit": line.credit or 0.0,
            }
            for line in lines
        ]

    grouped = OrderedDict()
    for line in lines:
        key = ("move", line.move_id.id) if line.move_id else ("line", line.id)
        if key not in grouped:
            grouped[key] = {
                "first_line": line,
                "references": [],
                "descriptions": [],
                "debit": 0.0,
                "credit": 0.0,
            }
        entry = grouped[key]
        entry["references"].append(
            line.ref or (line.move_id.ref if line.move_id else "") or ""
        )
        entry["descriptions"].append(line.name or "")
        entry["debit"] += line.debit or 0.0
        entry["credit"] += line.credit or 0.0

    rows = []
    for entry in grouped.values():
        first_line = entry["first_line"]
        rows.append({
            "transaction_ref": first_line.move_id.name if first_line.move_id else "",
            "date_str": format_report_date(env, first_line.date) if first_line.date else "",
            "reference": _join_unique_texts(entry["references"]),
            "description": _join_unique_texts(
                entry["descriptions"], max_len=MAX_MERGED_DESCRIPTION_LEN
            ),
            "debit": entry["debit"],
            "credit": entry["credit"],
        })
    return rows


def _write_row_dict(worksheet, row, row_vals, balance, formats):
    worksheet.write(row, 0, row_vals["transaction_ref"], formats["text"])
    worksheet.write(row, 1, row_vals["date_str"], formats["text"])
    worksheet.write(row, 2, row_vals["reference"], formats["text"])
    worksheet.write(row, 3, row_vals["description"], formats["text"])
    worksheet.write_number(row, 4, row_vals["debit"], formats["money"])
    worksheet.write_number(row, 5, row_vals["credit"], formats["money"])
    worksheet.write_number(row, 6, balance, formats["money"])


def _write_line_row(env, worksheet, row, line, balance, formats):
    transaction_ref = line.move_id.name if line.move_id else ""
    date_str = format_report_date(env, line.date) if line.date else ""
    reference = line.ref or (line.move_id.ref if line.move_id else "") or ""
    description = line.name or ""
    worksheet.write(row, 0, transaction_ref, formats["text"])
    worksheet.write(row, 1, date_str, formats["text"])
    worksheet.write(row, 2, reference, formats["text"])
    worksheet.write(row, 3, description, formats["text"])
    worksheet.write_number(row, 4, line.debit or 0.0, formats["money"])
    worksheet.write_number(row, 5, line.credit or 0.0, formats["money"])
    worksheet.write_number(row, 6, balance, formats["money"])


def _write_totals_row(worksheet, row, label, debit, credit, balance, text_fmt, money_fmt):
    worksheet.write(row, 0, "", text_fmt)
    worksheet.write(row, 1, "", text_fmt)
    worksheet.write(row, 2, "", text_fmt)
    worksheet.write(row, 3, label, text_fmt)
    worksheet.write_number(row, 4, debit, money_fmt)
    worksheet.write_number(row, 5, credit, money_fmt)
    worksheet.write_number(row, 6, balance, money_fmt)


class ProjectExpenseAllXlsxReport(models.AbstractModel):
    _name = "report.account_ledger.project_expense_all_xlsx"
    _inherit = "report.report_xlsx.abstract"
    _description = "Project Expense Report (All) XLSX"

    def generate_xlsx_report(self, workbook, data, results):
        formats = _build_formats(workbook)
        data_opts = data or {}
        for result in results:
            worksheet = workbook.add_worksheet("Project Expenses")
            _write_banner_and_headers(self.env, worksheet, result, formats)

            consolidate = (
                bool(data_opts["consolidate_lines"])
                if "consolidate_lines" in data_opts
                else bool(result.consolidate_xlsx_lines)
            )
            lines = result.line_ids.sorted(
                key=lambda l: (l.date or "", l.move_line_id.id or 0, l.id or 0)
            )
            export_rows = _build_all_xlsx_rows(self.env, lines, consolidate=consolidate)

            row = 4
            running_balance = 0.0
            total_debit = 0.0
            total_credit = 0.0
            for row_vals in export_rows:
                debit = row_vals["debit"]
                credit = row_vals["credit"]
                running_balance += debit - credit
                total_debit += debit
                total_credit += credit
                _write_row_dict(worksheet, row, row_vals, running_balance, formats)
                row += 1

            _write_totals_row(
                worksheet, row, "Totals",
                total_debit, total_credit, total_debit - total_credit,
                formats["header"], formats["header_money"],
            )


class ProjectExpenseBySectionXlsxReport(models.AbstractModel):
    _name = "report.account_ledger.project_expense_section_xlsx"
    _inherit = "report.report_xlsx.abstract"
    _description = "Project Expense Report (By Section) XLSX"

    def generate_xlsx_report(self, workbook, data, results):
        formats = _build_formats(workbook)
        for result in results:
            worksheet = workbook.add_worksheet("Project Expenses By Section")
            _write_banner_and_headers(self.env, worksheet, result, formats)

            grouped = defaultdict(list)
            for line in result.line_ids:
                key = line.cost_center_label or _("Unassigned")
                grouped[key].append(line)

            row = 4
            grand_debit = 0.0
            grand_credit = 0.0

            for cc_label in sorted(grouped.keys()):
                cc_lines = sorted(grouped[cc_label], key=lambda l: (l.date or "", l.move_line_id.id or 0))
                count_text = _("%s entry") % len(cc_lines) if len(cc_lines) == 1 else _("%s entries") % len(cc_lines)
                worksheet.merge_range(row, 0, row, 6, f"{cc_label} ({count_text})", formats["section"])
                row += 1

                section_balance = 0.0
                section_debit = 0.0
                section_credit = 0.0
                for line in cc_lines:
                    debit = line.debit or 0.0
                    credit = line.credit or 0.0
                    section_balance += debit - credit
                    section_debit += debit
                    section_credit += credit
                    _write_line_row(self.env, worksheet, row, line, section_balance, formats)
                    row += 1

                grand_debit += section_debit
                grand_credit += section_credit
                _write_totals_row(
                    worksheet, row, f"Subtotal - {cc_label}",
                    section_debit, section_credit, section_debit - section_credit,
                    formats["subtotal"], formats["subtotal_money"],
                )
                row += 1

            _write_totals_row(
                worksheet, row, "Totals",
                grand_debit, grand_credit, grand_debit - grand_credit,
                formats["header"], formats["header_money"],
            )

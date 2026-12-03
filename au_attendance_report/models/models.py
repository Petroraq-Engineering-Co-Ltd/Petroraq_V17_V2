from io import BytesIO
import base64
import inspect
from datetime import date, timedelta, datetime, time

import pytz
import xlwt

from odoo import models, fields, api
from odoo.exceptions import ValidationError
from odoo.tools import format_date, format_datetime


class AttendanceReportWizard(models.TransientModel):
    _name = 'attendance.report.wizard'
    _description = 'Attendance Report Wizard'

    year = fields.Selection(
        [(str(y), str(y)) for y in range(date.today().year, date.today().year - 5, -1)],
        string='Year', required=True, default=str(date.today().year)
    )
    month = fields.Selection(
        [(str(i), date(2000, i, 1).strftime('%B')) for i in range(1, 13)],
        string='Month'
    )
    date_from = fields.Date('Date From')
    date_to = fields.Date('Date To')
    employee_ids = fields.Many2many(
        'hr.employee',
        string='Employees',
        required=True,
    )
    show_leaves = fields.Boolean(string='Show Leaves',default=True)
    show_remaining_leaves = fields.Boolean(string='Show Remaining Leaves')

    @api.onchange('month', 'year')
    def _onchange_month(self):
        if self.month:
            year = int(self.year)
            month = int(self.month)
            self.date_from = date(year, month, 1)
            if month == 12:
                self.date_to = date(year, 12, 31)
            else:
                self.date_to = date(year, month + 1, 1) - timedelta(days=1)

    @api.constrains('date_from', 'date_to')
    def check_dates(self):
        for wizard in self:
            if wizard.date_from and wizard.date_to and wizard.date_from > wizard.date_to:
                raise ValidationError("Date From must be earlier than Date To.")
            if wizard.date_to and wizard.date_to > date.today():
                raise ValidationError("Date To cannot be in the future.")
            if wizard.date_from and wizard.date_from > date.today():
                raise ValidationError("Date From cannot be in the future.")

    def _get_day_planned_hours(self, employee, day_date):
        """Return planned hours for the employee on a date based on working schedule."""
        calendar = employee.resource_calendar_id or employee.company_id.resource_calendar_id
        if not calendar:
            return 0.0

        saturday_working = day_date.weekday() == 5
        if saturday_working and employee._etm_saturday_is_off(day_date):
            return 0.0

        day_start = datetime.combine(day_date, time.min)
        day_end = datetime.combine(day_date, time.max)

        # Prefer native calendar API when available (different signatures across versions/custom forks).
        get_work_hours = getattr(calendar, 'get_work_hours_count', False)
        if get_work_hours:
            try:
                signature = inspect.signature(get_work_hours)
                kwargs = {}
                if 'compute_leaves' in signature.parameters:
                    kwargs['compute_leaves'] = True
                if 'resource' in signature.parameters:
                    kwargs['resource'] = employee.resource_id
                elif 'resources' in signature.parameters:
                    kwargs['resources'] = employee.resource_id
                planned = get_work_hours(day_start, day_end, **kwargs)
                if planned:
                    return planned
            except Exception:
                # Fallback to explicit calendar/public holiday checks below.
                pass

        is_calendar_leave = self.env['resource.calendar.leaves'].search_count([
            ('calendar_id', 'in', [False, calendar.id]),
            ('date_from', '<=', day_end),
            ('date_to', '>=', day_start),
        ]) > 0
        if is_calendar_leave:
            return 0.0

        # Custom deployments can store public holidays on hr.public.holiday.
        if 'hr.public.holiday' in self.env:
            public_holiday_model = self.env['hr.public.holiday'].sudo()
            holiday_fields = public_holiday_model._fields
            holiday_domain = []
            if 'date_from' in holiday_fields and 'date_to' in holiday_fields:
                holiday_domain.extend([
                    ('date_from', '<=', day_date),
                    ('date_to', '>=', day_date),
                ])
            elif 'date' in holiday_fields:
                holiday_domain.append(('date', '=', day_date))

            if holiday_domain:
                if 'company_id' in holiday_fields:
                    holiday_domain.append(('company_id', 'in', [False, employee.company_id.id]))
                is_public_holiday = public_holiday_model.search_count(holiday_domain) > 0
                if is_public_holiday:
                    return 0.0

        weekday = str(day_date.weekday())
        planned_hours = 0.0
        for line in calendar.attendance_ids.filtered(lambda l: l.dayofweek == weekday):
            planned_hours += max(0.0, line.hour_to - line.hour_from)
        if (
            saturday_working
            and not planned_hours
            and employee._is_etm_attendance_covered(day_date)
        ):
            weekday_totals = {}
            for line in calendar.attendance_ids.filtered(
                lambda item: item.dayofweek in ("6", "0", "1", "2", "3")
            ):
                weekday_totals[line.dayofweek] = weekday_totals.get(line.dayofweek, 0.0) + max(
                    0.0, line.hour_to - line.hour_from
                )
            planned_hours = max(weekday_totals.values(), default=calendar.hours_per_day or 8.0)
        return planned_hours

    def _get_attendance_data(self, employee):
        result = []
        total_worked_hours = 0
        total_planned_hours = 0
        total_late_hours = 0
        total_overtime = 0
        total_absent_days = 0

        if not self.date_from or not self.date_to:
            return result, {
                'summary_worked_hours': 0,
                'summary_planned_hours': 0,
                'summary_absent_days': 0,
                'summary_late_hours': 0,
                'summary_difference': 0,
                'summary_overtime': 0,
            }

        leaves = self.env['hr.leave']
        if self.show_leaves:
            leaves = self.env['hr.leave'].search([
                ('employee_id', '=', employee.id),
                ('state', '=', 'validate'),
                ('request_date_from', '<=', self.date_to),
                ('request_date_to', '>=', self.date_from),
            ])

        date_range = (self.date_from + timedelta(days=i) for i in range((self.date_to - self.date_from).days + 1))

        tz_name = (
            employee.tz
            or employee.resource_calendar_id.tz
            or employee.company_id.partner_id.tz
            or self.env.company.partner_id.tz
            or 'Asia/Riyadh'
        )
        employee_tz = pytz.timezone(tz_name)
        Attendance = self.env['hr.attendance']

        for single_date in date_range:
            local_day_start = employee_tz.localize(datetime.combine(single_date, time.min))
            local_day_end = employee_tz.localize(
                datetime.combine(single_date + timedelta(days=1), time.min)
            )
            start_dt = local_day_start.astimezone(pytz.UTC).replace(tzinfo=None)
            end_dt = local_day_end.astimezone(pytz.UTC).replace(tzinfo=None)
            planned_hours = round(self._get_day_planned_hours(employee, single_date), 2)
            day_attendance = Attendance.search([
                ('employee_id', '=', employee.id),
                ('check_in', '>=', start_dt),
                ('check_in', '<', end_dt),
            ], order='check_in asc')
            has_attendance = bool(day_attendance)

            # Non-working day (weekend/public holiday/company leave) from calendar/work entries.
            if planned_hours <= 0 and not has_attendance:
                result.append({
                    'date': format_date(self.env, single_date),
                    'day': single_date.strftime('%A'),
                    'actual_hours': 0,
                    'check_in': '-',
                    'check_out': '-',
                    'worked_hours': 'Holiday',
                    'late_hours': 0,
                    'difference': 0,
                    'overtime': 0,
                    'absent': False,
                    'is_weekend': planned_hours <= 0,
                })
                continue

            on_leave = any(leave.request_date_from <= single_date <= leave.request_date_to for leave in leaves)
            total_planned_hours += planned_hours
            if on_leave:
                result.append({
                    'date': format_date(self.env, single_date),
                    'day': single_date.strftime('%A'),
                    'actual_hours': planned_hours,
                    'check_in': 'On Leave',
                    'check_out': 'On Leave',
                    'worked_hours': 'Leave',
                    'late_hours': 0,
                    'difference': 0,
                    'overtime': 0,
                    'absent': False,
                    'is_weekend': planned_hours <= 0,
                })
                continue

            if day_attendance:
                earliest_att = day_attendance[0]
                check_in = earliest_att.check_in
                check_outs = day_attendance.filtered('check_out').mapped('check_out')
                check_out = max(check_outs) if check_outs else False
                worked_hours = round(sum(day_attendance.mapped('worked_hours')), 2)
                local_check_in = earliest_att._attendance_local_datetime(check_in) if check_in else False

                if planned_hours > 0 and Attendance._is_late_absent_local_datetime(
                    local_check_in, employee=employee, target_date=single_date
                ):
                    cutoff_str = Attendance._get_late_absent_cutoff_time(
                        employee=employee, target_date=single_date
                    ).strftime('%H:%M:%S')
                    total_absent_days += 1
                    result.append({
                        'date': format_date(self.env, single_date),
                        'day': single_date.strftime('%A'),
                        'actual_hours': planned_hours,
                        'check_in': format_datetime(self.env, check_in),
                        'check_out': format_datetime(self.env, check_out) if check_out else '-',
                        'worked_hours': f'Absent (Late Check-in after {cutoff_str})',
                        'late_hours': 0,
                        'difference': planned_hours,
                        'overtime': 0,
                        'absent': True,
                        'is_weekend': planned_hours <= 0,
                    })
                    continue

                late_hours = 0
                difference = round((planned_hours - worked_hours), 2)
                overtime = max(0, worked_hours - planned_hours)

                total_worked_hours += worked_hours
                total_overtime += overtime
                total_late_hours += late_hours

                result.append({
                    'date': format_date(self.env, single_date),
                    'day': single_date.strftime('%A'),
                    'actual_hours': planned_hours,
                    'check_in': format_datetime(self.env, check_in),
                    'check_out': format_datetime(self.env, check_out) if check_out else '-',
                    'worked_hours': worked_hours,
                    'late_hours': late_hours,
                    'difference': difference,
                    'overtime': overtime,
                    'absent': False,
                    'is_weekend': planned_hours <= 0,
                })
            else:
                total_absent_days += 1
                result.append({
                    'date': format_date(self.env, single_date),
                    'day': single_date.strftime('%A'),
                    'actual_hours': planned_hours,
                    'check_in': 'Absent',
                    'check_out': 'Absent',
                    'worked_hours': 'Absent',
                    'late_hours': 0,
                    'difference': planned_hours,
                    'overtime': 0,
                    'absent': True,
                    'is_weekend': planned_hours <= 0,
                })

        if self.show_remaining_leaves:
            leave_allocation = self.env['hr.leave.allocation'].search([
                ('employee_id', '=', employee.id),
                ('holiday_status_id.allocation_type', '=', 'fixed'),
                ('state', '=', 'validate'),
            ])
            total_allocated = sum(leave_allocation.mapped('number_of_days_display'))
            total_taken = sum(leaves.mapped('number_of_days'))
            remaining = total_allocated - total_taken

            result.append({
                'date': '',
                'day': '',
                'actual_hours': '',
                'check_in': '',
                'check_out': '',
                'worked_hours': '',
                'late_hours': '',
                'difference': '',
                'overtime': '',
                'absent': False,
                'note': f'Remaining Leaves: {remaining:.2f} Days'
            })

        return result, {
            'summary_worked_hours': round(total_worked_hours, 2),
            'summary_planned_hours': round(total_planned_hours, 2),
            'summary_absent_days': total_absent_days,
            'summary_late_hours': round(total_late_hours, 2),
            'summary_difference': round(total_planned_hours - total_worked_hours, 2),
            'summary_overtime': round(total_overtime, 2),
        }

    def action_print_report(self):
        data = {
            'employee_ids': self.employee_ids.ids,
            'date_from': self.date_from,
            'date_to': self.date_to,
            'show_leaves': self.show_leaves,
            'show_remaining_leaves': self.show_remaining_leaves,
        }
        return self.env.ref('au_attendance_report.attendance_report_action').report_action(self, data=data)

    def generate_xls_report(self):
        company = self.env.company
        company_header = '%s - VAT Number %s' % (company.name or '', company.vat or '-')
        blue_idx = 0x21
        leave_style = xlwt.easyxf(
            'font: colour_index green;'
            'pattern: pattern solid, fore_colour light_green;'
            'borders: left thin, right thin, top thin, bottom thin;'
            'align: horiz center, vert center'
        )
        holiday_style = xlwt.easyxf(
            'font: colour_index black;'
            'borders: left thin, right thin, top thin, bottom thin;'
            'align: horiz center, vert center'
        )
        absent_style = xlwt.easyxf(
            'font: colour_index red;'
            'pattern: pattern solid, fore_colour rose;'
            'borders: left thin, right thin, top thin, bottom thin;'
            'align: horiz center, vert center'
        )
        default_style = xlwt.easyxf(
            'font: colour_index black;'
            'borders: left thin, right thin, top thin, bottom thin;'
            'align: horiz center, vert center'
        )
        workbook = xlwt.Workbook()
        workbook.set_colour_RGB(blue_idx, 0x12, 0x2A, 0xA0)
        col_widths = [15, 15, 15, 20, 20, 15, 15, 15, 15]
        title_style = xlwt.easyxf(
            'font: bold 1, colour white, height 320;'
            f'pattern: pattern solid, fore_colour {blue_idx};'
            'align: horiz center, vert center;'
            'borders: left thin, right thin, top thin, bottom thin'
        )
        subtitle_style = xlwt.easyxf(
            'font: bold 1, colour white, height 280;'
            f'pattern: pattern solid, fore_colour {blue_idx};'
            'align: horiz center, vert center;'
            'borders: left thin, right thin, top thin, bottom thin'
        )
        header_style = xlwt.easyxf(
            'font: bold 1, colour white;'
            f'pattern: pattern solid, fore_colour {blue_idx};'
            'align: horiz center, vert center;'
            'borders: left thin, right thin, top thin, bottom thin'
        )
        summary_title_style = xlwt.easyxf(
            'font: bold 1, colour white, height 220;'
            f'pattern: pattern solid, fore_colour {blue_idx};'
            'align: horiz center, vert center;'
            'borders: left thin, right thin, top thin, bottom thin'
        )
        summary_label_style = xlwt.easyxf(
            'font: bold 1; borders: left thin, right thin, top thin, bottom thin; align: horiz left')
        summary_value_style = xlwt.easyxf('borders: left thin, right thin, top thin, bottom thin; align: horiz right')

        for employee in self.employee_ids:
            sheet = workbook.add_sheet((employee.name or 'Employee')[:31])
            for col_index, width in enumerate(col_widths):
                sheet.col(col_index).width = 256 * width
            sheet.col(10).width = 256 * 25
            sheet.col(11).width = 256 * 15

            sheet.write_merge(0, 0, 0, 8, company_header, title_style)
            sheet.write_merge(1, 1, 0, 8, f'Attendance Report - {employee.name}', subtitle_style)
            sheet.write_merge(2, 2, 0, 8, f'Period: {self.date_from} to {self.date_to}', subtitle_style)
            row = 4

            headers = [
                'Date', 'Day', 'Actual Hours', 'Check-in', 'Check-out', 'Worked Hours',
                'Late Hours', 'Difference', 'Overtime'
            ]
            for col, header in enumerate(headers):
                sheet.write(row, col, header, header_style)
            row += 1

            attendance_lines, summary = self._get_attendance_data(employee)
            for line in attendance_lines:
                if isinstance(line, dict):
                    if line.get('absent'):
                        text_style = absent_style
                    elif line.get('worked_hours') == 'Leave':
                        text_style = leave_style
                    elif line.get('worked_hours') == 'Holiday':
                        text_style = holiday_style
                    else:
                        text_style = default_style

                    sheet.write(row, 0, line.get('date'), text_style)
                    sheet.write(row, 1, line.get('day'), text_style)
                    sheet.write(row, 2, line.get('actual_hours'), text_style)
                    sheet.write(row, 3, line.get('check_in'), text_style)
                    sheet.write(row, 4, line.get('check_out'), text_style)
                    sheet.write(row, 5, line.get('worked_hours'), text_style)
                    sheet.write(row, 6, line.get('late_hours'), text_style)
                    sheet.write(row, 7, line.get('difference'), text_style)
                    sheet.write(row, 8, line.get('overtime'), text_style)
                    row += 1

            summary_start_col = 10
            summary_start_row = 4
            sheet.write_merge(summary_start_row, summary_start_row, summary_start_col, summary_start_col + 1, 'Summary',
                              summary_title_style)
            summary_data = [
                ('Total Worked Hours', summary['summary_worked_hours']),
                ('Total Planned Hours', summary['summary_planned_hours']),
                ('Total Absent Days', summary['summary_absent_days']),
                ('Total Late Hours', summary['summary_late_hours']),
                ('Total Difference', summary['summary_difference']),
                ('Total Overtime', summary['summary_overtime']),
            ]
            for idx, (label, value) in enumerate(summary_data):
                sheet.write(summary_start_row + idx + 1, 10, label, summary_label_style)
                sheet.write(summary_start_row + idx + 1, 11, value, summary_value_style)

        xls_data = BytesIO()
        workbook.save(xls_data)
        xls_data.seek(0)

        return self.env['ir.attachment'].create({
            'name': 'Attendance Report.xls',
            'type': 'binary',
            'datas': base64.b64encode(xls_data.read()).decode('utf-8'),
            'mimetype': 'application/vnd.ms-excel',
        })

    def action_export_xls(self):
        attachment = self.generate_xls_report()
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/%s?download=true' % attachment.id,
            'target': 'new',
        }


class AttendanceReport(models.AbstractModel):
    _name = 'report.au_attendance_report.attendance_report_template'
    _description = 'Attendance Report Template'

    def _get_report_values(self, docids, data=None):
        employees = self.env['hr.employee'].browse(data.get('employee_ids', []))
        date_from = data.get('date_from')
        date_to = data.get('date_to')
        show_leaves = data.get('show_leaves', False)
        show_remaining_leaves = data.get('show_remaining_leaves', False)

        Wizard = self.env['attendance.report.wizard']
        wizard = Wizard.create({
            'employee_ids': [(6, 0, employees.ids)],
            'date_from': date_from,
            'date_to': date_to,
            'show_leaves': show_leaves,
            'show_remaining_leaves': show_remaining_leaves,
        })

        employee_reports = []
        for employee in employees:
            attendance_lines, summary = wizard._get_attendance_data(employee)
            employee_reports.append({
                'employee_name': employee.name,
                'attendance_lines': attendance_lines,
                'summary': summary,
            })

        return {
            'doc_ids': [wizard.id],
            'doc_model': 'attendance.report.wizard',
            'doc': wizard,
            'employee_reports': employee_reports,
            'date_from': date_from,
            'date_to': date_to,
        }

from odoo import models, fields, api, _
from odoo.tools import date_utils
from odoo.tools.float_utils import float_compare
from odoo.osv import expression
from dateutil.relativedelta import relativedelta
from odoo.exceptions import ValidationError
import re
import json
import math
from random import randint
import logging
from datetime import datetime, timedelta
import pandas as pd


_logger = logging.getLogger(__name__)


class HrEmployee(models.Model):
    """
    """
    # region [Initial]
    _inherit = 'hr.employee'
    # endregion [Initial]

    # region [Fields]

    add_overtime = fields.Boolean(string="Attendance Overtime")
    attendance_email_enabled = fields.Boolean(
        string="Attendance Email Alerts",
        default=True,
        help="When enabled, daily attendance alert emails are sent for late, early check-out, or absence.",
    )
    attendance_entry_mode = fields.Selection(
        [("automated", "Automated Attendance"), ("manual", "Manual / Site Attendance")],
        string="Attendance Entry Mode", required=True, default="automated",
        readonly=True, copy=False, tracking=True,
        help=("Automated employees are controlled by biometric or scheduled processes. "
              "Only Manual / Site employees can have attendance entered by HR."),
    )
    include_in_scheduled_attendance = fields.Boolean(
        string="Generate Attendance from Working Schedule", default=False,
        copy=False, tracking=True,
        help=("For Manual / Site Attendance employees only. When enabled, the scheduled "
              "attendance cron creates check-in and check-out from the employee's working "
              "calendar. HR can still manually add or correct attendance records."),
    )
    etm_attendance_policy_enabled = fields.Boolean(
        string="Task Management Attendance Policy",
        default=False,
        copy=False,
        tracking=True,
        help=("When enabled, the employee is subject to the daily task-submission "
              "attendance check and must complete 40 approved hours to earn Saturday "
              "off from the configured enforcement date. When disabled, the employee "
              "follows their normal working schedule, including Saturday. Changing this toggle does "
              "not alter existing attendance records."),
    )
    attendance_mode_change_request_count = fields.Integer(
        string="Attendance Mode Requests",
        compute="_compute_attendance_mode_change_request_count",
    )

    # endregion [Fields]

    @api.depends("attendance_entry_mode")
    def _compute_attendance_mode_change_request_count(self):
        counts = self.env["hr.attendance.mode.change.request"].sudo()._read_group(
            [("employee_id", "in", self.ids)], ["employee_id"], ["__count"],
        )
        count_by_employee = {employee.id: count for employee, count in counts}
        for employee in self:
            employee.attendance_mode_change_request_count = count_by_employee.get(employee.id, 0)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.context.get("install_mode"):
            for values in vals_list:
                if values.get("attendance_entry_mode", "automated") != "automated":
                    raise ValidationError(_(
                        "New employees must start with Automated Attendance. "
                        "Use an approved Attendance Mode Change request to switch modes."
                    ))
        return super().create(vals_list)

    def write(self, values):
        values = dict(values)
        if "attendance_entry_mode" in values:
            changing = self.filtered(
                lambda employee: employee.attendance_entry_mode != values["attendance_entry_mode"]
            )
            if changing:
                request = self.env["hr.attendance.mode.change.request"].sudo().browse(
                    self.env.context.get("attendance_mode_approval_request_id")
                )
                authorized = (
                    self.env.su and len(changing) == 1 and request.exists()
                    and request.state in ("hr_manager_approval", "md_approval")
                    and request.employee_id == changing
                    and request.current_mode == changing.attendance_entry_mode
                    and request.requested_mode == values["attendance_entry_mode"]
                )
                if not authorized:
                    raise ValidationError(_(
                        "Attendance Entry Mode can only be changed through an "
                        "approved Attendance Mode Change request."
                    ))
            if values.get("attendance_entry_mode") != "manual":
                values["include_in_scheduled_attendance"] = False
        if values.get("active") is False:
            self._close_open_attendances_for_archive()
        return super().write(values)

    def _attendance_policy_source_for_archive_checkout(self):
        self.ensure_one()
        if self.attendance_entry_mode == "manual" and self.include_in_scheduled_attendance:
            return "scheduled"
        if self.attendance_entry_mode != "automated":
            return False
        return "biometric" if self.compute_attendance else "scheduled"

    def _close_open_attendances_for_archive(self):
        Attendance = self.env["hr.attendance"].sudo()
        checkout_time = fields.Datetime.now()
        for employee in self.with_context(active_test=False):
            open_attendances = Attendance.search([
                ("employee_id", "=", employee.id), ("check_out", "=", False),
            ])
            if not open_attendances:
                continue
            attendance_context = {}
            source = employee._attendance_policy_source_for_archive_checkout()
            if source:
                attendance_context["attendance_policy_source"] = source
            open_attendances.with_context(**attendance_context).write({"check_out": checkout_time})

    def action_archive(self):
        self._close_open_attendances_for_archive()
        return super().action_archive()

    def action_request_attendance_mode_change(self):
        self.ensure_one()
        self.check_access_rights("read")
        self.check_access_rule("read")
        return {
            "type": "ir.actions.act_window", "name": _("Request Attendance Mode Change"),
            "res_model": "hr.attendance.mode.change.request", "view_mode": "form",
            "target": "current",
            "context": {
                "default_employee_id": self.id,
                "default_current_mode": self.attendance_entry_mode,
                "default_requested_mode": "manual" if self.attendance_entry_mode == "automated" else "automated",
            },
        }

    def action_view_attendance_mode_change_requests(self):
        self.ensure_one()
        action = self.env["ir.actions.actions"]._for_xml_id(
            "pr_hr_attendance.action_attendance_mode_change_request_all"
        )
        action["domain"] = [("employee_id", "=", self.id)]
        action["context"] = {"default_employee_id": self.id, "create": False}
        return action

    def _is_etm_participant(self):
        """Whether this employee is subject to ETM attendance policies."""
        self.ensure_one()
        return bool(self.sudo().etm_attendance_policy_enabled)

    @api.model
    def _etm_attendance_enforce_from(self):
        """Return the configured first business date for ETM attendance."""
        value = self.env["ir.config_parameter"].sudo().get_param(
            "pr_task_attendance.enforce_from"
        )
        if not value:
            return False
        try:
            return fields.Date.to_date(value)
        except (TypeError, ValueError):
            _logger.warning(
                "Ignoring invalid pr_task_attendance.enforce_from value %r; "
                "expected YYYY-MM-DD.", value,
            )
            return False

    def _etm_attendance_policy_applies(self, day):
        """Whether ETM attendance rules are active on this date."""
        enforce_from = self._etm_attendance_enforce_from()
        day = fields.Date.to_date(day) if day else False
        return bool(enforce_from and day and day >= enforce_from)

    def _is_etm_attendance_covered(self, day):
        """Whether the ETM attendance policy governs this employee on ``day``."""
        self.ensure_one()
        return self._is_etm_participant() and self._etm_attendance_policy_applies(day)

    def _is_scheduled_off_day(self, day):
        """Whether ``day`` is off in the employee's assigned work schedule.

        Attendance on such a day is optional: neither the 09:00 cutoff nor the
        missing-punch rule may turn it into an absence. Saturdays of employees
        covered by the ETM policy are excluded because they must be earned, see
        ``_etm_saturday_is_off``; their other off days, such as Friday, follow
        the schedule. A schedule without any working line defines no off days.
        """
        self.ensure_one()
        day = fields.Date.to_date(day) if day else False
        if not day or (day.weekday() == 5 and self._is_etm_attendance_covered(day)):
            return False
        employee = self.sudo()
        calendar = (
            employee.resource_calendar_id
            or employee.contract_id.resource_calendar_id
            or employee.company_id.resource_calendar_id
        )
        working_lines = calendar.attendance_ids.filtered(
            lambda line: not line.display_type
            and line.day_period != "lunch"
            and (not line.resource_id or line.resource_id == employee.resource_id)
        )
        if not working_lines:
            return False
        weekday = str(day.weekday())
        week_type = str(working_lines.get_week_type(day))
        return not working_lines.filtered(
            lambda line: line.dayofweek == weekday
            and (not calendar.two_weeks_calendar or line.week_type == week_type)
            and (not line.date_from or line.date_from <= day)
            and (not line.date_to or line.date_to >= day)
        )

    @api.model
    def _etm_week_bounds_for_saturday(self, saturday):
        """Return the Sunday-Thursday earning window for a Saturday."""
        return saturday - timedelta(days=6), saturday - timedelta(days=2)

    def _etm_approved_hours_before_saturday(self, saturday):
        self.ensure_one()
        if not saturday or saturday.weekday() != 5:
            return 0.0
        date_from, date_to = self._etm_week_bounds_for_saturday(saturday)
        rows = self.env["employee.task.idle.day"].sudo().search([
            ("employee_id", "=", self.id), ("date", ">=", date_from), ("date", "<=", date_to),
        ])
        return sum(rows.mapped("approved_hours"))

    def _etm_saturday_is_off(self, saturday):
        self.ensure_one()
        saturday = fields.Date.to_date(saturday) if saturday else False
        if (
            not saturday or saturday.weekday() != 5
            or not self._etm_attendance_policy_applies(saturday)
        ):
            return False
        # Employees outside the task-management attendance policy follow
        # their normal working calendar. Only opted-in employees can earn an
        # otherwise-working Saturday off by completing 40 approved hours.
        if not self._is_etm_participant():
            return False
        return float_compare(
            self._etm_approved_hours_before_saturday(saturday), 40.0, precision_digits=2,
        ) >= 0

    @api.model
    def _etm_saturday_off_map(self, employees, date_from, date_to):
        """Batch-evaluate earned-off Saturdays for employees over [date_from, date_to].

        Returns (enforce_from, participant_ids, earned_off_saturdays_by_emp) using
        the exact same Sun-Thu >= 40.0 approved hours rule as _etm_saturday_is_off().
        """
        enforce_from = self._etm_attendance_enforce_from()
        if not enforce_from or not employees or not date_from or not date_to:
            return False, set(), {}
        start = max(fields.Date.to_date(date_from), enforce_from)
        end = fields.Date.to_date(date_to)
        if end < start:
            return enforce_from, set(), {}

        participants = employees.sudo().filtered("etm_attendance_policy_enabled")
        participant_ids = set(participants.ids)
        if not participant_ids:
            return enforce_from, set(), {}

        days_until_sat = (5 - start.weekday()) % 7
        first_sat = start + timedelta(days=days_until_sat)
        saturdays = []
        sat = first_sat
        while sat <= end:
            saturdays.append(sat)
            sat += timedelta(days=7)
        if not saturdays:
            return enforce_from, participant_ids, {}

        window_start, _ = self._etm_week_bounds_for_saturday(saturdays[0])
        _, window_end = self._etm_week_bounds_for_saturday(saturdays[-1])
        idle_rows = self.env["employee.task.idle.day"].sudo().search([
            ("employee_id", "in", list(participant_ids)),
            ("date", ">=", window_start),
            ("date", "<=", window_end),
        ])
        hours_by_emp_sat = {}
        for row in idle_rows:
            if not row.date or row.date.weekday() in (4, 5):
                continue
            days_to_sat = (5 - row.date.weekday()) % 7
            target_sat = row.date + timedelta(days=days_to_sat)
            key = (row.employee_id.id, target_sat)
            hours_by_emp_sat[key] = hours_by_emp_sat.get(key, 0.0) + (row.approved_hours or 0.0)

        off_by_emp = {}
        for emp_id in participant_ids:
            for saturday in saturdays:
                if float_compare(
                    hours_by_emp_sat.get((emp_id, saturday), 0.0), 40.0, precision_digits=2,
                ) >= 0:
                    off_by_emp.setdefault(emp_id, set()).add(saturday)
        return enforce_from, participant_ids, off_by_emp

    def _get_attendance_relaxation_hours(self):
        """Return 1.0 when the employee's working schedule allows 1-hour relaxation, else 0.0."""
        self.ensure_one()
        emp = self.sudo()
        calendar = (
            emp.resource_calendar_id
            or emp.contract_id.resource_calendar_id
            or emp.company_id.resource_calendar_id
            or self.env.company.resource_calendar_id
        )
        if not calendar:
            return 1.0
        return 1.0 if getattr(calendar, "allow_one_hour_relaxation", True) else 0.0

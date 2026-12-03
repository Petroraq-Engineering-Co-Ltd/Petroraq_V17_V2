from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class HrAttendance(models.Model):
    _inherit = "hr.attendance"

    _ATTENDANCE_POLICY_SOURCES = {
        "biometric",
        "scheduled",
        "approved_shortage",
        "approved_leave",
    }
    _ATTENDANCE_PROTECTED_FIELDS = {
        "employee_id",
        "check_in",
        "check_out",
        "auto_generated_attendance",
        "checkin_device_id",
        "checkout_device_id",
    }
    _LATE_ABSENT_CUTOFF_TIME = time(9, 0, 0)

    @api.model
    def _get_late_absent_cutoff_time(self, employee=None, target_date=None):
        """Return the local late-absent cutoff time (schedule_start + 1h).

        Falls back to 09:00:00 when no employee, date, or working schedule
        line is available for that day.
        """
        if employee and target_date:
            emp = employee.sudo()
            calendar = (
                emp.resource_calendar_id
                or emp.contract_id.resource_calendar_id
                or emp.company_id.resource_calendar_id
                or self.env.company.resource_calendar_id
            )
            if calendar:
                weekday = str(target_date.weekday())
                schedule_lines = calendar.attendance_ids.filtered(
                    lambda attendance: attendance.dayofweek == weekday
                    and (not attendance.date_from or attendance.date_from <= target_date)
                    and (not attendance.date_to or attendance.date_to >= target_date)
                )
                if schedule_lines:
                    start_hour = min(schedule_lines.mapped("hour_from"))
                    relaxation_hours = emp._get_attendance_relaxation_hours()
                    cutoff_minutes = round((start_hour + relaxation_hours) * 60)
                    return (
                        datetime.combine(target_date, time.min)
                        + timedelta(minutes=cutoff_minutes)
                    ).time()
        return self._LATE_ABSENT_CUTOFF_TIME

    @api.model
    def _is_late_absent_local_datetime(self, local_dt, employee=None, target_date=None):
        if not local_dt:
            return False
        cutoff = self._get_late_absent_cutoff_time(
            employee=employee,
            target_date=target_date or local_dt.date(),
        )
        return local_dt.replace(microsecond=0).time() > cutoff

    auto_generated_attendance = fields.Boolean(
        string="Auto Generated",
        readonly=True,
        copy=False,
    )
    attendance_entry_source = fields.Selection(
        [
            ("manual", "Manual HR Entry"),
            ("biometric", "Biometric Device"),
            ("scheduled", "Scheduled Attendance"),
            ("approved_shortage", "Approved Shortage Correction"),
            ("approved_leave", "Approved Leave Cleanup"),
        ],
        string="Attendance Source",
        required=True,
        default="manual",
        readonly=True,
        copy=False,
        index=True,
    )
    attendance_day_status = fields.Selection(
        [
            ("normal", "Present"),
            ("missing_punch", "Missing Check-Out"),
            ("absent", "Absent"),
        ],
        string="Daily Attendance Status",
        default="normal",
        required=True,
        readonly=True,
        copy=False,
        index=True,
        help="Core daily status shared by Attendance, dashboards, workspace and payroll.",
    )
    attendance_status_reason = fields.Char(readonly=True, copy=False)

    attachment_ids = fields.Many2many(
        "ir.attachment",
        "hr_attendance_attachment_rel",
        "attendance_id",
        "attachment_id",
        string="Attachments",
        help="Optional supporting attachments for this attendance/overtime entry.",
    )

    @api.model
    def _attendance_policy_user_is_hr(self):
        return self.env.is_superuser() or any(
            self.env.user.has_group(group)
            for group in (
                "hr_attendance.group_hr_attendance_officer",
                "hr_attendance.group_hr_attendance_manager",
                "hr.group_hr_manager",
            )
        )

    @api.model
    def _attendance_policy_source(self):
        source = self.env.context.get("attendance_policy_source")
        return source if source in self._ATTENDANCE_POLICY_SOURCES else False

    @api.model
    def _check_attendance_policy_for_employees(self, employees, operation):
        employees = employees.with_context(active_test=False).exists()
        if not employees:
            raise ValidationError(_("Select a valid employee for the attendance entry."))

        source = self._attendance_policy_source()
        if source:
            if not self.env.su:
                raise AccessError(
                    _("System attendance source markers cannot be used manually.")
                )
            if source == "biometric":
                incompatible = employees.filtered(
                    lambda employee: employee.attendance_entry_mode != "automated"
                    or not employee.compute_attendance
                )
            elif source == "scheduled":
                incompatible = employees.filtered(
                    lambda employee: not (
                        (
                            employee.attendance_entry_mode == "automated"
                            and not employee.compute_attendance
                        )
                        or (
                            employee.attendance_entry_mode == "manual"
                            and employee.include_in_scheduled_attendance
                        )
                    )
                )
            else:
                incompatible = self.env["hr.employee"]
            if incompatible:
                raise ValidationError(
                    _(
                        "%s cannot be processed by the selected automated attendance source."
                    )
                    % ", ".join(incompatible.mapped("display_name"))
                )
            return

        automated = employees.filtered(
            lambda employee: employee.attendance_entry_mode == "automated"
        )
        if automated:
            raise AccessError(
                _(
                    "Attendance for automated employees cannot be manually %s. "
                    "Biometric or scheduled processes must manage it. Employees: %s"
                )
                % (operation, ", ".join(automated.mapped("display_name")))
            )
        if not self._attendance_policy_user_is_hr():
            raise AccessError(
                _("Only HR attendance staff can manage Manual / Site attendance.")
            )

    @api.model
    def _attendance_policy_employees_from_ids(self, employee_ids):
        employee_ids = {employee_id for employee_id in employee_ids if employee_id}
        return self.env["hr.employee"].sudo().with_context(
            active_test=False
        ).browse(list(employee_ids)).exists()

    def _attendance_policy_employee_ids_from_records(self):
        if not self:
            return []
        self.env.cr.execute(
            """
            SELECT DISTINCT employee_id
              FROM hr_attendance
             WHERE id IN %s
               AND employee_id IS NOT NULL
            """,
            [tuple(self.ids)],
        )
        return [row[0] for row in self.env.cr.fetchall()]

    @api.model_create_multi
    def create(self, vals_list):
        employee_ids = [values.get("employee_id") for values in vals_list]
        if not all(employee_ids):
            raise ValidationError(_("Every attendance entry requires an employee."))
        employees = self._attendance_policy_employees_from_ids(employee_ids)
        if set(employees.ids) != set(employee_ids):
            raise ValidationError(_("Select a valid employee for every attendance entry."))
        self._check_attendance_policy_for_employees(employees, _("created"))
        source = self._attendance_policy_source() or "manual"
        prepared = []
        for values in vals_list:
            prepared_values = dict(values)
            prepared_values["attendance_entry_source"] = source
            prepared.append(prepared_values)
        records = super().create(prepared)
        records._refresh_daily_attendance_status()
        return records

    def write(self, values):
        if not self:
            return super().write(values)
        if "attendance_entry_source" in values and self.filtered(
            lambda attendance: attendance.attendance_entry_source
            != values["attendance_entry_source"]
        ):
            raise AccessError(_("Attendance Source is immutable audit information."))
        if self._ATTENDANCE_PROTECTED_FIELDS.intersection(values):
            employee_ids = self._attendance_policy_employee_ids_from_records()
            if values.get("employee_id"):
                employee_ids.append(values["employee_id"])
            employees = self._attendance_policy_employees_from_ids(employee_ids)
            self._check_attendance_policy_for_employees(employees, _("modified"))
        result = super().write(values)
        if not self.env.context.get("skip_daily_attendance_status") and {
            "check_in", "check_out", "employee_id"
        }.intersection(values):
            self._refresh_daily_attendance_status()
        return result

    def _attendance_local_datetime(self, value):
        self.ensure_one()
        tz_name = (
            self.employee_id.tz
            or self.employee_id.resource_calendar_id.tz
            or self.employee_id.company_id.partner_id.tz
            or self.env.company.partner_id.tz
            or "Asia/Riyadh"
        )
        timezone = pytz.timezone(tz_name)
        return pytz.UTC.localize(fields.Datetime.to_datetime(value)).astimezone(timezone)

    def _refresh_daily_attendance_status(self, now=None):
        """Keep a durable status on the core attendance record.

        A check-in strictly after 09:00:00 (09:00:01 or later) is absent on a
        working day. A punch on a Saturday earned off under the ETM policy, or
        on a scheduled off day, is optional attendance and must never create a
        late, missing-punch, or absence penalty. A single punch or post-midnight
        sentinel
        (check_out <= check_in) on any other day remains a visible missing-punch
        issue during its local day and becomes absent as soon as that day has
        ended.
        """
        utc_now = fields.Datetime.to_datetime(now or fields.Datetime.now())
        for attendance in self.filtered("check_in"):
            local_check_in = attendance._attendance_local_datetime(attendance.check_in)
            local_now = attendance._attendance_local_datetime(utc_now)
            local_day = local_check_in.date()
            employee = attendance.employee_id
            cutoff_time = self._get_late_absent_cutoff_time(
                employee=employee, target_date=local_day
            )
            is_late = self._is_late_absent_local_datetime(
                local_check_in, employee=employee, target_date=local_day
            )
            has_valid_checkout = bool(
                attendance.check_out and attendance.check_out > attendance.check_in
            )
            # The off-day checks come last so that the cron only evaluates them
            # for attendances that would otherwise be penalized.
            if (
                attendance.attendance_entry_source == "approved_shortage"
                or (has_valid_checkout and not is_late)
                or employee._etm_saturday_is_off(local_day)
                or employee._is_scheduled_off_day(local_day)
            ):
                status = "normal"
                reason = False
            elif is_late:
                status = "absent"
                reason = _("Check-in was after %s.") % cutoff_time.strftime("%H:%M:%S")
            elif local_now.date() > local_day:
                status = "absent"
                reason = _("The missing daily punch was not resolved before midnight.")
            else:
                status = "missing_punch"
                reason = _("Only the first biometric punch was received; Check-Out is missing.")
            if (
                attendance.attendance_day_status != status
                or attendance.attendance_status_reason != reason
            ):
                attendance.with_context(skip_daily_attendance_status=True).write({
                    "attendance_day_status": status,
                    "attendance_status_reason": reason,
                })

    @api.model
    def _recompute_stale_sentinel_worked_hours(self):
        """Recompute worked_hours for sentinel rows where check_out <= check_in."""
        self.flush_model(["check_in", "check_out", "worked_hours"])
        self.env.cr.execute(
            """
            SELECT id
              FROM hr_attendance
             WHERE check_in IS NOT NULL
               AND check_out IS NOT NULL
               AND check_out <= check_in
               AND COALESCE(worked_hours, 0.0) > 0.0
            """
        )
        stale_ids = [row[0] for row in self.env.cr.fetchall()]
        if not stale_ids:
            return 0
        stale_records = self.sudo().browse(stale_ids)
        self.env.add_to_compute(self._fields["worked_hours"], stale_records)
        stale_records.flush_recordset(["worked_hours"])
        if hasattr(stale_records, "_sync_overtime_for_approval"):
            stale_records._sync_overtime_for_approval()
        return len(stale_records)

    @api.model
    def _repair_etm_saturday_attendance_statuses(self, from_date=None, employee_ids=None):
        """Re-evaluate existing Saturday punches from the enforcement date."""
        enforce_from = self.env["hr.employee"]._etm_attendance_enforce_from()
        if not enforce_from:
            return 0
        from_date = max(
            fields.Date.to_date(from_date or enforce_from), enforce_from,
        )

        # Include the preceding UTC day because an employee's local Saturday
        # can begin on Friday UTC in positive-offset time zones.
        search_from = datetime.combine(from_date - timedelta(days=1), time.min)
        domain = [
            ("check_in", ">=", search_from),
        ]
        if employee_ids:
            domain.append(("employee_id", "in", employee_ids))
        candidates = self.sudo().search(domain)
        affected = candidates.filtered(
            lambda attendance: attendance.employee_id._etm_saturday_is_off(
                attendance._attendance_local_datetime(attendance.check_in).date()
            )
        )
        affected._refresh_daily_attendance_status()
        return len(affected)

    @api.model
    def _repair_scheduled_off_day_statuses(self, from_date=None, employee_ids=None):
        """Clear late and missing-punch absences on scheduled off days.

        Absences recorded for any other reason (e.g. a missing task
        submission) are deliberately left to their own approval workflow.
        """
        from_date = fields.Date.to_date(
            from_date or self.env["hr.employee"]._etm_attendance_enforce_from()
        )
        if not from_date:
            return 0
        reasons = list({
            "Check-in was at or after 09:00:00.",
            "Check-in was after 09:00:00.",
            _("Check-in was after 09:00:00."),
            "The missing daily punch was not resolved before midnight.",
            _("The missing daily punch was not resolved before midnight."),
        })
        # Include the preceding UTC day for positive-offset time zones.
        domain = [
            ("check_in", ">=", datetime.combine(from_date - timedelta(days=1), time.min)),
            ("attendance_day_status", "=", "absent"),
            ("attendance_status_reason", "in", reasons),
        ]
        if employee_ids:
            domain.append(("employee_id", "in", employee_ids))

        def is_affected(attendance):
            day = attendance._attendance_local_datetime(attendance.check_in).date()
            return (
                day >= from_date
                and attendance.employee_id._is_scheduled_off_day(day)
            )

        affected = self.sudo().search(domain).filtered(is_affected)
        affected._refresh_daily_attendance_status()
        return len(affected)

    @api.model
    def cron_finalize_daily_attendance_statuses(self):
        self._recompute_stale_sentinel_worked_hours()
        missing_punch_reasons = list({
            "The missing daily punch was not resolved before midnight.",
            _("The missing daily punch was not resolved before midnight."),
        })
        candidates = self.sudo().search([
            ("check_in", "!=", False),
            "|",
            ("check_out", "=", False),
            "|",
            ("attendance_day_status", "!=", "absent"),
            "&",
            ("attendance_day_status", "=", "absent"),
            "|",
            ("attendance_status_reason", "in", missing_punch_reasons),
            ("attendance_status_reason", "=", False),
        ])
        candidates._refresh_daily_attendance_status()

        # Database restores can bring back completed records that were already
        # marked absent. Recheck the recent window so the repair is idempotent
        # even when Odoo does not rerun an already-installed migration.
        enforce_from = self.env["hr.employee"]._etm_attendance_enforce_from()
        if enforce_from:
            recent_from = fields.Date.context_today(self) - timedelta(days=8)
            self._repair_etm_saturday_attendance_statuses(from_date=recent_from)

    def unlink(self):
        if not self:
            return super().unlink()
        self._check_attendance_policy_for_employees(
            self._attendance_policy_employees_from_ids(
                self._attendance_policy_employee_ids_from_records()
            ),
            _("deleted"),
        )
        return super().unlink()

    @api.depends("worked_hours", "check_in", "check_out", "employee_id")
    def _compute_overtime_for_approval(self):
        """
        Compute overtime eligibility directly from worked hours and the
        employee's configured calendar hours per day.
        """
        for rec in self:
            if not rec.employee_id or not rec.check_out:
                rec.overtime_for_approval = 0.0
                continue

            allows_overtime = (
                ("allow_overtime" in rec.employee_id._fields and rec.employee_id.allow_overtime)
                or ("add_overtime" in rec.employee_id._fields and rec.employee_id.add_overtime)
            )
            if not allows_overtime:
                rec.overtime_for_approval = 0.0
                continue

            hours_per_day = rec.employee_id.resource_calendar_id.hours_per_day or 8.0
            worked_hours = rec.worked_hours or 0.0
            rec.overtime_for_approval = max(worked_hours - hours_per_day, 0.0)

    @api.model
    def _get_auto_attendance_timezone(self, employee):
        calendar = (
            employee.resource_calendar_id
            or employee.contract_id.resource_calendar_id
            or employee.company_id.resource_calendar_id
            or self.env.company.resource_calendar_id
        )
        return calendar.tz or employee.user_id.tz or self.env.user.tz or "Asia/Riyadh"

    @api.model
    def _get_auto_attendance_day_bounds(self, employee, target_date):
        timezone = pytz.timezone(self._get_auto_attendance_timezone(employee))
        day_start = timezone.localize(datetime.combine(target_date, time.min))
        day_end = day_start + timedelta(days=1)
        return (
            day_start.astimezone(pytz.UTC).replace(tzinfo=None),
            day_end.astimezone(pytz.UTC).replace(tzinfo=None),
            timezone,
        )

    @api.model
    def _get_auto_attendance_datetimes(self, employee, target_date):
        timezone = pytz.timezone(self._get_auto_attendance_timezone(employee))
        calendar = (
            employee.resource_calendar_id
            or employee.contract_id.resource_calendar_id
            or employee.company_id.resource_calendar_id
            or self.env.company.resource_calendar_id
        )
        weekday = str(target_date.weekday())
        schedule_lines = calendar.attendance_ids.filtered(
            lambda attendance: attendance.dayofweek == weekday
            and (not attendance.date_from or attendance.date_from <= target_date)
            and (not attendance.date_to or attendance.date_to >= target_date)
        ) if calendar else self.env["resource.calendar.attendance"]

        first_hour = min(schedule_lines.mapped("hour_from"), default=8.0)
        last_hour = max(schedule_lines.mapped("hour_to"), default=17.0)
        check_in = timezone.localize(
            datetime.combine(target_date, time.min)
            + timedelta(minutes=round(first_hour * 60))
        )
        check_out = timezone.localize(
            datetime.combine(target_date, time.min)
            + timedelta(minutes=round(last_hour * 60))
        )
        if check_out <= check_in:
            check_out += timedelta(days=1)
        return (
            check_in.astimezone(pytz.UTC).replace(tzinfo=None),
            check_out.astimezone(pytz.UTC).replace(tzinfo=None),
        )

    @api.model
    def _is_auto_attendance_public_holiday(self, employee, target_date):
        if "hr.public.holiday" not in self.env:
            return False

        PublicHoliday = self.env["hr.public.holiday"].sudo()
        holiday_domain = [
            ("date_from", "<=", target_date),
            ("date_to", ">=", target_date),
        ]
        if "state" in PublicHoliday._fields:
            holiday_domain.append(("state", "=", "active"))

        for holiday in PublicHoliday.search(holiday_domain):
            is_employee_holiday = bool(
                ("emp_ids" in holiday._fields and employee in holiday.emp_ids)
                or ("dep_ids" in holiday._fields and employee.department_id in holiday.dep_ids)
                or ("cat_ids" in holiday._fields and bool(employee.category_ids & holiday.cat_ids))
            )
            is_global_holiday = not any((
                "emp_ids" in holiday._fields and holiday.emp_ids,
                "dep_ids" in holiday._fields and holiday.dep_ids,
                "cat_ids" in holiday._fields and holiday.cat_ids,
            ))
            if is_employee_holiday or is_global_holiday:
                return True
        return False

    @api.model
    def _is_auto_attendance_working_day(self, employee, target_date, day_start_utc, day_end_utc):
        calendar = (
            employee.resource_calendar_id
            or employee.contract_id.resource_calendar_id
            or employee.company_id.resource_calendar_id
            or self.env.company.resource_calendar_id
        )
        saturday_policy_applies = (
            target_date.weekday() == 5
            and employee._is_etm_participant()
            and employee._etm_attendance_policy_applies(target_date)
        )
        if saturday_policy_applies and employee._etm_saturday_is_off(target_date):
            return False
        if not calendar:
            return False

        weekday = str(target_date.weekday())
        attendance_lines = calendar.attendance_ids.filtered(
            lambda attendance:
                attendance.dayofweek == weekday
                and (not attendance.date_from or attendance.date_from <= target_date)
                and (not attendance.date_to or attendance.date_to >= target_date)
        )
        if not attendance_lines and not saturday_policy_applies:
            return False

        leave_domain = [
            ("calendar_id", "in", [False, calendar.id]),
            ("date_from", "<", fields.Datetime.to_string(day_end_utc)),
            ("date_to", ">", fields.Datetime.to_string(day_start_utc)),
        ]
        if "resource_id" in self.env["resource.calendar.leaves"]._fields and employee.resource_id:
            leave_domain += ["|", ("resource_id", "=", False), ("resource_id", "=", employee.resource_id.id)]
        if self.env["resource.calendar.leaves"].sudo().search_count(leave_domain):
            return False

        if self._is_auto_attendance_public_holiday(employee, target_date):
            return False

        hr_leave_domain = [
            ("employee_id", "=", employee.id),
            ("state", "in", ["validate", "validate1"]),
            ("date_from", "<", fields.Datetime.to_string(day_end_utc)),
            ("date_to", ">", fields.Datetime.to_string(day_start_utc)),
        ]
        if self.env["hr.leave"].sudo().search_count(hr_leave_domain):
            return False

        return True

    @api.model
    def _has_attendance_on_day(self, employee, day_start_utc, day_end_utc):
        return bool(self.sudo().search_count([
            ("employee_id", "=", employee.id),
            ("check_in", "<", fields.Datetime.to_string(day_end_utc)),
            "|",
            ("check_out", "=", False),
            ("check_out", ">", fields.Datetime.to_string(day_start_utc)),
        ]))

    @api.model
    def _get_auto_attendance_target_date(self, company):
        timezone = (
            company.resource_calendar_id.tz
            or self.env.user.tz
            or "Asia/Riyadh"
        )
        return fields.Date.context_today(self.with_context(tz=timezone))

    @api.model
    def _get_auto_attendance_employees(self, company):
        return self.env["hr.employee"].sudo().search([
            ("active", "=", True),
            ("company_id", "=", company.id),
            "|",
            "&",
            ("attendance_entry_mode", "=", "automated"),
            ("compute_attendance", "=", False),
            "&",
            ("attendance_entry_mode", "=", "manual"),
            ("include_in_scheduled_attendance", "=", True),
        ])

    @api.model
    def cron_create_auto_management_attendance_check_in(self, target_date=False):
        Attendance = self.env["hr.attendance"].sudo().with_context(
            attendance_policy_source="scheduled"
        )
        companies = self.env["res.company"].sudo().search([])
        created_attendances = Attendance.browse()

        for company in companies:
            attendance_date = (
                fields.Date.to_date(target_date)
                if target_date else self._get_auto_attendance_target_date(company)
            )
            for employee in self._get_auto_attendance_employees(company):
                day_start_utc, day_end_utc, _timezone = self._get_auto_attendance_day_bounds(employee, attendance_date)
                if self._has_attendance_on_day(employee, day_start_utc, day_end_utc):
                    continue
                if not self._is_auto_attendance_working_day(employee, attendance_date, day_start_utc, day_end_utc):
                    continue

                check_in, _check_out = self._get_auto_attendance_datetimes(employee, attendance_date)
                created_attendances |= Attendance.create({
                    "employee_id": employee.id,
                    "check_in": fields.Datetime.to_string(check_in),
                    "auto_generated_attendance": True,
                })

        return created_attendances

    @api.model
    def cron_checkout_auto_management_attendance(self, target_date=False):
        Attendance = self.env["hr.attendance"].sudo().with_context(
            attendance_policy_source="scheduled"
        )
        companies = self.env["res.company"].sudo().search([])
        updated_attendances = Attendance.browse()

        for company in companies:
            attendance_date = (
                fields.Date.to_date(target_date)
                if target_date else self._get_auto_attendance_target_date(company)
            )
            for employee in self._get_auto_attendance_employees(company):
                day_start_utc, day_end_utc, _timezone = self._get_auto_attendance_day_bounds(employee, attendance_date)
                _check_in, check_out = self._get_auto_attendance_datetimes(employee, attendance_date)
                attendance = Attendance.search([
                    ("employee_id", "=", employee.id),
                    ("auto_generated_attendance", "=", True),
                    ("check_out", "=", False),
                    ("check_in", ">=", fields.Datetime.to_string(day_start_utc)),
                    ("check_in", "<", fields.Datetime.to_string(day_end_utc)),
                ], order="check_in desc, id desc", limit=1)
                if not attendance:
                    continue

                attendance.write({"check_out": fields.Datetime.to_string(check_out)})
                updated_attendances |= attendance

        return updated_attendances

    @api.model
    def cron_create_auto_management_attendance(self, target_date=False):
        return self.cron_create_auto_management_attendance_check_in(target_date=target_date)

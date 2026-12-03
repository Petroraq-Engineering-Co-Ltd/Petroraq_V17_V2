from datetime import date, datetime, timedelta

from odoo import Command
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestDailyAttendanceStatus(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.Attendance = cls.env["hr.attendance"]
        cls.calendar = cls.env["resource.calendar"].create({
            "name": "Riyadh Daily Status Calendar",
            "tz": "Asia/Riyadh",
            "company_id": cls.env.company.id,
            "attendance_ids": [Command.clear()],
        })
        cls.biometric_employee = cls.env["hr.employee"].create({
            "name": "Daily Status Biometric Employee",
            "identification_id": "DAILY-STATUS-001",
            "company_id": cls.env.company.id,
            "resource_calendar_id": cls.calendar.id,
            "compute_attendance": True,
        })

    def test_sentinel_checkout_stays_missing_or_absent_until_real_checkout(self):
        check_in = datetime(2026, 6, 1, 5, 30, 0)  # 08:30 Asia/Riyadh
        attendance = self.Attendance.sudo().with_context(
            attendance_policy_source="biometric",
        ).create({
            "employee_id": self.biometric_employee.id,
            "check_in": check_in,
        })

        attendance.sudo().with_context(
            attendance_policy_source="biometric",
            allow_late_attendance=True,
        ).write({"check_out": check_in})

        # Same local day: sentinel check_out == check_in is still missing_punch.
        attendance._refresh_daily_attendance_status(now=datetime(2026, 6, 1, 18, 0, 0))
        self.assertEqual(attendance.attendance_day_status, "missing_punch")

        # After local midnight: sentinel check_out == check_in becomes absent.
        attendance._refresh_daily_attendance_status(now=datetime(2026, 6, 1, 21, 5, 0))
        self.assertEqual(attendance.attendance_day_status, "absent")
        self.assertEqual(
            attendance.attendance_status_reason,
            "The missing daily punch was not resolved before midnight.",
        )

        # Real checkout > check_in recovers status to normal even days later.
        attendance.sudo().with_context(
            attendance_policy_source="biometric",
            allow_late_attendance=True,
        ).write({"check_out": check_in + timedelta(hours=9)})
        self.assertEqual(attendance.attendance_day_status, "normal")
        self.assertFalse(attendance.attendance_status_reason)

    def test_finalize_cron_recovers_missing_punch_absent_with_valid_checkout_only(self):
        check_in = datetime(2026, 6, 2, 5, 30, 0)
        # Case 1: Completed attendance still stuck as missing-punch absent.
        recoverable = self.Attendance.sudo().with_context(
            attendance_policy_source="biometric",
        ).create({
            "employee_id": self.biometric_employee.id,
            "check_in": check_in,
            "check_out": check_in + timedelta(hours=9),
        })
        recoverable.with_context(skip_daily_attendance_status=True).write({
            "attendance_day_status": "absent",
            "attendance_status_reason": "The missing daily punch was not resolved before midnight.",
        })

        # Case 2: Genuine missing punch with stale worked_hours from legacy SQL.
        genuine_sentinel = self.Attendance.sudo().with_context(
            attendance_policy_source="biometric",
        ).create({
            "employee_id": self.biometric_employee.id,
            "check_in": datetime(2026, 6, 3, 5, 30, 0),
            "check_out": datetime(2026, 6, 3, 5, 30, 0),
        })
        self.env.cr.execute(
            """
            UPDATE hr_attendance
               SET worked_hours = 8.5,
                   attendance_day_status = 'absent',
                   attendance_status_reason = 'The missing daily punch was not resolved before midnight.'
             WHERE id = %s
            """,
            [genuine_sentinel.id],
        )
        genuine_sentinel.invalidate_recordset()

        # Case 3: Late check-in (> 09:00:00 Asia/Riyadh) must stay absent even with valid checkout.
        late_att = self.Attendance.sudo().with_context(
            attendance_policy_source="biometric",
        ).create({
            "employee_id": self.biometric_employee.id,
            "check_in": datetime(2026, 6, 4, 6, 15, 0),  # 09:15 Asia/Riyadh
            "check_out": datetime(2026, 6, 4, 15, 15, 0),
        })
        self.assertEqual(late_att.attendance_day_status, "absent")

        # Case 4: Unrelated absent reason (e.g. task-list absence) must NOT be cleared.
        task_absent = self.Attendance.sudo().with_context(
            attendance_policy_source="biometric",
        ).create({
            "employee_id": self.biometric_employee.id,
            "check_in": datetime(2026, 6, 7, 5, 30, 0),
            "check_out": datetime(2026, 6, 7, 14, 30, 0),
        })
        task_absent.with_context(skip_daily_attendance_status=True).write({
            "attendance_day_status": "absent",
            "attendance_status_reason": "No task list was submitted for this working day before midnight.",
        })

        # Case 5: Legacy historical 09:00:00 absent record must stay untouched (forward-only).
        legacy_nine_absent = self.Attendance.sudo().with_context(
            attendance_policy_source="biometric",
        ).create({
            "employee_id": self.biometric_employee.id,
            "check_in": datetime(2026, 6, 8, 6, 0, 0),  # 09:00:00 Asia/Riyadh
            "check_out": datetime(2026, 6, 8, 15, 0, 0),
        })
        legacy_nine_absent.with_context(skip_daily_attendance_status=True).write({
            "attendance_day_status": "absent",
            "attendance_status_reason": "Check-in was at or after 09:00:00.",
        })

        self.Attendance.cron_finalize_daily_attendance_statuses()

        recoverable.invalidate_recordset()
        genuine_sentinel.invalidate_recordset()
        late_att.invalidate_recordset()
        task_absent.invalidate_recordset()
        legacy_nine_absent.invalidate_recordset()

        self.assertEqual(recoverable.attendance_day_status, "normal")
        self.assertFalse(recoverable.attendance_status_reason)

        self.assertEqual(genuine_sentinel.worked_hours, 0.0)
        self.assertEqual(genuine_sentinel.attendance_day_status, "absent")

        self.assertEqual(late_att.attendance_day_status, "absent")

        self.assertEqual(task_absent.attendance_day_status, "absent")
        self.assertEqual(
            task_absent.attendance_status_reason,
            "No task list was submitted for this working day before midnight.",
        )

        self.assertEqual(legacy_nine_absent.attendance_day_status, "absent")
        self.assertEqual(
            legacy_nine_absent.attendance_status_reason,
            "Check-in was at or after 09:00:00.",
        )

    def test_late_cutoff_exact_second_boundary_on_attendance(self):
        """08:59:59 and 09:00:00 local are present; 09:00:01+ local are absent."""
        cases = [
            # (local day, UTC check_in, expected status, expected reason)
            (datetime(2026, 6, 9, 5, 59, 59), "normal", False),   # 08:59:59 Asia/Riyadh
            (datetime(2026, 6, 10, 6, 0, 0), "normal", False),    # 09:00:00 Asia/Riyadh
            (datetime(2026, 6, 11, 6, 0, 1), "absent", "Check-in was after 09:00:00."),   # 09:00:01 Asia/Riyadh
            (datetime(2026, 6, 14, 6, 0, 59), "absent", "Check-in was after 09:00:00."),  # 09:00:59 Asia/Riyadh
        ]
        for check_in, expected_status, expected_reason in cases:
            att = self.Attendance.sudo().with_context(
                attendance_policy_source="biometric",
            ).create({
                "employee_id": self.biometric_employee.id,
                "check_in": check_in,
                "check_out": check_in + timedelta(hours=9),
            })
            self.assertEqual(att.attendance_day_status, expected_status, f"Failed for {check_in}")
            if expected_reason:
                self.assertEqual(att.attendance_status_reason, expected_reason)
            else:
                self.assertFalse(att.attendance_status_reason)

    def test_late_cutoff_exact_second_boundary_on_attendance_sheet(self):
        """Sheet cutoff distinguishes 09:00:00 (present) from 09:00:01-09:00:59 (absent)."""
        policy = self.env["hr.attendance.policy"].create({
            "name": "Cutoff Boundary Policy",
            **{
                field: self.env[model].create({"name": f"Boundary {field}"}).id
                for field, model in (
                    ("late_rule_id", "hr.late.rule"),
                    ("early_rule_id", "hr.early.rule"),
                    ("absence_rule_id", "hr.absence.rule"),
                    ("diff_rule_id", "hr.diff.rule"),
                )
            },
        })
        # Create biometric attendances on 5 consecutive working days in Asia/Riyadh (UTC+3).
        day_specs = [
            (date(2026, 6, 15), datetime(2026, 6, 15, 5, 59, 59), 8 + 59 / 60.0, False),  # 08:59:59 -> present
            (date(2026, 6, 16), datetime(2026, 6, 16, 6, 0, 0), 9.0, False),              # 09:00:00 -> present
            (date(2026, 6, 17), datetime(2026, 6, 17, 6, 0, 1), 9.0, True),               # 09:00:01 -> absent
            (date(2026, 6, 18), datetime(2026, 6, 18, 6, 0, 59), 9.0, True),              # 09:00:59 -> absent
            (date(2026, 6, 21), datetime(2026, 6, 21, 6, 1, 0), 9 + 1 / 60.0, True),      # 09:01:00 -> absent
        ]
        line_vals = []
        for local_day, utc_in, ac_sign_in_float, _expect_absent in day_specs:
            self.Attendance.sudo().with_context(
                attendance_policy_source="biometric",
            ).create({
                "employee_id": self.biometric_employee.id,
                "check_in": utc_in,
                "check_out": utc_in + timedelta(hours=9),
            })
            line_vals.append(Command.create({
                "date": local_day,
                "day": str(local_day.weekday()),
                "pl_sign_in": 8.0,
                "pl_sign_out": 17.0,
                "ac_sign_in": ac_sign_in_float,
                "ac_sign_out": ac_sign_in_float + 9.0,
                "worked_hours": 9.0,
                "late_in": 0.0,
                "early_check_out": 0.5,
                "overtime": 0.5,
            }))
        # Also include a predictive projected line at ac_sign_in == 9.0 with no punch -> stays present.
        projected_day = date(2026, 6, 22)
        line_vals.append(Command.create({
            "date": projected_day,
            "day": str(projected_day.weekday()),
            "pl_sign_in": 9.0,
            "pl_sign_out": 18.0,
            "ac_sign_in": 9.0,
            "ac_sign_out": 18.0,
            "worked_hours": 9.0,
        }))

        sheet = self.env["attendance.sheet"].create({
            "employee_id": self.biometric_employee.id,
            "date_from": date(2026, 6, 15),
            "date_to": date(2026, 6, 22),
            "att_policy_id": policy.id,
            "line_ids": line_vals,
        })
        sheet._mark_late_checkins_as_absent()

        lines_by_date = {line.date: line for line in sheet.line_ids}
        for local_day, _utc_in, _ac_float, expect_absent in day_specs:
            line = lines_by_date[local_day]
            if expect_absent:
                self.assertEqual(line.status, "ab", f"Expected absent on {local_day}")
                self.assertEqual(line.late_in, 0.0)
                self.assertEqual(line.early_check_out, 0.0)
                self.assertEqual(line.overtime, 0.0)
            else:
                self.assertNotEqual(line.status, "ab", f"Expected present on {local_day}")

        self.assertNotEqual(lines_by_date[projected_day].status, "ab")


@tagged("post_install", "-at_install")
class TestScheduledOffDay(TransactionCase):
    """Attendance on the off days of the assigned work schedule."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["ir.config_parameter"].sudo().set_param(
            "pr_task_attendance.enforce_from", "2026-09-14",
        )
        cls.saturday = date(2026, 9, 19)
        # 10:30 to 15:00 Asia/Riyadh on Saturday 2026-09-19.
        cls.late_in = datetime(2026, 9, 19, 7, 30)
        cls.late_out = datetime(2026, 9, 19, 12, 0)
        cls.calendar = cls._create_calendar("Sunday-Thursday", (6, 0, 1, 2, 3))
        cls.employee = cls._create_employee("Non-ETM Off Saturday", cls.calendar)

    @classmethod
    def _create_calendar(cls, name, weekdays):
        return cls.env["resource.calendar"].create({
            "name": name,
            "tz": "Asia/Riyadh",
            "company_id": cls.env.company.id,
            "attendance_ids": [Command.clear()] + [
                Command.create({
                    "name": f"Day {weekday}",
                    "dayofweek": str(weekday),
                    "day_period": "morning",
                    "hour_from": 8.0,
                    "hour_to": 17.0,
                })
                for weekday in weekdays
            ],
        })

    @classmethod
    def _create_employee(cls, name, calendar, **values):
        return cls.env["hr.employee"].create({
            "name": name,
            "identification_id": name,
            "company_id": cls.env.company.id,
            "resource_calendar_id": calendar.id,
            "compute_attendance": True,
            "tz": "Asia/Riyadh",
            **values,
        })

    def _punch(self, employee, check_in, check_out=False):
        return self.env["hr.attendance"].sudo().with_context(
            attendance_policy_source="biometric",
        ).create({
            "employee_id": employee.id,
            "check_in": check_in,
            "check_out": check_out,
        })

    def _create_sheet(self, employee, **line_values):
        policy = self.env["hr.attendance.policy"].create({
            "name": "Off Day Policy",
            **{
                field: self.env[model].create({"name": f"Off Day {field}"}).id
                for field, model in (
                    ("late_rule_id", "hr.late.rule"),
                    ("early_rule_id", "hr.early.rule"),
                    ("absence_rule_id", "hr.absence.rule"),
                    ("diff_rule_id", "hr.diff.rule"),
                )
            },
        })
        return self.env["attendance.sheet"].create({
            "employee_id": employee.id,
            "date_from": self.saturday,
            "date_to": self.saturday,
            "att_policy_id": policy.id,
            "line_ids": [Command.create({
                "date": self.saturday,
                "day": "5",
                "ac_sign_in": 10.5,
                "ac_sign_out": 15.0,
                "worked_hours": 4.5,
                **line_values,
            })],
        })

    def test_late_punch_on_off_day_is_not_absent(self):
        attendance = self._punch(self.employee, self.late_in, self.late_out)
        self.assertEqual(attendance.attendance_day_status, "normal")
        self.assertFalse(attendance.attendance_status_reason)

    def test_open_punch_on_off_day_is_not_absent_after_midnight(self):
        attendance = self._punch(self.employee, self.late_in)
        attendance._refresh_daily_attendance_status(now=datetime(2026, 9, 20, 9, 0))
        self.assertEqual(attendance.attendance_day_status, "normal")

    def test_cutoff_still_applies_on_scheduled_working_days(self):
        sunday = self._punch(
            self.employee, datetime(2026, 9, 20, 7, 30), datetime(2026, 9, 20, 15, 0),
        )
        self.assertEqual(sunday.attendance_day_status, "absent")
        worker = self._create_employee(
            "Non-ETM Working Saturday",
            self._create_calendar("Saturday-Thursday", (5, 6, 0, 1, 2, 3)),
        )
        saturday = self._punch(worker, self.late_in, self.late_out)
        self.assertEqual(saturday.attendance_day_status, "absent")

    def test_etm_employee_keeps_the_etm_saturday_rule(self):
        participant = self._create_employee(
            "ETM Participant", self.calendar, etm_attendance_policy_enabled=True,
        )
        # Fewer than 40 approved hours: Saturday is a working day.
        attendance = self._punch(participant, self.late_in, self.late_out)
        self.assertEqual(attendance.attendance_day_status, "absent")

    def test_friday_off_applies_to_etm_and_non_etm_employees(self):
        participant = self._create_employee(
            "ETM Friday", self.calendar, etm_attendance_policy_enabled=True,
        )
        # 10:30 to 15:00 Asia/Riyadh on Friday 2026-09-18.
        friday_in = datetime(2026, 9, 18, 7, 30)
        for employee in (participant, self.employee):
            attendance = self._punch(employee, friday_in, datetime(2026, 9, 18, 12, 0))
            self.assertEqual(attendance.attendance_day_status, "normal")
            attendance.write({
                "attendance_day_status": "absent",
                "attendance_status_reason": "Check-in was after 09:00:00.",
            })
            self.assertEqual(
                self.env["hr.attendance"]._repair_scheduled_off_day_statuses(
                    employee_ids=employee.ids,
                ), 1,
            )
            self.assertEqual(attendance.attendance_day_status, "normal")

    def test_etm_open_friday_punch_is_not_absent_after_midnight(self):
        participant = self._create_employee(
            "ETM Open Friday", self.calendar, etm_attendance_policy_enabled=True,
        )
        attendance = self._punch(participant, datetime(2026, 9, 18, 7, 30))
        attendance._refresh_daily_attendance_status(now=datetime(2026, 9, 19, 9, 0))
        self.assertEqual(attendance.attendance_day_status, "normal")

    def test_etm_scheduled_friday_keeps_the_cutoff(self):
        participant = self._create_employee(
            "ETM Working Friday",
            self._create_calendar("Monday-Friday", (0, 1, 2, 3, 4)),
            etm_attendance_policy_enabled=True,
        )
        attendance = self._punch(
            participant, datetime(2026, 9, 18, 7, 30), datetime(2026, 9, 18, 12, 0),
        )
        self.assertEqual(attendance.attendance_day_status, "absent")

    def test_etm_sheet_keeps_friday_as_weekend(self):
        participant = self._create_employee(
            "ETM Friday Sheet", self.calendar, etm_attendance_policy_enabled=True,
        )
        sheet = self._create_sheet(
            participant, date=date(2026, 9, 18), day="4", status="ab",
        )
        sheet._mark_late_checkins_as_absent()
        self.assertEqual(sheet.line_ids.status, "weekend")

    def test_off_day_follows_local_date(self):
        # 2026-09-19 22:30 UTC is already Sunday 01:30 in Riyadh, a working day.
        attendance = self._punch(self.employee, datetime(2026, 9, 19, 22, 30))
        attendance._refresh_daily_attendance_status(now=datetime(2026, 9, 21, 9, 0))
        self.assertEqual(attendance.attendance_day_status, "absent")

    def test_two_weeks_calendar_and_line_validity(self):
        self.assertTrue(self.employee._is_scheduled_off_day(self.saturday))
        line = self.env["resource.calendar.attendance"].create({
            "name": "Temporary Saturday",
            "calendar_id": self.calendar.id,
            "dayofweek": "5",
            "day_period": "morning",
            "hour_from": 8.0,
            "hour_to": 17.0,
            "date_to": date(2026, 9, 12),
        })
        self.assertFalse(self.employee._is_scheduled_off_day(date(2026, 9, 12)))
        self.assertTrue(self.employee._is_scheduled_off_day(self.saturday))

        line.date_to = False
        self.calendar.two_weeks_calendar = True
        this_week = line.get_week_type(self.saturday)
        self.calendar.attendance_ids.write({"week_type": str(this_week)})
        self.assertFalse(self.employee._is_scheduled_off_day(self.saturday))
        self.assertTrue(
            self.employee._is_scheduled_off_day(self.saturday + timedelta(days=7))
        )

    def test_repair_only_clears_off_day_penalties(self):
        off_day = self._punch(self.employee, self.late_in, self.late_out)
        task_absence = self._punch(
            self.employee, datetime(2026, 9, 26, 7, 30), datetime(2026, 9, 26, 12, 0),
        )
        working_day = self._punch(
            self.employee, datetime(2026, 9, 20, 7, 30), datetime(2026, 9, 20, 15, 0),
        )
        off_day.write({
            "attendance_day_status": "absent",
            "attendance_status_reason": "Check-in was after 09:00:00.",
        })
        task_absence.write({
            "attendance_day_status": "absent",
            "attendance_status_reason": "No task list was submitted.",
        })
        count = self.env["hr.attendance"]._repair_scheduled_off_day_statuses(
            employee_ids=self.employee.ids,
        )
        self.assertEqual(count, 1)
        self.assertEqual(off_day.attendance_day_status, "normal")
        self.assertEqual(task_absence.attendance_day_status, "absent")
        self.assertEqual(working_day.attendance_day_status, "absent")

    def test_sheet_keeps_off_day_as_weekend(self):
        self._punch(self.employee, self.late_in, self.late_out)
        for stale_status in (False, "ab", "weekend"):
            sheet = self._create_sheet(
                self.employee, status=stale_status, overtime=4.5, act_overtime=4.5,
            )
            sheet._mark_late_checkins_as_absent()
            self.assertEqual(sheet.line_ids.status, "weekend")
            self.assertEqual(sheet.line_ids.overtime, 4.5)
            sheet.unlink()

    def test_late_absent_cutoff_uses_employee_working_schedule(self):
        late_calendar = self.env["resource.calendar"].create({
            "name": "Late Shift 10:00 - 19:00",
            "tz": "Asia/Riyadh",
            "attendance_ids": [Command.clear()] + [
                Command.create({
                    "name": str(day),
                    "dayofweek": str(day),
                    "day_period": "morning",
                    "hour_from": 10.0,
                    "hour_to": 19.0,
                })
                for day in (6, 0, 1, 2, 3)
            ],
        })
        self.employee.resource_calendar_id = late_calendar
        # 11:00:00 Riyadh (08:00:00 UTC) is within 10:00 + 1h -> normal;
        # 11:00:01 Riyadh (08:00:01 UTC) -> absent ("Check-in was after 11:00:00.")
        ontime = self._punch(
            self.employee,
            datetime(2026, 9, 20, 8, 0, 0),
            datetime(2026, 9, 20, 17, 0, 0),
        )
        late = self._punch(
            self.employee,
            datetime(2026, 9, 21, 8, 0, 1),
            datetime(2026, 9, 21, 17, 0, 0),
        )
        self.assertEqual(ontime.attendance_day_status, "normal")
        self.assertFalse(ontime.attendance_status_reason)
        self.assertEqual(late.attendance_day_status, "absent")
        self.assertEqual(late.attendance_status_reason, "Check-in was after 11:00:00.")

        sheet = self.env["attendance.sheet"].create({
            "employee_id": self.employee.id,
            "company_id": self.employee.company_id.id,
            "att_policy_id": self.policy.id,
            "date_from": date(2026, 9, 20),
            "date_to": date(2026, 9, 21),
            "line_ids": [
                Command.create({
                    "date": date(2026, 9, 20),
                    "pl_sign_in": 10.0,
                    "pl_sign_out": 19.0,
                    "ac_sign_in": 11.0,
                    "ac_sign_out": 20.0,
                    "status": "normal",
                }),
                Command.create({
                    "date": date(2026, 9, 21),
                    "pl_sign_in": 10.0,
                    "pl_sign_out": 19.0,
                    "ac_sign_in": 11.0,
                    "ac_sign_out": 20.0,
                    "status": "normal",
                }),
            ],
        })
        sheet._mark_late_checkins_as_absent()
        statuses = {line.date: line.status for line in sheet.line_ids}
        self.assertEqual(statuses[date(2026, 9, 20)], "normal")
        self.assertEqual(statuses[date(2026, 9, 21)], "ab")

    def test_disable_one_hour_relaxation_removes_flex_window(self):
        strict_calendar = self.env["resource.calendar"].create({
            "name": "Strict Shift 08:00 - 17:00",
            "tz": "Asia/Riyadh",
            "allow_one_hour_relaxation": False,
            "attendance_ids": [Command.clear()] + [
                Command.create({
                    "name": str(day),
                    "dayofweek": str(day),
                    "day_period": "morning",
                    "hour_from": 8.0,
                    "hour_to": 17.0,
                })
                for day in (6, 0, 1, 2, 3)
            ],
        })
        self.employee.resource_calendar_id = strict_calendar
        # 08:00:00 Riyadh (05:00:00 UTC) -> normal; 08:00:01 Riyadh (05:00:01 UTC) -> absent
        ontime = self._punch(
            self.employee,
            datetime(2026, 9, 22, 5, 0, 0),
            datetime(2026, 9, 22, 14, 0, 0),
        )
        late = self._punch(
            self.employee,
            datetime(2026, 9, 23, 5, 0, 1),
            datetime(2026, 9, 23, 14, 0, 0),
        )
        self.assertEqual(ontime.attendance_day_status, "normal")
        self.assertEqual(late.attendance_day_status, "absent")
        self.assertEqual(late.attendance_status_reason, "Check-in was after 08:00:00.")

        sheet = self.env["attendance.sheet"].create({
            "employee_id": self.employee.id,
            "company_id": self.employee.company_id.id,
            "att_policy_id": self.policy.id,
            "date_from": date(2026, 9, 22),
            "date_to": date(2026, 9, 23),
            "line_ids": [
                Command.create({
                    "date": date(2026, 9, 22),
                    "pl_sign_in": 8.0,
                    "pl_sign_out": 17.0,
                    "ac_sign_in": 8.0,
                    "ac_sign_out": 17.0,
                    "status": "normal",
                }),
                Command.create({
                    "date": date(2026, 9, 23),
                    "pl_sign_in": 8.0,
                    "pl_sign_out": 17.0,
                    "ac_sign_in": 8.25,
                    "ac_sign_out": 17.25,
                    "status": "normal",
                }),
            ],
        })
        sheet.calculate_att_data()
        late_line = sheet.line_ids.filtered(lambda l: l.date == date(2026, 9, 23))
        self.assertAlmostEqual(late_line.late_in, 0.25, places=2)
        sheet._mark_late_checkins_as_absent()
        self.assertEqual(late_line.status, "ab")

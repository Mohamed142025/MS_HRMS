from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.utils import get_datetime

from ms_hrms import checkin_guard, permission_attendance, permission_cleanup, permissions
from ms_hrms.custom_hrms.doctype.attendance_penalty_processing.test_attendance_penalty_processing import (
	DAY,
	AttendancePenaltyTestCase,
)
from ms_hrms.custom_hrms.doctype.permission_request.permission_request import PermissionRequest
from ms_hrms.shift_attendance import PermissionAwareShiftType

# The shift is 09:00-17:00; check-in may begin an hour before it.
NEXT_DAY = "2026-11-02"


def at(time, day=DAY):
	return datetime.fromisoformat(f"{day} {time}")


class PermissionTestCase(AttendancePenaltyTestCase):
	"""On the penalties' test data: a policy deducting an hour for each time after 15
	minutes' grace, on a 2400 base (10 an hour)."""

	def make_master_data(self):
		super().make_master_data()
		frappe.db.set_value(
			"Shift Type",
			self.shift,
			{
				"begin_check_in_before_shift_start_time": 60,
				"allow_check_out_after_shift_end_time": 60,
				"determine_check_in_and_check_out": "Strictly based on Log Type in Employee Checkin",
				"working_hours_calculation_based_on": "First Check-in and Last Check-out",
				"working_hours_threshold_for_absent": 4,
				"working_hours_threshold_for_half_day": 6.5,
				"enable_auto_attendance": 1,
				"process_attendance_after": "2026-01-01",
				"last_sync_of_checkin": "2027-12-31 00:00:00",
				"enable_late_entry_marking": 1,
				"enable_early_exit_marking": 1,
				"late_entry_grace_period": 15,
				"early_exit_grace_period": 15,
			},
		)
		self.employee = self.add_employee()

	def permit(self, kind, start, end, day=DAY, status="Approved", employee=None):
		return self.add(
			"Permission Request",
			employee=employee or self.employee,
			permission_date=day,
			permission_type=kind,
			from_time=start,
			to_time=end,
			status=status,
			docstatus=0,
		)

	def punches(self, *times, day=DAY, employee=None, **values):
		"""IN and OUT in turn, as the app makes them."""
		for index, time in enumerate(times):
			self.add_checkin(employee or self.employee, "IN" if index % 2 == 0 else "OUT", time, day, **values)

	def penalties(self, in_time, out_time, *times):
		self.add_attendance(self.employee, in_time=in_time, out_time=out_time)
		if times:
			self.punches(*times)
		return [
			(row["penalty_type"], row["actual_minutes"], row["grace_period"], row["deduction_type"])
			for row in self.calculate(self.employee)
		]


class UnitTestPermissionPenalties(PermissionTestCase):
	def test_late_arrival_within_the_permission(self):
		self.permit("Late Arrival", "09:00:00", "11:00:00")
		self.assertEqual(self.penalties("10:30:00", "17:00:00"), [])

	def test_late_after_the_permission_has_no_grace(self):
		self.permit("Late Arrival", "09:00:00", "11:00:00")
		self.assertEqual(self.penalties("11:10:00", "17:00:00"), [("Late Entry", 10, 0, "Hour")])

	def test_the_tier_goes_by_the_minutes_after_the_permission(self):
		rule = {"enabled": 1, "occurrence_number": 0}
		policy = self.add_policy(
			tiers_from_shift_start=1,
			entry_rules=[
				{**rule, "max_late_minutes": 30, "deduction_type": "Hour", "deduction_value": 1},
				{**rule, "max_late_minutes": 0, "deduction_type": "Full Day", "deduction_value": 1},
			],
		)
		self.permit("Late Arrival", "09:00:00", "11:00:00")
		self.add_attendance(self.employee, in_time="11:30:00")
		(row,) = self.calculate(self.employee, policy)
		# 30 minutes, not the 150 from the shift's start.
		self.assertEqual((row["actual_minutes"], row["deduction_type"], row["deduction_amount"]), (30, "Hour", 10))
		self.assertIn("After permission", row["remarks"])

	def test_early_leave(self):
		self.permit("Early Leave", "15:00:00", "17:00:00")
		self.assertEqual(self.penalties("09:00:00", "14:30:00"), [("Early Exit", 30, 0, "Hour")])
		self.assertEqual(self.penalties("09:00:00", "15:00:00"), [("Early Exit", 30, 0, "Hour")])

	def during_work(self, *times):
		self.permit("During Working Hours", "12:00:00", "13:00:00")
		return self.penalties(times[0], times[-1], *times)

	def test_back_on_time(self):
		self.assertEqual(self.during_work("09:00:00", "12:00:00", "13:00:00", "17:00:00"), [])

	def test_late_return(self):
		self.assertEqual(
			self.during_work("09:00:00", "12:00:00", "13:05:00", "17:00:00"), [("Late Return", 5, 0, "Hour")]
		)

	def test_late_return_counts_every_minute(self):
		self.assertEqual(
			self.during_work("09:00:00", "12:00:00", "13:40:00", "17:00:00"), [("Late Return", 40, 0, "Hour")]
		)

	def test_leaving_before_the_permission(self):
		self.assertEqual(
			self.during_work("09:00:00", "11:30:00", "13:00:00", "17:00:00"), [("Early Exit", 30, 0, "Hour")]
		)

	def test_no_check_in_to_come_back(self):
		self.permit("During Working Hours", "12:00:00", "13:00:00")
		self.add_attendance(self.employee, in_time="09:00:00", out_time="17:00:00")
		self.add_checkin(self.employee, "IN", "09:00:00")
		self.add_checkin(self.employee, "OUT", "12:00:00")
		self.add_checkin(self.employee, "OUT", "17:00:00")
		(row,) = self.calculate(self.employee)
		self.assertEqual(
			(row["penalty_type"], row["actual_minutes"], row["review_required"], row["deduction_type"]),
			("Late Return", 240, 1, "Review Required"),
		)
		self.assertIn("No check-in to come back", row["remarks"])

	def test_hr_decides_a_day_with_no_check_in_to_come_back(self):
		self.permit("During Working Hours", "12:00:00", "13:00:00")
		self.add_attendance(self.employee, in_time="09:00:00", out_time="17:00:00")
		for kind, time in (("IN", "09:00:00"), ("OUT", "12:00:00"), ("OUT", "17:00:00")):
			self.add_checkin(self.employee, kind, time)
		doc = self.make_processing(self.employee)
		self.assert_refused("Resolve all Review Required", self.submit, doc)
		# HR finds the employee came back on time: no deduction.
		doc = frappe.get_doc(doc.doctype, doc.name)
		doc.details[0].update({"deduction_type": "No Deduction", "deduction_value": 0, "deduction_amount": 0})
		doc.save()
		self.submit(doc)
		self.assertEqual((doc.docstatus, doc.grand_total, self.get_salaries(doc)), (1, 0, []))

	def test_no_check_out_for_the_permission(self):
		self.assertEqual(self.during_work("09:00:00", "17:00:00"), [])

	def test_without_a_permission_as_before(self):
		self.permit("Late Arrival", "09:00:00", "11:00:00", status="Pending Approval")
		self.assertEqual(self.penalties("09:10:00", "17:00:00")[0][:3], ("Late Entry", 10, 15))

	def test_check_ins_a_permission_made_are_not_the_employee_s(self):
		# Marked before: its time was the permission's IN at 9:00; the employee came at 11:19.
		self.permit("Late Arrival", "09:00:00", "11:00:00")
		self.add_attendance(self.employee, in_time="09:00:00", out_time="17:00:00")
		self.add_checkin(self.employee, "IN", "09:00:00", custom_permission_request="P")
		self.add_checkin(self.employee, "IN", "11:19:00")
		self.add_checkin(self.employee, "OUT", "17:00:00")
		self.assertEqual([(row["penalty_type"], row["actual_minutes"]) for row in self.calculate(self.employee)], [("Late Entry", 19)])

	def test_a_permission_decided_after_get_attendance(self):
		name = self.permit("Late Arrival", "09:00:00", "11:00:00", status="Pending Approval")
		self.add_attendance(self.employee, in_time="11:30:00")
		doc = self.make_processing(self.employee)
		self.assertIn(name, str(frappe.local.message_log))
		self.assertEqual(doc.details[0].actual_minutes, 150)
		frappe.db.set_value("Permission Request", name, "status", "Approved")
		self.assert_refused("Get Attendance again", self.submit, frappe.get_doc(doc.doctype, doc.name))
		doc = self.make_processing(self.employee)
		self.assertEqual(doc.details[0].actual_minutes, 30)
		self.submit(doc)


class UnitTestPermissionAttendance(PermissionTestCase):
	def get_attendance(self, *times):
		logs = [
			frappe._dict(
				name=None, employee=self.employee, log_type=kind, time=at(time),
				shift_start=at("09:00:00"), shift_end=at("17:00:00"),
			)  # fmt: skip
			for time, kind in times
		]
		shift = frappe.get_doc("Shift Type", self.shift)
		self.assertIsInstance(shift, PermissionAwareShiftType)
		status, hours, late, early, _in, _out = shift.get_attendance(logs, 4, 6.5)
		return status, round(hours, 2), late, early

	def test_a_permission_s_time_counts_for_the_status(self):
		self.permit("Late Arrival", "09:00:00", "11:00:00")
		# 6 hours: a half day without it.
		self.assertEqual(self.get_attendance(("11:00:00", "IN"), ("17:00:00", "OUT")), ("Present", 6, False, False))
		# 4:20 worked and the permission's 2 hours: 6:20, below the half day's 6:30.
		self.assertEqual(self.get_attendance(("12:40:00", "IN"), ("17:00:00", "OUT"))[0::2], ("Half Day", True))

	def test_only_within_the_permission(self):
		self.permit("Late Arrival", "09:00:00", "10:00:00")
		# 5:20 worked and 1 hour of permission, not the 2:40 late.
		self.assertEqual(self.get_attendance(("11:40:00", "IN"), ("17:00:00", "OUT"))[:2], ("Half Day", 5.33))

	def test_time_away_is_not_worked(self):
		self.permit("During Working Hours", "12:00:00", "13:00:00")
		self.assertEqual(
			self.get_attendance(("09:00:00", "IN"), ("12:00:00", "OUT"), ("13:30:00", "IN"), ("17:00:00", "OUT"))[:2],
			("Present", 6.5),
		)

	def test_without_a_permission_as_before(self):
		self.assertEqual(self.get_attendance(("11:00:00", "IN"), ("17:00:00", "OUT")), ("Half Day", 6, True, False))

	def mark(self):
		start = at("09:00:00")
		for name in frappe.get_all("Employee Checkin", {"employee": self.employee}, pluck="name"):
			frappe.db.set_value(
				"Employee Checkin", name,
				{"shift": self.shift, "shift_start": start, "shift_end": at("17:00:00"),
				 "shift_actual_start": at("08:00:00"), "shift_actual_end": at("18:00:00")},
			)  # fmt: skip
		return permission_attendance.mark(self.employee, self.shift, start)

	def attendance(self):
		return frappe.db.get_value(
			"Attendance", {"employee": self.employee, "attendance_date": DAY, "docstatus": 1},
			["name", "status", "working_hours", "late_entry"], as_dict=True,
		)  # fmt: skip

	def test_approved_after_attendance_was_marked(self):
		self.punches("11:00:00", "17:00:00")
		with patch.object(permission_attendance, "as_administrator"):
			self.assertTrue(self.mark())
		self.assertEqual((self.attendance().status, self.attendance().late_entry), ("Half Day", 1))
		request = frappe._dict(doctype="Permission Request", name=self.permit("Late Arrival", "09:00:00", "11:00:00"))
		request.update(employee=self.employee, permission_date=DAY)
		permission_attendance.recalculate(request, permission_attendance.shift_days_of(request))
		attendance = self.attendance()
		self.assertEqual((attendance.status, attendance.working_hours, attendance.late_entry), ("Present", 6, 0))

	def test_a_paid_day_is_not_changed(self):
		self.punches("11:00:00", "17:00:00")
		self.mark()
		before = self.attendance()
		self.add("Salary Slip", employee=self.employee, start_date="2026-10-26", end_date="2026-11-25", docstatus=1)
		request = frappe._dict(doctype="Permission Request", name=self.permit("Late Arrival", "09:00:00", "11:00:00"))
		request.update(employee=self.employee, permission_date=DAY)
		permission_attendance.recalculate(request, permission_attendance.shift_days_of(request))
		self.assertEqual(self.attendance(), before)
		self.assertIn("Salary Slip", str(frappe.local.message_log))


class UnitTestPermissionRules(PermissionTestCase):
	def request(self, kind, start, end):
		doc = frappe.new_doc("Permission Request")
		doc.update(
			{"employee": self.employee, "permission_date": DAY, "permission_type": kind,
			 "from_time": start, "to_time": end, "status": "Pending Approval"}
		)  # fmt: skip
		return doc

	def test_within_the_shift(self):
		for kind, start, end in (
			("Late Arrival", "09:00:00", "11:00:00"),
			("Early Leave", "15:00:00", "17:00:00"),
			("During Working Hours", "12:00:00", "13:00:00"),
		):
			self.request(kind, start, end).validate_within_shift()

	def test_outside_the_shift(self):
		for kind, start, end in (
			("During Working Hours", "01:00:00", "03:00:00"),
			("Late Arrival", "10:00:00", "11:00:00"),
			("Early Leave", "15:00:00", "16:00:00"),
			("During Working Hours", "16:00:00", "18:00:00"),
		):
			message = self.assert_refused("not within the", self.request(kind, start, end).validate_within_shift)
			self.assertIn("09:00", message)
			self.assertIn("17:00", message)

	def holiday_on(self, day, weekly_off):
		holidays = self.add(
			"Holiday List", holiday_list_name=frappe.generate_hash(length=8), from_date="2026-01-01", to_date="2026-12-31",
			holidays=[{"holiday_date": day, "description": "Off", "weekly_off": weekly_off}],
		)  # fmt: skip
		frappe.db.set_value("Shift Type", self.shift, "holiday_list", holidays)
		frappe.clear_document_cache("Shift Type", self.shift)

	def test_no_permission_on_a_holiday(self):
		for weekly_off in (1, 0):
			self.holiday_on(DAY, weekly_off)
			self.assert_refused(
				"is a holiday", self.request("During Working Hours", "12:00:00", "13:00:00").validate_within_shift
			)
		# The next day is a working day.
		request = self.request("During Working Hours", "12:00:00", "13:00:00")
		request.permission_date = NEXT_DAY
		request.validate_within_shift()

	def add_leave(self, **values):
		return self.add(
			"Leave Application",
			**{"employee": self.employee, "leave_type": "Casual Leave", "from_date": DAY, "to_date": DAY,
			   "status": "Approved", "docstatus": 1, **values},
		)  # fmt: skip

	def test_no_permission_on_a_day_of_leave(self):
		leave = self.add_leave(from_date="2026-10-31", to_date=NEXT_DAY)
		self.assert_refused("full-day leave", self.request("Late Arrival", "09:00:00", "11:00:00").validate_within_shift)
		# Not when the leave is not approved.
		frappe.db.set_value("Leave Application", leave, "status", "Rejected")
		self.request("Late Arrival", "09:00:00", "11:00:00").validate_within_shift()

	def test_a_permission_on_a_half_day_of_leave(self):
		self.add_leave(half_day=1, half_day_date=DAY)
		self.request("Early Leave", "15:00:00", "17:00:00").validate_within_shift()

	def test_no_permission_on_leave_attendance(self):
		self.add_attendance(self.employee, status="On Leave", in_time=None, out_time=None)
		self.assert_refused("full-day leave", self.request("Late Arrival", "09:00:00", "11:00:00").validate_within_shift)

	def test_no_shift(self):
		frappe.db.set_value("Employee", self.employee, "default_shift", None)
		self.assert_refused("has no shift", self.request("Late Arrival", "09:00:00", "11:00:00").validate_within_shift)

	def test_approving_makes_no_check_ins(self):
		self.assertFalse(hasattr(PermissionRequest, "create_employee_checkins"))

	def test_old_check_ins_stay_when_their_permission_is_cancelled(self):
		name = self.permit("Late Arrival", "09:00:00", "11:00:00")
		checkin = self.add_checkin(self.employee, "IN", "09:00:00", custom_permission_request=name)
		doc = frappe.get_doc("Permission Request", name)
		doc._doc_before_save = frappe.copy_doc(doc)
		doc._doc_before_save.status = "Approved"
		doc.status = "Cancelled"
		doc.run_method("on_update")
		self.assertTrue(frappe.db.exists("Employee Checkin", checkin))


class UnitTestPermissionCheckIns(PermissionTestCase):
	def next_at(self, time, day=DAY):
		return checkin_guard.next_log_type(self.employee, at(time, day))[0]

	def test_approved_before_arriving(self):
		self.add_checkin(self.employee, "IN", "09:00:00", custom_permission_request="P")
		self.assertEqual(self.next_at("11:19:00"), "IN")
		self.add_checkin(self.employee, "IN", "11:19:00")
		self.assertEqual(self.next_at("17:00:00"), "OUT")

	def test_a_permission_for_a_later_day(self):
		self.permit("Early Leave", "15:00:00", "17:00:00", day="2026-11-04")
		self.add_checkin(self.employee, "IN", "08:45:00")
		self.assertEqual(self.next_at("18:16:00"), "OUT")
		self.assertFalse(frappe.db.exists("Employee Checkin", {"employee": self.employee, "time": (">", at("09:00:00"))}))

	def test_an_early_check_in_before_the_window(self):
		self.add_checkin(self.employee, "IN", "06:50:00")
		self.assertEqual(self.next_at("17:00:00"), "OUT")
		self.assertEqual(self.next_at("06:55:00"), "OUT")

	def test_yesterday_s_forgotten_check_out(self):
		self.add_checkin(self.employee, "IN", "08:45:00", day="2026-10-31")
		self.assertEqual(self.next_at("08:30:00"), "IN")


class UnitTestPermissionCleanup(PermissionTestCase):
	def test_preview_and_apply(self):
		kept_day, old_day = DAY, "2026-11-20"
		request = self.permit("Late Arrival", "09:00:00", "11:00:00")
		for day in (kept_day, old_day, "2026-12-20"):
			self.add_checkin(self.employee, "IN", "09:00:00", day, custom_permission_request=request)
		self.add_checkin(self.employee, "IN", "11:00:00", old_day)
		self.add("Salary Slip", employee=self.employee, start_date=DAY, end_date=DAY, docstatus=1)
		with patch.object(frappe.db, "rollback"):
			report = permission_cleanup.preview("2026-11-01")
			self.assertEqual(
				sorted(str(day["date"]) for day in report["change"]), ["2026-11-20", "2026-12-20"]
			)
			self.assertEqual([str(day["date"]) for day in report["keep"]], [kept_day])
			self.assertIn("Salary Slip", report["keep"][0]["why"])
			self.assertEqual(frappe.db.count("Employee Checkin", {"employee": self.employee}), 4)
			self.assertRaises(frappe.ValidationError, permission_cleanup.apply, "2026-11-01")
			permission_cleanup.apply("2026-11-01", confirm=1)
		self.assertEqual(
			sorted(str(get_datetime(t)) for t in frappe.get_all("Employee Checkin", {"employee": self.employee}, pluck="time")),
			[f"{DAY} 09:00:00", f"{old_day} 11:00:00"],
		)


class UnitTestPermissionHours(PermissionTestCase):
	def balance(self):
		from ms_hrms.hours_balance import compute

		employee = frappe.db.get_value(
			"Employee", self.employee,
			["name", "employee_name", "department", "date_of_joining", "relieving_date", "default_shift"], as_dict=True,
		)  # fmt: skip
		return compute([employee], DAY, DAY)[self.employee]

	def test_a_permission_is_not_counted_twice(self):
		# Marked before: 8 hours from the permission's IN at 9:00, as on 14/11.
		self.add("Permission Request", employee=self.employee, permission_date=DAY, permission_type="Late Arrival",
			from_time="09:00:00", to_time="11:00:00", duration=7200, status="Approved")  # fmt: skip
		self.add_attendance(self.employee, in_time="09:00:00", out_time="17:00:00", working_hours=8)
		self.add_checkin(self.employee, "IN", "09:00:00", custom_permission_request="P")
		self.punches("11:00:00", "17:00:00")
		row = self.balance()
		self.assertEqual((row.official, row.permission, row.worked_in_shift, row.late, row.unexplained), (8, 2, 6, 0, 0))

	def test_late_after_the_permission(self):
		self.add("Permission Request", employee=self.employee, permission_date=DAY, permission_type="Late Arrival",
			from_time="09:00:00", to_time="11:00:00", duration=7200, status="Approved")  # fmt: skip
		self.add_attendance(self.employee, in_time="11:30:00", out_time="17:00:00", working_hours=5.5)
		self.punches("11:30:00", "17:00:00")
		row = self.balance()
		self.assertEqual((row.late, row.grace, row.unexplained), (0.5, 0, 0))

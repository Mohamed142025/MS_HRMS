"""Daily Shortfall penalty policies: the shift's hours less those from the check-in to the
check-out and approved permissions, with the policy's grace, tiers and multipliers on the
shortfall. On the penalties' test data: a 09:00-17:00 shift and a 2400 base (10 an hour)."""

import frappe

from ms_hrms.custom_hrms.doctype.attendance_penalty_policy.attendance_penalty_policy import AttendancePenaltyPolicy
from ms_hrms.test_permissions import PermissionTestCase

# 15 minutes' grace; within 30 minutes the shortfall itself, past them twice it, the tier
# by the whole shortfall.
RULE = {"enabled": 1, "occurrence_number": 0, "deduction_type": "Minutes × Multiplier"}
TIERS = [{**RULE, "max_late_minutes": 30, "deduction_value": 1}, {**RULE, "max_late_minutes": 0, "deduction_value": 2}]


class UnitTestDailyShortfall(PermissionTestCase):
	def make_master_data(self):
		super().make_master_data()
		self.policy = self.shortfall_policy()

	def shortfall_policy(self, **values):
		return self.add_policy(
			calculation_method="Daily Shortfall",
			tiers_from_shift_start=1,
			entry_rules=[dict(rule) for rule in TIERS],
			exit_rules=[dict(rule) for rule in TIERS],
			**values,
		)

	def day(self, in_time, out_time, policy=None, **values):
		self.add_attendance(self.employee, in_time=in_time, out_time=out_time, **values)
		return [
			(row["penalty_type"], row["actual_minutes"], row["deduction_type"], row["deduction_amount"])
			for row in self.calculate(self.employee, policy)
		]

	def test_the_meeting_s_table(self):
		cases = [
			(("09:30:00", "17:30:00"), []),  # 8 hours: nothing
			(("09:10:00", "17:00:00"), [("Daily Shortfall", 10, "No Deduction", 0)]),  # within grace
			(("09:20:00", "17:00:00"), [("Daily Shortfall", 20, "Minutes × Multiplier", 3.33)]),  # 20 minutes
			(("09:30:00", "17:00:00"), [("Daily Shortfall", 30, "Minutes × Multiplier", 5)]),  # 30 minutes
			(("09:40:00", "17:00:00"), [("Daily Shortfall", 40, "Minutes × Multiplier", 13.33)]),  # 80 minutes
			(("10:00:00", "17:00:00"), [("Daily Shortfall", 60, "Minutes × Multiplier", 20)]),  # 120 minutes
		]
		for times, expected in cases:
			with self.subTest(times=times):
				frappe.db.savepoint("shortfall_case")
				self.assertEqual(self.day(*times), expected)
				frappe.db.rollback(save_point="shortfall_case")

	def test_late_and_early_together(self):
		# Each within grace on its own; 20 minutes short in all.
		self.assertEqual(self.day("09:10:00", "16:50:00"), [("Daily Shortfall", 20, "Minutes × Multiplier", 3.33)])

	def test_arriving_early_makes_up_for_leaving_early(self):
		self.assertEqual(self.day("08:30:00", "16:30:00"), [])

	def test_the_remarks(self):
		self.add_attendance(self.employee, in_time="09:20:00", out_time="17:00:00")
		(row,) = self.calculate(self.employee)
		self.assertIn("Required 8:00, worked 7:40", row["remarks"])

	def test_a_permission_counts_as_worked(self):
		self.permit("Late Arrival", "09:00:00", "11:00:00")
		self.assertEqual(self.day("11:00:00", "17:00:00"), [])

	def test_past_the_permission(self):
		self.permit("Late Arrival", "09:00:00", "11:00:00")
		self.add_attendance(self.employee, in_time="11:30:00", out_time="17:00:00")
		(row,) = self.calculate(self.employee)
		self.assertEqual((row["penalty_type"], row["actual_minutes"], row["deduction_amount"]), ("Daily Shortfall", 30, 5))
		self.assertIn("Approved permissions 2:00", row["remarks"])

	def test_a_permission_s_time_worked_is_not_counted_twice(self):
		# Arrived at 10 on a 9-11 permission: the hour 9-10 is the permission's, 10-17 worked.
		self.permit("Late Arrival", "09:00:00", "11:00:00")
		self.assertEqual(self.day("10:00:00", "17:00:00"), [])

	def test_an_early_leave(self):
		self.permit("Early Leave", "15:00:00", "17:00:00")
		self.assertEqual(self.day("09:00:00", "14:30:00"), [("Daily Shortfall", 30, "Minutes × Multiplier", 5)])

	def test_time_away_within_the_day_is_worked(self):
		# From the check-in to the check-out, as decided.
		self.add_attendance(self.employee, in_time="09:00:00", out_time="17:00:00")
		self.punches("09:00:00", "12:00:00", "13:30:00", "17:00:00")
		self.assertEqual(self.calculate(self.employee), [])

	def test_after_the_latest_arrival(self):
		policy = self.shortfall_policy(latest_arrival_hours=1)
		self.add_attendance(self.employee, in_time="10:30:00", out_time="18:30:00")
		(row,) = self.calculate(self.employee, policy)
		# Late entry from the shift's start, its tier by all 90 minutes: twice them.
		self.assertEqual((row["penalty_type"], row["actual_minutes"], row["deduction_amount"]), ("Late Entry", 90, 30))
		self.assertIn("Latest Arrival (1 hours", row["remarks"])

	def test_before_the_latest_arrival(self):
		self.assertEqual(self.day("09:50:00", "17:50:00", self.shortfall_policy(latest_arrival_hours=1)), [])

	def test_no_check_out(self):
		self.add_attendance(self.employee, in_time="09:00:00", out_time=None)
		(row,) = self.calculate(self.employee)
		self.assertEqual((row["actual_minutes"], row["deduction_type"], row["review_required"]), (480, "Review Required", 1))
		self.assertIn("not known", row["remarks"])

	def test_half_a_day_of_leave(self):
		self.assertEqual(self.day("09:00:00", "13:00:00", status="Half Day", leave_type="Casual Leave"), [])

	def test_a_half_day_for_too_few_hours(self):
		self.assertEqual(
			self.day("09:00:00", "13:00:00", status="Half Day"), [("Daily Shortfall", 240, "Minutes × Multiplier", 80)]
		)

	def test_occurrences_and_grace_as_before(self):
		policy = self.shortfall_policy(allowed_grace_occurrences=1)
		self.add_attendance(self.employee, in_time="09:10:00", out_time="17:00:00")
		self.add_attendance(self.employee, day="2026-11-02", in_time="09:10:00", out_time="17:00:00")
		rows = self.calculate(self.employee, policy)
		# The second time within grace is past the allowed one: 10 minutes deducted.
		self.assertEqual([(row["deduction_type"], row["deduction_amount"]) for row in rows],
			[("No Deduction", 0), ("Minutes × Multiplier", 1.67)])  # fmt: skip
		self.assertEqual([row["occurrence_number"] for row in rows], [0, 1])

	def test_a_late_entry_and_early_exit_policy_as_before(self):
		policy = self.add_policy()
		self.assertEqual(
			[(row[0], row[1]) for row in self.day("09:30:00", "17:30:00", policy)], [("Late Entry", 30)]
		)

	def test_submit(self):
		self.add_attendance(self.employee, in_time="09:40:00", out_time="17:00:00")
		doc = self.make_processing(self.employee)
		self.assertEqual((doc.total_entry_deduction, doc.grand_total), (13.33, 13.33))
		self.submit(doc)
		self.assertEqual(doc.docstatus, 1)

	def test_a_permission_approved_after_get_attendance(self):
		self.add_attendance(self.employee, in_time="09:40:00", out_time="17:00:00")
		doc = self.make_processing(self.employee)
		self.permit("Late Arrival", "09:00:00", "10:00:00")
		with self.assertRaises(frappe.ValidationError):
			self.submit(doc)

	def test_the_check_out_changed_after_get_attendance(self):
		name = self.add_attendance(self.employee, in_time="09:40:00", out_time="17:00:00")
		doc = self.make_processing(self.employee)
		frappe.db.set_value("Attendance", name, "out_time", "2026-11-01 17:40:00")
		with self.assertRaises(frappe.ValidationError):
			self.submit(doc)

	def test_latest_arrival_cannot_be_negative(self):
		policy = frappe.get_doc("Attendance Penalty Policy", self.policy)
		policy.latest_arrival_hours = -1
		with self.assertRaises(frappe.ValidationError):
			AttendancePenaltyPolicy.validate_values(policy)

	def test_no_times_at_all(self):
		# Marked by HR or from home with no check-ins: nothing known, nothing counted.
		self.assertEqual(self.day(None, None), [])
		self.assertEqual(self.day(None, None, day="2026-11-02", status="Work From Home"), [])

	def test_no_check_in(self):
		(row,) = self.day(None, "17:00:00")
		self.assertEqual(row[2], "Review Required")

	def test_after_the_latest_arrival_with_the_exit_grace(self):
		policy = self.shortfall_policy(latest_arrival_hours=1, exit_grace_period=10)
		self.add_attendance(self.employee, in_time="10:30:00", out_time="16:55:00")
		rows = self.calculate(self.employee, policy)
		self.assertEqual([(row["penalty_type"], row["deduction_type"]) for row in rows],
			[("Late Entry", "Minutes × Multiplier"), ("Early Exit", "No Deduction")])  # fmt: skip

	def test_a_night_shift(self):
		shift = self.add_shift("22:00:00", "06:00:00")
		frappe.db.set_value("Employee", self.employee, "default_shift", shift)
		self.add_attendance(self.employee, in_time="22:20:00", shift=shift, out_time=None)
		frappe.db.set_value("Attendance", {"employee": self.employee}, "out_time", "2026-11-02 06:00:00")
		(row,) = self.calculate(self.employee)
		self.assertEqual((row["actual_minutes"], row["deduction_amount"]), (20, 3.33))

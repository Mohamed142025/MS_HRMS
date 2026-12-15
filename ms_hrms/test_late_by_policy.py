"""Lateness and early exit in the Monthly Hours Balance: as they were, with no grace
(hours_balance), and as the employee's Attendance Penalty Policy counts them
(policy_minutes), checked against the penalties the processing works out."""

import frappe
from frappe.utils import flt

from ms_hrms import hours_balance
from ms_hrms.custom_hrms.doctype.attendance_penalty_processing.test_attendance_penalty_processing import (
	DAY,
	DAY_2,
	FROM,
	TO,
	AttendancePenaltyTestCase,
)
from ms_hrms.custom_hrms.services.attendance_penalty import policy_minutes, tier_minutes


class TestLateByPolicy(AttendancePenaltyTestCase):
	def employee_with_policy(self, **policy):
		employee = self.add_employee()
		policy = self.add_policy(apply_on="Employee", employee=employee, **policy)
		return employee, policy

	def balance(self, employee):
		row = frappe.db.get_value(
			"Employee", employee, ["name", "employee_name", "department", "date_of_joining", "relieving_date", "default_shift"], as_dict=True
		)
		return hours_balance.compute([row], FROM, TO)[employee]

	def test_actual_lateness_keeps_the_shifts_grace(self):
		# The shift excuses 15 minutes: 25 late is 10 late and 15 grace, 25 in all.
		frappe.db.set_value("Shift Type", self.shift, "late_entry_grace_period", 15)
		frappe.clear_document_cache("Shift Type", self.shift)
		employee = self.add_employee()
		self.add_attendance(employee, in_time="09:25:00")
		self.add_attendance(employee, day=DAY_2, in_time="09:10:00")
		row = self.balance(employee)
		self.assertAlmostEqual(row.late, 10 / 60, places=1)
		self.assertAlmostEqual(row.late_actual, 35 / 60, places=1)
		self.assertEqual(row.late_days, 1)
		self.assertEqual(row.late_actual_days, 2)
		# Nothing is counted twice: the balance left over is the same.
		self.assertAlmostEqual(row.late + row.grace, row.late_actual, places=1)

	def test_past_the_grace_the_tiers_count_from_the_shift_start(self):
		employee, _policy = self.employee_with_policy(tiers_from_shift_start=1)
		self.add_attendance(employee, in_time="09:25:00")
		self.add_attendance(employee, day=DAY_2, in_time="09:10:00")
		result = policy_minutes(employee, FROM, TO)
		self.assertAlmostEqual(result.late, 25 / 60)
		self.assertEqual(result.late_days, 1)

	def test_past_the_grace_only_the_minutes_after_it(self):
		employee, _policy = self.employee_with_policy(tiers_from_shift_start=0)
		self.add_attendance(employee, in_time="09:25:00")
		result = policy_minutes(employee, FROM, TO)
		self.assertAlmostEqual(result.late, 10 / 60)

	def test_the_grace_is_used_up(self):
		# One grace a month: the second day within it is counted.
		employee, _policy = self.employee_with_policy(tiers_from_shift_start=1, allowed_grace_occurrences=1)
		self.add_attendance(employee, in_time="09:10:00")
		self.add_attendance(employee, day=DAY_2, in_time="09:12:00")
		result = policy_minutes(employee, FROM, TO)
		self.assertAlmostEqual(result.late, 12 / 60)
		self.assertEqual(result.late_days, 1)
		# From the second day on, the first day's grace still counts.
		self.assertAlmostEqual(policy_minutes(employee, DAY_2, TO).late, 12 / 60)

	def test_early_exit_by_the_exit_grace(self):
		employee, _policy = self.employee_with_policy(tiers_from_shift_start=1, exit_grace_period=5)
		self.add_attendance(employee, in_time="09:00:00", out_time="16:50:00")
		self.add_attendance(employee, day=DAY_2, in_time="09:00:00", out_time="16:57:00")
		result = policy_minutes(employee, FROM, TO)
		self.assertAlmostEqual(result.early, 10 / 60)
		self.assertEqual(result.early_days, 1)
		self.assertEqual(result.late, 0)

	def test_the_same_minutes_as_the_processing(self):
		employee, policy = self.employee_with_policy(tiers_from_shift_start=1, allowed_grace_occurrences=1)
		for day, in_time, out_time in ((DAY, "09:25:00", "17:00:00"), (DAY_2, "09:05:00", "16:40:00"), ("2026-11-03", "09:14:00", "17:00:00")):
			self.add_attendance(employee, day=day, in_time=in_time, out_time=out_time)
		doc = frappe.get_doc("Attendance Penalty Policy", policy)
		details = self.calculate(employee, policy)
		expected = {"late": 0.0, "early": 0.0}
		for row in details:
			if row["deduction_type"] != "No Deduction":
				kind = "early" if row["penalty_type"] == "Early Exit" else "late"
				expected[kind] += tier_minutes(doc, row["actual_minutes"], row["counted_minutes"]) / 60
		result = policy_minutes(employee, FROM, TO)
		self.assertAlmostEqual(result.late, expected["late"])
		self.assertAlmostEqual(result.early, expected["early"])
		self.assertGreater(flt(expected["late"]), 0)

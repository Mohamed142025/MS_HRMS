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

	def test_deductions_by_the_occurrence(self):
		# The first time is free, every other time an hour.
		rules = [
			{"enabled": 1, "occurrence_number": 1, "max_late_minutes": 0, "deduction_type": "No Deduction", "deduction_value": 0},
			{"enabled": 1, "occurrence_number": 0, "max_late_minutes": 0, "deduction_type": "Hour", "deduction_value": 1},
		]
		employee, policy = self.employee_with_policy(entry_rules=rules)
		for day in (DAY, DAY_2, "2026-11-03"):
			self.add_attendance(employee, day=day, in_time="09:30:00")
		result = policy_minutes(employee, FROM, TO)
		self.assertAlmostEqual(result.deduction_hours, 2)
		# From the second day on, the first one is still the first time.
		self.assertAlmostEqual(policy_minutes(employee, DAY_2, TO).deduction_hours, 2)
		self.assertAlmostEqual(policy_minutes(employee, "2026-11-03", TO).deduction_hours, 1)

	def test_a_quarter_day_is_a_quarter_of_the_policys_day(self):
		rules = [{"enabled": 1, "occurrence_number": 0, "max_late_minutes": 0, "deduction_type": "Quarter Day", "deduction_value": 0}]
		employee, _policy = self.employee_with_policy(entry_rules=rules, working_hours_per_day=8)
		self.add_attendance(employee, in_time="09:40:00")
		self.assertAlmostEqual(policy_minutes(employee, FROM, TO).deduction_hours, 2)

	def test_the_same_deduction_as_the_processing(self):
		rules = [
			{"enabled": 1, "occurrence_number": 1, "max_late_minutes": 0, "deduction_type": "No Deduction", "deduction_value": 0},
			{"enabled": 1, "occurrence_number": 0, "max_late_minutes": 30, "deduction_type": "Minutes × Multiplier", "deduction_value": 2},
			{"enabled": 1, "occurrence_number": 0, "max_late_minutes": 0, "deduction_type": "Half Day", "deduction_value": 0},
		]
		employee, policy = self.employee_with_policy(entry_rules=rules, exit_rules=rules, tiers_from_shift_start=1)
		for day, in_time, out_time in (
			(DAY, "09:20:00", "17:00:00"), (DAY_2, "09:25:00", "16:30:00"), ("2026-11-03", "10:30:00", "17:00:00"),
		):  # fmt: skip
			self.add_attendance(employee, day=day, in_time=in_time, out_time=out_time)
		details = self.calculate(employee, policy)
		result = policy_minutes(employee, FROM, TO)
		self.assertAlmostEqual(result.deduction_amount, sum(flt(row["deduction_amount"]) for row in details), places=2)
		self.assertGreater(result.deduction_amount, 0)
		# 25 × 2 and 30 × 2 minutes, and half of an 8 hour day.
		self.assertAlmostEqual(result.deduction_hours, (50 + 60) / 60 + 4)

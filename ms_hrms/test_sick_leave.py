"""Sick leave by compensation tiers: days 1-90 of the calendar year at 75%, 91-180 at 85%; a
2400 base (80 a day). Attendance On Leave is written straight to the tables."""

import frappe
from frappe.utils import add_days, getdate

from ms_hrms import sick_leave
from ms_hrms.custom_hrms.doctype.attendance_penalty_processing.test_attendance_penalty_processing import (
	FROM,
	TO,
	AttendancePenaltyTestCase,
)

TIERS = [
	{"from_day": 1, "to_day": 90, "compensation_percent": 75},
	{"from_day": 91, "to_day": 180, "compensation_percent": 85},
]
FORMULA = "base / 30 * custom_sick_deduction_days"


class UnitTestSickLeave(AttendancePenaltyTestCase):
	def make_master_data(self):
		super().make_master_data()
		self.sick = self.add_leave_type(TIERS)
		self.employee = self.add_employee()

	def add_leave_type(self, tiers, **values):
		name = f"_Test Sick {frappe.generate_hash(length=6)}"
		return self.add(
			"Leave Type",
			name,
			leave_type_name=name,
			max_leaves_allowed=180,
			custom_is_sick_leave=1,
			custom_sick_leave_tiers=[dict(row) for row in tiers],
			**values,
		)

	def sick_days(self, first, count, leave_type=None, **values):
		for index in range(count):
			self.add_attendance(
				self.employee,
				str(add_days(getdate(first), index)),
				in_time=None,
				out_time=None,
				status="On Leave",
				leave_type=leave_type or self.sick,
				**values,
			)

	def result(self, start=FROM, end=TO):
		return sick_leave.get_sick_leave(self.employee, start, end)

	def tiers_of(self, result):
		return [(row.from_day, row.to_day, row.compensation_percent, row.days, row.deduction_days) for row in result.details]

	def test_the_first_tier(self):
		self.sick_days("2026-11-01", 5)
		result = self.result()
		self.assertEqual((result.days, result.deduction_days), (5, 1.25))
		self.assertEqual(self.tiers_of(result), [(1, 90, 75, 5, 1.25)])

	def test_into_the_second_tier(self):
		# 88 days earlier in the year: the period's 2 next days at 75%, the 3 after at 85%.
		self.sick_days("2026-01-01", 88)
		self.sick_days("2026-11-01", 5)
		result = self.result()
		self.assertEqual(self.tiers_of(result), [(1, 90, 75, 2, 0.5), (91, 180, 85, 3, 0.45)])
		self.assertEqual((result.days, result.deduction_days), (5, 0.95))
		self.assertIn("88 days taken this year before the period, 93 by its end, of 180", result.note)

	def test_past_the_last_tier_nothing_is_paid(self):
		short = self.add_leave_type([{"from_day": 1, "to_day": 2, "compensation_percent": 50}])
		self.sick_days("2026-11-01", 3, leave_type=short)
		self.assertEqual(self.tiers_of(self.result()), [(1, 2, 50, 2, 1), (3, 0, 0, 1, 1)])

	def test_counted_again_from_january(self):
		self.sick_days("2026-01-01", 89)
		self.sick_days("2026-12-30", 4)  # 30, 31 December: days 90 and 91; 1, 2 January: days 1 and 2
		result = self.result("2026-12-26", "2027-01-25")
		self.assertEqual(self.tiers_of(result), [(1, 90, 75, 3, 0.75), (91, 180, 85, 1, 0.15)])

	def test_other_days_are_not_counted(self):
		other = self.add("Leave Type", leave_type_name="_Test Casual")
		self.sick_days("2026-11-01", 1, leave_type=other)
		self.sick_days("2026-11-02", 1, docstatus=2)
		self.sick_days("2026-11-03", 1, docstatus=0)
		self.add_attendance(self.employee, "2026-11-04")
		self.add_attendance(self.employee, "2026-11-05", status="Absent", in_time=None, out_time=None)
		self.assertEqual(self.result().days, 0)

	def test_only_the_period(self):
		self.sick_days("2026-10-20", 10)  # 6 before 26 October
		result = self.result()
		self.assertEqual((result.days, self.tiers_of(result)), (4, [(1, 90, 75, 4, 1)]))

	def test_without_sick_leave(self):
		self.assertEqual(self.result(), {"days": 0, "deduction_days": 0, "details": [], "note": None})

	def test_the_leave_type_is_checked(self):
		def check(**values):
			doc = frappe.get_doc({"doctype": "Leave Type", "custom_is_sick_leave": 1, **values})
			sick_leave.validate_leave_type(doc)

		check(custom_sick_leave_tiers=TIERS)
		for values, message in (
			({"custom_sick_leave_tiers": TIERS, "is_lwp": 1}, "neither Leave Without Pay"),
			({"custom_sick_leave_tiers": TIERS, "is_ppl": 1}, "neither Leave Without Pay"),
			({"custom_sick_leave_tiers": []}, "Set the compensation tiers"),
			({"custom_sick_leave_tiers": [{"from_day": 2, "to_day": 90, "compensation_percent": 75}]}, "starts from day 1"),
			({"custom_sick_leave_tiers": [TIERS[0], {"from_day": 92, "to_day": 180, "compensation_percent": 85}]}, "starts from day 91"),
			({"custom_sick_leave_tiers": [{"from_day": 1, "to_day": 0, "compensation_percent": 75}]}, "To Day is before"),
			({"custom_sick_leave_tiers": [{"from_day": 1, "to_day": 90, "compensation_percent": 120}]}, "between 0% and 100%"),
		):
			with self.subTest(message=message), self.assertRaisesRegex(frappe.ValidationError, message):
				check(**values)

	def test_whole_days_only(self):
		other = self.add("Leave Type", leave_type_name="_Test Casual")
		application = frappe._dict(leave_type=self.sick, half_day=1)
		with self.assertRaisesRegex(frappe.ValidationError, "whole days"):
			sick_leave.validate_leave_application(application)
		sick_leave.validate_leave_application(frappe._dict(leave_type=self.sick, half_day=0))
		sick_leave.validate_leave_application(frappe._dict(leave_type=other, half_day=1))

	def test_deducted_by_the_component_s_formula(self):
		deduction = self.add(
			"Salary Component",
			f"_Test Sick Deduction {self.key}",
			salary_component=f"_Test Sick Deduction {self.key}",
			salary_component_abbr=f"SK{self.key}",
			type="Deduction",
			depends_on_payment_days=0,
		)
		self.add(
			"Salary Detail",
			parent=self.structure,
			parenttype="Salary Structure",
			parentfield="deductions",
			salary_component=deduction,
			abbr=f"SK{self.key}",
			amount_based_on_formula=1,
			formula=FORMULA,
			docstatus=1,
		)
		self.sick_days("2026-11-01", 5)

		slip = frappe.new_doc("Salary Slip")
		slip.update(
			{
				"employee": self.employee,
				"company": self.company,
				"currency": "EGP",
				"exchange_rate": 1,
				"salary_structure": self.structure,
				"posting_date": TO,
				"start_date": FROM,
				"end_date": TO,
				"payroll_frequency": "Monthly",
			}
		)
		slip.run_method("before_validate")  # the hooks, as on saving
		self.assertEqual((slip.custom_sick_leave_days, slip.custom_sick_deduction_days), (5, 1.25))
		self.assertEqual([(row.days, row.deduction_days) for row in slip.custom_sick_leave_details], [(5, 1.25)])

		slip._salary_structure_doc = frappe.get_doc("Salary Structure", self.structure)
		slip.set_salary_structure_assignment()
		slip.payment_days = slip.total_working_days = 30
		slip.calculate_component_amounts("deductions")
		self.assertEqual([row.amount for row in slip.deductions if row.salary_component == deduction], [100])

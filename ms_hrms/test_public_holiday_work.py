"""Salary Slip > Public Holiday Working Days, and a component paying it: on a Holiday List with
a public holiday on DAY, a weekly off on DAY_2 and DAY_3 a working day; a 2400 base (80 a day)."""

import frappe

from ms_hrms import public_holiday_work
from ms_hrms.custom_hrms.doctype.attendance_penalty_processing.test_attendance_penalty_processing import (
	DAY,
	DAY_2,
	DAY_3,
	FROM,
	TO,
	AttendancePenaltyTestCase,
)

FORMULA = "base / 30 * 2 * custom_public_holiday_days"


class UnitTestPublicHolidayWork(AttendancePenaltyTestCase):
	def make_master_data(self):
		super().make_master_data()
		self.holidays = self.add_holiday_list(DAY)
		self.employee = self.add_employee()
		self.assign(self.employee, self.holidays)

	def assign(self, assigned_to, holiday_list, applicable_for="Employee"):
		"""Frappe HR's Holiday List Assignment: how an employee or company gets its list."""
		self.add(
			"Holiday List Assignment",
			applicable_for=applicable_for,
			assigned_to=assigned_to,
			holiday_list=holiday_list,
			from_date="2026-01-01",
			docstatus=1,
		)

	def add_holiday_list(self, public_holiday):
		return self.add(
			"Holiday List",
			holiday_list_name=frappe.generate_hash(length=8),
			from_date="2026-01-01",
			to_date="2026-12-31",
			holidays=[
				{"holiday_date": public_holiday, "description": "Public", "weekly_off": 0},
				{"holiday_date": DAY_2, "description": "Friday", "weekly_off": 1},
			],
		)

	def days(self, employee=None):
		return public_holiday_work.get_public_holiday_days(employee or self.employee, FROM, TO)

	def test_a_day_worked_on_a_public_holiday(self):
		self.add_attendance(self.employee, DAY)
		self.assertEqual(self.days(), 1)

	def test_a_check_in_only_is_a_day(self):
		self.add_attendance(self.employee, DAY, out_time=None)
		self.assertEqual(self.days(), 1)

	def test_work_from_home_is_a_day(self):
		self.add_attendance(self.employee, DAY, status="Work From Home")
		self.assertEqual(self.days(), 1)

	def test_a_half_day_is_half(self):
		self.add_attendance(self.employee, DAY, status="Half Day")
		self.assertEqual(self.days(), 0.5)

	def test_not_a_weekly_off_or_a_working_day(self):
		self.add_attendance(self.employee, DAY_2)
		self.add_attendance(self.employee, DAY_3)
		self.assertEqual(self.days(), 0)

	def test_absence_on_leave_draft_or_cancelled_is_not_counted(self):
		self.add_attendance(self.employee, DAY, status="Absent")
		self.add_attendance(self.employee, DAY, status="On Leave")
		self.add_attendance(self.employee, DAY, docstatus=0)
		self.add_attendance(self.employee, DAY, docstatus=2)
		self.assertEqual(self.days(), 0)

	def test_only_the_slip_s_period(self):
		self.add_attendance(self.employee, DAY)
		self.assertEqual(public_holiday_work.get_public_holiday_days(self.employee, DAY_2, TO), 0)
		self.assertEqual(public_holiday_work.get_public_holiday_days(self.employee, FROM, DAY), 1)

	def test_several_holidays_add_up(self):
		self.add(
			"Holiday",
			parent=self.holidays,
			parenttype="Holiday List",
			parentfield="holidays",
			holiday_date=DAY_3,
			weekly_off=0,
		)
		self.add_attendance(self.employee, DAY)
		self.add_attendance(self.employee, DAY_3, status="Half Day")
		self.assertEqual(self.days(), 1.5)

	def test_the_shift_s_holiday_list_comes_first(self):
		# The shift's list has its public holiday on DAY_3, not DAY.
		frappe.db.set_value("Shift Type", self.shift, "holiday_list", self.add_holiday_list(DAY_3))
		self.add_attendance(self.employee, DAY)
		self.add_attendance(self.employee, DAY_3)
		self.assertEqual(self.days(), 1)
		# Without a shift, DAY goes by the employee's list, where it is a public holiday.
		frappe.db.set_value("Attendance", {"employee": self.employee, "attendance_date": DAY}, "shift", None)
		self.assertEqual(self.days(), 2)

	def test_the_company_s_list(self):
		employee = self.add_employee()
		self.assign(self.company, self.holidays, "Company")
		self.add_attendance(employee, DAY)
		self.assertEqual(self.days(employee), 1)

	def test_no_holiday_list(self):
		employee = self.add_employee()
		self.add_attendance(employee, DAY)
		self.assertEqual(self.days(employee), 0)

	def test_paid_by_the_component_s_formula(self):
		earning = self.add(
			"Salary Component",
			f"_Test Public Holiday {self.key}",
			salary_component=f"_Test Public Holiday {self.key}",
			salary_component_abbr=f"PH{self.key}",
			type="Earning",
			depends_on_payment_days=0,
		)
		frappe.db.set_value("Salary Structure", self.structure, "docstatus", 1)
		self.add(
			"Salary Detail",
			parent=self.structure,
			parenttype="Salary Structure",
			parentfield="earnings",
			salary_component=earning,
			abbr=f"PH{self.key}",
			amount_based_on_formula=1,
			formula=FORMULA,
			docstatus=1,
		)
		self.add_attendance(self.employee, DAY)
		self.add_attendance(self.employee, DAY_3)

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
		slip.run_method("before_validate")  # the hook, as on saving
		self.assertEqual(slip.custom_public_holiday_days, 1)

		slip._salary_structure_doc = frappe.get_doc("Salary Structure", self.structure)
		slip.set_salary_structure_assignment()
		slip.payment_days = slip.total_working_days = 30
		slip.calculate_component_amounts("earnings")
		self.assertEqual([row.amount for row in slip.earnings if row.salary_component == earning], [160])

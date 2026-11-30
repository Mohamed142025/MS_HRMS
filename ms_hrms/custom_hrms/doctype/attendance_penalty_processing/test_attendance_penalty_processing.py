# Copyright (c) 2026, Mohamed Sayed and Contributors
# See license.txt

from datetime import datetime
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase
from frappe.utils import add_days, get_datetime, getdate

from ms_hrms.custom_hrms.doctype.attendance_penalty_processing import attendance_penalty_processing
from ms_hrms.custom_hrms.services.attendance_penalty import calculate_for_employee, get_attendance_rows

FROM, TO = "2026-10-26", "2026-11-25"
DAY, DAY_2, DAY_3 = "2026-11-01", "2026-11-02", "2026-11-03"


class AttendancePenaltyTestCase(UnitTestCase):
	"""Penalties worked out, submitted and cancelled through the real methods, read from
	the database, for a company, employees and salaries made here. What the test needs to
	exist is written straight to the tables, commits are off, and everything is rolled
	back."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("penalty_test")
		self.addCleanup(frappe.db.rollback, save_point="penalty_test")
		self.made = []
		self.addCleanup(self.clear_cache)
		for patcher in (
			patch.object(type(frappe.local.db), "commit", lambda *args, **kwargs: None),
			patch("frappe.enqueue"),
			patch("frappe.sendmail"),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		frappe.local.message_log = []
		self.make_master_data()

	def make_master_data(self):
		self.key = frappe.generate_hash(length=6)
		self.company = self.add(
			"Company", f"_Test Pen {self.key}", abbr=self.key, default_currency="EGP", country="Egypt"
		)
		self.component = self.add(
			"Salary Component", f"_Test Penalty {self.key}", type="Deduction", salary_component_abbr=self.key,
			salary_component=f"_Test Penalty {self.key}", depends_on_payment_days=0,
		)  # fmt: skip
		self.period = self.add(
			"Payroll Period", f"_Test Pen Period {self.key}", company=self.company, start_date=FROM, end_date=TO
		)
		self.shift = self.add_shift("09:00:00", "17:00:00")
		self.policy = self.add_policy()

	def clear_cache(self):
		for doctype, name in self.made:
			frappe.clear_document_cache(doctype, name)

	def add(self, doctype, name=None, **values):
		doc = frappe.new_doc(doctype)
		doc.update({"name": name or frappe.generate_hash(length=10), **values})
		doc.db_insert()
		for child in doc.get_all_children():
			child.update({"name": frappe.generate_hash(length=10), "parent": doc.name, "docstatus": doc.docstatus})
			child.db_insert()
		self.made.append((doctype, doc.name))
		return doc.name

	def add_shift(self, start, end):
		return self.add("Shift Type", start_time=start, end_time=end)

	def add_policy(self, **values):
		"""A base of 2400 is 10 an hour: 10 for each time after a grace of 15 minutes."""
		rule = {"enabled": 1, "occurrence_number": 0, "max_late_minutes": 0, "deduction_type": "Hour", "deduction_value": 1}
		name = frappe.generate_hash(length=10)
		return self.add(
			"Attendance Penalty Policy",
			name,
			**{
				"policy_name": name,
				"enabled": 1,
				"apply_on": "All Employees",
				"reset_period": "Monthly",
				"entry_grace_period": 15,
				"exit_grace_period": 15,
				"deduction_based_on": "Basic Salary",
				"deduction_salary_component": self.component,
				"salary_divisor": 30,
				"working_hours_per_day": 8,
				"entry_rules": [dict(rule)],
				"exit_rules": [dict(rule)],
				**values,
			},
		)

	def add_employee(self, **values):
		employee = self.add(
			"Employee",
			**{
				"employee_name": frappe.generate_hash(length=8),
				"company": self.company,
				"status": "Active",
				"date_of_joining": "2020-01-01",
				"default_shift": self.shift,
				**values,
			},
		)
		self.structure = self.add(
			"Salary Structure", company=self.company, docstatus=1, is_active="Yes", currency="EGP"
		)
		self.add(
			"Salary Structure Assignment",
			employee=employee,
			company=self.company,
			salary_structure=self.structure,
			from_date="2026-01-01",
			base=2400,
			currency="EGP",
			docstatus=1,
		)
		return employee

	def add_attendance(self, employee, day=DAY, in_time="10:00:00", out_time="17:00:00", **values):
		return self.add(
			"Attendance",
			**{
				"employee": employee,
				"employee_name": frappe.db.get_value("Employee", employee, "employee_name"),
				"company": self.company,
				"attendance_date": day,
				"status": "Present",
				"shift": self.shift,
				"in_time": f"{day} {in_time}" if in_time else None,
				"out_time": f"{day} {out_time}" if out_time else None,
				"docstatus": 1,
				**values,
			},
		)

	def add_checkin(self, employee, log_type, time, day=DAY, **values):
		return self.add("Employee Checkin", employee=employee, log_type=log_type, time=f"{day} {time}", **values)

	def calculate(self, employee, policy=None):
		return calculate_for_employee(
			employee, FROM, TO, frappe.get_doc("Attendance Penalty Policy", policy or self.policy), self.period
		)


	def make_processing(self, employee=None, save=True, **values):
		"""As the form does: Get Attendance, then save."""
		doc = frappe.new_doc("Attendance Penalty Processing")
		doc.update(
			{
				"posting_date": "2026-11-30",
				"payroll_period": self.period,
				"from_date": FROM,
				"to_date": TO,
				"apply_on": "Employee" if employee else "All Employees",
				"employee": employee,
				"policy": self.policy,
				**values,
			}
		)
		with self.only_test_employees():
			doc.get_attendance()
		if save:
			doc.insert()
		return doc

	def only_test_employees(self):
		"""All Employees is every company's: here, those this test made."""
		names = [name for doctype, name in self.made if doctype == "Employee"]
		get_employees = attendance_penalty_processing.get_processing_employees
		return patch.object(
			attendance_penalty_processing,
			"get_processing_employees",
			lambda doc: [employee for employee in get_employees(doc) if employee in names],
		)

	def submit(self, doc):
		"""Rolled back when refused, as a request is."""
		frappe.db.savepoint("penalty_submit")
		try:
			doc.submit()
		except Exception:
			frappe.db.rollback(save_point="penalty_submit")
			raise
		return doc

	def get_salaries(self, doc):
		return frappe.get_all(
			"Additional Salary",
			{"ref_docname": doc.name, "docstatus": 1},
			["employee", "amount", "payroll_date", "overwrite_salary_structure_amount"],
		)

	def assert_refused(self, texts, function, *args, **kwargs):
		with self.assertRaises(frappe.ValidationError) as raised:
			function(*args, **kwargs)
		for text in [texts] if isinstance(texts, str) else texts:
			self.assertIn(text, str(raised.exception))
		return str(raised.exception)


class UnitTestPenaltyAttendance(AttendancePenaltyTestCase):
	def test_cancelled_attendance_replaced_on_time(self):
		employee = self.add_employee()
		policy = self.add_policy(allowed_grace_occurrences=1)
		self.add_attendance(employee, docstatus=2)
		self.add_attendance(employee, in_time="09:10:00", docstatus=2)
		self.add_attendance(employee, in_time="09:00:00")
		self.assertEqual(self.calculate(employee, policy), [])
		# Nor do they use up an occurrence or the one time within grace.
		self.add_attendance(employee, DAY_2, in_time="09:10:00")
		self.add_attendance(employee, DAY_3)
		self.assertEqual(
			[(row["occurrence_number"], row["deduction_type"]) for row in self.calculate(employee, policy)],
			[(0, "No Deduction"), (1, "Hour")],
		)

	def test_cancelled_attendance_replaced_late(self):
		employee = self.add_employee()
		self.add_attendance(employee, in_time="11:00:00", docstatus=2)
		new = self.add_attendance(employee, in_time="10:30:00")
		(row,) = self.calculate(employee)
		self.assertEqual(
			(row["attendance"], row["actual_minutes"], row["occurrence_number"], row["deduction_amount"]),
			(new, 90, 1, 10),
		)

	def test_only_submitted_attendance_of_these_statuses(self):
		employee = self.add_employee()
		self.add_attendance(employee, docstatus=0)
		self.add_attendance(employee, DAY_2, status="Absent")
		self.add_attendance(employee, DAY_3, status="On Leave")
		self.assertEqual(get_attendance_rows(employee, FROM, TO), [])
		names = [
			self.add_attendance(employee, f"2026-11-0{day}", status=status)
			for day, status in ((4, "Present"), (5, "Half Day"), (6, "Work From Home"))
		]
		self.assertEqual([row.name for row in get_attendance_rows(employee, FROM, TO)], names)
		self.assertEqual(
			[(row["attendance"], row["occurrence_number"], row["deduction_amount"]) for row in self.calculate(employee)],
			[(name, number, 10) for number, name in enumerate(names, start=1)],
		)

	def test_times_from_checkins(self):
		both = "The check-in and check-out times are from Employee Checkins, not the Attendance."
		for in_time, out_time, remark in (
			("10:00:00", "16:00:00", None),
			(None, "16:00:00", "The check-in time is from Employee Checkins, not the Attendance."),
			("10:00:00", None, "The check-out time is from Employee Checkins, not the Attendance."),
			(None, None, both),
		):
			employee = self.add_employee()
			self.add_attendance(employee, in_time=in_time, out_time=out_time)
			# The first IN and the last OUT.
			for log_type, time in (("IN", "10:00:00"), ("IN", "12:00:00"), ("OUT", "11:00:00"), ("OUT", "16:00:00")):
				self.add_checkin(employee, log_type, time)
			self.assertEqual(
				[
					(row["penalty_type"], row["actual_minutes"], row["deduction_amount"], row["remarks"])
					for row in self.calculate(employee)
				],
				[("Late Entry", 60, 10, remark), ("Early Exit", 60, 10, remark)],
			)

	def test_times_remark_is_added_to_the_rule_s(self):
		employee = self.add_employee()
		self.add_attendance(employee, in_time=None)
		self.add_checkin(employee, "IN", "09:10:00")
		(row,) = self.calculate(employee)
		self.assertEqual(
			row["remarks"].split("\n"),
			[
				"Within grace period; occurrence was not counted.",
				"The check-in time is from Employee Checkins, not the Attendance.",
			],
		)

	def test_a_time_found_nowhere_is_not_made_up(self):
		employee = self.add_employee()
		self.add_attendance(employee, out_time=None)
		(row,) = self.calculate(employee)
		self.assertEqual((row["penalty_type"], row["checkout_time"], row["remarks"]), ("Late Entry", None, None))


class UnitTestPenaltyPayroll(AttendancePenaltyTestCase):
	def make_slip(self, employee, start, end):
		"""A real salary slip, worked out by Frappe HR."""
		slip = frappe.new_doc("Salary Slip")
		slip.update(
			{
				"employee": employee,
				"company": self.company,
				"currency": "EGP",
				"exchange_rate": 1,
				"salary_structure": self.structure,
				"posting_date": end,
				"start_date": start,
				"end_date": end,
				"payroll_frequency": "Monthly",
			}
		)
		slip._salary_structure_doc = frappe.get_doc("Salary Structure", self.structure)
		slip.set_salary_structure_assignment()
		slip.payment_days = slip.total_working_days = 30
		slip.calculate_component_amounts("deductions")
		return [row.amount for row in slip.deductions if row.salary_component == self.component and row.amount]

	def test_in_the_period_s_salary_slip(self):
		employee = self.add_employee()
		self.add_attendance(employee)
		doc = self.submit(self.make_processing(employee))
		self.assertEqual(
			self.get_salaries(doc),
			[{"employee": employee, "amount": 10, "payroll_date": getdate(TO), "overwrite_salary_structure_amount": 0}],
		)
		self.assertEqual(str(doc.posting_date), "2026-11-30")
		self.assertEqual(self.make_slip(employee, FROM, TO), [10])
		self.assertEqual(self.make_slip(employee, "2026-11-26", "2026-12-25"), [])

	def test_two_processings_of_a_period_add_up(self):
		for in_structure in (False, True):
			employee = self.add_employee()
			if in_structure:
				self.add(
					"Salary Detail", parent=self.structure, parenttype="Salary Structure", parentfield="deductions",
					salary_component=self.component, abbr=self.key, amount=0, docstatus=1,
				)  # fmt: skip
				frappe.clear_document_cache("Salary Structure", self.structure)
			self.add_attendance(employee)
			first = self.submit(self.make_processing(employee))
			self.add_attendance(employee, DAY_2)
			self.add_attendance(employee, DAY_3)
			second = self.make_processing(employee)
			second.details = [row for row in second.details if str(row.attendance_date) != DAY]
			second.save()
			self.submit(second)
			self.assertEqual([self.get_salaries(doc)[0].amount for doc in (first, second)], [10, 20])
			self.assertEqual(sorted(self.make_slip(employee, FROM, TO)), [10, 20])

	def test_employee_who_left(self):
		employee = self.add_employee(relieving_date="2026-11-20")
		self.add_attendance(employee)
		doc = self.submit(self.make_processing(employee))
		self.assertEqual(self.get_salaries(doc)[0].payroll_date, getdate("2026-11-20"))
		self.assertEqual(self.make_slip(employee, FROM, TO), [10])

	def test_employee_who_left_before_the_period(self):
		left, employee = self.add_employee(relieving_date="2026-10-20"), self.add_employee()
		for name in (left, employee):
			self.add_attendance(name)
		doc = self.make_processing()
		self.assertEqual([row.employee for row in doc.details], [employee])
		self.assertIn(left, str(frappe.local.message_log))
		# Or when it is known only after Get Attendance.
		frappe.db.set_value("Employee", employee, "relieving_date", "2026-10-25")
		self.assert_refused(employee, self.submit, doc)
		self.assertEqual(self.get_salaries(doc), [])


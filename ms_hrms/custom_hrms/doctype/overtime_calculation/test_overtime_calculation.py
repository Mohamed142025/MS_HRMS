# Copyright (c) 2026, Mohamed Sayed and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from ms_hrms.custom_hrms.doctype.overtime_calculation import overtime_calculation
from ms_hrms.custom_hrms.doctype.overtime_calculation.overtime_calculation import (
	OvertimeCalculation,
	get_overlap_reviews,
	get_overlapping_requests,
	get_overlaps_to_review,
	get_paid_requests,
	get_rows_to_compare,
	get_salary_summary,
	reject_overlapping_request,
)
from ms_hrms.request_approvers import decide

EMPLOYEE = "_Test Overtime Employee"
DAY = "2026-10-28"
NEXT_DAY = "2026-10-29"
DAY_SHIFT = (f"{DAY} 09:00:00", f"{DAY} 17:00:00")
NIGHT_SHIFT = (f"{DAY} 22:00:00", f"{NEXT_DAY} 06:00:00")


class UnitTestOvertimeCalculation(UnitTestCase):
	"""The check-ins are written straight to the table, for an employee that does not exist,
	and each test's are rolled back: no test records are needed and nothing is committed."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("overtime_test")
		self.addCleanup(frappe.db.rollback, save_point="overtime_test")

	def add_checkin(self, log_type, time, shift=DAY_SHIFT, employee=EMPLOYEE):
		"""time: a time on DAY, or a full datetime."""
		checkin = frappe.new_doc("Employee Checkin")
		checkin.update(
			{
				"name": frappe.generate_hash(length=10),
				"employee": employee,
				"log_type": log_type,
				"time": time if " " in time else f"{DAY} {time}",
				"shift_start": shift[0] if shift else None,
				"shift_end": shift[1] if shift else None,
			}
		)
		checkin.db_insert()

	def get_request(self, from_time, to_time):
		return frappe._dict(
			employee=EMPLOYEE,
			overtime_date=DAY,
			overtime_type="Normal Working Day",
			from_time=from_time,
			to_time=to_time,
		)

	def get_actual_hours(self, from_time, to_time):
		return OvertimeCalculation.calculate_actual_hours(self.get_request(from_time, to_time))

	def get_calculated_hours(self, from_time, to_time, actual_hours, minimum=0.5):
		"""The hours paid by a policy with this minimum, through calculate_request_amount."""
		policy = frappe._dict(
			minimum_overtime=minimum,
			overtime_policy_rule=[
				frappe._dict(
					enabled=1, overtime_type="Normal Working Day", from_hour=0, to_hour=24, multiplier=1.5
				)
			],
		)
		doc = frappe.new_doc("Overtime Calculation")
		with (
			patch.object(frappe, "get_cached_doc", return_value=policy),
			patch.object(OvertimeCalculation, "get_hourly_rate", return_value=100),
		):
			return doc.calculate_request_amount(self.get_request(from_time, to_time), actual_hours)[0]

	def check(self, request, check_in, check_out, expected, shift=DAY_SHIFT):
		if check_in:
			self.add_checkin("IN", check_in, shift)
		if check_out:
			self.add_checkin("OUT", check_out, shift)
		actual_hours = self.get_actual_hours(*request)
		self.assertEqual(actual_hours, expected)
		return actual_hours

	# Actual hours

	def test_01_before_shift(self):
		self.check(("08:27:00", "09:00:00"), "08:27:31", "17:40:18", 0.54)

	def test_02_short_before_shift(self):
		self.check(("08:46:00", "09:00:00"), "08:46:26", "19:09:13", 0.23)

	def test_03_after_shift(self):
		self.check(("17:00:00", "17:30:00"), "08:27:31", "17:40:18", 0.5)

	def test_04_before_and_after_shift(self):
		self.check(("08:00:00", "18:00:00"), "08:30:00", "17:45:00", 1.25)

	def test_05_checked_in_after_shift_start(self):
		self.check(("08:00:00", "09:00:00"), "09:05:00", "17:00:00", 0)

	def test_06_within_shift(self):
		self.check(("10:00:00", "12:00:00"), "08:30:00", "17:45:00", 0)

	def test_07_before_shift_without_check_in(self):
		self.check(("08:00:00", "09:00:00"), None, "17:30:00", 0)

	def test_08_after_shift_without_check_in(self):
		self.check(("17:00:00", "18:00:00"), None, "17:30:00", 0.5)

	def test_09_without_check_out(self):
		self.check(("08:00:00", "09:00:00"), "08:30:00", None, 0)

	def test_10_before_night_shift(self):
		self.check(("21:00:00", "22:00:00"), "21:30:00", f"{NEXT_DAY} 06:00:00", 0.5, NIGHT_SHIFT)

	def test_request_past_midnight_after_shift(self):
		shift = (f"{DAY} 15:00:00", f"{DAY} 23:00:00")
		self.check(("23:00:00", "01:00:00"), "15:00:00", f"{NEXT_DAY} 00:30:00", 1.5, shift)

	def test_check_in_on_the_day_before(self):
		shift = (f"{DAY} 00:30:00", f"{DAY} 08:30:00")
		self.check(("00:00:00", "00:30:00"), "2026-10-27 23:50:00", "08:30:00", 0.5, shift)

	def test_checked_out_before_shift_start(self):
		self.check(("08:00:00", "09:00:00"), "08:00:00", "08:40:00", 0.67)

	def test_parts_are_rounded_once_together(self):
		# 17 seconds (0.0047 h) each: 0 if rounded apart, 0.01 together.
		self.check(("08:00:00", "18:00:00"), "08:59:43", "17:00:17", 0.01)

	def test_first_check_in_is_the_earliest_in_of_the_shift(self):
		self.add_checkin("IN", "08:50:00")
		self.add_checkin("IN", "08:30:00")
		# None of these is an IN of this employee's shift.
		self.add_checkin(None, "08:05:00")
		self.add_checkin("OUT", "08:10:00")
		self.add_checkin("IN", "08:15:00", shift=None)
		self.add_checkin("IN", "08:20:00", shift=(f"{DAY} 08:00:00", f"{DAY} 16:00:00"))
		self.add_checkin("IN", "08:00:00", employee="_Test Other Overtime Employee")
		self.add_checkin("OUT", "17:00:00")
		self.assertEqual(self.get_actual_hours("08:00:00", "09:00:00"), 0.5)

	# The policy's minimum, on the request's total

	def test_minimum_met_before_shift(self):
		request = ("08:27:00", "09:00:00")
		actual_hours = self.check(request, "08:27:31", "17:40:18", 0.54)
		self.assertEqual(self.get_calculated_hours(*request, actual_hours), 0.54)

	def test_minimum_not_met(self):
		request = ("08:46:00", "09:00:00")
		actual_hours = self.check(request, "08:46:26", "19:09:13", 0.23)
		self.assertEqual(self.get_calculated_hours(*request, actual_hours), 0)

	def test_minimum_met_before_and_after_shift(self):
		request = ("08:00:00", "18:00:00")
		actual_hours = self.check(request, "08:30:00", "17:45:00", 1.25)
		self.assertEqual(self.get_calculated_hours(*request, actual_hours), 1.25)

	def test_minimum_is_on_the_total_not_each_part(self):
		request = ("08:00:00", "18:00:00")
		actual_hours = self.check(request, "08:42:00", "17:18:00", 0.6)
		self.assertEqual(self.get_calculated_hours(*request, actual_hours), 0.6)

	# Weekly Off and Public Holiday

	def get_day_off_hours(self, holiday):
		self.add_checkin("IN", "09:30:00")
		self.add_checkin("OUT", "17:30:00")
		request = self.get_request("09:00:00", "18:00:00")
		request.overtime_type = "Weekly Off"
		with (
			patch.object(overtime_calculation, "get_holiday_list_for_employee", return_value="List"),
			patch.object(overtime_calculation, "is_holiday", return_value=holiday),
		):
			return (
				OvertimeCalculation.calculate_actual_hours(request),
				OvertimeCalculation.get_day_off_note(request),
			)

	def test_all_hours_count_on_a_holiday(self):
		self.assertEqual(self.get_day_off_hours(holiday=True), (8, None))

	def test_only_hours_outside_the_shift_count_when_not_a_holiday(self):
		hours, note = self.get_day_off_hours(holiday=False)
		self.assertEqual(hours, 0.5)
		self.assertTrue(note)

	# Paid once

	def add_request(self, from_time, to_time, date=DAY, status="Approved", docstatus=0):
		request = frappe.new_doc("Overtime Request")
		request.update(
			{
				"name": frappe.generate_hash(length=10),
				"employee": EMPLOYEE,
				"overtime_date": date,
				"from_time": from_time,
				"to_time": to_time,
				"status": status,
				"docstatus": docstatus,
			}
		)
		request.db_insert()
		return frappe.get_doc("Overtime Request", request.name)

	def test_overlapping_requests(self):
		first = self.add_request("17:00:00", "19:00:00")
		second = self.add_request("18:00:00", "20:00:00")
		touching = self.add_request("20:00:00", "21:00:00")
		night = self.add_request("23:00:00", "01:00:00")
		next_day = self.add_request("00:30:00", "02:00:00", date=NEXT_DAY)
		self.add_request("17:00:00", "21:00:00", status="Rejected")
		self.add_request("17:00:00", "21:00:00", docstatus=2)
		self.assertEqual(
			get_overlapping_requests([first, second, touching, night]),
			{
				first.name: [second.name],
				second.name: [first.name],
				# With a request that is not being collected.
				night.name: [next_day.name],
			},
		)

	def test_paid_requests(self):
		def add(doctype, **values):
			doc = frappe.new_doc(doctype)
			doc.update({"name": frappe.generate_hash(length=10), **values})
			doc.db_insert()

		def add_calculation(request, docstatus, amount=100):
			calculation = frappe.generate_hash(length=10)
			add(
				"Overtime Calculation Detail",
				parent=calculation,
				parenttype="Overtime Calculation",
				parentfield="overtime_details",
				employee=EMPLOYEE,
				overtime_request=request,
				overtime_amount=amount,
				processed=1,
			)
			add(
				"Additional Salary",
				employee=EMPLOYEE,
				ref_doctype="Overtime Calculation",
				ref_docname=calculation,
				docstatus=docstatus,
			)
			return calculation

		draft = add_calculation("_Test Draft", 0)
		submitted = add_calculation("_Test Submitted", 1)
		add_calculation("_Test Cancelled", 2)
		add_calculation("_Test Nothing Paid", 1, amount=0)
		self.assertEqual(
			get_paid_requests(
				["_Test Draft", "_Test Submitted", "_Test Cancelled", "_Test Nothing Paid", "_Test New"]
			),
			{"_Test Draft": draft, "_Test Submitted": submitted},
		)

	def test_rows_compare_what_is_paid(self):
		row = frappe._dict(overtime_request="R", overtime_date=DAY, overtime_amount=100, issue_type=None)
		self.assertEqual(
			get_rows_to_compare([row]), get_rows_to_compare([frappe._dict(row, issue_type="", issue="x")])
		)
		for change in ({"overtime_amount": 100.01}, {"issue_type": "Overlap"}, {"salary_component": "C"}):
			self.assertNotEqual(
				get_rows_to_compare([row]), get_rows_to_compare([frappe._dict(row, **change)])
			)

	def test_salary_component_is_where_overtime_is_paid(self):
		policy = frappe._dict(salary_component="Overtime", calculation_salary_component="Basic")
		doc = frappe.new_doc("Overtime Calculation")
		with patch.object(frappe, "get_cached_doc", return_value=policy):
			self.assertEqual(doc.get_salary_component(), "Overtime")


class OvertimeFlowTestCase(UnitTestCase):
	"""Collecting and paying through the real methods, for a company, employees and
	salaries made here. What the test needs to exist is written straight to the tables,
	commits are off, and everything is rolled back."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("overtime_flow")
		self.addCleanup(frappe.db.rollback, save_point="overtime_flow")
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

		self.key = frappe.generate_hash(length=6)
		self.company = self.add(
			"Company", f"_Test OT {self.key}", abbr=self.key, default_currency="EGP", country="Egypt"
		)
		self.department = self.add(
			"Department", f"_Test OT Dept {self.key}", company=self.company, lft=0, rgt=0
		)
		self.pay_component = self.add(
			"Salary Component", f"_Test OT Pay {self.key}", type="Earning", salary_component_abbr=self.key
		)
		self.basis_component = self.add(
			"Salary Component", f"_Test OT Basis {self.key}", type="Earning", salary_component_abbr=f"B{self.key}"
		)
		self.period = self.add(
			"Payroll Period",
			f"_Test OT Period {self.key}",
			company=self.company,
			start_date="2026-10-26",
			end_date="2026-11-25",
		)
		self.policy = self.add_policy()

	def clear_cache(self):
		for doctype, name in self.made:
			frappe.clear_document_cache(doctype, name)

	def add(self, doctype, name=None, **values):
		doc = frappe.new_doc(doctype)
		doc.update({"name": name or frappe.generate_hash(length=10), **values})
		doc.db_insert()
		for child in doc.get_all_children():
			child.update({"name": frappe.generate_hash(length=10), "parent": doc.name})
			child.db_insert()
		self.made.append((doctype, doc.name))
		return doc.name

	def add_policy(self, multipliers=(1.5, 2), **values):
		return self.add(
			"Overtime Policy",
			**{
				"policy_name": frappe.generate_hash(length=10),
				"company": self.company,
				"status": "Active",
				"effective_from": "2026-01-01",
				"apply_to": "All Employees",
				"calculation_basis": "Basic Salary",
				"salary_component": self.pay_component,
				"minimum_overtime": 0.5,
				"overtime_policy_rule": [
					{
						"overtime_type": "Normal Working Day",
						"enabled": 1,
						"from_hour": from_hour,
						"to_hour": to_hour,
						"multiplier": multiplier,
					}
					for (from_hour, to_hour), multiplier in zip(((0, 1), (1, 24)), multipliers, strict=True)
				],
				**values,
			},
		)

	def add_employee(self, base=2400, earnings=(), assignment=True, **values):
		"""base 2400: an hourly rate of 10. earnings: rows of their salary structure."""
		employee = self.add(
			"Employee",
			**{
				"employee_name": frappe.generate_hash(length=5),
				"company": self.company,
				"department": self.department,
				"status": "Active",
				"date_of_joining": "2020-01-01",
				**values,
			},
		)
		if assignment:
			structure = self.add(
				"Salary Structure", company=self.company, docstatus=1, earnings=list(earnings)
			)
			self.assignment = self.add(
				"Salary Structure Assignment",
				employee=employee,
				company=self.company,
				salary_structure=structure,
				from_date="2026-01-01",
				base=base,
				docstatus=1,
			)
		return employee

	def add_request(self, employee, from_time, to_time, date=DAY, worked=True, **values):
		"""An approved request, and check-ins that cover it when worked."""
		name = self.add(
			"Overtime Request",
			**{
				"employee": employee,
				"employee_name": frappe.db.get_value("Employee", employee, "employee_name"),
				"department": self.department,
				"company": self.company,
				"overtime_date": date,
				"overtime_type": "Normal Working Day",
				"from_time": from_time,
				"to_time": to_time,
				"reason": "Test",
				"status": "Approved",
				**values,
			},
		)
		if worked and not frappe.db.exists("Employee Checkin", {"employee": employee, "shift_start": f"{date} 09:00:00"}):
			for log_type, time in (("IN", "08:00:00"), ("OUT", "23:30:00")):
				self.add(
					"Employee Checkin",
					employee=employee,
					log_type=log_type,
					time=f"{date} {time}",
					shift_start=f"{date} 09:00:00",
					shift_end=f"{date} 17:00:00",
				)
		return name

	def calculate(self, employee=None, policy=None, collect=True):
		doc = frappe.get_doc(
			{
				"doctype": "Overtime Calculation",
				"company": self.company,
				"payroll_period": self.period,
				"from_date": "2026-10-26",
				"to_date": "2026-11-25",
				"overtime_policy": policy or self.policy,
				"apply_to": "Employee" if employee else "All Employees",
				"employee": employee,
			}
		).insert()
		if collect:
			overtime_calculation.build_details(doc.name)
			doc.reload()
		return doc

	def create(self, doc):
		frappe.db.savepoint("overtime_create")
		try:
			overtime_calculation.create_additional_salaries(doc.name)
		except Exception:
			frappe.db.rollback(save_point="overtime_create")
			raise
		return self.get_salaries(doc)

	def get_salaries(self, doc):
		return dict(
			frappe.get_all(
				"Additional Salary", {"ref_docname": doc.name}, ["employee", "amount"], as_list=True
			)
		)

	def assert_refused(self, text, function, *args, **kwargs):
		with self.assertRaises(frappe.ValidationError) as raised:
			function(*args, **kwargs)
		self.assertIn(text, str(raised.exception))
		return str(raised.exception)


class UnitTestOvertimeRate(OvertimeFlowTestCase):
	def get_row(self, employee, policy=None, to_time="19:00:00"):
		self.add_request(employee, "17:00:00", to_time)
		doc = self.calculate(employee, policy)
		return doc, doc.overtime_details[0]

	def assert_rate_issue(self, row, text):
		self.assertEqual((row.issue_type, row.hourly_rate, row.overtime_amount), ("Rate", 0, 0))
		self.assertEqual((row.calculated_hours, row.multiplier), (2, 1.75))
		self.assertIn(text, row.issue)

	def test_base_of_zero(self):
		doc, row = self.get_row(self.add_employee(base=0))
		self.assert_rate_issue(row, self.assignment)
		self.assert_refused(row.overtime_request, self.create, doc)
		self.assertEqual(self.get_salaries(doc), {})

	def test_one_rate_missing_stops_every_employee(self):
		paid, unpaid, other = self.add_employee(), self.add_employee(base=0), self.add_employee(assignment=False)
		requests = {e: self.add_request(e, "17:00:00", "19:00:00") for e in (paid, unpaid, other)}
		doc = self.calculate()
		rows = {row.employee: row for row in doc.overtime_details}
		self.assertEqual((rows[paid].issue_type, rows[paid].overtime_amount), ("", 35))
		self.assert_rate_issue(rows[unpaid], "Base")
		self.assert_rate_issue(rows[other], "No submitted Salary Structure Assignment")
		# Collecting lists them all, and so does the refusal.
		shown = str(frappe.local.message_log)
		message = self.assert_refused(requests[unpaid], self.create, doc)
		for text in (shown, message):
			self.assertIn(requests[unpaid], text)
			self.assertIn(requests[other], text)
			self.assertNotIn(requests[paid], text)
		self.assertEqual(self.get_salaries(doc), {})
		self.assertEqual(frappe.db.get_value("Overtime Calculation", doc.name, "status"), "Calculated")

	def test_assignment_after_the_period_or_not_submitted(self):
		for values in ({"from_date": "2026-11-26"}, {"docstatus": 0}):
			employee = self.add_employee()
			frappe.db.set_value("Salary Structure Assignment", self.assignment, values)
			self.assert_rate_issue(self.get_row(employee)[1], "No submitted Salary Structure Assignment")

	def test_salary_component(self):
		policy = self.add_policy(
			calculation_basis="Salary Component", calculation_salary_component=self.basis_component
		)
		component = {"salary_component": self.basis_component}
		for earnings, text in (
			([], "is not in the earnings"),
			([{**component, "amount": 0}], "has no amount"),
			([{**component, "amount": 2400, "amount_based_on_formula": 1, "formula": "base"}], "formula"),
		):
			# A Base does not stand in for the component.
			_doc, row = self.get_row(self.add_employee(base=2400, earnings=earnings), policy)
			self.assert_rate_issue(row, text)
			self.assertNotIn("2400", row.issue)
		doc, row = self.get_row(self.add_employee(base=0, earnings=[{**component, "amount": 2400}]), policy)
		self.assertEqual((row.issue_type, row.hourly_rate, row.overtime_amount), ("", 10, 35))
		self.assertEqual(self.create(doc), {row.employee: 35})

	def test_gross_salary(self):
		policy = self.add_policy(calculation_basis="Gross Salary")
		earnings = [{"salary_component": self.basis_component, "amount": 2400}]
		self.assertEqual(self.get_row(self.add_employee(0, earnings), policy)[1].overtime_amount, 35)
		self.assert_rate_issue(self.get_row(self.add_employee(), policy)[1], "no fixed amounts")

	def test_amounts(self):
		policy = frappe.get_doc("Overtime Policy", self.policy)
		doc = frappe.new_doc("Overtime Calculation")
		doc.update({"overtime_policy": policy.name, "to_date": "2026-11-25"})
		request = frappe._dict(employee=self.add_employee(), overtime_type="Normal Working Day")
		self.assertEqual(doc.calculate_request_amount(request, 0.54), (0.54, 8.1, 1.5, 10))
		self.assertEqual(doc.calculate_request_amount(request, 2), (2, 35, 1.75, 10))

	def test_the_rate_is_checked_before_rounding(self):
		# 1 / 240 rounds to 0.00, but is a rate.
		_doc, row = self.get_row(self.add_employee(base=1))
		self.assertEqual((row.issue_type, row.hourly_rate, row.overtime_amount), ("", 0, 0.01))

	def test_nothing_to_pay_is_not_a_rate_issue(self):
		_doc, row = self.get_row(self.add_employee(base=0), to_time="17:20:00")
		self.assertEqual((row.issue_type, row.actual_hours, row.calculated_hours), ("", 0.33, 0))
		_doc, row = self.get_row(self.add_employee(), self.add_policy(multipliers=(0, 0)))
		self.assertEqual((row.issue_type, row.hourly_rate, row.overtime_amount), ("", 10, 0))

	def test_other_issues_come_first(self):
		overlapping = self.add_employee(base=0)
		self.add_request(overlapping, "17:00:00", "19:00:00")
		self.add_request(overlapping, "18:00:00", "20:00:00")
		self.add_request(self.add_employee(base=0, status="Inactive"), "17:00:00", "19:00:00")
		self.add_request(self.add_employee(base=0), "17:00:00", "19:00:00", overtime_type="Public Holiday")
		self.assertEqual(
			sorted(row.issue_type for row in self.calculate().overtime_details),
			["Overlap", "Overlap", "Policy", "Skipped"],
		)

	def test_policy_errors_stop_the_calculation(self):
		# Whatever the employee's own data.
		for values, text in (
			({"calculation_basis": "Fixed Hourly Rate", "fixed_hourly_rate": 0}, "Fixed Hourly Rate"),
			({"calculation_basis": "Other"}, "Unsupported Calculation Basis"),
		):
			employee = self.add_employee(assignment=False)
			self.assert_refused(text, self.get_row, employee, self.add_policy(**values))

	def test_fixed_rate_needs_an_assignment(self):
		policy = self.add_policy(calculation_basis="Fixed Hourly Rate", fixed_hourly_rate=10)
		self.assertEqual(self.get_row(self.add_employee(base=0), policy)[1].overtime_amount, 35)
		self.assert_rate_issue(self.get_row(self.add_employee(assignment=False), policy)[1], "No submitted")

	def test_rate_corrected_after_collecting(self):
		doc, row = self.get_row(self.add_employee(base=0))
		frappe.db.set_value("Salary Structure Assignment", self.assignment, "base", 2400)
		self.assert_refused("Collect Overtime again", self.create, doc)
		overtime_calculation.build_details(doc.name)
		self.assertEqual(self.create(doc), {row.employee: 35})

	def test_rate_changed_after_collecting(self):
		doc, row = self.get_row(self.add_employee())
		frappe.db.set_value("Salary Structure Assignment", self.assignment, "base", 4800)
		self.assert_refused("Collect Overtime again", self.create, doc)
		self.assertEqual(self.get_salaries(doc), {})
		overtime_calculation.build_details(doc.name)
		self.assertEqual(self.create(doc), {row.employee: 70})


class UnitTestOvertimeOverlap(OvertimeFlowTestCase):
	def setUp(self):
		super().setUp()
		self.employee = self.add_employee()

	def get_reviews(self, *periods):
		"""What rejecting each of these requests would leave, all of them being reviewed."""
		names = [
			self.add_request(self.employee, from_time, to_time, date, worked=False)
			for from_time, to_time, date in (period if len(period) == 3 else (*period, DAY) for period in periods)
		]
		reviews = get_overlap_reviews([frappe.get_doc("Overtime Request", name) for name in names])
		return [reviews.get(name) for name in names]

	def get_parts(self, review):
		return [(part["start"][11:16], part["end"][11:16]) for part in review["uncovered"]]

	def test_same_time(self):
		for review in self.get_reviews(("17:00:00", "19:00:00"), ("17:00:00", "19:00:00")):
			self.assertTrue(review["overlaps"][0]["full"])
			self.assertEqual((review["uncovered"], review["uncovered_hours"]), ([], 0))

	def test_partial(self):
		first, second = self.get_reviews(("17:00:00", "20:15:00"), ("19:15:00", "21:00:00"))
		for review in (first, second):
			overlap = review["overlaps"][0]
			self.assertFalse(overlap["full"])
			self.assertEqual(
				overlap["overlap"], {"start": f"{DAY} 19:15:00", "end": f"{DAY} 20:15:00", "hours": 1}
			)
		self.assertEqual((self.get_parts(second), second["uncovered_hours"]), ([("20:15", "21:00")], 0.75))
		self.assertEqual((self.get_parts(first), first["uncovered_hours"]), ([("17:00", "19:15")], 2.25))

	def test_one_inside_another(self):
		outer, inner = self.get_reviews(("17:00:00", "21:00:00"), ("18:00:00", "19:00:00"))
		self.assertTrue(inner["overlaps"][0]["full"])
		self.assertEqual(inner["uncovered"], [])
		self.assertFalse(outer["overlaps"][0]["full"])
		self.assertEqual(self.get_parts(outer), [("17:00", "18:00"), ("19:00", "21:00")])
		self.assertEqual(outer["uncovered_hours"], 3)

	def test_three_requests(self):
		first, middle, last = self.get_reviews(
			("17:00:00", "19:00:00"), ("18:00:00", "21:00:00"), ("20:00:00", "22:00:00")
		)
		self.assertEqual(self.get_parts(middle), [("19:00", "20:00")])
		self.assertEqual(self.get_parts(first), [("17:00", "18:00")])
		self.assertEqual(self.get_parts(last), [("21:00", "22:00")])
		self.assertEqual([len(review["overlaps"]) for review in (first, middle, last)], [1, 2, 1])

	def test_together_they_cover_it_but_none_does_alone(self):
		review = self.get_reviews(("17:00:00", "21:00:00"), ("16:00:00", "19:00:00"), ("19:00:00", "22:00:00"))[0]
		self.assertEqual([overlap["full"] for overlap in review["overlaps"]], [False, False])
		self.assertEqual(review["uncovered"], [])

	def test_past_midnight(self):
		night, morning = self.get_reviews(("23:00:00", "02:00:00"), ("01:00:00", "03:00:00", NEXT_DAY))
		self.assertEqual(
			night["uncovered"], [{"start": f"{DAY} 23:00:00", "end": f"{NEXT_DAY} 01:00:00", "hours": 2}]
		)
		self.assertEqual(
			morning["uncovered"], [{"start": f"{NEXT_DAY} 02:00:00", "end": f"{NEXT_DAY} 03:00:00", "hours": 1}]
		)

	def test_only_approved_requests_cover(self):
		self.add_request(self.employee, "17:00:00", "21:00:00", status="Pending Approval", worked=False)
		self.add_request(self.employee, "17:00:00", "21:00:00", status="Rejected", worked=False)
		self.add_request(self.employee, "17:00:00", "21:00:00", docstatus=2, worked=False)
		self.add_request(self.add_employee(), "17:00:00", "21:00:00", worked=False)
		# One starting as the other ends does not overlap.
		self.assertEqual(
			self.get_reviews(("17:00:00", "19:00:00"), ("19:00:00", "20:00:00")), [None, None]
		)

	def test_overlap_outside_the_calculation(self):
		# Past midnight on the period's last day, with a request of the next one.
		inside = self.add_request(self.employee, "23:00:00", "01:00:00", "2026-11-25")
		outside = self.add_request(self.employee, "00:30:00", "02:00:00", "2026-11-26")
		doc = self.calculate(self.employee)
		self.assertEqual([row.overtime_request for row in doc.overtime_details], [inside])
		(review,) = get_overlaps_to_review(doc.name)
		self.assertEqual((review["request"], review["docstatus"], review["uncovered_hours"]), (inside, 0, 1.5))
		self.assertEqual(
			[(other["request"], other["collected"]) for other in review["overlaps"]], [(outside, False)]
		)

	def test_rejecting_needs_the_confirmation(self):
		kept = self.add_request(self.employee, "17:00:00", "20:15:00")
		rejected = self.add_request(self.employee, "19:15:00", "21:00:00")
		doc = self.calculate(self.employee)
		review = next(row for row in get_overlaps_to_review(doc.name) if row["request"] == rejected)
		seen = frappe.as_json([[part["start"], part["end"]] for part in review["uncovered"]])

		def reject(**kwargs):
			return reject_overlapping_request(doc.name, rejected, "Twice", **kwargs)

		for kwargs in ({}, {"uncovered": seen}, {"uncovered": seen, "confirmed": "0"}):
			self.assert_refused("Confirm it first", reject, **kwargs)
		for uncovered in (None, "[]", frappe.as_json([[f"{DAY} 20:00:00", f"{DAY} 21:00:00"]])):
			self.assert_refused("changed since", reject, uncovered=uncovered, confirmed=1)

		# The other request is made shorter after the user looked.
		frappe.db.set_value("Overtime Request", kept, "to_time", "20:00:00")
		self.assert_refused("changed since", reject, uncovered=seen, confirmed=1)
		# Or another now covers what they confirmed.
		frappe.db.set_value("Overtime Request", kept, "to_time", "21:00:00")
		self.assert_refused("changed since", reject, uncovered=seen, confirmed=1)
		frappe.db.set_value("Overtime Request", kept, "to_time", "20:15:00")

		self.assertEqual(frappe.db.get_value("Overtime Request", rejected, "status"), "Approved")
		self.assertTrue(reject(uncovered=seen, confirmed="1"))
		self.assertEqual(
			frappe.db.get_value("Overtime Request", rejected, ["status", "docstatus"]), ("Rejected", 0)
		)

		# Its remaining time can be requested, and only that.
		def request(from_time):
			return frappe.get_doc(
				{
					"doctype": "Overtime Request",
					"employee": self.employee,
					"overtime_date": DAY,
					"overtime_type": "Normal Working Day",
					"from_time": from_time,
					"to_time": "21:00:00",
					"reason": "Test",
				}
			).insert(ignore_links=True, ignore_mandatory=True)

		self.assert_refused("overlap", request, "20:14:00")
		new = request("20:15:00")
		self.assertEqual(new.status, "Pending Approval")
		new.status = "Approved"
		new.flags.ignore_links = new.flags.ignore_mandatory = True
		new.save()
		overtime_calculation.build_details(doc.name)
		doc.reload()
		self.assertEqual(
			sorted((row.overtime_request, row.issue_type) for row in doc.overtime_details),
			sorted([(kept, ""), (new.name, "")]),
		)

	def test_full_overlap_needs_no_confirmation_and_one_is_kept(self):
		first = self.add_request(self.employee, "17:00:00", "19:00:00", docstatus=1)
		second = self.add_request(self.employee, "17:00:00", "19:00:00", docstatus=1)
		doc = self.calculate(self.employee)
		self.assert_refused("Give the reason", reject_overlapping_request, doc.name, first, " ")
		# It has nothing to confirm, so what is confirmed is out of date.
		self.assert_refused(
			"changed since", reject_overlapping_request, doc.name, first, "Twice",
			uncovered=[[f"{DAY} 17:00:00", f"{DAY} 18:00:00"]], confirmed=1,
		)  # fmt: skip
		self.assertTrue(reject_overlapping_request(doc.name, first, "Twice"))
		self.assertEqual(frappe.db.get_value("Overtime Request", first, "docstatus"), 2)
		self.assert_refused("no longer overlaps", reject_overlapping_request, doc.name, second, "Twice")
		self.assertEqual(get_overlaps_to_review(doc.name), [])
		overtime_calculation.build_details(doc.name)
		self.assertEqual(self.create(doc), {self.employee: 35})

	def test_review_needs_write_permission(self):
		self.add_request(self.employee, "17:00:00", "19:00:00")
		doc = self.calculate(self.employee)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Guest")
		self.assertRaises(frappe.PermissionError, get_overlaps_to_review, doc.name)
		self.assertRaises(frappe.PermissionError, reject_overlapping_request, doc.name, "R", "Twice")


class UnitTestOvertimeDecision(OvertimeFlowTestCase):
	def setUp(self):
		super().setUp()
		self.approver = self.add_user()
		self.employee = self.add_employee(custom_overtime_approver=self.approver)
		self.addCleanup(frappe.set_user, "Administrator")

	def add_user(self):
		"""With no roles: what they may do is what the request's own rules give them."""
		email = f"{frappe.generate_hash(length=8)}@example.com"
		return self.add("User", email, email=email, first_name="Test", enabled=1, user_type="Website User")

	def get_request_doc(self, status="Pending Approval"):
		name = self.add_request(
			self.employee,
			"17:00:00",
			"19:00:00",
			status=status,
			worked=False,
			date=f"2026-11-{frappe.db.count('Overtime Request', {'employee': self.employee}) + 1:02}",
		)
		doc = frappe.get_doc("Overtime Request", name)
		doc.flags.ignore_permissions = doc.flags.ignore_links = doc.flags.ignore_mandatory = True
		return doc

	def test_only_decided_requests_are_submitted(self):
		for status in ("Draft", "Pending Approval", "Cancelled"):
			doc = self.get_request_doc(status)
			frappe.db.savepoint("overtime_submit")
			self.assert_refused("before it is approved or rejected", doc.submit)
			frappe.db.rollback(save_point="overtime_submit")
			self.assertEqual(frappe.db.get_value("Overtime Request", doc.name, "docstatus"), 0)
		for status in ("Approved", "Rejected"):
			doc = self.get_request_doc(status)
			doc.submit()
			self.assertEqual(
				frappe.db.get_value("Overtime Request", doc.name, ["status", "docstatus"]), (status, 1)
			)

	def test_decided_in_the_app_then_submitted(self):
		for decision in ("Approved", "Rejected"):
			doc = self.get_request_doc()
			# The app's own call saves without these flags: the cost center may be mandatory.
			with patch.object(type(doc), "_validate_links"), patch.object(type(doc), "_validate_mandatory"):
				frappe.set_user(self.add_user())
				self.assertRaises(frappe.PermissionError, decide, doc.doctype, doc.name, decision)
				frappe.set_user(self.approver)
				self.assertEqual(decide(doc.doctype, doc.name, decision, "Because"), decision)
			frappe.set_user("Administrator")
			doc.reload()
			self.assertEqual((doc.status, doc.docstatus, doc.approval_remarks), (decision, 0, "Because"))
			self.assertEqual(doc.approved_by, self.approver if decision == "Approved" else None)
			doc.flags.ignore_links = doc.flags.ignore_mandatory = True
			doc.submit()
			self.assertEqual((doc.status, doc.docstatus), (decision, 1))

	def test_decided_in_the_desk_then_submitted(self):
		for decision in ("Approved", "Rejected"):
			doc = self.get_request_doc()
			other = frappe.get_doc(doc.doctype, doc.name)
			doc.status = other.status = decision
			other.flags.update(doc.flags)
			frappe.set_user(self.add_user())
			self.assert_refused("not authorized", other.save)
			frappe.set_user(self.approver)
			doc.save()
			self.assertEqual((doc.status, doc.docstatus), (decision, 0))
			doc.submit()
			self.assertEqual((doc.status, doc.docstatus), (decision, 1))
			frappe.set_user("Administrator")

	def test_a_submitted_pending_request_cannot_be_decided(self):
		"""Those submitted before only decided ones could be."""
		for status in ("Approved", "Rejected"):
			doc = self.get_request_doc()
			frappe.db.set_value("Overtime Request", doc.name, "docstatus", 1)
			frappe.set_user(self.approver)
			self.assert_refused("not awaiting approval", decide, doc.doctype, doc.name, status)
			frappe.set_user("Administrator")
			doc.reload()
			doc.status = status
			self.assertRaises(frappe.UpdateAfterSubmitError, doc.save)
			# Its time can be requested again only once it is cancelled.
			new = frappe.copy_doc(doc)
			new.update({"status": "Pending Approval", "docstatus": 0})
			new.flags.ignore_links = new.flags.ignore_mandatory = True
			self.assert_refused("overlap", new.insert)
			doc = frappe.get_doc(doc.doctype, doc.name)
			doc.cancel()
			new.insert()
			self.assertEqual((new.status, new.docstatus), ("Pending Approval", 0))

	def test_pending_requests_are_listed_not_collected(self):
		def add(date, **values):
			return self.add_request(self.employee, "17:00:00", "19:00:00", date, **values)

		pending = {"status": "Pending Approval"}
		draft = add("2026-11-02", **pending)
		submitted = add("2026-11-03", docstatus=1, **pending)
		others = [
			add("2026-11-04", docstatus=2, **pending),
			add("2026-11-26", **pending),
			add("2026-11-05", company="Other", **pending),
			add("2026-11-08", status="Rejected"),
		]
		other_employee = self.add_request(self.add_employee(), "17:00:00", "19:00:00", **pending)

		# With nothing to collect they are in the message that says so.
		message = self.assert_refused("No Approved Overtime Requests", self.calculate, self.employee)
		self.assertIn(draft, message)
		self.assertIn(submitted, message)
		frappe.db.set_value("Overtime Calculation", {"company": self.company}, "docstatus", 2)

		approved = add("2026-11-01")
		frappe.local.message_log = []
		doc = self.calculate(self.employee)
		shown = str(frappe.local.message_log)
		for name in (draft, submitted):
			self.assertEqual(shown.count(name), 1)
		self.assertEqual(shown.count("Submitted: it can no longer"), 1)
		self.assertLess(shown.index(submitted), shown.index("Submitted: it can no longer"))
		for name in (*others, other_employee, approved):
			self.assertNotIn(name, shown)
		self.assertEqual([row.overtime_request for row in doc.overtime_details], [approved])
		self.assertEqual((doc.total_requests, doc.total_calculated_hours, doc.total_overtime_amount), (1, 2, 35))
		self.assertEqual(self.create(doc), {self.employee: 35})

		# When everything approved is paid, they are still listed.
		frappe.db.set_value("Overtime Calculation", doc.name, "payroll_period", None)
		message = self.assert_refused("already paid", self.calculate, self.employee)
		self.assertIn(draft, message)


class UnitTestOvertimeSummary(OvertimeFlowTestCase):
	TABLES = (
		"Overtime Calculation",
		"Overtime Calculation Detail",
		"Overtime Request",
		"Additional Salary",
		"Overtime Policy",
		"Version",
		"Comment",
	)

	def get_data(self):
		return {
			table: frappe.db.sql(f"select * from `tab{table}` order by name") for table in self.TABLES
		}

	def get_reasons(self, groups):
		return {group["title"]: [row["request"] for row in group["requests"]] for group in groups}

	def test_summary_is_what_is_created(self):
		paid, other, overlapping = self.add_employee(), self.add_employee(base=4800), self.add_employee()
		self.add_request(paid, "17:00:00", "19:00:00")
		self.add_request(paid, "17:00:00", "17:40:00", NEXT_DAY)
		self.add_request(other, "17:00:00", "19:00:00")
		overlaps = [self.add_request(overlapping, "17:00:00", to_time) for to_time in ("19:00:00", "20:00:00")]
		# The same employee, paid for another day.
		self.add_request(overlapping, "17:00:00", "19:00:00", NEXT_DAY)
		skipped = self.add_request(self.add_employee(status="Inactive"), "17:00:00", "19:00:00")
		minimum = self.add_request(paid, "17:00:00", "17:20:00", "2026-11-01")
		no_hours = self.add_request(paid, "17:00:00", "19:00:00", "2026-11-02", worked=False)
		policy = frappe.get_doc("Overtime Policy", self.policy)
		self.add(
			"Overtime Policy Rule",
			parent=policy.name,
			parenttype="Overtime Policy",
			parentfield="overtime_policy_rule",
			overtime_type="Public Holiday",
			enabled=1,
			from_hour=0,
			to_hour=24,
			multiplier=0,
		)
		self.add(
			"Overtime Policy Rule",
			parent=policy.name,
			parenttype="Overtime Policy",
			parentfield="overtime_policy_rule",
			overtime_type="Weekly Off",
			enabled=1,
			from_hour=0,
			to_hour=24,
			multiplier=2,
		)
		frappe.clear_document_cache("Overtime Policy", policy.name)
		note = self.add_request(
			paid, "17:00:00", "19:00:00", "2026-11-03", worked=False, overtime_type="Weekly Off"
		)
		holidays = patch.object(overtime_calculation, "is_holiday", return_value=True)
		lists = patch.object(overtime_calculation, "get_holiday_list_for_employee", return_value="List")
		with holidays, lists:
			multiplier = self.add_request(
				other, "17:00:00", "19:00:00", "2026-11-04", overtime_type="Public Holiday"
			)
			pending = [
				self.add_request(paid, "17:00:00", "19:00:00", f"2026-11-0{5 + docstatus}",
					status="Pending Approval", docstatus=docstatus)
				for docstatus in (0, 1)
			]  # fmt: skip
			doc = self.calculate()

			before = self.get_data()
			summary = get_salary_summary(doc.name)
			self.assertEqual(self.get_data(), before)

			self.assertEqual(summary["blocked"], [])
			reasons = self.get_reasons(summary["unpaid"])
			self.assertCountEqual(reasons.pop("Overlapping requests"), overlaps)
			self.assertEqual(
				reasons,
				{
					"Employees skipped": [skipped],
					"Below the policy's minimum, or rounded down to zero": [minimum],
					"No actual hours": [no_hours],
					"With a note": [note],
					"The policy's multiplier is zero": [multiplier],
				},
			)
			self.assertEqual(
				[(row["request"], row["submitted"]) for row in summary["pending"]],
				[(pending[0], False), (pending[1], True)],
			)
			self.assertIn("Apply To: Employee", summary["next_step"])

			# Every request is either paid or under one reason.
			unpaid = [name for names in self.get_reasons(summary["unpaid"]).values() for name in names]
			self.assertEqual(len(unpaid), len(set(unpaid)))
			created = self.create(doc)
		self.assertEqual((summary["employees"], summary["total"]), (len(created), sum(created.values())))
		self.assertEqual(created, {paid: 35 + 10.05, other: 70, overlapping: 35})
		doc.reload()
		self.assertEqual(
			sorted(unpaid), sorted(row.overtime_request for row in doc.overtime_details if not row.processed)
		)

	def test_what_blocks_is_shown_with_nothing_to_pay(self):
		self.add_request(self.add_employee(), "17:00:00", "19:00:00")
		rate = self.add_request(self.add_employee(base=0), "17:00:00", "19:00:00")
		policy = self.add_request(
			self.add_employee(), "17:00:00", "19:00:00", overtime_type="Public Holiday"
		)
		doc = self.calculate()
		summary = get_salary_summary(doc.name)
		self.assertEqual((summary["employees"], summary["total"], summary["unpaid"]), (0, 0, []))
		self.assertEqual([group["requests"][0]["request"] for group in summary["blocked"]], [rate, policy])
		message = self.assert_refused(rate, self.create, doc)
		self.assertIn(policy, message)

	def test_an_employee_calculation_resolves_first(self):
		employee = self.add_employee()
		self.add_request(employee, "17:00:00", "19:00:00")
		doc = self.calculate(employee)
		self.assertIsNone(get_salary_summary(doc.name)["next_step"])
		self.add_request(employee, "17:00:00", "19:00:00", NEXT_DAY, status="Pending Approval")
		next_step = get_salary_summary(doc.name)["next_step"]
		self.assertIn("before creating", next_step)
		self.assertNotIn("Apply To", next_step)
		self.create(doc)
		self.assert_refused("already exists", self.calculate, employee)

	def test_summary_checks_what_creating_does(self):
		employee = self.add_employee()
		self.add_request(employee, "17:00:00", "19:00:00")
		doc = self.calculate(employee)
		frappe.db.set_value("Salary Structure Assignment", self.assignment, "base", 4800)
		self.assert_refused("Collect Overtime again", get_salary_summary, doc.name)
		overtime_calculation.build_details(doc.name)
		self.create(doc)
		self.assert_refused("after calculation is completed", get_salary_summary, doc.name)

	def test_summary_needs_write_permission(self):
		employee = self.add_employee()
		self.add_request(employee, "17:00:00", "19:00:00")
		doc = self.calculate(employee)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Guest")
		self.assertRaises(frappe.PermissionError, get_salary_summary, doc.name)

	def test_what_is_left_is_paid_by_an_employee_calculation(self):
		employee, other = self.add_employee(), self.add_employee()
		self.add_request(other, "17:00:00", "19:00:00")
		self.add_request(employee, "17:00:00", "19:00:00", NEXT_DAY)
		kept, rejected = (self.add_request(employee, "17:00:00", "18:00:00") for _i in range(2))
		doc = self.calculate()
		self.assertEqual(self.create(doc), {employee: 35, other: 35})
		self.assert_refused("already exists", self.calculate)

		reject_overlapping_request(doc.name, rejected, "Twice")
		left = self.calculate(employee)
		self.assertEqual([row.overtime_request for row in left.overtime_details], [kept])
		summary = get_salary_summary(left.name)
		self.assertEqual((summary["employees"], summary["total"]), (1, 15))
		self.assertEqual(self.create(left), {employee: 15})

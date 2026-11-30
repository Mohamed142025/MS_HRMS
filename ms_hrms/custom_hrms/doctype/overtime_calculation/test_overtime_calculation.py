# Copyright (c) 2026, Mohamed Sayed and Contributors
# See license.txt

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from ms_hrms.custom_hrms.doctype.overtime_calculation import overtime_calculation
from ms_hrms.custom_hrms.doctype.overtime_calculation.overtime_calculation import (
	OvertimeCalculation,
	get_overlapping_requests,
	get_paid_requests,
	get_rows_to_compare,
)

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

# Copyright (c) 2026, Mohamed Sayed and Contributors
# See license.txt

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase
from frappe.utils import get_datetime, getdate

from ms_hrms import penalty_guard, permission_attendance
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


class UnitTestPenaltyDuplicates(AttendancePenaltyTestCase):
	def get_days(self, doc):
		return [(row.employee, str(row.attendance_date)) for row in doc.details]

	def add_old_processing(self, employee, day=DAY, **values):
		"""As submitted before the details kept the attendance's name."""
		return self.add(
			"Attendance Penalty Processing",
			payroll_period=self.period,
			from_date=FROM,
			to_date=TO,
			status="Submitted",
			docstatus=1,
			details=[
				{
					"employee": employee,
					"attendance_date": day,
					"payroll_period": self.period,
					"penalty_type": "Late Entry",
					"policy": self.policy,
					"occurrence_number": 1,
					"deduction_type": "Hour",
					"parenttype": "Attendance Penalty Processing",
					"parentfield": "details",
					**values,
				}
			],
		)

	def test_details_keep_the_attendance(self):
		employee = self.add_employee()
		names = [self.add_attendance(employee, day) for day in (DAY, DAY_2)]
		doc = self.submit(self.make_processing(employee))
		self.assertEqual(
			frappe.get_all("Attendance Penalty Detail", {"parent": doc.name}, pluck="attendance", order_by="idx"),
			names,
		)
		other = self.make_processing(employee=self.add_employee(), save=False)
		other.append("details", {**doc.details[0].as_dict(), "name": None, "attendance": None})
		self.assert_refused("attendance", other.before_submit)

	def test_days_already_submitted_are_left_out(self):
		employee, other = self.add_employee(), self.add_employee()
		self.add_attendance(employee)
		first = self.submit(self.make_processing(employee))
		self.add_attendance(employee, DAY_2)
		self.add_attendance(other)
		frappe.local.message_log = []
		doc = self.make_processing()
		self.assertEqual(sorted(self.get_days(doc)), sorted([(employee, DAY_2), (other, DAY)]))
		message = str(frappe.local.message_log)
		for text in (employee, frappe.utils.formatdate(DAY), first.name):
			self.assertIn(text, message)
		self.assertNotIn(other, message)
		self.submit(doc)
		self.assertEqual(sum(row.amount for row in self.get_salaries(doc)), 20)

	def test_attendance_marked_again_is_not_penalized_twice(self):
		employee = self.add_employee()
		old = self.add_attendance(employee)
		self.submit(self.make_processing(employee))
		draft = self.make_processing(self.add_employee(), save=False)
		# However it was cancelled.
		frappe.db.set_value("Attendance", old, "docstatus", 2)
		new = self.add_attendance(employee, in_time="11:00:00")
		self.assertEqual(self.make_processing(employee, save=False).details, [])
		for fieldname, value in calculate_for_employee(
			employee, FROM, TO, frappe.get_doc("Attendance Penalty Policy", self.policy), self.period
		)[0].items():
			draft.details or draft.append("details", {})
			draft.details[0].set(fieldname, value)
		self.assertEqual(draft.details[0].attendance, new)
		draft.insert()
		self.assert_refused("already in a submitted processing", self.submit, draft)

	def test_old_details_without_attendance(self):
		employee, other = self.add_employee(), self.add_employee()
		drafts = {}
		for name, day in ((employee, DAY), (employee, DAY_2), (other, DAY)):
			self.add_attendance(name, day)
		for key, keep in (("same", (employee, DAY)), ("day", (employee, DAY_2)), ("employee", (other, DAY))):
			drafts[key] = self.make_processing(save=False)
			drafts[key].details = [
				row for row in drafts[key].details if (row.employee, str(row.attendance_date)) == keep
			]
			drafts[key].insert()
		old = self.add_old_processing(employee)
		self.assert_refused([old, employee, frappe.utils.formatdate(DAY)], self.submit, drafts["same"])
		self.submit(drafts["day"])
		self.submit(drafts["employee"])

	def test_a_cancelled_processing_does_not_count(self):
		employee = self.add_employee()
		self.add_attendance(employee, in_time="10:00:00", out_time="16:00:00")
		doc = self.submit(self.make_processing(employee))
		# Late and early on the same day, in the same processing.
		self.assertEqual([row.penalty_type for row in doc.details], ["Late Entry", "Early Exit"])
		self.assertEqual(self.get_salaries(doc)[0].amount, 20)
		doc = frappe.get_doc(doc.doctype, doc.name)
		doc.cancel()
		self.assertEqual(self.get_salaries(doc), [])
		again = self.submit(self.make_processing(employee))
		self.assertEqual([row.occurrence_number for row in again.details], [1, 2])

		# Also when its details were not cancelled with it.
		other = self.add_employee()
		self.add_attendance(other)
		frappe.db.set_value("Attendance Penalty Processing", self.add_old_processing(other), "docstatus", 2)
		self.assertEqual(self.get_days(self.make_processing(other)), [(other, DAY)])

	def test_nothing_new(self):
		employee = self.add_employee()
		self.add_attendance(employee)
		draft = self.make_processing(employee)
		first = self.submit(self.make_processing(employee))
		frappe.local.message_log = []
		draft.get_attendance()
		self.assertIn("There are no new penalties", str(frappe.local.message_log))
		self.assertIn(first.name, str(frappe.local.message_log))
		self.assertEqual((draft.details, draft.status, draft.grand_total), ([], "Draft", 0))
		draft.save()
		self.assertEqual(frappe.db.count("Attendance Penalty Detail", {"parent": draft.name}), 0)
		self.assert_refused("Get Attendance", self.submit, draft)

	def test_two_collected_before_either_is_submitted(self):
		employee = self.add_employee()
		self.add_attendance(employee)
		first, second = self.make_processing(employee), self.make_processing()
		self.submit(first)
		self.assert_refused([first.name, employee], self.submit, second)
		self.assertEqual(self.get_salaries(second), [])
		self.assertEqual(frappe.db.get_value(second.doctype, second.name, ["docstatus", "status"]), (0, "Calculated"))

	def test_occurrences_continue_and_count_once(self):
		employee = self.add_employee()
		policy = self.add_policy(allowed_grace_occurrences=1)
		self.add_attendance(employee)
		self.add_attendance(employee, DAY_2, in_time="09:10:00")
		self.submit(self.make_processing(employee, policy=policy))
		# The same day again, as older processings could have it.
		self.add_old_processing(employee, policy=policy)
		self.add_attendance(employee, DAY_3)
		self.add_attendance(employee, "2026-11-04", in_time="09:10:00")
		doc = self.make_processing(employee, policy=policy)
		# One occurrence so far; the time within grace was used, so the second is one too.
		self.assertEqual(
			[(str(row.attendance_date), row.occurrence_number) for row in doc.details],
			[(DAY_3, 2), ("2026-11-04", 3)],
		)


class UnitTestPenaltyIsCurrent(AttendancePenaltyTestCase):
	def assert_changed(self, doc, employee):
		self.assert_refused(
			["Get Attendance again", employee, frappe.utils.formatdate(DAY)], self.submit, frappe.get_doc(doc.doctype, doc.name)
		)
		self.assertEqual(self.get_salaries(doc), [])

	def test_unchanged(self):
		employee = self.add_employee()
		self.add_attendance(employee, in_time="10:00:00.654321", out_time=None)
		self.add_attendance(employee, DAY_2, in_time=None)
		self.add_checkin(employee, "IN", "10:00:00", DAY_2)
		doc = self.make_processing(employee)
		# As the form saves it, without fractions of a second.
		frappe.db.set_value("Attendance Penalty Detail", doc.details[0].name, "checkin_time", f"{DAY} 10:00:00")
		self.submit(frappe.get_doc(doc.doctype, doc.name))

	def test_attendance_changed(self):
		for values in (
			{"docstatus": 2},
			{"docstatus": 0},
			{"status": "Absent"},
			{"status": "On Leave"},
			{"in_time": f"{DAY} 09:30:00"},
			{"out_time": f"{DAY} 16:59:00"},
			{"in_time": None},
			{"attendance_date": DAY_2},
			{"shift": "other"},
		):
			employee = self.add_employee()
			name = self.add_attendance(employee)
			doc = self.make_processing(employee)
			if "shift" in values:
				# Other times, or only another name.
				values = {"shift": self.add_shift("09:00:00", "17:00:00")}
			frappe.db.set_value("Attendance", name, values)
			with self.subTest(values):
				self.assert_changed(doc, employee)

	def test_attendance_deleted(self):
		employee = self.add_employee()
		name = self.add_attendance(employee)
		doc = self.make_processing(employee)
		frappe.db.delete("Attendance", name)
		self.assert_changed(doc, employee)

	def test_shift_times_changed(self):
		employee = self.add_employee()
		self.add_attendance(employee)
		doc = self.make_processing(employee)
		frappe.db.set_value("Shift Type", self.shift, "start_time", "09:30:00")
		frappe.clear_document_cache("Shift Type", self.shift)
		self.assert_changed(doc, employee)

	def test_default_shift_changed(self):
		employee = self.add_employee()
		self.add_attendance(employee, shift=None)
		doc = self.make_processing(employee)
		frappe.db.set_value("Employee", employee, "default_shift", self.add_shift("08:00:00", "16:00:00"))
		self.assert_changed(doc, employee)

	def test_checkin_used_changed(self):
		for change in ("time", "deleted", "earlier"):
			employee = self.add_employee()
			self.add_attendance(employee, in_time=None)
			checkin = self.add_checkin(employee, "IN", "10:00:00")
			doc = self.make_processing(employee)
			if change == "time":
				frappe.db.set_value("Employee Checkin", checkin, "time", f"{DAY} 10:30:00")
			elif change == "deleted":
				frappe.db.delete("Employee Checkin", checkin)
			else:
				self.add_checkin(employee, "IN", "09:20:00")
			with self.subTest(change):
				self.assert_changed(doc, employee)

	def test_checkins_not_used_may_change(self):
		employee = self.add_employee()
		self.add_attendance(employee)
		doc = self.make_processing(employee)
		self.add_checkin(employee, "IN", "09:20:00")
		self.submit(doc)

	def test_details_with_no_amount_are_checked_too(self):
		for in_time, rule in (("09:10:00", None), ("10:00:00", "No Deduction")):
			employee = self.add_employee()
			name = self.add_attendance(employee, in_time=in_time)
			doc = self.make_processing(employee)
			if rule:
				doc.details[0].update({"deduction_type": rule, "deduction_amount": 0})
				doc.save()
			self.assertEqual(doc.grand_total, 0)
			frappe.db.set_value("Attendance", name, "in_time", f"{DAY} 09:20:00")
			self.assert_changed(doc, employee)

	def test_hr_may_change_the_deduction(self):
		employee = self.add_employee()
		self.add_attendance(employee)
		doc = self.make_processing(employee)
		doc.details[0].deduction_amount = 4
		doc.save()
		self.assertEqual(self.get_salaries(self.submit(doc))[0].amount, 4)

		other = self.add_employee()
		self.add_attendance(other)
		doc = self.make_processing(other, policy=self.add_policy(entry_rules=[]))
		self.assertEqual(doc.details[0].deduction_type, "Review Required")
		self.assert_refused("Review Required", self.submit, doc)
		doc = frappe.get_doc(doc.doctype, doc.name)
		doc.details[0].update({"deduction_type": "Half Day", "deduction_amount": 40})
		doc.save()
		self.assertEqual(self.get_salaries(self.submit(doc))[0].amount, 40)

	def test_period_changed(self):
		employee = self.add_employee()
		self.add_attendance(employee)
		doc = self.make_processing(employee)
		doc.to_date = "2026-11-30"
		doc.save()
		self.assert_refused("The period is not the one", self.submit, doc)


class UnitTestPenaltyGuard(AttendancePenaltyTestCase):
	def make_penalized(self, named=True, **values):
		employee = self.add_employee()
		attendance = self.add_attendance(employee, **values)
		doc = self.submit(self.make_processing(employee))
		if not named:
			frappe.db.set_value("Attendance Penalty Detail", {"parent": doc.name}, "attendance", None)
		return employee, frappe.get_doc("Attendance", attendance), frappe.get_doc(doc.doctype, doc.name)

	def get_data(self, attendance):
		return frappe.db.sql("select * from `tabAttendance` where name = %s", attendance.name)

	def test_cancelling_attendance(self):
		for named in (True, False):
			employee, attendance, doc = self.make_penalized(named)
			checkin = self.add_checkin(employee, "IN", "10:00:00", attendance=attendance.name)
			before = self.get_data(attendance)
			frappe.db.savepoint("penalty_cancel")
			self.assert_refused([doc.name, "Cancel that first"], attendance.cancel)
			frappe.db.rollback(save_point="penalty_cancel")
			self.assertEqual(self.get_data(attendance), before)
			self.assertEqual(frappe.db.get_value("Employee Checkin", checkin, "attendance"), attendance.name)
			# Another day, or employee, is not affected.
			frappe.get_doc("Attendance", self.add_attendance(employee, DAY_2)).cancel()
			frappe.get_doc("Attendance", self.add_attendance(self.add_employee())).cancel()

			doc.cancel()
			attendance = frappe.get_doc("Attendance", attendance.name)
			attendance.cancel()
			self.assertEqual(attendance.docstatus, 2)

	def test_changing_attendance_in_place(self):
		for named in (True, False):
			employee, attendance, doc = self.make_penalized(named)
			before = self.get_data(attendance)
			for values in ({"status": "On Leave"}, {"in_time": f"{DAY} 09:00:00"}, {"half_day_status": "Absent"}):
				changed = frappe.get_doc("Attendance", attendance.name)
				self.assert_refused(doc.name, changed.db_set, values)
				self.assertEqual(self.get_data(attendance), before)
			# What penalties do not go by.
			frappe.get_doc("Attendance", attendance.name).db_set("employee_name", "Other")
			doc.cancel()
			frappe.get_doc("Attendance", attendance.name).db_set("status", "Work From Home")

	def test_leaves_and_attendance_requests(self):
		employee, attendance, doc = self.make_penalized()
		before = self.get_data(attendance)
		leave = frappe.new_doc("Leave Application")
		leave.update(
			{"name": "_Test", "employee": employee, "from_date": DAY, "to_date": DAY, "status": "Approved", "leave_type": "X"}
		)
		self.assert_refused(doc.name, leave.create_or_update_attendance, attendance.name, DAY)
		with patch(
			"hrms.hr.doctype.leave_application.leave_application.get_holiday_dates_for_employee", return_value=[DAY]
		):
			self.assert_refused(doc.name, leave.update_attendance)
		request = frappe.new_doc("Attendance Request")
		request.update(
			{
				"name": "_Test",
				"employee": employee,
				"from_date": DAY,
				"to_date": DAY,
				"shift": self.shift,
				"reason": "Work From Home",
			}
		)
		self.assert_refused(doc.name, request.create_or_update_attendance, DAY)
		self.assertEqual(self.get_data(attendance), before)

	def test_cancelling_the_leave_of_a_half_day(self):
		for named in (True, False):
			employee, attendance, doc = self.make_penalized(named, status="Half Day")
			leave = frappe.new_doc("Leave Application")
			leave.update({"employee": employee, "from_date": DAY, "to_date": DAY_2})
			self.assert_refused(doc.name, leave.run_method, "before_cancel")
			leave.update({"from_date": DAY_2})
			leave.run_method("before_cancel")
			doc.cancel()
			leave.update({"from_date": DAY})
			leave.run_method("before_cancel")

	def test_half_days_of_the_attendance_tool(self):
		employee, attendance, doc = self.make_penalized(status="Half Day")
		before = self.get_data(attendance)

		def mark():
			penalty_guard.mark_employee_attendance(
				"[]", "Present", DAY, mark_half_day=True, half_day_status="Present",
				half_day_employee_list=frappe.as_json([employee]), shift=self.shift, late_entry=0, early_exit=0,
			)  # fmt: skip

		self.assert_refused(doc.name, mark)
		self.assertEqual(self.get_data(attendance), before)
		doc.cancel()
		mark()
		self.assertEqual(frappe.db.get_value("Attendance", attendance.name, "half_day_status"), "Present")
		self.assertEqual(
			frappe.get_hooks("override_whitelisted_methods")[
				"hrms.hr.doctype.employee_attendance_tool.employee_attendance_tool.mark_employee_attendance"
			][-1],
			"ms_hrms.penalty_guard.mark_employee_attendance",
		)

	def test_permission_request(self):
		for named in (True, False):
			employee, attendance, doc = self.make_penalized(named, owner="Administrator")
			start = get_datetime(f"{DAY} 09:00:00")
			self.add_checkin(
				employee, "IN", "10:00:00", shift=self.shift, shift_start=start, attendance=attendance.name
			)
			before = self.get_data(attendance)
			request = SimpleNamespace(doctype="Permission Request", name="_Test Permission")
			frappe.local.message_log = []
			permission_attendance.recalculate(request, {(employee, self.shift, start)})
			self.assertEqual(self.get_data(attendance), before)
			# Told which to cancel first, and not logged as a failure.
			self.assertIn(doc.name, str(frappe.local.message_log))
			self.assertIn("cancelled first", str(frappe.local.message_log))
			self.assertFalse(
				frappe.db.exists("Error Log", {"method": ("like", "%_Test Permission%")})
			)
			doc.cancel()
			self.assertIsNone(penalty_guard.get_processing_of(employee, DAY))

	def test_the_processing_is_not_cancelled_along_with_an_attendance(self):
		from frappe.desk.form.linked_with import get_submitted_linked_docs

		_employee, attendance, doc = self.make_penalized()
		linked = get_submitted_linked_docs("Attendance", attendance.name)["docs"]
		self.assertNotIn(doc.name, [row["name"] for row in linked])

import frappe
from frappe.tests import UnitTestCase
from frappe.utils import add_days, getdate, now_datetime, nowdate

from ms_hrms import hours_balance

# A working day last week: past, and its assignment long since marked Inactive by HRMS.
DAY = add_days(getdate(nowdate()), -7)


class UnitTestHoursBalanceShifts(UnitTestCase):
	"""The shift a past day is measured against, and its lateness, on records written straight
	to the tables and rolled back."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("hours_balance_test")
		self.addCleanup(frappe.db.rollback, save_point="hours_balance_test")
		# No holidays at all, so the day is a working day whatever the weekday.
		self.holidays = self.add(
			"Holiday List", holiday_list_name=frappe.generate_hash(length=8), from_date=add_days(DAY, -60), to_date=add_days(DAY, 60)
		)
		self.nine = self.add_shift("09:00:00", "17:00:00")
		self.ten = self.add_shift("10:00:00", "18:00:00")
		# No Default Shift: without an assignment the day has no shift.
		self.employee = self.add(
			"Employee",
			employee_name=frappe.generate_hash(length=6),
			status="Active",
			date_of_joining="2020-01-01",
			holiday_list=self.holidays,
		)

	def add(self, doctype, name=None, **values):
		doc = frappe.new_doc(doctype)
		doc.update({"name": name or frappe.generate_hash(length=10), **values})
		doc.db_insert()
		return doc.name

	def add_shift(self, start, end):
		return self.add(
			"Shift Type", start_time=start, end_time=end, late_entry_grace_period=0, early_exit_grace_period=0, holiday_list=self.holidays
		)

	def assign(self, shift, status, end_date, set_on, created=None):
		name = self.add(
			"Shift Assignment", employee=self.employee, shift_type=shift, start_date=add_days(DAY, -2), end_date=end_date,
			status=status, docstatus=1,
		)
		# When its status last changed (HRMS's job, or HR), and when it was made.
		frappe.db.sql(
			"update `tabShift Assignment` set modified = %s, creation = %s where name = %s",
			(set_on, created or set_on, name),
		)
		return name

	def punch(self, time, log_type):
		self.add("Employee Checkin", employee=self.employee, time=f"{DAY} {time}", log_type=log_type)

	def balance(self):
		employee = frappe.db.get_value(
			"Employee", self.employee,
			["name", "employee_name", "department", "date_of_joining", "relieving_date", "default_shift"],
			as_dict=True,
		)
		return hours_balance.compute([employee], DAY, DAY)[self.employee]

	def test_an_assignment_marked_inactive_when_it_ended_keeps_its_shift(self):
		# Ended the day after DAY, last week; HRMS set it Inactive since.
		self.assign(self.nine, "Inactive", add_days(DAY, 1), now_datetime())
		self.punch("09:30:00", "IN")
		self.punch("17:00:00", "OUT")
		row = self.balance()
		self.assertEqual(row.no_shift_days, 0)
		self.assertEqual(row.official, 8.0)
		self.assertEqual(row.late, 0.5)
		self.assertEqual(row.late_days, 1)

	def test_an_assignment_called_off_before_it_ended_does_not_count(self):
		# HR set it Inactive while it still had a month to run.
		self.assign(self.nine, "Inactive", add_days(DAY, 30), now_datetime())
		self.punch("09:30:00", "IN")
		self.punch("17:00:00", "OUT")
		row = self.balance()
		self.assertEqual(row.no_shift_days, 1)
		self.assertEqual(row.late, 0)

	def test_an_active_assignment_wins_over_an_ended_one(self):
		# Both cover DAY: the Active one (10 to 6), though made first, not the ended one (9 to 5).
		self.assign(self.ten, "Active", None, add_days(DAY, -10), created=add_days(DAY, -10))
		self.assign(self.nine, "Inactive", add_days(DAY, 1), now_datetime())
		self.punch("10:30:00", "IN")
		self.punch("18:00:00", "OUT")
		row = self.balance()
		self.assertEqual(row.late, 0.5)

	def test_a_lone_out_is_no_lateness(self):
		# Only a check-out; HR marked the day Present with no times.
		self.assign(self.nine, "Active", None, add_days(DAY, -10))
		self.add("Attendance", employee=self.employee, attendance_date=DAY, status="Present", docstatus=1)
		self.punch("17:12:00", "OUT")
		row = self.balance()
		self.assertEqual(row.late, 0)
		self.assertEqual(row.late_days, 0)

	def test_lateness_counts_from_the_arrival_not_a_stray_out_before_it(self):
		self.assign(self.nine, "Active", None, add_days(DAY, -10))
		self.punch("08:50:00", "OUT")
		self.punch("09:20:00", "IN")
		self.punch("17:00:00", "OUT")
		row = self.balance()
		self.assertAlmostEqual(row.late, 0.3, places=1)
		self.assertEqual(row.late_days, 1)

from datetime import datetime
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from ms_hrms import app_notifications, attendance_watch, web_push

# Today: a notification is sent once for the day it is made.
DAY = frappe.utils.today()
NEXT_DAY = frappe.utils.add_days(DAY, 1)


def at(time, day=DAY):
	return datetime.fromisoformat(f"{day} {time}")


class UnitTestAttendanceWatch(UnitTestCase):
	"""Managers' teams, their notification and the check-out reminder, on employees and
	check-ins written straight to the tables and rolled back."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("watch_test")
		self.addCleanup(frappe.db.rollback, save_point="watch_test")
		self.addCleanup(frappe.set_user, "Administrator")
		for patcher in (patch("frappe.enqueue"), patch("frappe.sendmail")):
			patcher.start()
			self.addCleanup(patcher.stop)
		self.shift = self.add("Shift Type", start_time="09:00:00", end_time="17:00:00", begin_check_in_before_shift_start_time=60)
		self.night = self.add("Shift Type", start_time="22:00:00", end_time="06:00:00", begin_check_in_before_shift_start_time=60)
		self.manager_user, self.manager = self.add_person()
		self.team = [self.add_person(reports_to=self.manager)[1] for _i in range(3)]
		self.other = self.add_person()[1]
		self.employees = [self.manager, *self.team, self.other]
		frappe.db.set_single_value(
			"HR Settings",
			{
				attendance_watch.NOTIFY_FIELD: 1,
				attendance_watch.NOTIFY_AFTER_FIELD: 15,
				app_notifications.SETTINGS["check_out"]: 1,
				app_notifications.CHECK_OUT_AFTER_FIELD: 15,
			},
		)
		frappe.clear_document_cache("HR Settings", "HR Settings")

	def add(self, doctype, name=None, **values):
		doc = frappe.new_doc(doctype)
		doc.update({"name": name or frappe.generate_hash(length=10), **values})
		doc.db_insert()
		return doc.name

	def add_user(self, roles=()):
		email = f"{frappe.generate_hash(length=8)}@example.com"
		self.add("User", email, email=email, first_name="Test", enabled=1, user_type="System User")
		for role in roles:
			self.add("Has Role", parent=email, parenttype="User", parentfield="roles", role=role)
		frappe.clear_cache(user=email)
		return email

	def add_person(self, shift=None, **values):
		user = self.add_user()
		employee = self.add(
			"Employee",
			employee_name=frappe.generate_hash(length=6),
			status="Active",
			date_of_joining="2020-01-01",
			user_id=user,
			default_shift=shift or self.shift,
			**values,
		)
		return user, employee

	def check_in(self, employee, time, log_type="IN", day=DAY):
		return self.add("Employee Checkin", employee=employee, time=f"{day} {time}", log_type=log_type)

	def get_day(self, now=None):
		"""get_day sees the test's employees only, wherever it is called from."""
		get_day = attendance_watch.get_day
		test = self

		def day_of(day=None, now=None, employees=None, **kwargs):
			return get_day(day=day, now=now, employees=test.employees if employees is None else employees, **kwargs)

		return patch.object(attendance_watch, "get_day", day_of)

	def notifications(self, user, doctype):
		return frappe.get_all(
			"PWA Notification",
			filters={"to_user": user, "reference_document_type": doctype},
			fields=["message", "reference_document_name"],
		)

	# The screen

	def test_a_manager_sees_their_team(self):
		self.check_in(self.team[0], "08:55:00")
		with self.get_day(), patch.object(attendance_watch, "now_datetime", return_value=at("09:30:00")):
			frappe.set_user(self.manager_user)
			board = attendance_watch.get_board()
			self.assertTrue(board["team"])
			self.assertEqual(sorted(row["employee"] for row in board["not_in"]), sorted(self.team[1:]))
			self.assertEqual(board["counts"]["present"], 1)
			self.assertEqual(attendance_watch.get_overview()["not_in"], 2)
			self.assertTrue(attendance_watch.get_overview()["team"])

			# Someone who manages no one.
			frappe.set_user(frappe.db.get_value("Employee", self.team[0], "user_id"))
			self.assertIsNone(attendance_watch.get_overview())
			self.assertRaises(frappe.PermissionError, attendance_watch.get_board)
			# HR sees everyone.
			frappe.set_user(self.add_user(["System Manager"]))
			board = attendance_watch.get_board()
			self.assertFalse(board["team"])
			self.assertEqual(len(board["not_in"]), 4)

	def test_left_employees_are_not_in_the_team(self):
		frappe.db.set_value("Employee", self.team[0], "status", "Left")
		self.assertEqual(sorted(attendance_watch.get_team(self.manager_user)), sorted(self.team[1:]))
		frappe.db.set_value("Employee", self.manager, "status", "Left")
		self.assertEqual(attendance_watch.get_team(self.manager_user), [])

	# The manager's notification

	def notify(self, time):
		with self.get_day(), patch.object(attendance_watch, "_recipients", return_value=[self.hr_user]):
			attendance_watch.notify_not_checked_in(now=at(time))

	def test_the_manager_hears_of_their_team(self):
		self.hr_user = self.add_user(["System Manager"])
		self.check_in(self.team[0], "09:05:00")
		self.notify("09:10:00")
		self.assertEqual(self.notifications(self.manager_user, "Shift Type"), [])
		self.notify("09:16:00")
		(note,) = self.notifications(self.manager_user, "Shift Type")
		self.assertEqual(note.reference_document_name, self.shift)
		self.assertIn("2 of your team have not checked in yet", note.message)
		# HR hears of everyone (the manager too), and each once a day.
		self.assertIn("4 have not checked in yet", self.notifications(self.hr_user, "Shift Type")[0].message)
		self.notify("09:30:00")
		self.assertEqual(len(self.notifications(self.manager_user, "Shift Type")), 1)
		self.assertEqual(len(self.notifications(self.hr_user, "Shift Type")), 1)
		# Members who did not check in: no notification of their own.
		self.assertEqual(self.notifications(frappe.db.get_value("Employee", self.team[1], "user_id"), "Shift Type"), [])

	def test_a_manager_who_watches_everyone_hears_once(self):
		self.hr_user = self.manager_user
		self.notify("09:16:00")
		(note,) = self.notifications(self.manager_user, "Shift Type")
		self.assertIn("5 have not checked in yet", note.message)

	def test_no_notification_when_turned_off(self):
		self.hr_user = self.add_user(["System Manager"])
		frappe.db.set_single_value("HR Settings", attendance_watch.NOTIFY_FIELD, 0)
		frappe.clear_document_cache("HR Settings", "HR Settings")
		self.notify("09:16:00")
		self.assertEqual(self.notifications(self.manager_user, "Shift Type"), [])

	# The check-out reminder

	def remind(self, time, day=DAY):
		with self.get_day():
			app_notifications.remind_check_out(now=at(time, day))

	def test_check_out_reminder(self):
		user = frappe.db.get_value("Employee", self.team[0], "user_id")
		check_in = self.check_in(self.team[0], "08:50:00")
		for time in ("16:00:00", "17:10:00"):
			self.remind(time)
		self.assertEqual(self.notifications(user, "Employee Checkin"), [])
		self.remind("17:16:00")
		(note,) = self.notifications(user, "Employee Checkin")
		self.assertEqual(note.reference_document_name, check_in)
		self.assertIn("ended at <b>17:00</b> and you have not checked out yet", note.message)
		self.remind("17:30:00")
		self.assertEqual(len(self.notifications(user, "Employee Checkin")), 1)
		# Those who did not check in hear nothing of checking out.
		self.assertEqual(self.notifications(frappe.db.get_value("Employee", self.team[1], "user_id"), "Employee Checkin"), [])

	def test_no_reminder_after_checking_out(self):
		for log_type, employee in (("OUT", self.team[0]), ("", self.team[1])):
			self.check_in(employee, "08:50:00")
			self.check_in(employee, "16:30:00", log_type)
		self.check_in(self.team[2], "08:50:00")
		self.add("Attendance", employee=self.team[2], attendance_date=DAY, docstatus=1, status="Present", out_time=f"{DAY} 17:00:00")
		self.remind("17:16:00")
		for employee in self.team:
			self.assertEqual(self.notifications(frappe.db.get_value("Employee", employee, "user_id"), "Employee Checkin"), [])

	def test_not_reminded_hours_later(self):
		user = frappe.db.get_value("Employee", self.team[0], "user_id")
		self.check_in(self.team[0], "08:50:00")
		self.remind("19:16:00")
		self.assertEqual(self.notifications(user, "Employee Checkin"), [])

	def test_night_shift_ends_the_next_day(self):
		user, employee = self.add_person(shift=self.night)
		self.employees.append(employee)
		check_in = self.check_in(employee, "21:55:00")
		self.remind("06:16:00", NEXT_DAY)
		(note,) = self.notifications(user, "Employee Checkin")
		self.assertEqual(note.reference_document_name, check_in)

	def test_check_in_and_check_out_reminders_do_not_stop_each_other(self):
		user, employee = self.add_person(shift=self.night)
		self.employees.append(employee)
		self.check_in(employee, "21:55:00")
		self.remind("06:16:00", NEXT_DAY)
		frappe.db.set_single_value("HR Settings", {app_notifications.SETTINGS["check_in"]: 1, app_notifications.CHECK_IN_AFTER_FIELD: 15})
		frappe.clear_document_cache("HR Settings", "HR Settings")
		with self.get_day():
			app_notifications.remind_check_in(now=at("22:16:00", NEXT_DAY))
		self.assertEqual(
			sorted(bool(note.reference_document_name) for note in self.notifications(user, "Employee Checkin")),
			[False, True],
		)

	def test_reminder_titles(self):
		note = frappe._dict(to_user=self.manager_user, reference_document_type="Employee Checkin")
		self.assertEqual(web_push.get_title(note), "Check-in reminder")
		note.reference_document_name = "x"
		self.assertEqual(web_push.get_title(note), "Check-out reminder")

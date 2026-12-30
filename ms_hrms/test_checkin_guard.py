from datetime import datetime
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from ms_hrms import attendance_watch, checkin_guard

DAY, LATER = "2027-04-05", "2027-04-08"


def at(time, day=DAY):
	return datetime.fromisoformat(f"{day} {time}")


class UnitTestCheckinDirection(UnitTestCase):
	"""Whether a check-in made now is IN or OUT, on check-ins written straight to the tables
	and rolled back. The shift is 09:00-17:00; check-in may begin an hour before it and end
	an hour after."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("checkin_test")
		self.addCleanup(frappe.db.rollback, save_point="checkin_test")
		self.addCleanup(frappe.set_user, "Administrator")
		self.shift = self.add(
			"Shift Type", start_time="09:00:00", end_time="17:00:00",
			begin_check_in_before_shift_start_time=60, allow_check_out_after_shift_end_time=60,
		)  # fmt: skip
		self.user, self.employee = self.add_person(self.shift)

	def add(self, doctype, name=None, **values):
		doc = frappe.new_doc(doctype)
		doc.update({"name": name or frappe.generate_hash(length=10), **values})
		doc.db_insert()
		return doc.name

	def add_person(self, shift=None):
		email = f"{frappe.generate_hash(length=8)}@example.com"
		self.add("User", email, email=email, first_name="Test", enabled=1)
		employee = self.add(
			"Employee", employee_name="Test", status="Active", date_of_joining="2020-01-01",
			user_id=email, default_shift=shift, custom_checkin_device="phone-1",
		)  # fmt: skip
		return email, employee

	def log(self, time, log_type="IN", day=DAY, **values):
		return self.add("Employee Checkin", employee=self.employee, time=f"{day} {time}", log_type=log_type, **values)

	def next_at(self, time, day=DAY):
		return checkin_guard.next_log_type(self.employee, at(time, day))[0]

	def test_a_permission_for_a_later_day_does_not_count(self):
		self.log("08:45:00")
		# Made when the permission was approved, for three days later.
		self.log("15:00:00", "OUT", LATER, custom_permission_request="P")
		self.assertEqual(self.next_at("12:00:00"), "OUT")
		# After the shift, to check out late: the real case, at 18:16.
		self.assertEqual(self.next_at("18:16:00"), "OUT")
		log_type, last = checkin_guard.next_log_type(self.employee, at("18:16:00"))
		self.assertEqual((log_type, str(last.time)), ("OUT", f"{DAY} 08:45:00"))

	def test_an_early_leave_today(self):
		self.log("08:45:00")
		# Made by a permission before permissions stopped making check-ins: not the employee's.
		self.log("13:00:00", "OUT", custom_permission_request="P")
		self.assertEqual(self.next_at("12:59:00"), "OUT")
		self.assertEqual(self.next_at("14:00:00"), "OUT")
		self.log("13:10:00", "OUT")
		self.assertEqual(self.next_at("14:00:00"), "IN")

	def test_a_late_arrival_today(self):
		self.log("09:00:00", "IN", custom_permission_request="P")
		self.assertEqual(self.next_at("11:30:00"), "IN")
		self.log("11:30:00", "IN")
		self.assertEqual(self.next_at("12:00:00"), "OUT")

	def self_check_in(self, sent, now, day=DAY):
		"""As the app sends it, with the phone's own time and direction."""
		doc = frappe.get_doc(
			{"doctype": "Employee Checkin", "employee": self.employee, "log_type": sent,
			 "time": "2020-01-01 00:00:00", "custom_app_device": "phone-1"}
		)  # fmt: skip
		frappe.set_user(self.user)
		try:
			with patch.object(checkin_guard, "now_datetime", return_value=at(now, day)):
				checkin_guard.before_insert(doc)
		finally:
			frappe.set_user("Administrator")
		return str(doc.time), doc.log_type

	def test_the_app_s_direction_is_corrected(self):
		self.assertEqual(self.self_check_in("OUT", "08:45:00"), (f"{DAY} 08:45:00", "IN"))
		self.log("08:45:00")
		self.log("15:00:00", "OUT", LATER)
		for sent in ("IN", None, "OUT"):
			self.assertEqual(self.self_check_in(sent, "18:16:00"), (f"{DAY} 18:16:00", "OUT"))

	def test_hr_and_imports_keep_what_they_give(self):
		self.log("08:45:00")
		doc = frappe.get_doc({"doctype": "Employee Checkin", "employee": self.employee, "log_type": "IN", "time": f"{DAY} 18:16:00"})
		checkin_guard.before_insert(doc)
		self.assertEqual(doc.log_type, "IN")
		self.assertIn("ms_hrms.checkin_guard.before_insert", frappe.get_doc_hooks()["Employee Checkin"]["before_insert"])

	def own_check_in(self, user, **values):
		"""A check-in the user adds for their own employee, as they give it."""
		doc = frappe.get_doc(
			{"doctype": "Employee Checkin", "employee": self.employee, "log_type": "OUT", "time": f"{DAY} 07:00:00", **values}
		)
		frappe.set_user(user)
		try:
			with patch.object(checkin_guard, "now_datetime", return_value=at("12:00:00")):
				checkin_guard.before_insert(doc)
				return doc, checkin_guard.is_self_checkin(doc)
		finally:
			frappe.set_user("Administrator")

	def make_hr(self, user):
		frappe.get_doc("User", user).add_roles("HR Manager")

	def test_an_import_keeps_the_sheet_s_time_for_the_importer_s_own_employee(self):
		self.make_hr(self.user)
		frappe.flags.in_import = True
		self.addCleanup(setattr, frappe.flags, "in_import", False)
		doc, self_checkin = self.own_check_in(self.user)
		self.assertFalse(self_checkin)
		self.assertEqual((str(doc.time), doc.log_type), (f"{DAY} 07:00:00", "OUT"))
		self.assertFalse(doc.get("custom_device_check"))
		# Even an employee who is not HR, whom an import is not the app.
		doc, self_checkin = self.own_check_in(self.add_person(self.shift)[0])
		self.assertFalse(self_checkin)

	def test_hr_adding_their_own_check_in_in_the_desk(self):
		self.make_hr(self.user)
		doc, self_checkin = self.own_check_in(self.user)
		self.assertFalse(self_checkin)
		self.assertEqual((str(doc.time), doc.log_type), (f"{DAY} 07:00:00", "OUT"))

	def test_hr_in_the_app_is_held_to_it(self):
		self.make_hr(self.user)
		doc, self_checkin = self.own_check_in(self.user, custom_app_device="phone-1")
		self.assertTrue(self_checkin)
		self.assertEqual((str(doc.time), doc.log_type, doc.custom_device_check), (f"{DAY} 12:00:00", "IN", "Registered Device"))
		# Another phone: refused, or marked for review, as HR Settings say.
		frappe.db.set_single_value("HR Settings", checkin_guard.POLICY_FIELD, checkin_guard.BLOCK)
		with patch.object(checkin_guard.frappe, "enqueue"):
			self.assertRaises(frappe.ValidationError, self.own_check_in, self.user, custom_app_device="phone-2")
		frappe.db.set_single_value("HR Settings", checkin_guard.POLICY_FIELD, checkin_guard.REVIEW)
		doc, _self = self.own_check_in(self.user, custom_app_device="phone-2")
		self.assertEqual(doc.custom_device_check, "Other Device")

	def test_an_employee_leaving_the_phone_out_is_still_the_app(self):
		# Not HR: without the phone's id they cannot choose the time.
		self.assertRaises(frappe.ValidationError, self.own_check_in, self.user)
		self.assertRaises(frappe.ValidationError, self.own_check_in, self.user, custom_app_device="  ")

	def test_a_check_out_forgotten_yesterday(self):
		self.log("08:45:00", day="2027-04-04")
		self.assertEqual(self.next_at("08:30:00"), "IN")
		# But late on the same evening it is still that shift's.
		self.assertEqual(self.next_at("22:00:00", "2027-04-04"), "OUT")
		self.assertEqual(self.next_at("23:30:00", "2027-04-04"), "IN")

	def test_check_ins_with_no_direction_alternate(self):
		self.log("08:45:00", None)
		self.assertEqual(self.next_at("12:00:00"), "OUT")
		self.log("12:30:00", "")
		self.assertEqual(self.next_at("13:00:00"), "IN")

	def test_without_a_shift(self):
		frappe.db.set_value("Employee", self.employee, "default_shift", None)
		self.log("08:45:00")
		self.assertEqual(self.next_at("18:16:00"), "OUT")
		self.assertEqual(self.next_at("08:30:00", "2027-04-06"), "IN")

	def test_the_app_s_context(self):
		self.log("08:45:00")
		self.log("15:00:00", "OUT", LATER)
		frappe.set_user(self.user)
		with (
			patch.object(checkin_guard, "now_datetime", return_value=at("18:16:00")),
			patch("hrms.api.get_current_employee", return_value=self.employee),
		):
			context = checkin_guard.get_checkin_context("phone-1")
		self.assertEqual(
			(context["now"], context["next_log_type"], context["last_log"]),
			(f"{DAY} 18:16:00", "OUT", {"time": f"{DAY} 08:45:00", "log_type": "IN"}),
		)
		self.assertEqual((context["device"], context["blocked"]), ("registered", False))

	def test_not_in_yet_counts_real_check_ins_only(self):
		self.log("09:00:00", "IN", custom_permission_request="P")
		(row,) = attendance_watch.get_day(DAY, now=at("09:30:00"), employees=[self.employee])
		self.assertEqual(row.status, "not_in")
		self.log("11:00:00", "IN")
		(row,) = attendance_watch.get_day(DAY, now=at("10:30:00"), employees=[self.employee])
		self.assertEqual(row.status, "not_in")
		(row,) = attendance_watch.get_day(DAY, now=at("11:30:00"), employees=[self.employee])
		self.assertEqual(row.status, "present")

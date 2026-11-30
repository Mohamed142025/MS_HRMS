from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from ms_hrms import request_duplicates

DAY, DAY_2, DAY_3 = "2027-02-01", "2027-02-02", "2027-02-03"


class UnitTestRequestDuplicates(UnitTestCase):
	"""The rules, on requests written straight to the tables and rolled back. That one of
	two sent at once is refused needs two connections, so it is not tested here."""

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("duplicates_test")
		self.addCleanup(frappe.db.rollback, save_point="duplicates_test")
		self.employee = self.add("Employee", employee_name="Test")

	def add(self, doctype, **values):
		doc = frappe.new_doc(doctype)
		doc.update({"name": frappe.generate_hash(length=10), **values})
		doc.db_insert()
		return doc.name

	def new(self, doctype, **values):
		doc = frappe.new_doc(doctype)
		doc.update({"employee": self.employee, "from_date": DAY, "to_date": DAY, **values})
		return doc

	def add_request(self, doctype, **values):
		return self.add(doctype, **{"employee": self.employee, "from_date": DAY, "to_date": DAY, **values})

	def assert_refused(self, doc, name):
		with self.assertRaises(frappe.ValidationError) as raised:
			request_duplicates.validate(doc)
		self.assertIn(name, str(raised.exception))

	def test_leaves(self):
		name = self.add_request("Leave Application", to_date=DAY_2, status="Open", leave_type="A")
		self.assert_refused(self.new("Leave Application", leave_type="A"), name)
		self.assert_refused(self.new("Leave Application", from_date=DAY_2, to_date=DAY_3, leave_type="B"), name)
		request_duplicates.validate(self.new("Leave Application", from_date=DAY_3, to_date=DAY_3))
		request_duplicates.validate(self.new("Leave Application", employee=self.add("Employee")))
		for values in ({"status": "Rejected"}, {"status": "Cancelled"}, {"status": "Approved", "docstatus": 2}):
			frappe.db.set_value("Leave Application", name, values)
			request_duplicates.validate(self.new("Leave Application"))

	def test_half_days(self):
		half = {"half_day": 1, "half_day_date": DAY, "total_leave_days": 0.5}
		name = self.add_request("Leave Application", status="Approved", leave_type="A", **half)
		# The same one again, or a whole day.
		self.assert_refused(self.new("Leave Application", leave_type="A", **half), name)
		self.assert_refused(self.new("Leave Application", leave_type="B", total_leave_days=1), name)
		# The other half of the day from another type, and no third half.
		request_duplicates.validate(self.new("Leave Application", leave_type="B", **half))
		second = self.add_request("Leave Application", status="Open", leave_type="B", **half)
		with self.assertRaises(frappe.ValidationError) as raised:
			request_duplicates.validate(self.new("Leave Application", leave_type="C", **half))
		self.assertTrue(name in str(raised.exception) or second in str(raised.exception))

	def test_longer_leaves_that_meet_on_a_half_day(self):
		# As Frappe HR allows: one ends with the half day the other starts with.
		self.add_request(
			"Leave Application", to_date=DAY_2, status="Open", leave_type="A",
			half_day=1, half_day_date=DAY_2, total_leave_days=1.5,
		)  # fmt: skip
		request_duplicates.validate(
			self.new(
				"Leave Application", from_date=DAY_2, to_date=DAY_3, leave_type="A",
				half_day=1, half_day_date=DAY_2, total_leave_days=1.5,
			)  # fmt: skip
		)

	def test_attendance_requests(self):
		name = self.add_request("Attendance Request", shift="Morning")
		self.assert_refused(self.new("Attendance Request", shift="Morning"), name)
		self.assert_refused(self.new("Attendance Request"), name)
		request_duplicates.validate(self.new("Attendance Request", shift="Evening"))
		frappe.db.set_value("Attendance Request", name, "shift", None)
		self.assert_refused(self.new("Attendance Request", shift="Morning"), name)
		with patch.object(request_duplicates, "get_rejected_names", return_value=[name]):
			request_duplicates.validate(self.new("Attendance Request", shift="Morning"))

	def test_shift_requests(self):
		morning = self.add("Shift Type", start_time="09:00:00", end_time="17:00:00")
		late = self.add("Shift Type", start_time="16:00:00", end_time="23:00:00")
		night = self.add("Shift Type", start_time="23:00:00", end_time="06:00:00")
		# With no end date.
		name = self.add_request("Shift Request", to_date=None, shift_type=morning, status="Draft")
		self.assert_refused(self.new("Shift Request", from_date=DAY_3, to_date=DAY_3, shift_type=morning), name)
		self.assert_refused(self.new("Shift Request", to_date=None, shift_type=late), name)
		request_duplicates.validate(self.new("Shift Request", shift_type=night))
		frappe.db.set_value("Shift Request", name, "status", "Rejected")
		request_duplicates.validate(self.new("Shift Request", shift_type=morning))

	def test_deciding_an_older_duplicate_is_not_refused(self):
		values = {"leave_type": "A", "status": "Open"}
		other = self.add_request("Leave Application", **values)
		doc = frappe.get_doc("Leave Application", self.add_request("Leave Application", **values))

		def save_as(status, saved="Open", **changes):
			doc._doc_before_save = frappe.copy_doc(doc)
			doc._doc_before_save.update({"status": saved, "from_date": DAY, "to_date": DAY})
			doc.update({"status": status, "from_date": DAY, "to_date": DAY, **changes})
			return doc

		for status in ("Approved", "Rejected", "Cancelled"):
			request_duplicates.validate(save_as(status))
		# Moved to other dates, or put back.
		self.assert_refused(save_as("Open", to_date=DAY_2), other)
		self.assert_refused(save_as("Open", saved="Rejected"), other)

	def test_hooks(self):
		for doctype in request_duplicates.FIELDS:
			self.assertIn("ms_hrms.request_duplicates.validate", frappe.get_doc_hooks()[doctype]["validate"])

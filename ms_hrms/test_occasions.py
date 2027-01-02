"""The occasions (birthdays, work anniversaries, holidays and leave tomorrow) are sent once
a day, whatever a worker's defaults' cache says and however many runs there are at once."""

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from ms_hrms import app_notifications as an

NOW = "2027-01-06 10:00:00"
TODAY = "2027-01-06"


class UnitTestOccasionsOnce(UnitTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.savepoint("occasions_test")
		self.addCleanup(frappe.db.rollback, save_point="occasions_test")
		self.addCleanup(frappe.cache_manager.clear_defaults_cache, "__default")
		self.sent = []
		for patcher in (
			patch.object(an, "_send_occasions", side_effect=lambda today: self.sent.append(str(today))),
			patch.object(type(frappe.local.db), "commit", lambda *args, **kwargs: None),
		):
			patcher.start()
			self.addCleanup(patcher.stop)
		frappe.db.delete("DefaultValue", {"parent": "__default", "defkey": an.OCCASIONS_SENT})
		frappe.db.set_single_value("HR Settings", an.OCCASIONS_AT_FIELD, "09:00:00")
		frappe.clear_document_cache("HR Settings", "HR Settings")
		self.addCleanup(frappe.clear_document_cache, "HR Settings", "HR Settings")

	def write_marker(self, value):
		"""Straight to the table, as another process does, leaving this one's cache as it was."""
		frappe.db.delete("DefaultValue", {"parent": "__default", "defkey": an.OCCASIONS_SENT})
		frappe.get_doc(
			{"doctype": "DefaultValue", "parent": "__default", "parenttype": "__default",
			 "parentfield": "system_defaults", "defkey": an.OCCASIONS_SENT, "defvalue": value}
		).db_insert()  # fmt: skip

	def test_sent_once_in_a_day(self):
		an.send_occasions(NOW)
		an.send_occasions(NOW)
		an.send_occasions("2027-01-06 17:55:00")
		self.assertEqual(self.sent, [TODAY])
		an.send_occasions("2027-01-07 10:00:00")
		self.assertEqual(self.sent, [TODAY, "2027-01-07"])

	def test_not_before_the_time(self):
		an.send_occasions("2027-01-06 08:59:00")
		self.assertEqual(self.sent, [])

	def test_a_stale_cache_does_not_send_again(self):
		# This worker's cache says yesterday; another run saved today in the database.
		self.write_marker("2027-01-05")
		frappe.cache_manager.clear_defaults_cache("__default")
		self.assertEqual(frappe.db.get_default(an.OCCASIONS_SENT), "2027-01-05")
		self.write_marker(TODAY)
		self.assertEqual(frappe.db.get_default(an.OCCASIONS_SENT), "2027-01-05")
		an.send_occasions(NOW)
		self.assertEqual(self.sent, [])

	def test_the_day_is_saved_before_sending(self):
		seen = []
		an._send_occasions.side_effect = lambda today: seen.append(an.occasions_sent_on())
		an.send_occasions(NOW)
		self.assertEqual(seen, [TODAY])

	def test_not_while_another_run_holds_the_lock(self):
		conf = frappe.local.conf
		other = frappe.database.get_db(
			host=conf.db_host, port=conf.db_port, user=conf.db_user, password=conf.db_password, cur_db_name=conf.db_name
		)
		other.connect()
		lock = f"{conf.db_name}:{an.OCCASIONS_SENT}"
		try:
			self.assertEqual(other.sql("select get_lock(%s, 0)", lock)[0][0], 1)
			an.send_occasions(NOW)
			self.assertEqual(self.sent, [])
		finally:
			other.sql("select release_lock(%s)", lock)
			other.close()
		an.send_occasions(NOW)
		self.assertEqual(self.sent, [TODAY])

	def test_the_same_message_once_a_day(self):
		user = frappe.db.get_value("User", {"name": ("not in", ("Administrator", "Guest")), "enabled": 1})
		made = []
		with patch("frappe.model.document.Document.insert", lambda doc, **kwargs: made.append(doc.message)):
			with patch.object(an, "sent_today", side_effect=lambda *args: bool(made)):
				for _ in range(3):
					an.notify(user, "Happy birthday", "Employee", "E-1", once_a_day=True)
		self.assertEqual(made, ["Happy birthday"])

	def test_sent_today_looks_at_today_s_notifications(self):
		user = frappe.db.get_value("User", {"name": ("not in", ("Administrator", "Guest")), "enabled": 1})
		doc = frappe.new_doc("PWA Notification")
		doc.update({"from_user": "Administrator", "to_user": user, "message": "Happy birthday",
		            "reference_document_type": "Employee", "reference_document_name": "E-1"})  # fmt: skip
		doc.db_insert()
		self.assertTrue(an.sent_today(user, "Happy birthday", "Employee", "E-1"))
		self.assertFalse(an.sent_today(user, "Happy birthday", "Employee", "E-2"))
		frappe.db.set_value("PWA Notification", doc.name, "creation", "2020-01-01 09:00:00", update_modified=False)
		self.assertFalse(an.sent_today(user, "Happy birthday", "Employee", "E-1"))

"""A penalized day's attendance changes only after its penalties are cancelled.

Once an Attendance Penalty Processing is submitted, the attendance of each employee and
day in it stays as it is: changing it would leave a deduction for times that are no
longer there. Whoever tries is told which processing to cancel first, and what they were
doing is not saved. By employee and day, not by the attendance's name: details saved
before names were kept have none, and attendance marked again has another.

Frappe's link check covers only cancelling an attendance a detail names, so it is
checked here wherever Frappe HR changes submitted attendance:

- cancelled: by hand, with its Attendance Request, by a leave on a holiday, or by a
  biometric import correcting absences (Attendance, before cancel);
- its status or times changed in place, by a leave or an Attendance Request
  (Document.db_set: Attendance, before change);
- cancelled straight in the database with its leave (Leave Application, before cancel);
- half days updated straight in the database by the Employee Attendance Tool.

A Permission Request leaves such attendance alone (permission_attendance). Frappe HR's
scheduler completing a half day of leave is not covered: it has no event and no user.

The checks read what is saved by then, not as when the transaction began. The attendance
is locked before the penalty details, in the order submitting penalties locks them, so
the two do not wait for each other.
"""

import frappe
from frappe import _
from frappe.utils import format_date, get_link_to_form, getdate

from ms_hrms.custom_hrms.services.attendance_penalty import get_penalized_days, read_attendance

# What a penalty, or whether there is one, goes by.
PROTECTED_FIELDS = (
	"docstatus",
	"employee",
	"attendance_date",
	"status",
	"half_day_status",
	"leave_type",
	"shift",
	"in_time",
	"out_time",
	"working_hours",
	"late_entry",
	"early_exit",
)


def get_processing_of(employee, date):
	"""The submitted Attendance Penalty Processing that has this employee's day."""
	return get_penalized_days([employee], date, date, for_update=True).get((employee, getdate(date)))


def check_attendance(employee, date):
	processing = get_processing_of(employee, date)
	if processing:
		employee_name = frappe.db.get_value("Employee", employee, "employee_name") or employee
		frappe.throw(
			_(
				"The attendance of {0} on {1} cannot be changed: its penalties are in Attendance "
				"Penalty Processing {2}. Cancel that first."
			).format(
				frappe.bold(employee_name),
				format_date(date),
				get_link_to_form("Attendance Penalty Processing", processing),
			),
			title=_("Attendance Has Penalties"),
		)


def before_attendance_cancel(doc, method=None):
	check_attendance(doc.employee, doc.attendance_date)


def before_attendance_change(doc, method=None):
	"""db_set has changed the document, and not yet the database."""
	saved = frappe.db.get_value("Attendance", doc.name, PROTECTED_FIELDS, as_dict=True, for_update=True)
	if not saved or saved.docstatus != 1:
		return
	if any(_value(doc, field) != _value(saved, field) for field in PROTECTED_FIELDS):
		check_attendance(saved.employee, saved.attendance_date)


def _value(doc, field):
	"""Comparable: dates and times as the database has them, nothing set as None."""
	value = doc.get(field)
	if field in ("in_time", "out_time"):
		return frappe.utils.get_datetime(value) if value else None
	if field == "attendance_date":
		return getdate(value)
	if field in ("docstatus", "late_entry", "early_exit"):
		return frappe.utils.cint(value)
	if field == "working_hours":
		return frappe.utils.flt(value, 6)
	return value or None


def before_leave_cancel(doc, method=None):
	"""Its attendance is cancelled with it (LeaveApplication.cancel_attendance)."""
	for attendance in read_attendance(
		"""employee = %(employee)s and attendance_date between %(from_date)s and %(to_date)s
		and docstatus = 1 and status in ('On Leave', 'Half Day')""",
		{"employee": doc.employee, "from_date": doc.from_date, "to_date": doc.to_date},
		for_update=True,
	):
		check_attendance(attendance.employee, attendance.attendance_date)


@frappe.whitelist()
def mark_employee_attendance(
	employee_list,
	status,
	date,
	leave_type=None,
	company=None,
	late_entry=None,
	early_exit=None,
	shift=None,
	mark_half_day=False,
	half_day_status=None,
	half_day_employee_list=None,
):
	"""Frappe HR's, after checking the half days it updates."""
	from hrms.hr.doctype.employee_attendance_tool.employee_attendance_tool import (
		mark_employee_attendance as mark,
	)

	if frappe.utils.sbool(mark_half_day):
		frappe.has_permission("Attendance", "write", throw=True)
		half_days = frappe.parse_json(half_day_employee_list) or []
		if half_days:
			for attendance in read_attendance(
				"employee in %(employees)s and attendance_date = %(date)s and docstatus = 1",
				{"employees": sorted(half_days), "date": getdate(date)},
				for_update=True,
			):
				check_attendance(attendance.employee, attendance.attendance_date)

	return mark(
		employee_list=employee_list,
		status=status,
		date=date,
		leave_type=leave_type,
		company=company,
		late_entry=late_entry,
		early_exit=early_exit,
		shift=shift,
		mark_half_day=mark_half_day,
		half_day_status=half_day_status,
		half_day_employee_list=half_day_employee_list,
	)

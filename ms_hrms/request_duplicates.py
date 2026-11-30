"""An employee does not make the same type of request twice for the same time.

Frappe HR and ms_hrms refuse a request that overlaps another of its type, but Frappe HR
reads the others as they were when it began: the same request sent twice at once (a
double tap, or a slow connection sending it again) was saved twice. Here the employee is
locked first, so their requests are saved one after the other, and the others are read as
they are by then. Permission and Overtime Requests do this in their own overlap checks,
with lock_employee.

The rules are Frappe HR's own, with two more:
- leaves: not another half day of the same type on the same day (two types are allowed);
- attendance requests: one with no shift overlaps those of any shift.

Rejected and cancelled requests do not count here. Checked when a request is made, when
what it is for changes, and when it is put back after being rejected or cancelled, so
deciding an older one is not refused. Expense claims and advances have no time; the app
sends each of them once (FormView).
"""

import frappe
from frappe import _
from frappe.utils import cint, flt, formatdate, get_link_to_form, getdate

from ms_hrms.request_approvers import get_rejected_names

INACTIVE = ("Rejected", "Cancelled")
# What each request is for.
FIELDS = {
	"Leave Application": ("employee", "from_date", "to_date", "half_day", "half_day_date", "leave_type"),
	"Attendance Request": ("employee", "from_date", "to_date", "shift"),
	"Shift Request": ("employee", "from_date", "to_date", "shift_type"),
}


def setup():
	"""Indexes, so that reading an employee's requests locks theirs only; run after every
	migrate."""
	for doctype, date in (
		("Attendance Request", "from_date"),
		("Shift Request", "from_date"),
		("Permission Request", "permission_date"),
	):
		frappe.db.add_index(doctype, ["employee", date])


def lock_employee(employee):
	frappe.db.get_value("Employee", employee, "name", for_update=True)


def validate(doc, method=None):
	if not doc.employee or not doc.from_date or not _is_checked(doc):
		return
	lock_employee(doc.employee)
	conflict = CONFLICTS[doc.doctype](doc, _get_others(doc))
	if conflict:
		frappe.throw(
			_("{0} {1} already covers this time, from {2} to {3}.").format(
				_(doc.doctype),
				get_link_to_form(doc.doctype, conflict.name),
				formatdate(conflict.from_date),
				formatdate(conflict.to_date) if conflict.to_date else _("no end date"),
			),
			title=_("Request Already Made"),
		)


def _is_checked(doc):
	if doc.get("status") in INACTIVE:
		return False
	before = doc.get_doc_before_save()
	return (
		not before
		or before.get("status") in INACTIVE
		or any(_value(doc, field) != _value(before, field) for field in FIELDS[doc.doctype])
	)


def _value(doc, field):
	value = doc.get(field)
	if field.endswith("_date"):
		return getdate(value) if value else None
	return cint(value) if field == "half_day" else value or None


def _get_others(doc):
	"""The employee's other requests of this type over these dates, as they are now."""
	fields = ["name", *FIELDS[doc.doctype]]
	if doc.doctype == "Leave Application":
		fields.append("total_leave_days")
		condition = "and status in ('Open', 'Approved')"
	elif doc.doctype == "Shift Request":
		condition = "and ifnull(status, '') not in ('Rejected', 'Cancelled')"
	else:
		condition = ""
	rows = frappe.db.sql(
		f"""select {", ".join(f"`{field}`" for field in fields)} from `tab{doc.doctype}`
		where employee = %(employee)s and docstatus < 2 and name != %(name)s {condition}
		and (to_date >= %(from_date)s or to_date is null)
		and (%(to_date)s is null or from_date <= %(to_date)s)
		order by from_date, name for update""",
		{
			"employee": doc.employee,
			"name": doc.name or "",
			"from_date": getdate(doc.from_date),
			"to_date": getdate(doc.to_date) if doc.to_date else None,
		},
		as_dict=True,
	)
	# Rejected attendance requests stay drafts.
	rejected = set(get_rejected_names(doc.doctype)) if rows else set()
	return [row for row in rows if row.name not in rejected]


def _leave_conflict(doc, others):
	half_days = [
		row
		for row in others
		if cint(doc.half_day) and cint(row.half_day) and getdate(row.half_day_date) == getdate(doc.half_day_date)
	]
	for row in others:
		if row not in half_days:
			return row
		# Frappe HR's rule for two half days on the same day, half of it each.
		one_day = flt(doc.total_leave_days) == 0.5
		if not (
			one_day
			or getdate(doc.from_date) == getdate(row.to_date)
			or getdate(doc.to_date) == getdate(row.from_date)
		):
			return row
		if len(half_days) >= 2:
			return row
		if one_day and flt(row.total_leave_days) == 0.5 and row.leave_type == doc.leave_type:
			return row
	return None


def _attendance_conflict(doc, others):
	return next((row for row in others if not doc.shift or not row.shift or row.shift == doc.shift), None)


def _shift_conflict(doc, others):
	from hrms.hr.doctype.shift_assignment.shift_assignment import has_overlapping_timings

	return next((row for row in others if has_overlapping_timings(doc.shift_type, row.shift_type)), None)


CONFLICTS = {
	"Leave Application": _leave_conflict,
	"Attendance Request": _attendance_conflict,
	"Shift Request": _shift_conflict,
}

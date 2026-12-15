"""Work on public holidays, counted on the salary slip for a salary component to pay.

Salary Slip > Public Holiday Working Days: the employee's submitted attendance in the slip's
period that fell on a public holiday: a holiday of the Holiday List the attendance goes by
(the shift's, else the employee's), not a weekly off. Present and Work From Home count as a
day, Half Day as half. It is set before the slip's components are calculated, so a
component's formula can pay it, e.g. base / 30 * 2 * custom_public_holiday_days. The
assignment carries the same field, always 0, for Frappe HR's evaluation without a slip.

The attendance comes from check-ins (with the shift's "Mark Auto Attendance on Holidays"),
an approved Attendance Request with "Include Holidays", or HR marking it. Overtime stays by
the hour, through Overtime Requests.
"""

import frappe
from frappe.utils import flt, getdate

FIELD = "custom_public_holiday_days"
DAYS = {"Present": 1, "Work From Home": 1, "Half Day": 0.5}


def setup():
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	create_custom_fields(
		{
			"Salary Slip": [
				{
					"fieldname": FIELD,
					"fieldtype": "Float",
					"label": "Public Holiday Working Days",
					"read_only": 1,
					"insert_after": "payment_days",
					"description": "Attendance on public holidays in the period (Half Day counts as half). "
					"Use it in a component's formula, e.g. base / 30 * 2 * custom_public_holiday_days.",
				}
			],
			# Frappe HR evaluates the formulas on the assignment too, with no slip (its default
			# amounts, CTC): there it is 0, and the slip's own value takes its place.
			"Salary Structure Assignment": [
				{
					"fieldname": FIELD,
					"fieldtype": "Float",
					"label": "Public Holiday Working Days",
					"hidden": 1,
					"read_only": 1,
					"insert_after": "base",
				}
			],
		},
		update=True,
	)


def set_public_holiday_days(doc, method=None):
	"""Salary Slip before_validate: before the components are calculated."""

	if doc.meta.has_field(FIELD):
		doc.set(FIELD, get_public_holiday_days(doc.employee, doc.start_date, doc.end_date))


def get_public_holiday_days(employee, start_date, end_date):
	if not (employee and start_date and end_date):
		return 0

	attendance = frappe.get_all(
		"Attendance",
		filters={
			"employee": employee,
			"docstatus": 1,
			"status": ["in", list(DAYS)],
			"attendance_date": ["between", [getdate(start_date), getdate(end_date)]],
		},
		fields=["attendance_date", "status", "shift"],
	)

	return flt(
		sum(
			DAYS[row.status]
			for row in attendance
			if is_public_holiday(get_holiday_list(employee, row), row.attendance_date)
		),
		2,
	)


def get_holiday_list(employee, attendance):
	from erpnext.setup.doctype.employee.employee import get_holiday_list_for_employee

	return (
		attendance.shift and frappe.get_cached_value("Shift Type", attendance.shift, "holiday_list")
	) or get_holiday_list_for_employee(employee, raise_exception=False, as_on=attendance.attendance_date)


def is_public_holiday(holiday_list, date):
	if not holiday_list:
		return False

	return bool(
		frappe.db.exists(
			"Holiday",
			{
				"parent": holiday_list,
				"parenttype": "Holiday List",
				"holiday_date": getdate(date),
				"weekly_off": 0,
			},
		)
	)

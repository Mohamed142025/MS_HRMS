"""Each employee's official hours for a period (a month by default), by their shift, and where they went: worked,
leave, absence, lateness, early exit, grace, permissions and overtime
(ms_hrms.hours_balance). Seen by those who see the HR Dashboard."""

import frappe
from frappe import _
from frappe.utils import date_diff, getdate

from ms_hrms.hours_balance import compute, month_bounds


def execute(filters=None):
	from ms_hrms.hr_dashboard import _employed, _employees, check_view

	check_view()
	filters = frappe._dict(filters or {})
	start, end = get_period(filters)
	employees = [e for e in _employees(filters.company, filters.department) if _employed(e, start, end)]
	rows = compute(employees, start, end)
	data = []
	for employee in employees:
		row = rows[employee.name]
		data.append(
			{
				**{key: row[key] for key in row if key not in ("leave_by_type", "shifts")},
				"shift": ", ".join(row.shifts) or _("No shift"),
				"leave_types": ", ".join(f"{_(k)} {v}" for k, v in row.leave_by_type.items()),
			}
		)
	return get_columns(), data


def get_period(filters):
	"""From and to date, or the month of the older month filter."""
	if not (filters.from_date and filters.to_date):
		return month_bounds(filters.month)
	start, end = getdate(filters.from_date), getdate(filters.to_date)
	if end < start:
		frappe.throw(_("To Date cannot be before From Date."))
	if date_diff(end, start) > 366:
		frappe.throw(_("The period cannot be longer than a year."))
	return start, end


def get_columns():
	def hours(label, fieldname, width=100):
		return {"label": _(label), "fieldname": fieldname, "fieldtype": "Float", "precision": 1, "width": width}

	def days(label, fieldname):
		return {"label": _(label), "fieldname": fieldname, "fieldtype": "Int", "width": 90}

	return [
		{"label": _("Employee"), "fieldname": "employee", "fieldtype": "Link", "options": "Employee", "width": 130},
		{"label": _("Employee Name"), "fieldname": "employee_name", "fieldtype": "Data", "width": 180},
		{"label": _("Department"), "fieldname": "department", "fieldtype": "Link", "options": "Department", "width": 160},
		{"label": _("Shift"), "fieldname": "shift", "fieldtype": "Data", "width": 110},
		days("Working Days", "working_days"),
		hours("Official Hours", "official", 110),
		hours("Worked", "worked_in_shift"),
		hours("Worked (All)", "worked"),
		hours("Leave Hours", "leave"),
		{"label": _("Leave Types"), "fieldname": "leave_types", "fieldtype": "Data", "width": 160},
		hours("Absent", "absent"),
		days("Absent Days", "absent_days"),
		hours("Late", "late"),
		days("Late Days", "late_days"),
		hours("Early Exit", "early"),
		hours("Grace", "grace"),
		hours("Permissions", "permission"),
		hours("Overtime", "overtime"),
		hours("Unexplained", "unexplained"),
	]

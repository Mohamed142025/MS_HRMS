"""Each employee's official hours for a period (a month by default), by their shift, and where they went: worked,
leave, absence, lateness, early exit, permissions and overtime (ms_hrms.hours_balance).
Lateness and early exit both as they were (from the shift's start and end, with no grace)
and as the employee's Attendance Penalty Policy counts them, with the deduction it makes
of them as hours and as an amount (policy_minutes). Seen by
those who see the HR Dashboard."""

import frappe
from frappe import _
from frappe.utils import add_days, date_diff, getdate, nowdate

from ms_hrms.hours_balance import compute, month_bounds


def execute(filters=None):
	from ms_hrms.custom_hrms.services.attendance_penalty import policy_minutes
	from ms_hrms.hr_dashboard import _employed, _employees, check_view

	check_view()
	filters = frappe._dict(filters or {})
	start, end = get_period(filters)
	employees = [e for e in _employees(filters.company, filters.department) if _employed(e, start, end)]
	rows = compute(employees, start, end)
	data = []
	for employee in employees:
		row = rows[employee.name]
		policy = policy_minutes(employee.name, start, min(end, add_days(getdate(nowdate()), -1)))
		data.append(
			{
				**{key: row[key] for key in row if key not in ("leave_by_type", "shifts")},
				"shift": ", ".join(row.shifts) or _("No shift"),
				"leave_types": ", ".join(f"{_(k)} {hours_minutes(v)}" for k, v in row.leave_by_type.items()),
				"penalty_policy": policy and policy.policy,
				"late_policy": policy and round(policy.late, 4),
				"late_policy_days": policy and policy.late_days,
				"early_policy": policy and round(policy.early, 4),
				"deduction_hours": policy and round(policy.deduction_hours, 4),
				"deduction_amount": policy and policy.deduction_amount,
				"review_required": policy and policy.review_required,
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


def hours_minutes(hours):
	"""1.9 hours as 1:54."""
	minutes = round(abs(hours or 0) * 60)
	return f"{'-' if (hours or 0) < 0 and minutes else ''}{minutes // 60}:{minutes % 60:02d}"


def get_columns():
	# Hours as numbers, for sorting and the total; shown as hours and minutes (the formatter).
	def hours(label, fieldname, width=100):
		return {"label": _(label), "fieldname": fieldname, "fieldtype": "Float", "precision": 4, "width": width, "hours_minutes": 1}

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
		hours("Actual Late", "late_actual", 110),
		days("Late Days", "late_actual_days"),
		hours("Late per Policy", "late_policy", 120),
		days("Late Days per Policy", "late_policy_days"),
		hours("Actual Early Exit", "early_actual", 120),
		hours("Early Exit per Policy", "early_policy", 130),
		hours("Deduction Hours", "deduction_hours", 120),
		{"label": _("Deduction Amount"), "fieldname": "deduction_amount", "fieldtype": "Currency", "width": 120},
		days("To Review", "review_required"),
		{"label": _("Penalty Policy"), "fieldname": "penalty_policy", "fieldtype": "Link", "options": "Attendance Penalty Policy", "width": 160},
		hours("Permissions", "permission"),
		hours("Overtime", "overtime"),
		hours("Unexplained", "unexplained"),
	]

"""Sick leave paid by compensation tiers, deducted through a salary component.

Leave Type > Sick Leave with Compensation Tiers: a leave type paid in part, by how many of
its days the employee took in the calendar year: e.g. days 1-90 at 75% of a day's pay and
91-180 at 85%. The days are its attendance On Leave (an approved Leave Application marks
it; holidays count as the leave type's "Include holidays within leaves as leaves" says),
counted from the 1st of January. It is taken in whole days, and is neither Leave Without
Pay nor Partially Paid Leave: the payment days stay whole, and the part not paid is
deducted by a component.

Salary Slip > Sick Leave: the period's sick leave days, the deduction days (each day the
part of a day's pay its tier does not pay: 0.25 at 75%), by tier, set before the components
are calculated, so a deduction component's formula can take them, e.g.
(BSS + AS1 + AS2) / 30 * custom_sick_deduction_days. The assignment carries the same field,
always 0, for Frappe HR's evaluation of the formulas without a slip.
"""

from collections import defaultdict
from datetime import date

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

FLAG = "custom_is_sick_leave"
TIERS = "custom_sick_leave_tiers"
DAYS_FIELD = "custom_sick_leave_days"
DEDUCTION_FIELD = "custom_sick_deduction_days"
DETAILS = "custom_sick_leave_details"
NOTE = "custom_sick_leave_note"


def setup():
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	shown = f"eval:doc.{DAYS_FIELD}"
	# After Public Holiday Working Days, where the slip has it.
	anchor = "custom_public_holiday_days" if frappe.get_meta("Salary Slip").has_field("custom_public_holiday_days") else "payment_days"
	create_custom_fields(
		{
			"Leave Type": [
				{
					"fieldname": "custom_sick_leave_section",
					"fieldtype": "Section Break",
					"label": "Sick Leave",
					"depends_on": "eval:!doc.is_lwp && !doc.is_ppl",
					"insert_after": "is_compensatory",
				},
				{
					"fieldname": FLAG,
					"fieldtype": "Check",
					"label": "Sick Leave with Compensation Tiers",
					"insert_after": "custom_sick_leave_section",
					"description": "Paid in part by the tiers below, by the days taken in the calendar year; the "
					"rest of a day's pay is deducted by a component using the salary slip's Sick Leave "
					"Deduction Days. Taken in whole days.",
				},
				{
					"fieldname": TIERS,
					"fieldtype": "Table",
					"label": "Compensation Tiers",
					"options": "Sick Leave Tier",
					"depends_on": f"eval:doc.{FLAG}",
					"mandatory_depends_on": f"eval:doc.{FLAG}",
					"insert_after": FLAG,
				},
			],
			"Salary Slip": [
				{
					"fieldname": "custom_sick_leave_section",
					"fieldtype": "Section Break",
					"label": "Sick Leave",
					"depends_on": shown,
					"insert_after": anchor,
				},
				{
					"fieldname": DAYS_FIELD,
					"fieldtype": "Float",
					"label": "Sick Leave Days",
					"read_only": 1,
					"insert_after": "custom_sick_leave_section",
				},
				{"fieldname": "custom_sick_leave_column", "fieldtype": "Column Break", "insert_after": DAYS_FIELD},
				{
					"fieldname": DEDUCTION_FIELD,
					"fieldtype": "Float",
					"label": "Sick Leave Deduction Days",
					"read_only": 1,
					"insert_after": "custom_sick_leave_column",
					"description": "Each sick leave day, the part of a day's pay its tier does not pay. Use it in a "
					"deduction's formula, e.g. base / 30 * custom_sick_deduction_days.",
				},
				{
					"fieldname": "custom_sick_leave_details_section",
					"fieldtype": "Section Break",
					"depends_on": shown,
					"insert_after": DEDUCTION_FIELD,
				},
				{
					"fieldname": DETAILS,
					"fieldtype": "Table",
					"label": "Sick Leave Details",
					"options": "Sick Leave Deduction Detail",
					"read_only": 1,
					"insert_after": "custom_sick_leave_details_section",
				},
				{
					"fieldname": NOTE,
					"fieldtype": "Small Text",
					"label": "Sick Leave Taken This Year",
					"read_only": 1,
					"insert_after": DETAILS,
				},
			],
			# Frappe HR evaluates the formulas on the assignment too, with no slip (its default
			# amounts, CTC): there it is 0, and the slip's own value takes its place.
			"Salary Structure Assignment": [
				{
					"fieldname": DEDUCTION_FIELD,
					"fieldtype": "Float",
					"label": "Sick Leave Deduction Days",
					"hidden": 1,
					"read_only": 1,
					"insert_after": "base",
				}
			],
		},
		update=True,
	)


# Leave Type and Leave Application


def validate_leave_type(doc, method=None):
	if not doc.get(FLAG):
		return
	if doc.is_lwp or doc.is_ppl:
		frappe.throw(
			_(
				"A sick leave with compensation tiers is neither Leave Without Pay nor Partially Paid Leave: "
				"its deduction would be made twice."
			)
		)
	tiers = sorted(doc.get(TIERS) or [], key=lambda row: cint(row.from_day))
	if not tiers:
		frappe.throw(_("Set the compensation tiers of the sick leave."))
	expected = 1
	for row in tiers:
		if cint(row.from_day) != expected:
			frappe.throw(
				_("Row {0}: the tiers follow one another from day 1, so this one starts from day {1}.").format(row.idx, expected)
			)
		if cint(row.to_day) < cint(row.from_day):
			frappe.throw(_("Row {0}: To Day is before From Day.").format(row.idx))
		if not 0 <= flt(row.compensation_percent) <= 100:
			frappe.throw(_("Row {0}: the compensation is between 0% and 100%.").format(row.idx))
		expected = cint(row.to_day) + 1


def validate_leave_application(doc, method=None):
	if doc.half_day and doc.leave_type and frappe.db.get_value("Leave Type", doc.leave_type, FLAG):
		frappe.throw(_("{0} is taken in whole days, not half days.").format(doc.leave_type))


# Salary Slip


def set_sick_leave(doc, method=None):
	"""Salary Slip before_validate: before the components are calculated."""
	if not doc.meta.has_field(DEDUCTION_FIELD):
		return
	result = get_sick_leave(doc.employee, doc.start_date, doc.end_date)
	doc.set(DAYS_FIELD, result.days)
	doc.set(DEDUCTION_FIELD, result.deduction_days)
	doc.set(DETAILS, result.details)
	doc.set(NOTE, result.note)


def get_sick_leave(employee, start_date, end_date):
	result = frappe._dict(days=0, deduction_days=0, details=[], note=None)
	if not (employee and start_date and end_date):
		return result
	start, end = getdate(start_date), getdate(end_date)
	types = {
		row.name: row
		for row in frappe.get_all("Leave Type", filters={FLAG: 1}, fields=["name", "max_leaves_allowed"])
	}
	if not types:
		return result

	# Each type's days from the 1st of January of the period's first year to its end.
	taken = frappe.get_all(
		"Attendance",
		filters={
			"employee": employee,
			"docstatus": 1,
			"status": "On Leave",
			"leave_type": ["in", list(types)],
			"attendance_date": ["between", [date(start.year, 1, 1), end]],
		},
		fields=["attendance_date", "leave_type"],
		order_by="attendance_date asc",
	)
	if not any(start <= getdate(row.attendance_date) <= end for row in taken):
		return result

	tiers = {name: get_tiers(name) for name in types}
	counted = defaultdict(int)  # (type, year): days so far
	groups = {}  # (type, tier index): detail
	before = defaultdict(int)
	for row in taken:
		day = getdate(row.attendance_date)
		counted[(row.leave_type, day.year)] += 1
		if day < start:
			before[row.leave_type] += 1
			continue
		number = counted[(row.leave_type, day.year)]
		index, tier = find_tier(tiers[row.leave_type], number)
		detail = groups.setdefault(
			(row.leave_type, index),
			frappe._dict(
				leave_type=row.leave_type,
				from_day=tier.from_day,
				to_day=tier.to_day,
				compensation_percent=tier.compensation_percent,
				days=0,
				deduction_days=0,
			),
		)
		detail.days += 1
		detail.deduction_days = flt(detail.days * (1 - flt(tier.compensation_percent) / 100), 4)

	result.details = [groups[key] for key in sorted(groups, key=lambda key: (key[0], key[1]))]
	result.days = flt(sum(row.days for row in result.details), 2)
	result.deduction_days = flt(sum(row.deduction_days for row in result.details), 4)
	result.note = "\n".join(
		_("{0}: {1} days taken this year before the period, {2} by its end, of {3}.").format(
			name,
			before[name],
			before[name] + sum(row.days for row in result.details if row.leave_type == name),
			"{0:g}".format(flt(types[name].max_leaves_allowed)) if flt(types[name].max_leaves_allowed) else "-",
		)
		for name in sorted({row.leave_type for row in result.details})
	)
	return result


def get_tiers(leave_type):
	return frappe.get_all(
		"Sick Leave Tier",
		filters={"parenttype": "Leave Type", "parent": leave_type, "parentfield": TIERS},
		fields=["from_day", "to_day", "compensation_percent"],
		order_by="from_day asc",
	)


def find_tier(tiers, number):
	"""The tier of the year's day number; past the last one, nothing is paid."""
	for index, tier in enumerate(tiers):
		if cint(tier.from_day) <= number <= cint(tier.to_day):
			return index, tier
	last = cint(tiers[-1].to_day) if tiers else 0
	return len(tiers), frappe._dict(from_day=last + 1, to_day=0, compensation_percent=0)

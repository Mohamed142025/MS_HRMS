from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, get_datetime, get_first_day, get_last_day, get_time


SHORTFALL = "Daily Shortfall"
PENALTY_TYPES = {"Late Entry", "Early Exit", "Late Return", SHORTFALL}
# Coming back late from a permission during working hours, and a day's shortfall: the
# entry rules' tiers.
ENTRY_TYPES = ("Late Entry", "Late Return", SHORTFALL)
# The entry grace period excuses these; the exit's, an early exit.
ENTRY_GRACE = ("Late Entry", SHORTFALL)
# Lateness and leaving early count on submitted attendance of these statuses only.
PENALIZED_STATUSES = ("Present", "Half Day", "Work From Home")


def get_applicable_policy(employee, policy_name=None, as_of=None):
	if policy_name:
		policy = frappe.get_doc("Attendance Penalty Policy", policy_name)
		if not policy.enabled:
			frappe.throw(_("Policy {0} is disabled.").format(policy_name))
		return policy

	employee_department = frappe.db.get_value("Employee", employee, "department")
	filters = {"enabled": 1}
	for apply_on, scope in (("Employee", employee), ("Department", employee_department), ("All Employees", None)):
		candidate_filters = {**filters, "apply_on": apply_on}
		if apply_on == "Employee":
			candidate_filters["employee"] = scope
		elif apply_on == "Department":
			candidate_filters["department"] = scope
		name = frappe.db.get_value("Attendance Penalty Policy", candidate_filters, "name")
		if name:
			return frappe.get_doc("Attendance Penalty Policy", name)
	return None


def get_period_start(attendance_date, reset_period):
	attendance_date = getdate(attendance_date)
	if reset_period == "Quarterly":
		month = ((attendance_date.month - 1) // 3) * 3 + 1
		return date(attendance_date.year, month, 1)
	if reset_period == "Yearly":
		return date(attendance_date.year, 1, 1)
	if reset_period == "Never":
		return date(1900, 1, 1)
	return get_first_day(attendance_date)


def get_period_end(attendance_date, reset_period):
	attendance_date = getdate(attendance_date)
	if reset_period == "Quarterly":
		month = ((attendance_date.month - 1) // 3) * 3 + 3
		return date(attendance_date.year, month, calendar.monthrange(attendance_date.year, month)[1])
	if reset_period == "Yearly":
		return date(attendance_date.year, 12, 31)
	if reset_period == "Never":
		return date(9999, 12, 31)
	return get_last_day(attendance_date)


def get_existing_occurrences(employee, policy, payroll_period, attendance_date):
	period_start = get_period_start(attendance_date, policy.reset_period)
	period_end = get_period_end(attendance_date, policy.reset_period)
	period_filter = "d.payroll_period = %(payroll_period)s" if payroll_period else "d.attendance_date between %(period_start)s and %(period_end)s"
	# A day counts once for each penalty, also where older processings have it twice.
	return frappe.db.sql(
		f"""
		select count(distinct d.attendance_date, d.penalty_type)
		from `tabAttendance Penalty Detail` d
		join `tabAttendance Penalty Processing` p on p.name = d.parent
		where p.docstatus = 1
			and d.employee = %(employee)s
			and {period_filter}
			and d.policy = %(policy)s
			and d.occurrence_number > 0
		""",
		{"employee": employee, "policy": policy.name, "payroll_period": payroll_period, "period_start": period_start, "period_end": period_end},
	)[0][0]


def get_existing_grace_occurrences(employee, policy, payroll_period, attendance_date):
	period_start = get_period_start(attendance_date, policy.reset_period)
	period_end = get_period_end(attendance_date, policy.reset_period)
	period_filter = "d.payroll_period = %(payroll_period)s" if payroll_period else "d.attendance_date between %(period_start)s and %(period_end)s"
	return frappe.db.sql(
		f"""
		select count(distinct d.attendance_date, d.penalty_type)
		from `tabAttendance Penalty Detail` d
		join `tabAttendance Penalty Processing` p on p.name = d.parent
		where p.docstatus = 1
			and d.employee = %(employee)s
			and {period_filter}
			and d.policy = %(policy)s
			and d.occurrence_number = 0
			and d.deduction_type = 'No Deduction'
		""",
		{"employee": employee, "policy": policy.name, "payroll_period": payroll_period, "period_start": period_start, "period_end": period_end},
	)[0][0]


MULTIPLIER = "Minutes × Multiplier"
LATE_ARRIVAL, EARLY_LEAVE, DURING_WORK = "Late Arrival", "Early Leave", "During Working Hours"


def match_rule(policy, penalty_type, occurrence_number, counted_minutes):
	"""The rule for this occurrence and these minutes: a row for this very occurrence
	before one for every occurrence (0), then the tightest Maximum Minutes that fits."""
	rules = policy.entry_rules if penalty_type in ENTRY_TYPES else policy.exit_rules
	matches = [
		rule
		for rule in rules
		if rule.enabled
		and cint(rule.occurrence_number) in (cint(occurrence_number), 0)
		and (not cint(rule.max_late_minutes) or counted_minutes <= cint(rule.max_late_minutes))
	]
	return (
		sorted(
			matches,
			key=lambda rule: (cint(rule.occurrence_number) == 0, cint(rule.max_late_minutes) or 10**9),
		)[0]
		if matches
		else None
	)


def tier_minutes(policy, actual_minutes, counted_minutes):
	"""The minutes the tiers and the multiplier go by: from the shift start, or after grace."""
	return actual_minutes if cint(getattr(policy, "tiers_from_shift_start", 0)) else counted_minutes


def get_penalized_days(employees, from_date, to_date, exclude=None, for_update=False):
	"""The employees' days already in a submitted processing, other than this one:
	{(employee, date): processing}. By day, not by the attendance's name, which changes
	when it is marked again and which older details do not have.

	Locked, the details are read as they are now, not as when the transaction began. They
	carry their processing's docstatus, so the processings are not locked too."""
	if not employees:
		return {}
	rows = frappe.db.sql(
		f"""select employee, attendance_date, parent from `tabAttendance Penalty Detail`
		where employee in %(employees)s and attendance_date between %(from_date)s and %(to_date)s
		and docstatus = 1 and parenttype = 'Attendance Penalty Processing' and parent != %(exclude)s
		order by employee, attendance_date {"for update" if for_update else ""}""",
		{
			"employees": sorted(employees),
			"from_date": getdate(from_date),
			"to_date": getdate(to_date),
			"exclude": exclude or "",
		},
		as_dict=True,
	)
	# Cancelled without its details; a cancelled processing stays cancelled.
	cancelled = set(
		frappe.get_all(
			"Attendance Penalty Processing",
			filters={"name": ("in", list({row.parent for row in rows})), "docstatus": 2},
			pluck="name",
		)
		if rows
		else []
	)
	return {
		(row.employee, getdate(row.attendance_date)): row.parent for row in rows if row.parent not in cancelled
	}


def get_shift_window(attendance, for_update=False):
	shift_name = attendance.get("shift") or attendance.get("shift_type")
	if not shift_name:
		shift_name = frappe.db.get_value("Employee", attendance.employee, "default_shift", for_update=for_update)
	if not shift_name or not frappe.db.exists("Shift Type", shift_name):
		return shift_name, None, None
	shift = frappe.get_cached_doc("Shift Type", shift_name)
	start_time = shift.start_time
	end_time = shift.end_time
	if not start_time or not end_time:
		return shift_name, None, None
	attendance_date = getdate(attendance.attendance_date)
	start = datetime.combine(attendance_date, _as_time(start_time))
	end = datetime.combine(attendance_date, _as_time(end_time))
	if end <= start:
		end += timedelta(days=1)
	return shift_name, start, end


def _as_time(value):
	if isinstance(value, time):
		return value
	if isinstance(value, datetime):
		return value.time()
	return get_time(value)


def get_attendance_rows(employee, from_date, to_date):
	"""The employee's attendance that penalties are worked out for, with its times."""
	rows = read_attendance(
		"""employee = %(employee)s and attendance_date between %(from_date)s and %(to_date)s
		and docstatus = 1 and status in %(statuses)s""",
		{"employee": employee, "from_date": from_date, "to_date": to_date, "statuses": PENALIZED_STATUSES},
	)
	for row in rows:
		set_missing_times(row)
	return rows


def read_attendance(conditions, values, for_update=False):
	"""Locked, the rows are read as they are now, not as when the transaction began, and
	stay so until it ends."""
	return frappe.db.sql(
		f"""select name, employee, attendance_date, status, docstatus, shift, in_time, out_time, leave_type
		from `tabAttendance` where {conditions}
		order by attendance_date, name {"for update" if for_update else ""}""",
		values,
		as_dict=True,
	)


def set_missing_times(row, for_update=False):
	"""The day's real check-ins (not those permissions made), as row.logs; a missing time,
	or one a permission's check-in set, is taken from them: the first IN, the last OUT.
	times_from_checkins says which were."""
	from ms_hrms.permissions import FIELD, has_permission_field

	row.times_from_checkins = []
	made = f", `{FIELD}` as made_by" if has_permission_field() else ", null as made_by"
	checkins = frappe.db.sql(
		f"""select time, log_type{made} from `tabEmployee Checkin`
		where employee = %(employee)s and time between %(start)s and %(end)s
		order by time {"lock in share mode" if for_update else ""}""",
		{
			"employee": row.employee,
			"start": f"{row.attendance_date} 00:00:00",
			"end": f"{add_days(row.attendance_date, 1)} 06:00:00",
		},
		as_dict=True,
	)
	day = getdate(row.attendance_date)
	by_permission = {get_datetime(item.time) for item in checkins if item.made_by}
	# The day's for its missing times; past midnight too for the permissions (shifts that end then).
	row.logs = [item for item in checkins if not item.made_by]
	real = [item for item in row.logs if get_datetime(item.time).date() == day]
	for field in ("in_time", "out_time"):
		if row.get(field) and get_datetime(row.get(field)) in by_permission:
			row[field] = None
	ins = [get_datetime(item.time) for item in real if item.log_type == "IN"]
	outs = [get_datetime(item.time) for item in real if item.log_type == "OUT"]
	if not row.in_time and ins:
		row.in_time = ins[0]
		row.times_from_checkins.append("in_time")
	if not row.out_time and outs:
		row.out_time = outs[-1]
		row.times_from_checkins.append("out_time")


def _late_arrival_remark(attendance):
	if attendance.get("after_latest_arrival"):
		return _(
			"Arrived later than the policy's Latest Arrival ({0} hours after the shift's start): late entry and early exit are counted, not the shortfall."
		).format(f"{flt(attendance.after_latest_arrival):g}")
	return None


def get_times_remark(attendance):
	"""Where the times come from, when not from the attendance, for HR to check."""
	times = attendance.get("times_from_checkins") or []
	if len(times) == 2:
		return _("The check-in and check-out times are from Employee Checkins, not the Attendance.")
	if "in_time" in times:
		return _("The check-in time is from Employee Checkins, not the Attendance.")
	if "out_time" in times:
		return _("The check-out time is from Employee Checkins, not the Attendance.")
	return None


def calculate_penalty(policy, attendance, penalty_type, actual_minutes, shift_start, shift_end, occurrence_number=None, grace_available=True, grace=None):
	"""grace: the minutes excused, the policy's by default (none after a permission)."""
	if grace is None:
		grace = cint(policy.entry_grace_period if penalty_type in ENTRY_GRACE else policy.exit_grace_period)
	actual_minutes = max(0, cint(actual_minutes))
	if actual_minutes <= grace and grace_available:
		return {
			"actual_minutes": actual_minutes,
			"grace_period": grace,
			"counted_minutes": 0,
			"occurrence_number": 0,
			"deduction_type": "No Deduction",
			"deduction_value": 0,
			"deduction_amount": 0,
			"review_required": 0,
			"remarks": _("Within grace period; occurrence was not counted."),
		}
	counted_minutes = max(0, actual_minutes - grace)
	occurrence_number = occurrence_number or 1
	rule = match_rule(policy, penalty_type, occurrence_number, tier_minutes(policy, actual_minutes, counted_minutes))
	if not rule:
		return {
			"actual_minutes": actual_minutes,
			"grace_period": grace,
			"counted_minutes": counted_minutes,
			"occurrence_number": occurrence_number,
			"deduction_type": "Review Required",
			"deduction_value": 0,
			"deduction_amount": 0,
			"review_required": 1,
			"remarks": _("No matching penalty rule; HR review is required."),
		}
	return {
		"actual_minutes": actual_minutes,
		"grace_period": grace,
		"counted_minutes": counted_minutes,
		"occurrence_number": occurrence_number,
		"deduction_type": rule.deduction_type,
		"deduction_value": flt(rule.deduction_value),
		"deduction_amount": 0,
		"review_required": 0,
		"remarks": _("{0} minutes × {1}").format(
			tier_minutes(policy, actual_minutes, counted_minutes), f"{flt(rule.deduction_value):g}"
		)
		if rule.deduction_type == MULTIPLIER
		else None,
	}


def get_salary_basis(employee, policy, from_date, to_date, salary_component=None):
	slip_fields = {field.fieldname for field in frappe.get_meta("Salary Slip").fields}
	fields = [field for field in ("name", "company", "gross_pay", "start_date", "end_date") if field in slip_fields]
	slip = frappe.get_all(
		"Salary Slip",
		filters={
			"employee": employee,
			"docstatus": 1,
			"start_date": ["<=", to_date],
			"end_date": [">=", from_date],
		},
		fields=fields,
		order_by="start_date desc",
		limit=1,
	)
	if not slip:
		assignment = frappe.db.get_value(
			"Salary Structure Assignment",
			{"employee": employee, "docstatus": 1, "from_date": ["<=", to_date]},
			["base", "salary_structure"],
			as_dict=True,
		)
		if assignment and policy.deduction_based_on == "Basic Salary":
			return flt(assignment.base), None
		return 0, None
	slip = slip[0]
	if policy.deduction_based_on == "Gross Salary":
		return flt(slip.gross_pay), slip
	if policy.deduction_based_on == "Salary Component":
		amount = frappe.db.get_value(
			"Salary Detail",
			{"parent": slip.name, "parenttype": "Salary Slip", "salary_component": salary_component, "parentfield": "earnings"},
			"amount",
		)
		return flt(amount), slip
	basic_amount = frappe.db.get_value(
		"Salary Detail",
		{"parent": slip.name, "parenttype": "Salary Slip", "salary_component": "Basic Salary", "parentfield": "earnings"},
		"amount",
	)
	if basic_amount is not None:
		return flt(basic_amount), slip
	assignment = frappe.db.get_value(
		"Salary Structure Assignment",
		{"employee": employee, "docstatus": 1, "from_date": ["<=", to_date]},
		"base",
		order_by="from_date desc",
	)
	return flt(assignment), slip


def calculate_deduction_amount(deduction_type, deduction_value, salary_basis, policy, minutes=0):
	daily_rate = Decimal(str(flt(salary_basis))) / Decimal(str(flt(policy.salary_divisor)))
	hourly_rate = daily_rate / Decimal(str(flt(policy.working_hours_per_day)))
	value = Decimal(str(flt(deduction_value)))
	amounts = {
		"No Deduction": Decimal("0"),
		"Minutes": hourly_rate * value / Decimal("60"),
		# The minutes late or early, multiplied (Deduction Value is the multiplier).
		MULTIPLIER: hourly_rate * Decimal(str(flt(minutes))) * value / Decimal("60"),
		"Hour": hourly_rate * value,
		"Quarter Day": daily_rate / Decimal("4") * (value or Decimal("1")),
		"Half Day": daily_rate / Decimal("2") * (value or Decimal("1")),
		"Full Day": daily_rate * (value or Decimal("1")),
	}
	return flt(amounts.get(deduction_type, Decimal("0")), 2)


def ensure_salary_component(component_name=None):
	component_name = component_name or "Late Attendance Deduction"
	if frappe.db.exists("Salary Component", component_name):
		return component_name
	component = frappe.get_doc(
		{
			"doctype": "Salary Component",
			"salary_component": component_name,
			"type": "Deduction",
		}
	)
	component.insert(ignore_permissions=True)
	return component.name


def calculate_for_employee(employee, from_date, to_date, policy, payroll_period=None, skip_dates=()):
	"""skip_dates: days already in a submitted processing, whose occurrences are counted
	from there."""
	rows = []
	occurrence_number = get_existing_occurrences(employee, policy, payroll_period, from_date)
	grace_occurrences = get_existing_grace_occurrences(employee, policy, payroll_period, from_date)
	allowed_grace_occurrences = cint(policy.allowed_grace_occurrences)
	salary_basis, _slip = get_salary_basis(employee, policy, from_date, to_date, policy.salary_component)
	def add(attendance, penalty_type, actual_minutes, shift, checkin, checkout, grace=None, extra=None):
		nonlocal occurrence_number, grace_occurrences
		limit = cint(policy.entry_grace_period if penalty_type in ENTRY_GRACE else policy.exit_grace_period) if grace is None else grace
		within_grace = actual_minutes <= limit
		grace_available = not within_grace or not allowed_grace_occurrences or grace_occurrences < allowed_grace_occurrences
		if within_grace:
			grace_occurrences += 1
		if not within_grace or not grace_available:
			occurrence_number += 1
		result = calculate_penalty(policy, attendance, penalty_type, actual_minutes, shift[1], shift[2], occurrence_number, grace_available, grace)
		result["deduction_amount"] = calculate_deduction_amount(
			result["deduction_type"],
			result["deduction_value"],
			salary_basis,
			policy,
			tier_minutes(policy, result["actual_minutes"], result["counted_minutes"]),
		)
		if extra:
			result.update(extra(result))
		rows.append(_detail(employee, attendance, payroll_period, shift[0], shift[1], shift[2], checkin, checkout, penalty_type, policy, result))

	for attendance in get_attendance_rows(employee, from_date, to_date):
		if getdate(attendance.attendance_date) in skip_dates:
			continue
		shift = get_shift_window(attendance)
		shift_type, shift_start, shift_end = shift
		if not shift_start or not shift_end:
			continue
		checkin = get_datetime(attendance.get("in_time")) if attendance.get("in_time") else None
		checkout = get_datetime(attendance.get("out_time")) if attendance.get("out_time") else None
		for penalty_type, minutes, grace, finding in day_penalties(attendance, shift, policy):
			add(attendance, penalty_type, minutes, shift, checkin, checkout, grace, finding and _extra(finding))
	return rows


def policy_minutes(employee, from_date, to_date):
	"""The employee's lateness and early exit from to to date as their penalty policy counts
	them, as Attendance Penalty Processing does (calculate_for_employee): none within the
	grace period while grace is left, else the minutes the tiers go by (from the shift start
	or after grace: tier_minutes). Coming back late from a permission and a Daily Shortfall
	count as lateness. With the deduction the rules make of them, as hours (deduction_hours)
	and as an amount, and the times no rule fits (review_required). Occurrences and grace
	are counted from the start of the policy's reset period. None without a policy."""
	policy = get_applicable_policy(employee, as_of=from_date)
	if not policy:
		return None
	from_date, to_date = getdate(from_date), getdate(to_date)
	allowed = cint(policy.allowed_grace_occurrences)
	salary_basis, _slip = get_salary_basis(employee, policy, from_date, to_date, policy.salary_component)
	result = frappe._dict(
		policy=policy.name, late=0.0, early=0.0, late_days=set(), early_days=set(),
		deduction_hours=0.0, deduction_amount=0.0, review_required=0,
	)  # fmt: skip
	occurrence, used, period = 0, 0, None
	for attendance in get_attendance_rows(employee, get_period_start(from_date, policy.reset_period), to_date):
		day = getdate(attendance.attendance_date)
		if get_period_start(day, policy.reset_period) != period:
			period, occurrence, used = get_period_start(day, policy.reset_period), 0, 0
		shift = get_shift_window(attendance)
		if not shift[1] or not shift[2]:
			continue
		for penalty_type, minutes, grace, _finding in day_penalties(attendance, shift, policy):
			limit = cint(policy.entry_grace_period if penalty_type in ENTRY_GRACE else policy.exit_grace_period) if grace is None else grace
			within = minutes <= limit
			available = not within or not allowed or used < allowed
			if within:
				used += 1
			if not within or not available:
				occurrence += 1
			if day < from_date or (within and available):
				continue
			penalty = calculate_penalty(policy, attendance, penalty_type, minutes, shift[1], shift[2], occurrence, available, grace)
			counted = tier_minutes(policy, penalty["actual_minutes"], penalty["counted_minutes"])
			result.review_required += cint(penalty["review_required"])
			result.deduction_hours += deduction_hours(penalty["deduction_type"], penalty["deduction_value"], policy, counted)
			result.deduction_amount += calculate_deduction_amount(
				penalty["deduction_type"], penalty["deduction_value"], salary_basis, policy, counted
			)
			if not counted:
				continue
			kind = "early" if penalty_type == "Early Exit" else "late"
			result[kind] += counted / 60
			result[f"{kind}_days"].add(day)
	result.late_days, result.early_days = len(result.late_days), len(result.early_days)
	return result


def deduction_hours(deduction_type, deduction_value, policy, minutes=0):
	"""A deduction as hours of work: as calculate_deduction_amount, with a day of the policy's
	Working Hours Per Day."""
	day = flt(policy.working_hours_per_day)
	value = flt(deduction_value)
	return {
		"Minutes": value / 60,
		MULTIPLIER: flt(minutes) * value / 60,
		"Hour": value,
		"Quarter Day": day / 4 * (value or 1),
		"Half Day": day / 2 * (value or 1),
		"Full Day": day * (value or 1),
	}.get(deduction_type, 0.0)


def day_penalties(attendance, shift, policy=None):
	"""The day's lateness and leaving early, in order: (penalty type, minutes, grace or
	None for the policy's, the permission's finding or a shortfall's note, or None).
	Without a permission from the shift's bounds with the policy's grace; after one, from
	its bounds with none (permissions). With a Daily Shortfall policy, the day's shortfall
	instead (daily_shortfall)."""
	if policy and policy.get("calculation_method") == SHORTFALL:
		shortfall = daily_shortfall(attendance, shift, policy)
		if shortfall is not None:
			return shortfall
	_shift_type, shift_start, shift_end = shift
	checkin = get_datetime(attendance.get("in_time")) if attendance.get("in_time") else None
	checkout = get_datetime(attendance.get("out_time")) if attendance.get("out_time") else None
	findings = get_permission_findings(attendance, shift_start)
	kinds = attendance.get("permission_kinds") or set()
	result = []
	if LATE_ARRIVAL in kinds:
		result += [("Late Entry", f.minutes, 0, f) for f in findings if f.kind == "Late Entry" and f.minutes > 0]
	elif checkin and checkin > shift_start:
		result.append(("Late Entry", (checkin - shift_start).total_seconds() / 60, None, None))
	result += [
		(f.kind, f.minutes, 0, f)
		for f in findings
		if f.permission.permission_type == DURING_WORK and (f.minutes > 0 or f.get("no_return"))
	]
	if EARLY_LEAVE in kinds:
		result += [
			("Early Exit", f.minutes, 0, f)
			for f in findings
			if f.kind == "Early Exit" and f.permission.permission_type == EARLY_LEAVE and f.minutes > 0
		]
	elif checkout and checkout < shift_end:
		result.append(("Early Exit", (shift_end - checkout).total_seconds() / 60, None, None))
	return result


def daily_shortfall(attendance, shift, policy):
	"""A Daily Shortfall policy's day: [(SHORTFALL, minutes, None, note)] or [] with none,
	or None when the day counts late entry and early exit instead (arriving after the
	policy's Latest Arrival).

	The shift's hours (half on a Half Day of leave) less those from the check-in to the
	check-out and the approved permissions' time outside them, within the shift; time
	worked past the shift makes up for arriving late. With neither a check-in nor a check-out (marked
	by HR, work from home) nothing is known and nothing is counted, as with late entry and
	early exit; with one of them only, the shortfall is not known: the whole shift, for HR
	to review."""
	from ms_hrms.permissions import get_approved_permissions

	_shift_type, shift_start, shift_end = shift
	checkin = get_datetime(attendance.get("in_time")) if attendance.get("in_time") else None
	checkout = get_datetime(attendance.get("out_time")) if attendance.get("out_time") else None
	latest = flt(policy.get("latest_arrival_hours"))
	if latest > 0 and checkin and checkin > shift_start + timedelta(hours=latest):
		attendance.after_latest_arrival = latest
		return None
	required = (shift_end - shift_start).total_seconds() / 60
	# Half a day of leave; a Half Day for too few hours worked owes the whole shift.
	if attendance.get("status") == "Half Day" and attendance.get("leave_type"):
		required /= 2
	if not checkin and not checkout:
		return []
	if not checkin or not checkout or checkout <= checkin:
		return [(SHORTFALL, required, None, frappe._dict(missing=True, required=required))]
	worked = (checkout - checkin).total_seconds() / 60
	permissions = get_approved_permissions(attendance.employee, attendance.attendance_date, shift_start)
	away = _union(
		(max(p.start, shift_start), min(p.end, shift_end)) for p in permissions if min(p.end, shift_end) > max(p.start, shift_start)
	)
	credit = sum((end - start).total_seconds() for start, end in _outside(away, checkin, checkout)) / 60
	minutes = max(0.0, required - worked - credit)
	if minutes <= 0:
		return []
	return [(SHORTFALL, minutes, None, frappe._dict(required=required, worked=worked, credit=credit, permissions=permissions))]


def _union(spans):
	merged = []
	for start, end in sorted(spans):
		if merged and start <= merged[-1][1]:
			merged[-1] = (merged[-1][0], max(merged[-1][1], end))
		else:
			merged.append((start, end))
	return merged


def _outside(spans, start, end):
	"""The parts of the spans before start or after end."""
	for span_start, span_end in spans:
		if span_start < start:
			yield span_start, min(span_end, start)
		if span_end > end:
			yield max(span_start, end), span_end


def _hours(minutes):
	minutes = round(minutes)
	return f"{minutes // 60}:{minutes % 60:02d}"


def _shortfall_extra(note):
	"""What the shortfall is made of, in the remarks; with no check-in or check-out, for HR
	to review."""
	from ms_hrms.permissions import describe

	def extra(result):
		if note.get("missing"):
			return {
				"deduction_type": "Review Required",
				"deduction_value": 0,
				"deduction_amount": 0,
				"review_required": 1,
				"remarks": _("No check-in or check-out: the day's shortfall is not known. Counted as the whole shift ({0}) for HR to review.").format(_hours(note.required)),
			}
		lines = [_("Required {0}, worked {1} (check-in to check-out).").format(_hours(note.required), _hours(note.worked))]
		if note.credit:
			lines.append(
				_("Approved permissions {0}: {1}.").format(
					_hours(note.credit), ", ".join(describe(permission) for permission in note.permissions)
				)
			)
		return {"remarks": "\n".join(filter(None, [result.get("remarks"), *lines]))}

	return extra


def _extra(item):
	"""A permission's finding or a shortfall's note, as calculate_for_employee's extra."""
	return _permission_extra(item) if item.get("permission") else _shortfall_extra(item)


def get_permission_findings(attendance, shift_start):
	"""What the day's approved permissions excuse, from its real check-ins (permissions);
	attendance.permission_kinds is set to their types."""
	from ms_hrms.permissions import analyze, get_approved_permissions

	permissions = get_approved_permissions(attendance.employee, attendance.attendance_date, shift_start)
	attendance.permission_kinds = {permission.permission_type for permission in permissions}
	if not permissions:
		return []
	return analyze(attendance.get("logs") or [], permissions, attendance.get("in_time"), attendance.get("out_time")).findings


def _permission_extra(finding):
	"""After a permission: its name and bounds in the remarks; with no check-in to come back
	from it, for HR to review."""
	from ms_hrms.permissions import describe

	def extra(result):
		lines = [_("After permission {0}, with no grace period.").format(describe(finding.permission))]
		if finding.get("no_return"):
			lines.append(_("No check-in to come back from the permission: counted to the day's last check-in."))
			return {
				"deduction_type": "Review Required",
				"deduction_value": 0,
				"deduction_amount": 0,
				"review_required": 1,
				"remarks": "\n".join(lines),
			}
		return {"remarks": "\n".join(filter(None, [result.get("remarks"), *lines]))}

	return extra


def _detail(employee, attendance, payroll_period, shift_type, shift_start, shift_end, checkin, checkout, penalty_type, policy, result):
	return {
		"employee": employee,
		"attendance": attendance.name,
		"attendance_date": attendance.attendance_date,
		"payroll_period": payroll_period,
		"shift_type": shift_type,
		"shift_start": shift_start,
		"shift_end": shift_end,
		"checkin_time": checkin,
		"checkout_time": checkout,
		"penalty_type": penalty_type,
		"policy": policy.name,
		**result,
		"remarks": "\n".join(filter(None, [result.get("remarks"), _late_arrival_remark(attendance), get_times_remark(attendance)]))
		or None,
	}

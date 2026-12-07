"""Approved Permission Requests, and what they excuse in a day's attendance.

A permission is read from the request itself: it makes no check-ins. Employee Checkins
are the real ones only (the app, the biometric device, HR). Check-ins that permissions
made before (custom_permission_request) are left out wherever check-ins are read
(real_checkins).

A permission is the allowance, with no grace period on top of it, and lateness or leaving
early is counted from its bounds, not the shift's:
- Late Arrival (from the shift's start to to_time): late = first check-in - to_time;
- Early Leave (from from_time to the shift's end): early = from_time - last check-out;
- During Working Hours (from_time to to_time, within the shift): leaving before from_time
  is leaving early (from_time - the check-out); coming back after to_time is a Late
  Return (the check-in after it - to_time). Without a check-out the permission is taken as
  on time, and a late return counted from the first check-in after from_time; without a
  check-in to come back, the absence runs to the day's last check-in, for HR to review.

For the attendance's status, a permission's time not worked counts as worked, within its
bounds only.
"""

from datetime import datetime, timedelta

import frappe
from frappe.utils import get_datetime, get_time, getdate

FIELD = "custom_permission_request"
LATE_ARRIVAL = "Late Arrival"
EARLY_LEAVE = "Early Leave"
DURING_WORK = "During Working Hours"
LATE_RETURN = "Late Return"


# Check-ins


def has_permission_field():
	return frappe.get_meta("Employee Checkin").has_field(FIELD)


def real_checkins(alias=""):
	"""A SQL condition: the check-in is real, not made by a permission."""
	if not has_permission_field():
		return "1=1"
	column = f"{alias}.`{FIELD}`" if alias else f"`{FIELD}`"
	return f"ifnull({column}, '') = ''"


def real_filter():
	"""The same, as get_all filters."""
	return {FIELD: ("is", "not set")} if has_permission_field() else {}


def permission_checkin_names(names):
	"""Of these check-ins, those a permission made."""
	if not names or not has_permission_field():
		return set()
	return set(
		frappe.get_all(
			"Employee Checkin", filters={"name": ("in", list(names)), FIELD: ("is", "set")}, pluck="name"
		)
	)


# Shifts and permissions


def get_shift(employee, day):
	"""The employee's shift on the day, with its start and end: the Shift Assignment that
	covers it, else the Default Shift. None without either."""
	day = getdate(day)
	assignments = frappe.get_all(
		"Shift Assignment",
		filters={"employee": employee, "docstatus": 1, "start_date": ("<=", day)},
		or_filters=[["end_date", "is", "not set"], ["end_date", ">=", day]],
		fields=["shift_type", "status"],
		order_by="start_date desc",
	)
	active = [row for row in assignments if row.status == "Active"] or assignments
	name = active[0].shift_type if active else frappe.db.get_value("Employee", employee, "default_shift")
	if not name:
		return None
	shift = frappe.db.get_value("Shift Type", name, ["name", "start_time", "end_time"], as_dict=True)
	if not shift or shift.start_time is None or shift.end_time is None:
		return None
	start = datetime.combine(day, get_time(shift.start_time))
	end = datetime.combine(day, get_time(shift.end_time))
	if end <= start:
		end += timedelta(days=1)
	return frappe._dict(name=name, start=start, end=end)


def place(value, shift_start):
	"""A time of the shift's day as a moment within it: in a shift past midnight, a time
	before its start is the next day's."""
	moment = datetime.combine(shift_start.date(), get_time(value))
	return moment + timedelta(days=1) if moment < shift_start - timedelta(hours=1) else moment


def get_approved_permissions(employee, day, shift_start=None):
	"""The employee's approved permissions on the day, with their start and end placed in
	the shift (when its start is given)."""
	rows = frappe.get_all(
		"Permission Request",
		filters={
			"employee": employee,
			"permission_date": getdate(day),
			"status": "Approved",
			"docstatus": ("<", 2),
		},
		fields=["name", "permission_type", "from_time", "to_time"],
		order_by="from_time asc",
	)
	base = shift_start or datetime.combine(getdate(day), datetime.min.time())
	for row in rows:
		row.start = place(row.from_time, base)
		row.end = place(row.to_time, base)
	return rows


def describe(permission):
	return f"{permission.name} ({permission.permission_type} {_clock(permission.start)}-{_clock(permission.end)})"


def _clock(moment):
	return moment.strftime("%H:%M")


# The day


def typed(logs):
	"""(time, IN/OUT) in order; check-ins with no direction alternate, starting IN."""
	result, last = [], "OUT"
	for log in sorted(logs, key=lambda log: get_datetime(log.time)):
		kind = log.log_type if log.get("log_type") in ("IN", "OUT") else ("IN" if last == "OUT" else "OUT")
		result.append((get_datetime(log.time), kind))
		last = kind
	return result


def _minutes(delta):
	return max(0.0, delta.total_seconds() / 60)


def analyze(logs, permissions, in_time=None, out_time=None):
	"""What the permissions excuse in a day, from its real check-ins (see the module's
	docstring). in_time and out_time default to the first IN and the last OUT.

	Returns: late (Late Arrival), early (Early Leave), and for each During Working Hours
	permission its early exit, late return and gap away; and credit, the permissions' time
	not worked in seconds (for the status)."""
	moments = typed(logs)
	ins = [time for time, kind in moments if kind == "IN"]
	outs = [time for time, kind in moments if kind == "OUT"]
	in_time = get_datetime(in_time) if in_time else (ins[0] if ins else None)
	out_time = get_datetime(out_time) if out_time else (outs[-1] if outs and (not in_time or outs[-1] > in_time) else None)
	last_log = moments[-1][0] if moments else None

	result = frappe._dict(findings=[], gaps=[], in_time=in_time, out_time=out_time, credit=0.0)
	for permission in permissions:
		if permission.permission_type == LATE_ARRIVAL:
			if in_time:
				result.findings.append(
					frappe._dict(kind="Late Entry", permission=permission, minutes=_minutes(in_time - permission.end))
				)
		elif permission.permission_type == EARLY_LEAVE:
			if out_time:
				result.findings.append(
					frappe._dict(kind="Early Exit", permission=permission, minutes=_minutes(permission.start - out_time))
				)
		elif permission.permission_type == DURING_WORK:
			result.findings.extend(_during_work(permission, ins, outs, in_time, last_log, result.gaps))

	worked = _subtract([(in_time, out_time)] if in_time and out_time else [], result.gaps)
	for permission in permissions:
		span = (permission.end - permission.start).total_seconds()
		result.credit += max(0.0, span - _overlap((permission.start, permission.end), worked))
	return result


def _during_work(permission, ins, outs, in_time, last_log, gaps):
	findings = []
	departure = max((time for time in outs if (not in_time or time > in_time) and time < permission.end), default=None)
	if departure:
		findings.append(frappe._dict(kind="Early Exit", permission=permission, minutes=_minutes(permission.start - departure)))
		back = min((time for time in ins if time > departure), default=None)
		if back:
			gaps.append((departure, back))
			findings.append(frappe._dict(kind=LATE_RETURN, permission=permission, minutes=_minutes(back - permission.end)))
		else:
			# Not seen coming back: away until the day's last check-in, for HR to review.
			if last_log and last_log > departure:
				gaps.append((departure, last_log))
			findings.append(
				frappe._dict(
					kind=LATE_RETURN,
					permission=permission,
					minutes=_minutes((last_log or departure) - permission.end),
					no_return=True,
				)
			)
	else:
		# No check-out: the permission is taken as on time.
		back = min((time for time in ins if time > permission.start and (not in_time or time > in_time)), default=None)
		if back:
			gaps.append((permission.start, back))
			findings.append(frappe._dict(kind=LATE_RETURN, permission=permission, minutes=_minutes(back - permission.end)))
	return findings


def _subtract(intervals, gaps):
	for gap_start, gap_end in gaps:
		pieces = []
		for start, end in intervals:
			if gap_end <= start or gap_start >= end:
				pieces.append((start, end))
				continue
			if gap_start > start:
				pieces.append((start, gap_start))
			if gap_end < end:
				pieces.append((gap_end, end))
		intervals = pieces
	return intervals


def _overlap(span, intervals):
	return sum(max(0.0, (min(span[1], end) - max(span[0], start)).total_seconds()) for start, end in intervals)


def gap_hours(analysis, in_time, out_time):
	"""The hours of the gaps within the first check-in to the last check-out."""
	if not in_time or not out_time:
		return 0.0
	inside = _subtract([(in_time, out_time)], [])
	return sum(_overlap(gap, inside) for gap in analysis.gaps) / 3600

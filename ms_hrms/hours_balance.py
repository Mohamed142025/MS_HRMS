"""The monthly hours balance: an employee's official hours for the month, by their shift,
and where they went.

For each working day of the month (from joining, or the employee's first attendance or
check-in if later, to leaving, up to yesterday, without the
holidays and weekly offs of the shift's holiday list, else the employee's):
- official: the shift's length (start to end; 9 to 5 is 8 hours). The day's shift is the
  Shift Assignment that covered that day (shift_history: also one HRMS set Inactive when it
  ended), else the employee's Default Shift; without either, HR Settings' Standard Working
  Hours, else 8 hours;
- leave: an approved Leave Application covering the day (a half day, half the hours), or
  On Leave / Half Day attendance; by leave type;
- absent: Absent attendance, or no attendance, check-in or leave at all ("no record");
- late: minutes from the shift's start plus its grace period to the first check-in that is
  not an OUT (a day whose only punch is an OUT has no lateness: it is no arrival); early
  exit likewise from the last check-out to the shift's end less its grace period. After an
  approved permission, from its bounds with no grace (permissions): the first check-in
  after a Late Arrival, the last check-out before an Early Leave, and leaving before and
  coming back after one during working hours (counted as late). Without a shift, only the
  days marked late or early;
- permission: approved Permission Requests;
- worked: on a day with a permission, first to last real check-in less the time away on
  it; else Attendance's working hours, else first to last check-in; within the shift, less
  the permissions' hours, for the balance. A present day with neither is counted as worked
  in full and shown as "present without check-ins";
Check-ins are the real ones: not those permissions made before, nor any before its time.
- overtime: approved Overtime Requests;
- grace: the minutes of lateness and early exit the shift's grace periods excuse;
- late_actual, early_actual: lateness and early exit with no grace (late plus its grace),
  with the days of each;
- unexplained: official less worked, leave, absent, late, early exit, grace and permission
  hours.
  Large values point to missing data.
"""

from collections import defaultdict
from datetime import datetime, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, flt, get_datetime, get_first_day, get_last_day, getdate, now_datetime, nowdate

from hrms.utils.holiday_list import get_holiday_list_for_employee

from ms_hrms import permissions as perms
from ms_hrms.permissions import analyze, place, real_checkins
from ms_hrms.shift_history import COUNTS_SQL, ordered

DEFAULT_DAILY_HOURS = 8
PRESENT = ("Present", "Work From Home", "Half Day")
FIELDS = (
	"official", "worked", "worked_in_shift", "leave", "absent", "late", "early", "grace", "permission", "overtime", "unexplained",
	"late_actual", "early_actual",
)


def month_bounds(month=None):
	start = get_first_day(getdate(month or nowdate()))
	return start, get_last_day(start)


def compute(employees, start, end):
	"""Each employee's balance over the days from start to end (up to yesterday): a dict by
	employee of hours, days and the leave hours by type."""
	start, end = getdate(start), min(getdate(end), add_days(getdate(nowdate()), -1))
	result = {}
	if not employees or end < start:
		for employee in employees:
			result[employee.name] = _empty(employee)
		return result
	names = [e.name for e in employees]
	ctx = _Context(names, start, end)
	for employee in employees:
		result[employee.name] = _balance(employee, start, end, ctx)
	return result


def _empty(employee):
	row = frappe._dict({key: 0.0 for key in FIELDS})
	row.update(
		employee=employee.name,
		employee_name=employee.employee_name,
		department=employee.department,
		working_days=0, holidays=0, leave_days=0, absent_days=0, unrecorded_days=0, late_days=0,
		early_days=0, late_actual_days=0, early_actual_days=0, permissions=0, unpunched_days=0, no_shift_days=0, shifts=[], leave_by_type={}, not_recorded=0,
	)
	return row


class _Context:
	"""Everything the balance reads for these employees and days, read once."""

	def __init__(self, names, start, end):
		self.start, self.end = start, end
		# Check-ins made ahead (a permission approved for later) count once their time comes.
		params = {"names": names, "from": start, "to": end, "to_next": add_days(end, 1), "now": now_datetime()}
		self.assignments = defaultdict(list)
		# Also those HRMS set Inactive once they ended: past days keep their shift.
		for row in frappe.db.sql(
			f"""select employee, shift_type, start_date, end_date, status, modified, creation from `tabShift Assignment`
			where docstatus = 1 and {COUNTS_SQL} and employee in %(names)s
			and start_date <= %(to)s and (end_date is null or end_date >= %(from)s)""",
			params, as_dict=True,
		):
			self.assignments[row.employee].append(row)
		for employee, rows in self.assignments.items():
			self.assignments[employee] = ordered(rows)
		self.attendance = {}
		for row in frappe.db.sql(
			"""select employee, attendance_date, status, working_hours, in_time, out_time, late_entry, early_exit,
			leave_type, shift from `tabAttendance`
			where docstatus = 1 and employee in %(names)s and attendance_date between %(from)s and %(to)s""",
			params, as_dict=True,
		):
			self.attendance[(row.employee, getdate(row.attendance_date))] = row
		self.logs = defaultdict(list)
		# Real check-ins only (not those permissions made), and none before its time.
		for row in frappe.db.sql(
			f"""select employee, time, log_type from `tabEmployee Checkin`
			where employee in %(names)s and time >= %(from)s and time < date_add(%(to_next)s, interval 1 day)
			and time <= %(now)s and {real_checkins()}
			order by time""",
			params, as_dict=True,
		):
			self.logs[row.employee].append(frappe._dict(time=get_datetime(row.time), log_type=row.log_type))
		self.leaves = {}
		for row in frappe.db.sql(
			"""select employee, leave_type, from_date, to_date, half_day, half_day_date from `tabLeave Application`
			where docstatus = 1 and status = 'Approved' and employee in %(names)s
			and from_date <= %(to)s and to_date >= %(from)s""",
			params, as_dict=True,
		):
			day = max(getdate(row.from_date), self.start)
			while day <= min(getdate(row.to_date), self.end):
				half = cint(row.half_day) and (not row.half_day_date or getdate(row.half_day_date) == day)
				self.leaves[(row.employee, day)] = (row.leave_type, 0.5 if half else 1)
				day = add_days(day, 1)
		self.permissions = defaultdict(list)
		for row in frappe.db.sql(
			"""select employee, permission_date, permission_type, duration, from_time, to_time, name from `tabPermission Request`
			where status = 'Approved' and docstatus < 2 and employee in %(names)s
			and permission_date between %(from)s and %(to)s""",
			params, as_dict=True,
		):
			self.permissions[(row.employee, getdate(row.permission_date))].append(row)
		self.overtime = defaultdict(float)
		for row in frappe.db.sql(
			"""select employee, overtime_date, requested_hours from `tabOvertime Request`
			where status = 'Approved' and docstatus < 2 and employee in %(names)s
			and overtime_date between %(from)s and %(to)s""",
			params, as_dict=True,
		):
			self.overtime[(row.employee, getdate(row.overtime_date))] += flt(row.requested_hours)
		# Days before an employee's first attendance or check-in are not counted: the
		# system was not recording them yet.
		self.recorded_from = {}
		for employee, day in frappe.db.sql(
			"""select employee, min(day) from (
				select employee, min(attendance_date) day from `tabAttendance` where docstatus = 1 and employee in %(names)s group by employee
				union all
				select employee, min(date(time)) day from `tabEmployee Checkin` where employee in %(names)s group by employee
			) firsts group by employee""",
			params,
		):
			self.recorded_from[employee] = getdate(day)
		self.shift_types = {}
		self.holidays = {}
		self.default_hours = flt(frappe.db.get_single_value("HR Settings", "standard_working_hours")) or DEFAULT_DAILY_HOURS

	def shift_type(self, name):
		if name and name not in self.shift_types:
			self.shift_types[name] = frappe.db.get_value(
				"Shift Type", name,
				["name", "start_time", "end_time", "late_entry_grace_period", "early_exit_grace_period", "holiday_list"],
				as_dict=True,
			)
		return self.shift_types.get(name) if name else None

	def holiday_dates(self, holiday_list):
		if not holiday_list:
			return set()
		if holiday_list not in self.holidays:
			self.holidays[holiday_list] = {
				getdate(d)
				for d in frappe.get_all(
					"Holiday", filters={"parent": holiday_list, "holiday_date": ("between", (self.start, self.end))}, pluck="holiday_date"
				)
			}
		return self.holidays[holiday_list]


def _shift_on(employee, day, ctx):
	for row in ctx.assignments.get(employee.name, []):
		if getdate(row.start_date) <= day and (not row.end_date or getdate(row.end_date) >= day):
			return ctx.shift_type(row.shift_type)
	return ctx.shift_type(employee.get("default_shift"))


def _as_time(value):
	if isinstance(value, timedelta):
		return (datetime.min + value).time()
	return get_datetime(f"2000-01-01 {value}").time()


def _window(shift, day):
	start = datetime.combine(day, _as_time(shift.start_time))
	end = datetime.combine(day, _as_time(shift.end_time))
	if end <= start:
		end += timedelta(days=1)
	return start, end


def _balance(employee, start, end, ctx):
	row = _empty(employee)
	joined = getdate(employee.date_of_joining) if employee.get("date_of_joining") else start
	recorded = ctx.recorded_from.get(employee.name)
	if not recorded:
		row.not_recorded = 1
		return row
	joined = max(joined, recorded)
	left = getdate(employee.relieving_date) if employee.get("relieving_date") else end
	own_list = get_holiday_list_for_employee(employee.name, raise_exception=False, as_on=start)
	shifts = set()
	leave_by_type = defaultdict(float)
	day = max(start, joined)
	while day <= min(end, left):
		shift = _shift_on(employee, day, ctx)
		holidays = ctx.holiday_dates((shift and shift.holiday_list) or own_list)
		if day in holidays:
			row.holidays += 1
			day = add_days(day, 1)
			continue
		if shift:
			window = _window(shift, day)
			hours = (window[1] - window[0]).total_seconds() / 3600
			shifts.add(shift.name)
		else:
			window, hours = None, ctx.default_hours
			row.no_shift_days += 1
		row.working_days += 1
		row.official += hours
		expected = hours

		attendance = ctx.attendance.get((employee.name, day))
		leave = ctx.leaves.get((employee.name, day))
		if not leave and attendance and attendance.status == "On Leave":
			leave = (attendance.leave_type or _("Leave"), 1)
		if not leave and attendance and attendance.status == "Half Day":
			leave = (attendance.leave_type or _("Leave"), 0.5)
		if leave:
			share = hours * leave[1]
			row.leave += share
			row.leave_days += leave[1]
			leave_by_type[leave[0]] += share
			expected = hours - share
			if leave[1] == 1:
				ctx_overtime(row, employee, day, ctx)
				day = add_days(day, 1)
				continue

		# The day's check-ins: from 3 hours before the shift's start to 5 after its end, else the date.
		# Arrivals: the punches that are not an OUT (an imported punch may have no type). A lone
		# OUT is not an arrival: used as one, it made the day hours late.
		punches, arrivals = [], []
		for log in ctx.logs.get(employee.name, []):
			moment = log.time
			if (window and window[0] - timedelta(hours=3) <= moment <= window[1] + timedelta(hours=5)) or (not window and moment.date() == day):
				punches.append(moment)
				if log.log_type != "OUT":
					arrivals.append(moment)
		first = get_datetime(attendance.in_time) if attendance and attendance.in_time else (arrivals[0] if arrivals else None)
		last = get_datetime(attendance.out_time) if attendance and attendance.out_time else (punches[-1] if len(punches) > 1 else None)

		present = (attendance and attendance.status in PRESENT) or bool(punches)
		if (attendance and attendance.status == "Absent") or not present:
			row.absent += expected
			row.absent_days += 1
			if not attendance:
				row.unrecorded_days += 1
			ctx_overtime(row, employee, day, ctx)
			day = add_days(day, 1)
			continue

		permissions = ctx.permissions.get((employee.name, day), [])
		row.permission += sum(flt(p.duration) for p in permissions) / 3600
		row.permissions += len(permissions)

		late = early = 0.0
		# The minutes the shift's grace periods excuse today, for the lateness with no grace.
		late_grace = early_grace = 0.0
		if window and permissions:
			# After a permission, from its bounds with no grace (permissions), and from the
			# real check-ins: attendance marked before may have a permission's for its times.
			if punches:
				first, last = (arrivals[0] if arrivals else None), (punches[-1] if len(punches) > 1 else None)
			placed = [
				frappe._dict(p, start=place(p.from_time, window[0]), end=place(p.to_time, window[0])) for p in permissions
			]
			logs = [log for log in ctx.logs.get(employee.name, []) if window[0] - timedelta(hours=3) <= log.time <= window[1] + timedelta(hours=5)]
			analysis = analyze(logs, placed, first, last)
			kinds = {p.permission_type for p in permissions}
			for finding in analysis.findings:
				if finding.kind == "Late Entry":
					late += finding.minutes
				elif finding.kind == "Early Exit":
					early += finding.minutes
				else:
					# Coming back late is time away, as lateness is.
					late += finding.minutes
			if perms.LATE_ARRIVAL not in kinds and first:
				minutes = max(0.0, (first - window[0]).total_seconds() / 60)
				late_grace = min(minutes, cint(shift.late_entry_grace_period))
				late += max(0.0, minutes - cint(shift.late_entry_grace_period))
			if perms.EARLY_LEAVE not in kinds and last:
				minutes = max(0.0, (window[1] - last).total_seconds() / 60)
				early_grace = min(minutes, cint(shift.early_exit_grace_period))
				early += max(0.0, minutes - cint(shift.early_exit_grace_period))
			gaps = perms.gap_hours(analysis, first, last)
		else:
			gaps = 0.0
			if window and first:
				minutes = max(0.0, (first - window[0]).total_seconds() / 60)
				late_grace = min(minutes, cint(shift.late_entry_grace_period))
				late = max(0.0, minutes - cint(shift.late_entry_grace_period))
			elif attendance and attendance.late_entry:
				row.late_days += 1
			if window and last:
				minutes = max(0.0, (window[1] - last).total_seconds() / 60)
				early_grace = min(minutes, cint(shift.early_exit_grace_period))
				early = max(0.0, minutes - cint(shift.early_exit_grace_period))
			elif attendance and attendance.early_exit:
				row.early_days += 1
		row.grace += (late_grace + early_grace) / 60
		if late:
			row.late += late / 60
			row.late_days += 1
		if early:
			row.early += early / 60
			row.early_days += 1
		if late + late_grace:
			row.late_actual += (late + late_grace) / 60
			row.late_actual_days += 1
		if early + early_grace:
			row.early_actual += (early + early_grace) / 60
			row.early_actual_days += 1

		# Worked: from the real check-ins less the time away on a permission, when there is
		# one (attendance marked before may count a permission's check-ins); else the
		# attendance's working hours, else first to last check-in.
		worked = None
		if permissions and first and last:
			worked = max(0.0, (last - first).total_seconds() / 3600 - gaps)
		if worked is None:
			worked = flt(attendance.working_hours) if attendance and flt(attendance.working_hours) > 0 else None
		if worked is None and first and last:
			worked = (last - first).total_seconds() / 3600
		if worked is None:
			worked = expected
			row.unpunched_days += 1
		# The permission's hours are counted apart: not again as worked within the shift.
		expected = max(0.0, expected - sum(flt(p.duration) for p in permissions) / 3600)
		row.worked += worked
		row.worked_in_shift += min(worked, expected)
		ctx_overtime(row, employee, day, ctx)
		day = add_days(day, 1)

	row.unexplained = row.official - (row.worked_in_shift + row.leave + row.absent + row.late + row.early + row.grace + row.permission)
	for key in FIELDS:
		# To the second: shown as hours and minutes (the report), so no minute is lost.
		row[key] = round(row[key], 4)
	row.leave_by_type = {k: round(v, 4) for k, v in leave_by_type.items()}
	row.shifts = sorted(shifts)
	return row


def ctx_overtime(row, employee, day, ctx):
	row.overtime += ctx.overtime.get((employee.name, day), 0)


# The API


@frappe.whitelist()
def get_hours(company=None, department=None, month=None):
	"""The balance of the month for the dashboard's employees, by employee and in total."""
	from ms_hrms.hr_dashboard import _employed, _employees, check_view

	check_view()
	start, end = month_bounds(month)
	employees = [e for e in _employees(company, department) if _employed(e, start, end)]
	rows = list(compute(employees, start, end).values())
	total = {key: round(sum(r[key] for r in rows), 1) for key in FIELDS}
	for key in ("working_days", "absent_days", "unrecorded_days", "late_days", "early_days", "late_actual_days", "early_actual_days", "permissions", "unpunched_days", "no_shift_days"):
		total[key] = sum(r[key] for r in rows)
	departments = defaultdict(lambda: defaultdict(float))
	for r in rows:
		for key in FIELDS:
			departments[r.department or _("No Department")][key] += r[key]
		departments[r.department or _("No Department")]["employees"] += 1
	return {
		"month": str(start),
		"until": str(min(end, add_days(getdate(nowdate()), -1))),
		"default_hours": flt(frappe.db.get_single_value("HR Settings", "standard_working_hours")) or DEFAULT_DAILY_HOURS,
		"rows": sorted(rows, key=lambda r: r.employee_name or ""),
		"total": total,
		"departments": [{"department": d, **{k: round(v, 1) for k, v in values.items()}} for d, values in sorted(departments.items())],
	}


def employee_months(employee, to_date, months=12):
	"""One employee's balance for each of the months to the date, oldest first."""
	row = frappe.db.get_value(
		"Employee", employee,
		["name", "employee_name", "department", "company", "date_of_joining", "relieving_date", "default_shift"],
		as_dict=True,
	)
	result = []
	for i in range(months - 1, -1, -1):
		start, end = month_bounds(add_months(getdate(to_date), -i))
		balance = compute([row], start, end)[row.name]
		balance["month"] = start.strftime("%Y-%m")
		result.append(balance)
	return result

"""Remove the check-ins permissions made, now that permissions make none.

Run from the bench, first to see what would change, then to do it:

	bench --site SITE execute ms_hrms.permission_cleanup.preview --kwargs "{'since': '2026-11-26'}"
	bench --site SITE execute ms_hrms.permission_cleanup.apply --kwargs "{'since': '2026-11-26', 'confirm': 1}"

since is the date the change runs from. The check-ins a permission made (Employee Checkin
with a Permission Request) on or after it, and any of them still to come, are removed,
and the attendance of each shift they were in is worked out again from the real
check-ins with the day's approved permissions (permission_attendance, shift_attendance).
Before it they stay as they are. Each day is left as it is, and listed, when:
- a submitted Salary Slip's period has it (paid);
- a submitted Attendance Penalty Processing has it (cancel it first, see penalty_guard).

preview changes nothing. apply does the same, after confirm; an attendance that cannot be
worked out again is logged and left to HR, as when a permission is approved.
"""

from collections import defaultdict
from types import SimpleNamespace

import frappe
from frappe.utils import get_datetime, getdate, now_datetime

from ms_hrms import permissions as perms


def preview(since):
	report = _plan(since)
	_print(report)
	return report


def apply(since, confirm=0):
	if not frappe.utils.cint(confirm):
		frappe.throw("Run preview first, then apply with confirm=1.")
	report = _plan(since)
	_print(report)
	from ms_hrms.permission_attendance import recalculate

	for day in report["change"]:
		for name in day["checkins"]:
			frappe.delete_doc("Employee Checkin", name, ignore_permissions=True, force=True)
		request = frappe.db.exists("Permission Request", day["request"]) and frappe.get_doc("Permission Request", day["request"])
		recalculate(request or SimpleNamespace(doctype="Permission Request", name=day["request"]), {(day["employee"], day["shift"], day["shift_start"])} if day["shift"] else set())
		after = frappe.db.get_value(
			"Attendance",
			{"employee": day["employee"], "attendance_date": day["date"], "docstatus": 1},
			["name", "status", "working_hours"],
			as_dict=True,
		)
		day["attendance_after"] = after
	print(f"Done: {sum(len(day['checkins']) for day in report['change'])} check-ins removed.")
	for day in report["change"]:
		print(f"  {day['employee']} {day['date']}: now {day.get('attendance_after')}")
	return report


def _plan(since):
	"""What apply would do: the days to change and those kept, with why."""
	if not perms.has_permission_field():
		return {"change": [], "keep": []}
	since = getdate(since)
	now = now_datetime()
	rows = frappe.db.sql(
		f"""select name, employee, time, log_type, shift, shift_start, attendance, `{perms.FIELD}` as request
		from `tabEmployee Checkin`
		where ifnull(`{perms.FIELD}`, '') != '' and (time >= %(since)s or time > %(now)s)
		order by employee, time""",
		{"since": since, "now": now},
		as_dict=True,
	)
	days = defaultdict(list)
	for row in rows:
		shift_start = get_datetime(row.shift_start) if row.shift_start else None
		date = shift_start.date() if shift_start else get_datetime(row.time).date()
		if not row.shift:
			shift = perms.get_shift(row.employee, date)
			row.shift, shift_start = (shift.name, shift.start) if shift else (None, None)
		days[(row.employee, date, row.shift, shift_start)].append(row)

	from ms_hrms.permission_attendance import _salary_slip_of
	from ms_hrms.penalty_guard import get_processing_of

	report = {"since": str(since), "change": [], "keep": []}
	for (employee, date, shift, shift_start), checkins in sorted(days.items(), key=lambda item: (item[0][0], item[0][1])):
		day = {
			"employee": employee,
			"employee_name": frappe.db.get_value("Employee", employee, "employee_name"),
			"date": date,
			"shift": shift,
			"shift_start": shift_start,
			"request": checkins[0].request,
			"checkins": [row.name for row in checkins],
			"times": [f"{row.log_type} {get_datetime(row.time):%H:%M}" for row in checkins],
		}
		attendance = frappe.db.get_value(
			"Attendance",
			{"employee": employee, "attendance_date": date, "docstatus": 1},
			["name", "status", "working_hours", "in_time", "out_time"],
			as_dict=True,
		)
		day["attendance"] = attendance
		slip = _salary_slip_of(employee, date)
		processing = get_processing_of(employee, date)
		if slip:
			report["keep"].append({**day, "why": f"paid by Salary Slip {slip}"})
			continue
		if processing:
			report["keep"].append({**day, "why": f"in submitted Attendance Penalty Processing {processing}"})
			continue
		day["attendance_would_be"] = _would_be(employee, shift, shift_start, set(day["checkins"])) if attendance else None
		drafts = frappe.db.sql(
			"""select distinct d.parent from `tabAttendance Penalty Detail` d
			join `tabAttendance Penalty Processing` p on p.name = d.parent
			where p.docstatus = 0 and d.employee = %s and d.attendance_date = %s""",
			(employee, date),
			pluck=True,
		)
		day["draft_penalties"] = drafts
		report["change"].append(day)
	frappe.db.rollback()
	return report


def _would_be(employee, shift, shift_start, removed):
	"""The attendance worked out again without the removed check-ins (nothing saved)."""
	if not shift or not shift_start:
		return None
	logs = frappe.get_all(
		"Employee Checkin",
		filters={"employee": employee, "shift": shift, "shift_start": shift_start},
		fields=["name", "employee", "log_type", "time", "shift_start", "shift_end"],
		order_by="time",
	)
	logs = [log for log in logs if log.name not in removed]
	if not logs:
		return {"status": "no check-ins left: absent or left to HR"}
	from ms_hrms.shift_attendance import PermissionAwareShiftType

	shift_type = frappe.get_doc("Shift Type", shift)
	if not isinstance(shift_type, PermissionAwareShiftType):
		# Before the site's cache knows of it (a migrate clears it).
		shift_type = PermissionAwareShiftType(shift_type.as_dict())
	status, hours, late, early, _in, _out = shift_type.get_attendance(
		logs,
		frappe.utils.flt(shift_type.working_hours_threshold_for_absent),
		frappe.utils.flt(shift_type.working_hours_threshold_for_half_day),
	)
	return {"status": status, "working_hours": round(hours, 2), "late_entry": late, "early_exit": early}


def _print(report):
	print(f"Since {report.get('since')}: {len(report['change'])} days to change, {len(report['keep'])} kept.")
	for day in report["change"]:
		print(
			f"  CHANGE {day['employee']} {day['employee_name']} {day['date']} ({day['request']}): "
			f"remove {', '.join(day['times'])}; attendance {day['attendance'] and (day['attendance'].status, day['attendance'].working_hours)}"
			f" -> {day.get('attendance_would_be')}"
			+ (f"; draft penalties to Get Attendance again: {', '.join(day['draft_penalties'])}" if day.get("draft_penalties") else "")
		)
	for day in report["keep"]:
		print(f"  KEEP   {day['employee']} {day['employee_name']} {day['date']} ({day['request']}): {day['why']}")

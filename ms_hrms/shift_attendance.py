"""Attendance marked from check-ins, with the day's approved permissions (permissions).

Frappe HR's Shift Type marks a shift's attendance from its check-ins; here it is given the
real check-ins only (not those permissions made before), and a day with an approved
permission is worked out with it:
- working hours: from the real check-ins, less the time away during a During Working
  Hours permission (from leaving to coming back);
- status: the permissions' time not worked counts as worked against the shift's absent
  and half day thresholds, within their bounds only;
- late entry and early exit: from the permission's bounds, with no grace period.
Without a permission it is Frappe HR's own.
"""

from datetime import timedelta

from frappe.utils import cint
from hrms.hr.doctype.employee_checkin.employee_checkin import calculate_working_hours
from hrms.hr.doctype.shift_type.shift_type import ShiftType

from ms_hrms import permissions as perms

FIRST_AND_LAST = "First Check-in and Last Check-out"


class PermissionAwareShiftType(ShiftType):
	def get_attendance(self, logs, working_hours_threshold_for_absent, working_hours_threshold_for_half_day):
		made = perms.permission_checkin_names([log.name for log in logs if log.get("name")])
		real = [log for log in logs if log.get("name") not in made]
		if not real:
			return "Absent", 0, False, False, None, None
		shift_start, shift_end = logs[0].shift_start, logs[0].shift_end
		permissions = perms.get_approved_permissions(real[0].employee, shift_start.date(), shift_start)
		if not permissions:
			return super().get_attendance(real, working_hours_threshold_for_absent, working_hours_threshold_for_half_day)

		hours, in_time, out_time = calculate_working_hours(
			real, self.determine_check_in_and_check_out, self.working_hours_calculation_based_on
		)
		analysis = perms.analyze(real, permissions, in_time, out_time)
		if self.working_hours_calculation_based_on == FIRST_AND_LAST:
			hours = max(0.0, hours - perms.gap_hours(analysis, in_time, out_time))

		kinds = {permission.permission_type for permission in permissions}
		late_entry = early_exit = False
		if cint(self.enable_late_entry_marking) and in_time:
			if perms.LATE_ARRIVAL in kinds:
				late_entry = any(f.kind == "Late Entry" and f.minutes > 0 for f in analysis.findings)
			else:
				late_entry = in_time > shift_start + timedelta(minutes=cint(self.late_entry_grace_period))
		if cint(self.enable_early_exit_marking) and out_time:
			if perms.EARLY_LEAVE in kinds:
				early_exit = any(
					f.kind == "Early Exit" and f.permission.permission_type == perms.EARLY_LEAVE and f.minutes > 0
					for f in analysis.findings
				)
			else:
				early_exit = out_time < shift_end - timedelta(minutes=cint(self.early_exit_grace_period))

		counted = hours + analysis.credit / 3600
		if working_hours_threshold_for_absent and counted < working_hours_threshold_for_absent:
			status = "Absent"
		elif working_hours_threshold_for_half_day and counted < working_hours_threshold_for_half_day:
			status = "Half Day"
		else:
			status = "Present"
		return status, hours, late_entry, early_exit, in_time, out_time

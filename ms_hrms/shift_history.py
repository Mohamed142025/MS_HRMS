"""Which Shift Assignments count for a past day.

HRMS's daily job (mark_expired_shift_assignments_as_inactive) sets every assignment whose
end date has passed to Inactive. Read with status = 'Active' alone, every past day lost its
shift: no window, so no lateness or early exit, the default hours as official hours, and a
"no shift" day. An assignment counts here when it is Active, or when it is Inactive because
its time ran out (its end date is before the day it was set Inactive). One HR set Inactive
by hand before it ended (to call it off) still does not count.

When two count on the same day, an Active one wins, then the most recently created.
"""
from frappe.utils import getdate

# For SQL on `tabShift Assignment` (submitted assignments: add docstatus = 1 yourself).
COUNTS_SQL = "(status = 'Active' or (end_date is not null and end_date < date(modified)))"
# Fields counts() and ordered() need, for frappe.get_all.
FIELDS = ["status", "end_date", "modified", "creation"]


def counts(row):
	"""Whether this assignment (with FIELDS) counts for the days it covers."""
	if row.status == "Active":
		return True
	return bool(row.end_date) and getdate(row.end_date) < getdate(row.modified)


def ordered(rows):
	"""The assignments that count, the one to use first: Active, then the newest."""
	rows = [row for row in rows if counts(row)]
	rows.sort(key=lambda row: str(row.creation or ""), reverse=True)
	rows.sort(key=lambda row: row.status != "Active")
	return rows

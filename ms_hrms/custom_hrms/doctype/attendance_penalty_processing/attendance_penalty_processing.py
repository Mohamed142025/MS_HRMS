from __future__ import annotations

import json
from collections import Counter

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, escape_html, flt, formatdate, get_datetime, getdate, today

from ms_hrms.custom_hrms.services.attendance_penalty import (
	ENTRY_TYPES,
	PENALIZED_STATUSES,
	calculate_for_employee,
	day_penalties,
	get_applicable_policy,
	get_penalized_days,
	get_shift_window,
	read_attendance,
	set_missing_times,
)


REQUIRED_IN_DETAILS = ("employee", "attendance", "attendance_date", "payroll_period", "policy")


class AttendancePenaltyProcessing(Document):
	def before_cancel(self):
		self.ignore_linked_doctypes = ["Attendance Penalty Detail"]

	def check_if_latest(self):
		# Frappe locks the document and its details here. When submitting, what is checked
		# once locked (before_submit) is locked first: the employees, so that two
		# processings with the same one are submitted one after the other, then their
		# attendance. Whoever waits for these holds nothing the other needs.
		if self.docstatus == 1:
			get_employees_who_left({row.employee for row in self.details if row.employee}, self.from_date, for_update=True)
			self.read_details_attendance()
		super().check_if_latest()

	def _validate_links(self):
		# Before Frappe's own message, which names neither the employee nor the day.
		# Checked again, with the rest, once locked (before_submit).
		if self._action == "submit":
			self.validate_attendance_is_submitted()
		super()._validate_links()

	def validate(self):
		self.validate_dates()
		self.validate_scope()
		self.calculate_totals()
		if self.docstatus == 0 and self.status == "Submitted":
			self.status = "Calculated"

	def validate_dates(self):
		if not self.posting_date:
			self.posting_date = today()
		if not self.from_date or not self.to_date:
			frappe.throw(_("From Date and To Date are required."))
		if getdate(self.from_date) > getdate(self.to_date):
			frappe.throw(_("From Date cannot be after To Date."))

	def resolve_payroll_period(self):
		if self.payroll_period:
			period = frappe.get_cached_doc("Payroll Period", self.payroll_period)
		else:
			period_name = frappe.db.get_value(
				"Payroll Period",
				{"start_date": ["<=", self.from_date], "end_date": [">=", self.to_date]},
				"name",
			)
			if not period_name:
				frappe.throw(_("Select a Payroll Period covering the processing dates."))
			self.payroll_period = period_name
			period = frappe.get_cached_doc("Payroll Period", self.payroll_period)
		self.from_date = period.start_date
		self.to_date = period.end_date

	def validate_scope(self):
		if self.apply_on == "Department" and not self.department:
			frappe.throw(_("Department is required."))
		if self.apply_on == "Employee" and not self.employee:
			frappe.throw(_("Employee is required."))

	def calculate_totals(self):
		# Coming back late from a permission and a day's shortfall go with the entry: their
		# tiers are the entry's.
		self.total_entry_deduction = sum(
			flt(row.deduction_amount) for row in self.details if row.penalty_type in ENTRY_TYPES
		)
		self.total_exit_deduction = sum(flt(row.deduction_amount) for row in self.details if row.penalty_type == "Early Exit")
		self.grand_total = flt(self.total_entry_deduction) + flt(self.total_exit_deduction)

	@frappe.whitelist()
	def get_attendance(self):
		self.check_permission("write")
		self.validate_dates()
		self.resolve_payroll_period()
		employees = get_processing_employees(self)
		if not employees:
			frappe.throw(_("No employees matched the selected scope."))
		self.set("details", [])
		left = get_employees_who_left(employees, self.from_date)
		penalized = get_penalized_days(employees, self.from_date, self.to_date, exclude=self.name)
		skipped = {}
		for employee in employees:
			if employee in left:
				continue
			policy = get_applicable_policy(employee, self.policy)
			if not policy:
				continue
			days = {day: processing for (name, day), processing in penalized.items() if name == employee}
			skipped.update({(employee, day): processing for day, processing in days.items()})
			for detail in calculate_for_employee(
				employee, self.from_date, self.to_date, policy, self.payroll_period, skip_dates=days
			):
				detail["penalty_processing"] = self.name
				row = self.append("details", {})
				for fieldname, value in detail.items():
					row.set(fieldname, value)
				missing = [
					fieldname
					for fieldname in REQUIRED_IN_DETAILS
					if not row.get(fieldname)
				]
				if missing:
					frappe.throw(_("Generated detail row is missing: {0}").format(", ".join(missing)))
		self.calculate_totals()
		self.status = "Calculated" if self.details or not skipped else "Draft"
		self.show_left_out(left, skipped)
		self.show_pending_permissions()
		return self.as_dict()

	def show_pending_permissions(self):
		"""Permissions still awaiting approval on days with penalties: approved, they would
		change them."""
		days = {(row.employee, getdate(row.attendance_date)) for row in self.details}
		if not days:
			return
		pending = frappe.get_all(
			"Permission Request",
			filters={
				"employee": ("in", list({employee for employee, _day in days})),
				"permission_date": ("between", [min(day for _e, day in days), max(day for _e, day in days)]),
				"status": "Pending Approval",
				"docstatus": ("<", 2),
			},
			fields=["name", "employee", "employee_name", "permission_date", "permission_type", "from_time", "to_time"],
		)
		pending = [row for row in pending if (row.employee, getdate(row.permission_date)) in days]
		if pending:
			frappe.msgprint(
				format_list(
					_("Permissions awaiting approval on days with penalties. Approved, they change them: decide them first, then Get Attendance again:"),
					[
						f"{row.employee_name or row.employee}: {formatdate(row.permission_date)} - {row.name} "
						f"({_(row.permission_type)} {str(row.from_time)[:5]}-{str(row.to_time)[:5]})"
						for row in pending
					],
				),
				title=_("Permissions Awaiting Approval"),
				indicator="orange",
			)

	def show_left_out(self, left, skipped):
		"""Who and which days were not calculated, for HR to review."""
		parts = []
		if left:
			parts.append(
				format_list(
					_("They left before the period, so no penalties were calculated. Review them:"),
					[
						_("{0} ({1}) left on {2}").format(row.employee_name, row.name, formatdate(row.relieving_date))
						for row in left.values()
					],
				)
			)
		if skipped:
			title = (
				_("These days are already in a submitted processing, so they were left out:")
				if self.details
				else _("There are no new penalties. These days are already in a submitted processing:")
			)
			parts.append(format_list(title, describe_days(skipped)))
		if parts:
			frappe.msgprint("".join(parts), title=_("Attendance to Review"), indicator="orange")

	def before_submit(self):
		if self.status != "Calculated":
			frappe.throw(_("Get Attendance and review the calculations before submitting."))
		if not self.details:
			frappe.throw(_("There are no attendance penalty details to submit."))
		for row in self.details:
			missing = [
				fieldname
				for fieldname in REQUIRED_IN_DETAILS
				if not row.get(fieldname)
			]
			if missing:
				frappe.throw(_("Detail row {0} is missing: {1}").format(row.idx, ", ".join(missing)))
		if any(row.review_required and row.deduction_type == "Review Required" for row in self.details):
			frappe.throw(_("Resolve all Review Required details before submitting."))
		# Read as they are now: the employees and their attendance are locked already
		# (check_if_latest), and the details already submitted are locked as they are read.
		self.validate_employees_who_left()
		self.validate_period_is_current()
		self.validate_attendance_is_current()
		self.validate_days_are_not_penalized()
		self.show_pending_permissions()

	def on_submit(self):
		self.create_additional_salaries()
		self.db_set("status", "Submitted")

	def on_cancel(self):
		for name in json.loads(self.additional_salary_references or "[]"):
			if frappe.db.exists("Additional Salary", name):
				salary = frappe.get_doc("Additional Salary", name)
				if salary.docstatus == 1:
					salary.cancel()
		self.db_set("status", "Cancelled")

	def validate_employees_who_left(self):
		left = get_employees_who_left({row.employee for row in self.details}, self.from_date, for_update=True)
		if left:
			frappe.throw(
				format_list(
					_("They left before the period. Get Attendance again:"),
					[f"{row.employee_name} ({row.name})" for row in left.values()],
				)
			)

	def validate_period_is_current(self):
		"""Get Attendance sets the Payroll Period's dates, which decide the salary slip."""
		period = frappe.db.get_value(
			"Payroll Period", self.payroll_period, ["start_date", "end_date"], as_dict=True
		)
		from_date, to_date = getdate(self.from_date), getdate(self.to_date)
		if (
			(from_date, to_date) != (getdate(period.start_date), getdate(period.end_date))
			or any(row.payroll_period != self.payroll_period for row in self.details)
			or any(not from_date <= getdate(row.attendance_date) <= to_date for row in self.details)
		):
			frappe.throw(_("The period is not the one the attendance was read for. Get Attendance again."))

	def validate_attendance_is_submitted(self):
		names = {row.attendance for row in self.details if row.attendance}
		if not names:
			return
		submitted = set(
			frappe.get_all("Attendance", filters={"name": ("in", list(names)), "docstatus": 1}, pluck="name")
		)
		self.throw_changed([row for row in self.details if row.attendance in names - submitted])

	def read_details_attendance(self):
		names = sorted({row.attendance for row in self.details if row.attendance})
		return read_attendance("name in %(names)s", {"names": names}, for_update=True) if names else []

	def validate_attendance_is_current(self):
		"""Each detail's attendance, its shift and its times are still those the detail
		was calculated from. The deduction is not compared: HR may have changed it."""
		attendance = {row.name: row for row in self.read_details_attendance()}
		for row in attendance.values():
			set_missing_times(row, for_update=True)
			row.shift_window = get_shift_window(row, for_update=True)
		changed = [row for row in self.details if not is_current(row, attendance.get(row.attendance))]
		# The day's penalties as they would be now: a permission approved or cancelled since,
		# or a check-in it was counted from changed, gives others. HR may remove a row.
		policies = {row.attendance: row.policy for row in self.details}
		expected = {
			name: Counter(
				(kind, cint(minutes))
				for kind, minutes, _grace, _finding in day_penalties(row, row.shift_window, self.policy_of(policies.get(name)))
			)
			for name, row in attendance.items()
			if row.shift_window[1]
		}
		for name in {row.attendance for row in self.details if row not in changed}:
			saved = Counter((row.penalty_type, cint(row.actual_minutes)) for row in self.details if row.attendance == name)
			if saved - expected.get(name, Counter()):
				changed += [row for row in self.details if row.attendance == name]
		self.throw_changed(changed)

	@staticmethod
	def policy_of(name):
		return frappe.get_cached_doc("Attendance Penalty Policy", name) if name else None

	def throw_changed(self, rows):
		if rows:
			frappe.throw(
				format_list(
					_("The attendance of these days changed since it was read. Get Attendance again:"),
					describe_days({(row.employee, getdate(row.attendance_date)): None for row in rows}),
				),
				title=_("Attendance Changed"),
			)

	def validate_days_are_not_penalized(self):
		days = {(row.employee, getdate(row.attendance_date)) for row in self.details}
		penalized = get_penalized_days(
			{employee for employee, _day in days},
			min(day for _employee, day in days),
			max(day for _employee, day in days),
			exclude=self.name,
			for_update=True,
		)
		duplicates = {day: penalized[day] for day in days if day in penalized}
		if duplicates:
			frappe.throw(
				format_list(
					_(
						"These days are already in a submitted processing. Get Attendance again to "
						"leave them out, or cancel that processing first:"
					),
					describe_days(duplicates),
				),
				title=_("Already Processed"),
			)

	def get_payroll_date(self, relieving_date):
		"""The end of the period, or when the employee left if earlier."""
		if relieving_date and getdate(relieving_date) < getdate(self.to_date):
			return getdate(relieving_date)
		return getdate(self.to_date)

	def create_additional_salaries(self):
		from ms_hrms.custom_hrms.services.attendance_penalty import ensure_salary_component

		created = []
		for (employee, component), rows in group_details_by_employee(self.details).items():
			amount = flt(sum(flt(row.deduction_amount) for row in rows))
			if amount <= 0:
				continue
			if frappe.db.exists("Additional Salary", {"ref_doctype": self.doctype, "ref_docname": self.name, "employee": employee, "docstatus": ["!=", 2]}):
				frappe.throw(_("An Additional Salary already exists for {0} and this processing.").format(employee))
			company, relieving_date = frappe.db.get_value("Employee", employee, ["company", "relieving_date"])
			values = {
				"doctype": "Additional Salary",
				"employee": employee,
				"salary_component": ensure_salary_component(component),
				"amount": amount,
				# In the salary slip of the period, whenever this is posted.
				"payroll_date": self.get_payroll_date(relieving_date),
				# Added to the other processings' of the same period, not in their place.
				"overwrite_salary_structure_amount": 0,
				"company": company,
			}
			meta = frappe.get_meta("Additional Salary")
			if meta.has_field("ref_doctype"):
				values.update({"ref_doctype": self.doctype, "ref_docname": self.name})
			salary = frappe.get_doc(values)
			salary.insert(ignore_permissions=True)
			salary.submit()
			created.append(salary.name)
		self.additional_salary = created[0] if created else None
		self.additional_salary_references = json.dumps(created)
		self.db_set({"additional_salary": self.additional_salary, "additional_salary_references": self.additional_salary_references})


def get_processing_employees(processing):
	filters = {"status": "Active"}
	if processing.apply_on == "Employee":
		return [processing.employee] if processing.employee else []
	if processing.apply_on == "Department":
		filters["department"] = processing.department
	return frappe.get_all("Employee", filters=filters, pluck="name")


def get_employees_who_left(employees, from_date, for_update=False):
	"""Those of these employees who left before this date: {employee: row}. Locked, all
	of them are, in the same order every time, and stay so until the transaction ends."""
	if not employees:
		return {}
	rows = frappe.db.sql(
		f"""select name, employee_name, relieving_date from `tabEmployee`
		where name in %(employees)s order by name {"for update" if for_update else ""}""",
		{"employees": sorted(employees)},
		as_dict=True,
	)
	return {
		row.name: row for row in rows if row.relieving_date and getdate(row.relieving_date) < getdate(from_date)
	}


def format_list(title, lines):
	return "{0}<ul>{1}</ul>".format(title, "".join(f"<li>{escape_html(line)}</li>" for line in lines))


def describe_days(days):
	"""A line for each (employee, day), with its processing when it has one."""
	names = dict(
		frappe.get_all(
			"Employee",
			filters={"name": ("in", list({employee for employee, _day in days}))},
			fields=["name", "employee_name"],
			as_list=True,
		)
	)
	return [
		f"{names.get(employee) or employee} ({employee}): {formatdate(day)}"
		+ (f" - {processing}" if processing else "")
		for (employee, day), processing in sorted(days.items(), key=lambda item: item[0])
	]


def is_current(detail, attendance):
	if (
		not attendance
		or attendance.docstatus != 1
		or attendance.status not in PENALIZED_STATUSES
		or attendance.employee != detail.employee
		or getdate(attendance.attendance_date) != getdate(detail.attendance_date)
	):
		return False
	shift_type, shift_start, shift_end = attendance.shift_window
	return (detail.shift_type or None) == (shift_type or None) and all(
		_to_seconds(saved) == _to_seconds(current)
		for saved, current in (
			(detail.shift_start, shift_start),
			(detail.shift_end, shift_end),
			(detail.checkin_time, attendance.in_time),
			(detail.checkout_time, attendance.out_time),
		)
	)


def _to_seconds(value):
	"""The form may not keep fractions of a second."""
	return get_datetime(value).replace(microsecond=0) if value else None


def group_details_by_employee(details):
	grouped = {}
	for row in details:
		policy = frappe.get_cached_doc("Attendance Penalty Policy", row.policy)
		component = policy.deduction_salary_component
		grouped.setdefault((row.employee, component), []).append(row)
	return grouped

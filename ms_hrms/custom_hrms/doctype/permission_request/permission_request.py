# Copyright (c) 2026, Mohamed Sayed and contributors
# For license information, please see license.txt

import re

import frappe

from frappe import _
from frappe.model.document import Document
from frappe.utils import get_first_day, get_last_day, now_datetime, time_diff_in_seconds

from ms_hrms.custom_hrms.doctype.permission_policy.permission_policy import (
    get_applicable_policy,
)
from ms_hrms import permissions as permission_rules
from ms_hrms.permission_attendance import get_shift_days, shift_days_of
from ms_hrms.permission_attendance import recalculate as recalculate_attendance
from ms_hrms.request_duplicates import lock_employee


# =============================================================================
# Constants
# =============================================================================

COUNTED_STATUSES = (
    "Pending Approval",
    "Approved",
)

IGNORED_OVERLAP_STATUSES = (
    "Rejected",
    "Cancelled",
)


# =============================================================================
# Permission Request
# =============================================================================

class PermissionRequest(Document):
    """
    Permission Request Controller.

    Business Rules
    --------------

    Employee
    --------
    Normal users:
        Automatically use the Employee linked to their User.

    HR Manager / System Manager / Administrator:
        Can create requests for any active Employee.

    Status
    ------
    New Request:
        Draft

    Valid transitions:

        Draft -> Pending Approval

        Pending Approval -> Approved
        Pending Approval -> Rejected
        Pending Approval -> Cancelled

        Approved -> Cancelled

    Only Department Approvers can change the status.

    Permission Policy
    -----------------
    Policy is resolved using:

        Employee
        Designation
        Employee Grade
        Department
        All Employees

    Duration Limits
    ---------------
    Minimum and Maximum Permission Duration are ALWAYS validated
    before Save.

    This means they apply even when the request is still Draft.

    Example:

        Minimum = 15m
        Maximum = 2h

    A request of:

        10m -> Rejected
        15m -> Allowed
        30m -> Allowed
        2h  -> Allowed
        2h 1m -> Rejected

    Daily / Monthly Limits
    ----------------------
    These rules are checked only for:

        Pending Approval
        Approved

    Time Conflict
    -------------
    Draft requests are included.

    Pending Approval and Approved requests are included.

    Rejected and Cancelled requests are ignored.

    Boundary touching is allowed.

    Shift
    -----
    The permission is within the employee's shift that day: a Late
    Arrival from its start, an Early Leave to its end, During Working
    Hours inside it (validate_within_shift).

    Attendance
    ----------
    A permission makes no Employee Checkins. Its day's attendance is
    worked out from the real check-ins with it (ms_hrms.permissions,
    ms_hrms.shift_attendance), and again when it is approved, stops
    being approved, or changes while approved
    (ms_hrms.permission_attendance). Check-ins a permission made before
    stay as they are, and are not counted.
    """

    # =========================================================================
    # Document Lifecycle
    # =========================================================================

    def before_validate(self):
        """
        Prepare the document before validation.
        """

        # ---------------------------------------------------------------------
        # New Permission Requests must enter the approval flow immediately.
        # ---------------------------------------------------------------------

        if self.is_new():
            self.status = "Pending Approval"

        # ---------------------------------------------------------------------
        # Normal users automatically use their linked Employee.
        #
        # HR Manager / System Manager / Administrator can select
        # another Employee.
        #
        # Only when the request is made: saving it afterwards, as its
        # approver does when deciding it, keeps its Employee.
        # ---------------------------------------------------------------------

        if self.is_new() and not self.can_create_request_for_other_employee():
            self.set_employee_from_current_user()

        # ---------------------------------------------------------------------
        # Always refresh Employee related information.
        # ---------------------------------------------------------------------

        if self.employee:
            self.set_employee_details()

    def validate(self):
        """
        Execute all Permission Request validations.

        IMPORTANT:
            Everything inside this method happens BEFORE Save.
        """

        # =====================================================================
        # Basic Validation
        # =====================================================================

        self.validate_employee()
        self.validate_permission_date()
        self.validate_time_range()
        self.validate_within_shift()

        # =====================================================================
        # Calculate Duration
        # =====================================================================

        self.calculate_duration()

        # =====================================================================
        # Status
        # =====================================================================

        self.validate_status_transition()

        # =====================================================================
        # Resolve Permission Policy
        # =====================================================================

        self.resolve_permission_policy()

        # =====================================================================
        # IMPORTANT
        #
        # Duration Policy MUST be checked BEFORE Save.
        #
        # This applies to Draft as well.
        # =====================================================================

        self.validate_policy_duration_limits()

        # =====================================================================
        # Time Overlap
        # =====================================================================

        self.validate_permission_overlap()

        # =====================================================================
        # Daily / Monthly Policy Limits
        #
        # Only Pending Approval / Approved consume limits.
        # =====================================================================

        self.validate_policy_usage_limits()

    def on_update(self):
        """
        Execute post-save business actions: the attendance of the
        permission's day is worked out again when it is approved, stops
        being approved, or changes while approved.
        """

        # ---------------------------------------------------------------------
        # A permission makes no check-ins: the attendance of its day is worked
        # out again with it (ms_hrms.permission_attendance, ms_hrms.permissions)
        # when it is approved, stops being approved, or changes while approved.
        # Check-ins a permission made before stay; they are not counted
        # (ms_hrms.permissions.real_checkins).
        # ---------------------------------------------------------------------

        previous = self.get_doc_before_save()
        was_approved = bool(previous) and str(previous.status or "").strip() == "Approved"

        if not (
            self.has_been_approved()
            or (was_approved and not self.is_approved())
            or (self.is_approved() and self.has_checkin_relevant_fields_changed())
        ):
            return

        shift_days = shift_days_of(self)
        if previous:
            shift_days |= shift_days_of(previous)
        shift_days |= get_shift_days(self.name)
        recalculate_attendance(self, shift_days)

    def on_cancel(self):
        """
        Keep the custom status field aligned with Frappe document cancellation.
        """

        self.status = "Cancelled"

        if self.meta.has_field("approval_date"):
            self.approval_date = None

        self.db_update()

        # Only an approved permission was counted in its day's attendance.
        previous = self.get_doc_before_save()
        if previous and str(previous.status or "").strip() != "Approved":
            return

        shift_days = shift_days_of(self) | get_shift_days(self.name)
        recalculate_attendance(self, shift_days)

    # =========================================================================
    # Employee Resolution
    # =========================================================================

    def set_employee_from_current_user(self):
        """
        Resolve the active Employee linked to the current User.
        """

        current_user = frappe.session.user

        if not current_user or current_user == "Guest":
            frappe.throw(
                _("You must be logged in with a valid User account."),
                title=_("Authentication Required"),
            )

        employee = frappe.db.get_value(
            "Employee",
            {
                "user_id": current_user,
                "status": "Active",
            },
            "name",
        )

        if not employee:
            frappe.throw(
                _(
                    "No active Employee is linked to the current User "
                    "account: {0}."
                ).format(
                    frappe.bold(current_user)
                ),
                title=_("Employee Not Found"),
            )

        self.employee = employee

    def set_employee_details(self):
        """
        Always derive Employee information from Employee master.
        """

        employee_data = frappe.db.get_value(
            "Employee",
            self.employee,
            [
                "employee_name",
                "department",
                "designation",
            ],
            as_dict=True,
        )

        if not employee_data:
            frappe.throw(
                _("Employee {0} does not exist.").format(
                    frappe.bold(self.employee)
                ),
                title=_("Invalid Employee"),
            )

        self.employee_name = employee_data.employee_name
        self.department = employee_data.department
        self.designation = employee_data.designation

    def validate_employee(self):
        """
        Validate Employee selection server-side.

        Normal users:
            Only their own Employee.

        HR Manager / System Manager / Administrator:
            Can create requests for other Employees.
        """

        if not self.employee:
            frappe.throw(
                _("Employee is required."),
                title=_("Missing Employee"),
            )

        if self.can_create_request_for_other_employee():
            return

        # ---------------------------------------------------------------------
        # The rule is about whose request it is: it applies when the request
        # is made or moved to another Employee, not when its approver saves
        # it to decide it.
        # ---------------------------------------------------------------------

        if not self.is_new() and not self.has_value_changed("employee"):
            return

        current_user = frappe.session.user

        employee_user = frappe.db.get_value(
            "Employee",
            self.employee,
            "user_id",
        )

        if employee_user != current_user:
            frappe.throw(
                _(
                    "You are not allowed to create a Permission Request "
                    "for another Employee."
                ),
                title=_("Permission Denied"),
            )

    def can_create_request_for_other_employee(self):
        """
        Determine whether the current User can select another Employee.
        """

        current_user = frappe.session.user

        if current_user == "Administrator":
            return True

        roles = frappe.get_roles(current_user)

        return bool(
            "System Manager" in roles
            or "HR Manager" in roles
        )

    # =========================================================================
    # Permission Date
    # =========================================================================

    def validate_permission_date(self):
        """
        Validate Permission Date.
        """

        if not self.permission_date:
            frappe.throw(
                _("Permission Date is required."),
                title=_("Missing Permission Date"),
            )

    # =========================================================================
    # Time Validation
    # =========================================================================

    def validate_time_range(self):
        """
        Ensure From Time is strictly earlier than To Time.
        """

        if not self.from_time or not self.to_time:
            frappe.throw(
                _("From Time and To Time are required."),
                title=_("Missing Permission Time"),
            )

        duration_seconds = time_diff_in_seconds(
            f"2000-01-01 {self.to_time}",
            f"2000-01-01 {self.from_time}",
        )

        if duration_seconds <= 0:
            frappe.throw(
                _("From Time must be earlier than To Time."),
                title=_("Invalid Time Range"),
            )

    def validate_within_shift(self):
        """
        The permission is within the employee's shift that day (Shift
        Assignment, else Default Shift): a Late Arrival from its start, an
        Early Leave to its end, During Working Hours inside it. Checked when
        the request is made or changed, and when it is approved.
        """

        if str(self.status or "").strip() in ("Rejected", "Cancelled"):
            return

        previous = self.get_doc_before_save()
        if (
            previous
            and not self.has_checkin_relevant_fields_changed()
            and not self.has_been_approved()
        ):
            return

        shift = permission_rules.get_shift(self.employee, self.permission_date)
        if not shift:
            frappe.throw(
                _(
                    "{0} has no shift on {1}: assign a shift before "
                    "requesting a permission."
                ).format(
                    frappe.bold(self.employee_name or self.employee),
                    frappe.bold(frappe.format(self.permission_date, "Date")),
                ),
                title=_("No Shift"),
            )

        self.validate_working_day(shift)

        start = permission_rules.place(self.from_time, shift.start)
        end = permission_rules.place(self.to_time, shift.start)
        shift_text = _("{0} shift, from {1} to {2}").format(
            _(shift.name), shift.start.strftime("%H:%M"), shift.end.strftime("%H:%M")
        )

        if self.permission_type == permission_rules.LATE_ARRIVAL:
            valid = start == shift.start and end <= shift.end
            rule = _("A Late Arrival starts when the shift starts ({0}).").format(
                shift.start.strftime("%H:%M")
            )
        elif self.permission_type == permission_rules.EARLY_LEAVE:
            valid = end == shift.end and start >= shift.start
            rule = _("An Early Leave ends when the shift ends ({0}).").format(
                shift.end.strftime("%H:%M")
            )
        else:
            valid = shift.start <= start < end <= shift.end
            rule = _("A permission during working hours is within the shift.")

        if not valid or end <= start:
            frappe.throw(
                _(
                    "The permission from {0} to {1} is not within the {2}. {3}"
                ).format(
                    frappe.bold(start.strftime("%H:%M")),
                    frappe.bold(end.strftime("%H:%M")),
                    shift_text,
                    rule,
                ),
                title=_("Permission Outside the Shift"),
            )

    def validate_working_day(self, shift):
        """
        No permission on a day off: a holiday or weekly off of the shift's
        holiday list (else the employee's), or a day of full-day leave
        (approved Leave Application or On Leave attendance; half a day is
        a working day).
        """

        from erpnext.setup.doctype.employee.employee import get_holiday_list_for_employee
        from erpnext.setup.doctype.holiday_list.holiday_list import is_holiday

        day = frappe.utils.getdate(self.permission_date)
        employee = frappe.bold(self.employee_name or self.employee)
        date_text = frappe.bold(frappe.format(day, "Date"))

        holiday_list = frappe.get_cached_value(
            "Shift Type", shift.name, "holiday_list"
        ) or get_holiday_list_for_employee(
            self.employee, raise_exception=False, as_on=day
        )
        if holiday_list and is_holiday(holiday_list, day):
            frappe.throw(
                _("{0} is a holiday for {1}: no permission on a day off.").format(
                    date_text, employee
                ),
                title=_("Permission on a Holiday"),
            )

        leave = frappe.db.sql(
            """
            select leave_type from `tabLeave Application`
            where employee = %(employee)s and docstatus = 1 and status = 'Approved'
                and %(day)s between from_date and to_date
                and not (half_day = 1 and (half_day_date = %(day)s
                    or (half_day_date is null and from_date = to_date)))
            limit 1
            """,
            {"employee": self.employee, "day": day},
        )
        on_leave = leave or frappe.db.get_value(
            "Attendance",
            {"employee": self.employee, "attendance_date": day, "docstatus": 1, "status": "On Leave"},
            ["leave_type"],
            as_dict=True,
        )
        if on_leave:
            leave_type = leave[0][0] if leave else on_leave.leave_type
            frappe.throw(
                _("{0} is on {1} on {2}: no permission on a day of full-day leave.").format(
                    employee,
                    frappe.bold(_(leave_type or "Leave")),
                    date_text,
                ),
                title=_("Permission on a Leave Day"),
            )

    def calculate_duration(self):
        """
        Calculate Permission Request duration in seconds.
        """

        duration_seconds = time_diff_in_seconds(
            f"2000-01-01 {self.to_time}",
            f"2000-01-01 {self.from_time}",
        )

        if duration_seconds <= 0:
            frappe.throw(
                _("Permission duration must be greater than zero."),
                title=_("Invalid Duration"),
            )

        self.duration = duration_seconds

    # =========================================================================
    # Status Engine
    # =========================================================================

    def validate_status_transition(self):
        """
        Validate Permission Request status transitions.
        """

        # ---------------------------------------------------------------------
        # New document must always be Draft.
        # ---------------------------------------------------------------------

        if self.is_new():
            self.status = "Pending Approval"
            return

        previous_status = (
            self.get_db_value("status")
            or "Draft"
        )

        current_status = (
            self.status
            or "Draft"
        )

        # ---------------------------------------------------------------------
        # Normalize status values.
        # ---------------------------------------------------------------------

        previous_status = str(previous_status).strip()
        current_status = str(current_status).strip()

        # ---------------------------------------------------------------------
        # Always save normalized status.
        # ---------------------------------------------------------------------

        self.status = current_status

        if current_status == "Draft":
            frappe.throw(
                _(
                    "Permission Request cannot be saved as Draft. "
                    "It must be submitted for approval."
                ),
                title=_("Draft Not Allowed"),
            )

        # ---------------------------------------------------------------------
        # Nothing changed.
        # ---------------------------------------------------------------------

        if current_status == previous_status:
            return

        # ---------------------------------------------------------------------
        # Only Department Approvers can change status.
        # ---------------------------------------------------------------------

        if not self.is_department_approver():
            frappe.throw(
                _(
                    "Only the Department Approver can change the "
                    "Permission Request status."
                ),
                title=_("Approval Permission Denied"),
            )

        allowed_transitions = {

            "Draft": {
                "Pending Approval",
            },

            "Pending Approval": {
                "Approved",
                "Rejected",
                "Cancelled",
            },

            "Approved": {
                "Cancelled",
            },

            "Rejected": set(),

            "Cancelled": set(),
        }

        allowed_statuses = allowed_transitions.get(
            previous_status,
            set(),
        )

        if current_status not in allowed_statuses:
            frappe.throw(
                _(
                    "Invalid status transition: {0} → {1}."
                ).format(
                    frappe.bold(previous_status),
                    frappe.bold(current_status),
                ),
                title=_("Invalid Status Transition"),
            )

        if current_status == "Approved":
            self.approval_date = now_datetime()
        elif previous_status == "Approved":
            self.approval_date = None

    def is_department_approver(self):
        """
        Check whether current User approves this Employee's Permission
        Requests: the Employee's own Permission Request Approver or, when
        none is set, an approver on the Employee's Department
        (ms_hrms.request_approvers).
        """

        from ms_hrms.request_approvers import is_approver

        current_user = frappe.session.user

        if not current_user or current_user == "Guest":
            return False

        return is_approver(
            "Permission Request",
            self.employee,
            current_user,
        )

    # =========================================================================
    # Permission Policy Resolver
    # =========================================================================

    def resolve_permission_policy(self):
        """
        Resolve the applicable Permission Policy.
        """

        company = frappe.db.get_value(
            "Employee",
            self.employee,
            "company",
        )

        if not company:
            frappe.throw(
                _(
                    "Employee {0} is not linked to a Company."
                ).format(
                    frappe.bold(self.employee)
                ),
                title=_("Company Not Found"),
            )

        policy = get_applicable_policy(
            employee=self.employee,
            company=company,
        )

        if not policy:
            frappe.throw(
                _(
                    "No active Permission Policy was found for Employee "
                    "{0}."
                ).format(
                    frappe.bold(self.employee)
                ),
                title=_("Permission Policy Not Found"),
            )

        self.permission_policy = policy.name

    # =========================================================================
    # Duration Parser
    # =========================================================================

    @staticmethod
    def duration_to_seconds(value):
        """
        Convert a Frappe Duration value to seconds.

        Supported examples:

            900
            900.0
            "900"
            "15m"
            "2h"
            "1h 30m"
            "1h 30m 20s"
            "00:15:00"

        Frappe Duration fields are normally stored as seconds,
        but this helper also safely handles human-readable values.
        """

        if value is None:
            return 0.0

        # ---------------------------------------------------------------------
        # Numeric value
        # ---------------------------------------------------------------------

        if isinstance(value, (int, float)):
            return float(value)

        value = str(value).strip()

        if not value:
            return 0.0

        # ---------------------------------------------------------------------
        # Plain numeric string
        #
        # Example:
        #
        # "900"
        # ---------------------------------------------------------------------

        try:
            return float(value)
        except (TypeError, ValueError):
            pass

        # ---------------------------------------------------------------------
        # HH:MM:SS
        #
        # Example:
        #
        # 00:15:00
        # 02:00:00
        # ---------------------------------------------------------------------

        if ":" in value:

            parts = value.split(":")

            try:

                if len(parts) == 3:

                    hours = float(parts[0])
                    minutes = float(parts[1])
                    seconds = float(parts[2])

                    return (
                        hours * 3600
                        + minutes * 60
                        + seconds
                    )

                if len(parts) == 2:

                    minutes = float(parts[0])
                    seconds = float(parts[1])

                    return (
                        minutes * 60
                        + seconds
                    )

            except (TypeError, ValueError):
                pass

        # ---------------------------------------------------------------------
        # Human readable Duration
        #
        # Examples:
        #
        # 15m
        # 2h
        # 1h 30m
        # 1h 30m 20s
        # ---------------------------------------------------------------------

        normalized = value.lower()

        pattern = re.compile(
            r"([0-9]+(?:\.[0-9]+)?)\s*"
            r"(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)"
        )

        matches = pattern.findall(normalized)

        if matches:

            total_seconds = 0.0

            for amount, unit in matches:

                amount = float(amount)

                if unit in (
                    "h",
                    "hr",
                    "hrs",
                    "hour",
                    "hours",
                ):
                    total_seconds += amount * 3600

                elif unit in (
                    "m",
                    "min",
                    "mins",
                    "minute",
                    "minutes",
                ):
                    total_seconds += amount * 60

                elif unit in (
                    "s",
                    "sec",
                    "secs",
                    "second",
                    "seconds",
                ):
                    total_seconds += amount

            return total_seconds

        # ---------------------------------------------------------------------
        # Unknown value
        # ---------------------------------------------------------------------

        frappe.throw(
            _(
                "Unable to understand Permission Duration value: {0}."
            ).format(
                frappe.bold(value)
            ),
            title=_("Invalid Duration Value"),
        )

    # =========================================================================
    # Policy Duration Validation
    # =========================================================================

    def validate_policy_duration_limits(self):
        """
        Validate Minimum / Maximum Permission Duration.

        IMPORTANT:

        This validation happens BEFORE Save.

        It applies to ALL statuses, including:

            Draft
            Pending Approval
            Approved

        Example:

            Policy Minimum = 15m

            Requested = 10m

            Result:
                Save is blocked.
        """

        if not self.permission_policy:
            return

        policy = frappe.get_doc(
            "Permission Policy",
            self.permission_policy,
        )

        requested_seconds = self.duration_to_seconds(
            self.duration
        )

        # =====================================================================
        # Minimum Duration
        # =====================================================================

        minimum_duration = self.duration_to_seconds(
            policy.min_permission_duration
        )

        if minimum_duration > 0:

            if requested_seconds < minimum_duration:

                frappe.throw(
                    _(
                        "Permission Request cannot be saved because "
                        "the requested duration is below the minimum "
                        "allowed duration.<br><br>"
                        "<b>Minimum allowed:</b> {0}<br>"
                        "<b>Requested duration:</b> {1}"
                    ).format(
                        frappe.bold(
                            self.format_duration(
                                minimum_duration
                            )
                        ),
                        frappe.bold(
                            self.format_duration(
                                requested_seconds
                            )
                        ),
                    ),
                    title=_("Minimum Permission Duration"),
                )

        # =====================================================================
        # Maximum Duration
        # =====================================================================

        maximum_duration = self.duration_to_seconds(
            policy.max_permission_duration
        )

        if maximum_duration > 0:

            if requested_seconds > maximum_duration:

                frappe.throw(
                    _(
                        "Permission Request cannot be saved because "
                        "the requested duration exceeds the maximum "
                        "allowed duration.<br><br>"
                        "<b>Maximum allowed:</b> {0}<br>"
                        "<b>Requested duration:</b> {1}"
                    ).format(
                        frappe.bold(
                            self.format_duration(
                                maximum_duration
                            )
                        ),
                        frappe.bold(
                            self.format_duration(
                                requested_seconds
                            )
                        ),
                    ),
                    title=_("Maximum Permission Duration"),
                )

    # =========================================================================
    # Policy Usage Validation
    # =========================================================================

    def validate_policy_usage_limits(self):
        """
        Enforce Daily / Monthly Permission Policy limits.

        Only:

            Pending Approval
            Approved

        consume daily/monthly limits.
        """

        current_status = str(
            self.status or "Draft"
        ).strip()

        if current_status not in COUNTED_STATUSES:
            return

        if not self.permission_policy:
            return

        policy = frappe.get_doc(
            "Permission Policy",
            self.permission_policy,
        )

        self.validate_daily_permission_limit(policy)

        self.validate_daily_hours_limit(policy)

        self.validate_monthly_permission_limit(policy)

        self.validate_monthly_hours_limit(policy)

    # =========================================================================
    # Daily / Monthly Policy Limits
    # =========================================================================

    def validate_daily_permission_limit(self, policy):
        """
        Validate maximum Permission Requests per day.
        """

        maximum_permissions = policy.max_permissions_per_day

        if not maximum_permissions:
            return

        current_count = self.get_daily_permission_count()

        if current_count >= maximum_permissions:
            frappe.throw(
                _(
                    "The employee has already reached the maximum "
                    "of {0} Permission Requests allowed per day."
                ).format(
                    frappe.bold(maximum_permissions)
                ),
                title=_("Daily Permission Limit"),
            )

    def validate_daily_hours_limit(self, policy):
        """
        Validate maximum Permission hours per day.
        """

        maximum_hours = policy.max_hours_per_day

        if not maximum_hours:
            return

        used_seconds = self.get_daily_permission_seconds()

        requested_seconds = self.duration_to_seconds(
            self.duration
        )

        maximum_seconds = (
            float(maximum_hours) * 3600
        )

        if used_seconds + requested_seconds > maximum_seconds:

            frappe.throw(
                _(
                    "The employee cannot exceed {0} permission hours "
                    "per day.<br><br>"
                    "<b>Existing permission hours:</b> {1}<br>"
                    "<b>Requested duration:</b> {2}"
                ).format(
                    frappe.bold(
                        self.format_hours(
                            maximum_hours
                        )
                    ),
                    frappe.bold(
                        self.format_seconds_as_hours(
                            used_seconds
                        )
                    ),
                    frappe.bold(
                        self.format_seconds_as_hours(
                            requested_seconds
                        )
                    ),
                ),
                title=_("Daily Permission Hours Limit"),
            )

    def validate_monthly_permission_limit(self, policy):
        """
        Validate maximum Permission Requests per month.
        """

        maximum_permissions = (
            policy.max_permissions_per_month
        )

        if not maximum_permissions:
            return

        current_count = (
            self.get_monthly_permission_count()
        )

        if current_count >= maximum_permissions:

            frappe.throw(
                _(
                    "The employee has already reached the maximum "
                    "of {0} Permission Requests allowed per month."
                ).format(
                    frappe.bold(maximum_permissions)
                ),
                title=_("Monthly Permission Limit"),
            )

    def validate_monthly_hours_limit(self, policy):
        """
        Validate maximum Permission hours per month.
        """

        maximum_hours = (
            policy.max_hours_per_month
        )

        if not maximum_hours:
            return

        used_seconds = (
            self.get_monthly_permission_seconds()
        )

        requested_seconds = self.duration_to_seconds(
            self.duration
        )

        maximum_seconds = (
            float(maximum_hours) * 3600
        )

        if used_seconds + requested_seconds > maximum_seconds:

            frappe.throw(
                _(
                    "The employee cannot exceed {0} permission hours "
                    "per month.<br><br>"
                    "<b>Existing permission hours:</b> {1}<br>"
                    "<b>Requested duration:</b> {2}"
                ).format(
                    frappe.bold(
                        self.format_hours(
                            maximum_hours
                        )
                    ),
                    frappe.bold(
                        self.format_seconds_as_hours(
                            used_seconds
                        )
                    ),
                    frappe.bold(
                        self.format_seconds_as_hours(
                            requested_seconds
                        )
                    ),
                ),
                title=_("Monthly Permission Hours Limit"),
            )

    # =========================================================================
    # Permission Overlap
    # =========================================================================

    def validate_permission_overlap(self):
        """
        Prevent overlapping Permission Requests.

        Included:

            Draft
            Pending Approval
            Approved

        Ignored:

            Rejected
            Cancelled

        Boundary touching is allowed.
        """

        current_status = str(
            self.status or "Draft"
        ).strip()

        # ---------------------------------------------------------------------
        # Current request itself is Cancelled / Rejected.
        # ---------------------------------------------------------------------

        if current_status in IGNORED_OVERLAP_STATUSES:
            return

        if not self.employee:
            return

        if not self.permission_date:
            return

        if not self.from_time or not self.to_time:
            return

        # ---------------------------------------------------------------------
        # One at a time for the employee: the same request sent twice at
        # once waits here, then finds the first (the search reads the
        # requests as they are now). Not needed to decide a request.
        # ---------------------------------------------------------------------

        previous = self.get_doc_before_save()

        for_update = (
            not previous
            or previous.status in IGNORED_OVERLAP_STATUSES
            or self.has_checkin_relevant_fields_changed()
        )

        if for_update:
            lock_employee(self.employee)

        # ---------------------------------------------------------------------
        # Search for overlapping request.
        #
        # Existing From < Current To
        #
        # AND
        #
        # Existing To > Current From
        #
        # Boundary touching is allowed.
        # ---------------------------------------------------------------------

        overlapping_request = frappe.db.sql(
            f"""
            SELECT
                name,
                from_time,
                to_time,
                status

            FROM `tabPermission Request`

            WHERE
                employee = %(employee)s

                AND permission_date = %(permission_date)s

                AND name != %(name)s

                AND TRIM(
                    COALESCE(status, 'Draft')
                ) NOT IN (
                    'Rejected',
                    'Cancelled'
                )

                AND from_time < %(to_time)s

                AND to_time > %(from_time)s

            ORDER BY
                from_time ASC

            LIMIT 1
            {"FOR UPDATE" if for_update else ""}
            """,
            {
                "employee": self.employee,
                "permission_date": self.permission_date,
                "name": self.name or "",
                "from_time": self.from_time,
                "to_time": self.to_time,
            },
            as_dict=True,
        )

        if not overlapping_request:
            return

        existing = overlapping_request[0]

        existing_status = str(
            existing.status or "Draft"
        ).strip()

        # ---------------------------------------------------------------------
        # Second safety check.
        # ---------------------------------------------------------------------

        if existing_status in IGNORED_OVERLAP_STATUSES:
            return

        frappe.throw(
            _(
                "This Permission Request overlaps with an existing "
                "Permission Request ({0}) for the same Employee on "
                "{1} from {2} to {3}."
            ).format(
                frappe.bold(existing.name),
                frappe.bold(self.permission_date),
                frappe.bold(existing.from_time),
                frappe.bold(existing.to_time),
            ),
            title=_("Permission Time Conflict"),
        )

    # =========================================================================
    # Policy Query Helpers
    # =========================================================================

    def get_daily_permission_count(self):
        """
        Return number of counted Permission Requests for the day.
        """

        result = frappe.db.sql(
            """
            SELECT COUNT(name)

            FROM `tabPermission Request`

            WHERE
                employee = %(employee)s

                AND permission_date = %(permission_date)s

                AND TRIM(
                    COALESCE(status, 'Draft')
                ) IN (
                    'Pending Approval',
                    'Approved'
                )

                AND name != %(name)s
            """,
            {
                "employee": self.employee,
                "permission_date": self.permission_date,
                "name": self.name or "",
            },
        )

        return int(
            result[0][0] or 0
        )

    def get_daily_permission_seconds(self):
        """
        Return total Permission duration in seconds for the day.
        """

        result = frappe.db.sql(
            """
            SELECT COALESCE(
                SUM(duration),
                0
            )

            FROM `tabPermission Request`

            WHERE
                employee = %(employee)s

                AND permission_date = %(permission_date)s

                AND TRIM(
                    COALESCE(status, 'Draft')
                ) IN (
                    'Pending Approval',
                    'Approved'
                )

                AND name != %(name)s
            """,
            {
                "employee": self.employee,
                "permission_date": self.permission_date,
                "name": self.name or "",
            },
        )

        return float(
            result[0][0] or 0
        )

    def get_permission_month(self):
        """
        Return the month the monthly limits count within: the company's
        Payroll Period covering the Permission Date (e.g. 26th to 25th),
        or the calendar month when no Payroll Period covers it.
        """

        company = frappe.db.get_value(
            "Employee",
            self.employee,
            "company",
        )

        period = frappe.db.get_value(
            "Payroll Period",
            {
                "company": company,
                "start_date": ["<=", self.permission_date],
                "end_date": [">=", self.permission_date],
            },
            ["start_date", "end_date"],
            as_dict=True,
        )

        if period:
            return {
                "month_start": period.start_date,
                "month_end": period.end_date,
            }

        return {
            "month_start": get_first_day(self.permission_date),
            "month_end": get_last_day(self.permission_date),
        }

    def get_monthly_permission_count(self):
        """
        Return number of counted Permission Requests for the month.
        """

        result = frappe.db.sql(
            """
            SELECT COUNT(name)

            FROM `tabPermission Request`

            WHERE
                employee = %(employee)s

                AND permission_date BETWEEN %(month_start)s
                    AND %(month_end)s

                AND TRIM(
                    COALESCE(status, 'Draft')
                ) IN (
                    'Pending Approval',
                    'Approved'
                )

                AND name != %(name)s
            """,
            {
                "employee": self.employee,
                "name": self.name or "",
                **self.get_permission_month(),
            },
        )

        return int(
            result[0][0] or 0
        )

    def get_monthly_permission_seconds(self):
        """
        Return total Permission duration in seconds for the month.
        """

        result = frappe.db.sql(
            """
            SELECT COALESCE(
                SUM(duration),
                0
            )

            FROM `tabPermission Request`

            WHERE
                employee = %(employee)s

                AND permission_date BETWEEN %(month_start)s
                    AND %(month_end)s

                AND TRIM(
                    COALESCE(status, 'Draft')
                ) IN (
                    'Pending Approval',
                    'Approved'
                )

                AND name != %(name)s
            """,
            {
                "employee": self.employee,
                "name": self.name or "",
                **self.get_permission_month(),
            },
        )

        return float(
            result[0][0] or 0
        )

    # =========================================================================
    # Formatting Helpers
    # =========================================================================

    @staticmethod
    def format_duration(seconds):
        """
        Format seconds as human-readable duration.
        """

        seconds = int(
            float(seconds or 0)
        )

        hours, remainder = divmod(
            seconds,
            3600,
        )

        minutes, _seconds = divmod(
            remainder,
            60,
        )

        if hours and minutes:
            return _(
                "{0} hours {1} minutes"
            ).format(
                hours,
                minutes,
            )

        if hours:
            return _(
                "{0} hours"
            ).format(
                hours,
            )

        return _(
            "{0} minutes"
        ).format(
            minutes,
        )

    @staticmethod
    def format_seconds_as_hours(seconds):
        """
        Format seconds as decimal hours.
        """

        hours = float(
            seconds or 0
        ) / 3600

        return _(
            "{0:.2f} hours"
        ).format(
            hours,
        )

    @staticmethod
    def format_hours(hours):
        """
        Format configured policy hours.
        """

        return _(
            "{0:.2f} hours"
        ).format(
            float(hours),
        )

    # =========================================================================
    # Approval Detection
    # =========================================================================

    def has_been_approved(self):
        """
        Return True only when the document transitions into Approved.
        """

        current_status = str(
            self.status or ""
        ).strip()

        if current_status != "Approved":
            return False

        previous_doc = self.get_doc_before_save()

        if not previous_doc:
            return True

        previous_status = str(
            previous_doc.status or ""
        ).strip()

        return previous_status != "Approved"

    def has_been_cancelled(self):
        """
        Return True only when the document transitions into Cancelled.
        """

        current_status = str(
            self.status or ""
        ).strip()

        if current_status != "Cancelled":
            return False

        previous_doc = self.get_doc_before_save()

        if not previous_doc:
            return False

        previous_status = str(
            previous_doc.status or ""
        ).strip()

        return previous_status != "Cancelled"

    def is_approved(self):
        """
        Return True when the current status is Approved.
        """

        return str(
            self.status or ""
        ).strip() == "Approved"

    def has_checkin_relevant_fields_changed(self):
        """
        Return True when a field that affects Employee Checkin
        creation changed compared to the last saved version.

        Checked fields:

            Employee
            Permission Type
            Permission Date
            From Time
            To Time
        """

        previous_doc = self.get_doc_before_save()

        if not previous_doc:
            return False

        checkin_relevant_fields = (
            "employee",
            "permission_type",
            "permission_date",
            "from_time",
            "to_time",
        )

        return any(
            self.get(field) != previous_doc.get(field)
            for field in checkin_relevant_fields
        )

# =============================================================================
# API
# =============================================================================

@frappe.whitelist()
def get_current_user_employee():
    """
    Return the active Employee linked to the current User.
    """

    current_user = frappe.session.user

    if not current_user or current_user == "Guest":
        frappe.throw(
            _("You must be logged in with a valid User account."),
            title=_("Authentication Required"),
        )

    employee = frappe.db.get_value(
        "Employee",
        {
            "user_id": current_user,
            "status": "Active",
        },
        [
            "name",
            "employee_name",
            "department",
            "designation",
        ],
        as_dict=True,
    )

    if not employee:
        frappe.throw(
            _(
                "No active Employee is linked to User {0}."
            ).format(
                frappe.bold(current_user)
            ),
            title=_("Employee Not Found"),
        )

    return employee


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def get_employee_query(
    doctype,
    txt,
    searchfield,
    start,
    page_len,
    filters=None,
):
    """
    Employee Link query for Permission Request.

    Normal User:
        Only own Employee.

    HR Manager / System Manager / Administrator:
        Any active Employee.
    """

    current_user = frappe.session.user

    if not current_user or current_user == "Guest":
        return []

    roles = frappe.get_roles(current_user)

    is_admin = current_user == "Administrator"

    is_system_manager = (
        "System Manager" in roles
    )

    is_hr_manager = (
        "HR Manager" in roles
    )

    # =========================================================================
    # HR Manager / System Manager / Administrator
    # =========================================================================

    if (
        is_admin
        or is_system_manager
        or is_hr_manager
    ):

        search_text = f"%{txt}%"

        return frappe.db.sql(
            """
            SELECT
                name,
                employee_name

            FROM `tabEmployee`

            WHERE
                status = 'Active'

                AND (
                    name LIKE %(txt)s
                    OR employee_name LIKE %(txt)s
                )

            ORDER BY employee_name

            LIMIT %(start)s, %(page_len)s
            """,
            {
                "txt": search_text,
                "start": start,
                "page_len": page_len,
            },
        )

    # =========================================================================
    # Normal User
    # =========================================================================

    employee = frappe.db.get_value(
        "Employee",
        {
            "user_id": current_user,
            "status": "Active",
        },
        [
            "name",
            "employee_name",
        ],
        as_dict=True,
    )

    if not employee:
        return []

    search_text = f"%{txt}%"

    return frappe.db.sql(
        """
        SELECT
            name,
            employee_name

        FROM `tabEmployee`

        WHERE
            name = %(employee)s

            AND (
                name LIKE %(txt)s
                OR employee_name LIKE %(txt)s
            )

        ORDER BY employee_name

        LIMIT %(start)s, %(page_len)s
        """,
        {
            "employee": employee.name,
            "txt": search_text,
            "start": start,
            "page_len": page_len,
        },
    )
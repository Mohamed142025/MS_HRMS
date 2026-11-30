import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, formatdate, format_time, get_datetime, getdate, now_datetime


class OvertimeRequest(Document):
    """
    Overtime Request Controller.

    Business Responsibilities
    --------------------------
    1. Synchronize Employee master data.
    2. Ensure the selected Employee belongs to the logged-in User.
    3. Validate overtime request information.
    4. Calculate requested overtime hours.
    5. Authorize Status changes by the Employee's Overtime Approver or,
       when none is set, Department.custom_overtime_approver
       (ms_hrms.request_approvers).
    6. Only submit requests that are approved or rejected.
    7. Maintain approval audit information:
           approved_by
           approval_date
    8. Protect server-controlled audit fields.
    """

    # =========================================================================
    # Constants
    # =========================================================================

    STATUS_DRAFT = "Draft"
    STATUS_PENDING_APPROVAL = "Pending Approval"
    STATUS_APPROVED = "Approved"
    STATUS_REJECTED = "Rejected"
    STATUS_CANCELLED = "Cancelled"

    STATUS_FIELD = "status"

    APPROVED_BY_FIELD = "approved_by"
    APPROVAL_DATE_FIELD = "approval_date"

    EMPLOYEE_USER_FIELD = "user_id"

    # =========================================================================
    # Document Lifecycle
    # =========================================================================

    def before_validate(self):
        """
        New Overtime Requests enter the approval flow immediately, so
        their approver finds them awaiting approval (as Permission
        Requests do). Other statuses stay subject to
        validate_status_change.
        """

        if self.is_new() and self.get(self.STATUS_FIELD) in (None, "", self.STATUS_DRAFT):
            self.set(self.STATUS_FIELD, self.STATUS_PENDING_APPROVAL)

        # Approved By and the approval date are the server's, set when the request is
        # approved (set_status_audit_fields); a new request carries neither.
        if self.is_new():
            self.set(self.APPROVED_BY_FIELD, None)
            self.set(self.APPROVAL_DATE_FIELD, None)

        self.set_cost_center()

    def set_cost_center(self):
        """
        The employee's cost center, not one they choose (the app shows
        it read only): the employee's payroll cost center, else their
        department's, else the company's default.
        """

        if not self.employee or (self.cost_center and not self.is_new()):
            return

        cost_center = get_employee_cost_center(self.employee, self.company)
        if cost_center:
            self.cost_center = cost_center

    def validate(self):
        """
        Main validation pipeline.

        All business rules are enforced server-side.
        """

        # ---------------------------------------------------------------------
        # Employee / User Validation
        # ---------------------------------------------------------------------

        self.validate_user_employee()

        self.validate_employee()

        # ---------------------------------------------------------------------
        # Overtime Validation
        # ---------------------------------------------------------------------

        self.validate_overtime_date()
        self.validate_overtime_type()
        self.validate_time_range()

        self.calculate_requested_hours()
        self.validate_overlap()

        # ---------------------------------------------------------------------
        # Approval
        # ---------------------------------------------------------------------

        self.validate_status_change()
        self.set_status_audit_fields()

    # =========================================================================
    # Before Save
    # =========================================================================

    def before_save(self):
        """
        Protect server-controlled approval fields.
        """

        self.protect_audit_fields()

    # =========================================================================
    # Before Submit
    # =========================================================================

    def before_submit(self):
        """
        Submitting means it was decided: until its approver
        approves or rejects it, the request stays a draft. Once
        submitted, its Status can no longer change.
        """

        if self.status not in (self.STATUS_APPROVED, self.STATUS_REJECTED):

            frappe.throw(
                _(
                    "Overtime Request cannot be submitted before it is "
                    "approved or rejected. Its status is {0}."
                ).format(
                    frappe.bold(_(self.status))
                )
            )

    # =========================================================================
    # User / Employee Validation
    # =========================================================================

    def validate_user_employee(self):
        """
        Ensure the selected Employee belongs to the currently
        logged-in User.

        Business Rule
        -------------

        Employee.user_id must equal frappe.session.user.

        Example:

            Logged User:
                hr@gesc.com.eg

            Employee:
                EMP-00015

            Employee.user_id:
                hr@gesc.com.eg

        Allowed:

            hr@gesc.com.eg
                    ↓
            Employee linked to hr@gesc.com.eg

        Not Allowed:

            hr@gesc.com.eg
                    ↓
            Another Employee
        """

        current_user = frappe.session.user

        # ---------------------------------------------------------------------
        # Administrator
        # ---------------------------------------------------------------------

        if current_user == "Administrator":
            return

        # ---------------------------------------------------------------------
        # Existing Request
        #
        # The rule is about whose request it is, so it applies when the
        # request is created or moved to another Employee. Saving it
        # afterwards, as its approver does when deciding it, is allowed.
        # ---------------------------------------------------------------------

        if not self.is_new() and not self.has_value_changed("employee"):
            return

        # ---------------------------------------------------------------------
        # Guest
        # ---------------------------------------------------------------------

        if not current_user or current_user == "Guest":

            frappe.throw(
                _(
                    "Guest users are not allowed to create "
                    "Overtime Requests."
                )
            )

        # ---------------------------------------------------------------------
        # Employee Mandatory
        # ---------------------------------------------------------------------

        if not self.employee:

            frappe.throw(
                _(
                    "No Employee is linked to your User account."
                )
            )

        # ---------------------------------------------------------------------
        # Get Employee User
        # ---------------------------------------------------------------------

        employee_user = frappe.db.get_value(
            "Employee",
            self.employee,
            self.EMPLOYEE_USER_FIELD
        )

        # ---------------------------------------------------------------------
        # Employee has no User
        # ---------------------------------------------------------------------

        if not employee_user:

            frappe.throw(
                _(
                    "The selected Employee is not linked "
                    "to any User account."
                )
            )

        # ---------------------------------------------------------------------
        # Employee belongs to another User
        # ---------------------------------------------------------------------

        if employee_user != current_user:

            frappe.throw(
                _(
                    "You are not allowed to create an Overtime Request "
                    "for another Employee."
                )
            )

    # =========================================================================
    # Get Employee For Current User
    # =========================================================================

    @staticmethod
    def get_employee_for_current_user():
        """
        Return the active Employee linked to the currently
        logged-in User.

        Source:

            Employee.user_id

        Returns:

            Employee name

        or:

            None
        """

        current_user = frappe.session.user

        # ---------------------------------------------------------------------
        # Invalid Session
        # ---------------------------------------------------------------------

        if not current_user or current_user == "Guest":
            return None

        # ---------------------------------------------------------------------
        # Administrator
        # ---------------------------------------------------------------------

        if current_user == "Administrator":
            return None

        # ---------------------------------------------------------------------
        # Find Active Employee
        # ---------------------------------------------------------------------

        employee = frappe.db.get_value(
            "Employee",
            {
                "user_id": current_user,
                "status": "Active",
            },
            "name"
        )

        return employee or None

    # =========================================================================
    # Employee Validation
    # =========================================================================

    def validate_employee(self):
        """
        Validate Employee and synchronize employee master data.
        """

        if not self.employee:

            frappe.throw(
                _("Employee is mandatory.")
            )

        employee = frappe.get_cached_doc(
            "Employee",
            self.employee
        )

        if not employee:

            frappe.throw(
                _("Employee {0} was not found.").format(
                    frappe.bold(self.employee)
                )
            )

        # ---------------------------------------------------------------------
        # Synchronize Employee Master Data
        # ---------------------------------------------------------------------

        self.employee_name = employee.employee_name
        self.department = employee.department
        self.designation = employee.designation
        self.company = employee.company

        # ---------------------------------------------------------------------
        # Required Employee Information
        # ---------------------------------------------------------------------

        if not employee.department:

            frappe.throw(
                _(
                    "Employee {0} does not have a Department assigned."
                ).format(
                    frappe.bold(self.employee)
                )
            )

        if not employee.company:

            frappe.throw(
                _(
                    "Employee {0} does not have a Company assigned."
                ).format(
                    frappe.bold(self.employee)
                )
            )

    # =========================================================================
    # Overtime Date
    # =========================================================================

    def validate_overtime_date(self):
        """
        Validate Overtime Date.
        """

        if not self.overtime_date:

            frappe.throw(
                _("Overtime Date is mandatory.")
            )

    # =========================================================================
    # Overtime Type
    # =========================================================================

    def validate_overtime_type(self):
        """
        Validate Overtime Type.

        Allowed values:

            Normal Working Day
            Weekly Off
            Public Holiday
        """

        if not self.overtime_type:

            frappe.throw(
                _("Overtime Type is mandatory.")
            )

        allowed_types = {
            "Normal Working Day",
            "Weekly Off",
            "Public Holiday",
        }

        if self.overtime_type not in allowed_types:

            frappe.throw(
                _(
                    "Invalid Overtime Type: {0}"
                ).format(
                    frappe.bold(
                        self.overtime_type
                    )
                )
            )

    # =========================================================================
    # Time Validation
    # =========================================================================

    def validate_time_range(self):
        """
        Validate From Time and To Time.

        Overnight overtime is supported.

        Examples:

            18:00 -> 22:00
            22:00 -> 02:00
        """

        if not self.from_time:

            frappe.throw(
                _("From Time is mandatory.")
            )

        if not self.to_time:

            frappe.throw(
                _("To Time is mandatory.")
            )

        if self.from_time == self.to_time:

            frappe.throw(
                _(
                    "From Time and To Time cannot be the same."
                )
            )

    # =========================================================================
    # Requested Hours
    # =========================================================================

    def calculate_requested_hours(self):
        """
        Calculate Requested Hours from From Time and To Time.

        Supports overnight overtime.
        """

        if (
            not self.overtime_date
            or not self.from_time
            or not self.to_time
        ):

            self.requested_hours = 0
            return

        start_datetime = get_datetime(
            f"{self.overtime_date} {self.from_time}"
        )

        end_datetime = get_datetime(
            f"{self.overtime_date} {self.to_time}"
        )

        # ---------------------------------------------------------------------
        # Overnight Overtime
        # ---------------------------------------------------------------------

        if end_datetime < start_datetime:

            end_datetime = add_days(
                end_datetime,
                1
            )

        # ---------------------------------------------------------------------
        # Calculate Duration
        # ---------------------------------------------------------------------

        duration_seconds = (
            end_datetime - start_datetime
        ).total_seconds()

        requested_hours = (
            duration_seconds / 3600
        )

        if requested_hours <= 0:

            frappe.throw(
                _("Requested Hours must be greater than zero.")
            )

        self.requested_hours = round(
            requested_hours,
            2
        )

    # =========================================================================
    # Overlap
    # =========================================================================

    def validate_overlap(self):
        """
        The same hours are requested and approved once.

        Checked when the request is made, its employee or times change,
        or it is put back to waiting: against requests waiting or
        approved. When it is approved: against approved ones, so of two
        older requests that overlap one can still be approved.
        """

        if self.status in (self.STATUS_REJECTED, self.STATUS_CANCELLED):
            return

        previous = self.get_doc_before_save()

        if (
            not previous
            or previous.employee != self.employee
            or get_request_period(previous) != get_request_period(self)
            or previous.status in (self.STATUS_REJECTED, self.STATUS_CANCELLED)
        ):
            statuses = [
                self.STATUS_DRAFT,
                self.STATUS_PENDING_APPROVAL,
                self.STATUS_APPROVED,
            ]
        elif (
            self.status == self.STATUS_APPROVED
            and previous.status != self.STATUS_APPROVED
        ):
            statuses = [self.STATUS_APPROVED]
        else:
            return

        # One at a time for the employee, so two sent together (a double
        # tap in the app) do not both pass.
        frappe.db.get_value("Employee", self.employee, "name", for_update=True)

        period = get_request_period(self)
        others = frappe.db.sql(
            """select name, overtime_date, from_time, to_time
            from `tabOvertime Request`
            where employee = %(employee)s and name != %(name)s
            and docstatus < 2 and status in %(statuses)s
            and from_time is not null and to_time is not null
            and overtime_date between %(from_date)s and %(to_date)s
            order by overtime_date, from_time for update""",
            {
                "employee": self.employee,
                "name": self.name or "",
                "statuses": statuses,
                # A request can run past midnight.
                "from_date": add_days(getdate(self.overtime_date), -1),
                "to_date": add_days(getdate(self.overtime_date), 1),
            },
            as_dict=True,
        )

        for other in others:

            if periods_overlap(period, get_request_period(other)):

                frappe.throw(
                    _(
                        "These hours overlap Overtime Request {0} "
                        "on {1}, from {2} to {3}."
                    ).format(
                        frappe.bold(other.name),
                        formatdate(other.overtime_date),
                        format_time(other.from_time),
                        format_time(other.to_time),
                    ),
                    title=_("Overlapping Overtime Request"),
                )

    # =========================================================================
    # Status Authorization
    # =========================================================================

    def validate_status_change(self):
        """
        Validate manual Status changes.

        Only users configured inside:

            Department.custom_overtime_approver

        can change Status.
        """

        # ---------------------------------------------------------------------
        # Status did not change
        # ---------------------------------------------------------------------

        if not self.has_value_changed(
            self.STATUS_FIELD
        ):
            return

        # ---------------------------------------------------------------------
        # HR's review of overlapping requests, already checked
        # (overtime_calculation.reject_overlapping_request)
        # ---------------------------------------------------------------------

        if (
            self.flags.hr_review
            and self.get(self.STATUS_FIELD) == self.STATUS_REJECTED
        ):
            return

        # ---------------------------------------------------------------------
        # Get Previous Document
        #
        # A new Overtime Request has no previous document, so it is
        # treated as if its previous Status was Draft. This closes a
        # self-approval gap where a new document could otherwise be
        # inserted with Status already set to Approved, bypassing the
        # Overtime Approver check below entirely.
        # ---------------------------------------------------------------------

        previous_doc = self.get_doc_before_save()

        previous_status = (
            previous_doc.get(self.STATUS_FIELD)
            if previous_doc
            else self.STATUS_DRAFT
        )

        current_status = self.get(
            self.STATUS_FIELD
        )

        # ---------------------------------------------------------------------
        # No Real Change
        # ---------------------------------------------------------------------

        if previous_status == current_status:
            return

        # ---------------------------------------------------------------------
        # Administrator Bypass
        # ---------------------------------------------------------------------

        if frappe.session.user == "Administrator":
            return

        # ---------------------------------------------------------------------
        # Any Employee May Submit Their Own Request For Approval
        # ---------------------------------------------------------------------

        if current_status == self.STATUS_PENDING_APPROVAL:
            return

        # ---------------------------------------------------------------------
        # Check Overtime Approver
        # ---------------------------------------------------------------------

        if not self.is_overtime_approver():

            frappe.throw(
                _(
                    "You are not authorized to change the Status "
                    "of this Overtime Request. Only the configured "
                    "Overtime Approver for the employee's Department "
                    "can change the Status."
                )
            )

    # =========================================================================
    # Overtime Approver Authorization
    # =========================================================================

    def is_overtime_approver(self):
        """
        Check whether the current user approves this Employee's Overtime
        Requests: the Employee's own Overtime Approver or, when none is
        set, an approver in Department.custom_overtime_approver
        (ms_hrms.request_approvers).
        """

        from ms_hrms.request_approvers import is_approver

        current_user = frappe.session.user

        if not current_user or current_user == "Guest":
            return False

        return is_approver(
            "Overtime Request",
            self.employee,
            current_user,
        )

    # =========================================================================
    # Approval Audit
    # =========================================================================

    def set_status_audit_fields(self):
        """
        Automatically maintain approval audit information.

        When Status changes to Approved:

            approved_by
                =
            current logged-in user

            approval_date
                =
            current server date/time
        """

        if not self.has_value_changed(
            self.STATUS_FIELD
        ):
            return

        previous_doc = self.get_doc_before_save()

        if not previous_doc:
            return

        previous_status = previous_doc.get(
            self.STATUS_FIELD
        )

        current_status = self.get(
            self.STATUS_FIELD
        )

        # =========================================================================
        # Approved
        # =========================================================================

        if (
            current_status == self.STATUS_APPROVED
            and previous_status != self.STATUS_APPROVED
        ):

            self.set_field_if_exists(
                self.APPROVED_BY_FIELD,
                frappe.session.user
            )

            self.set_field_if_exists(
                self.APPROVAL_DATE_FIELD,
                now_datetime()
            )

        # =========================================================================
        # Status changed away from Approved
        # =========================================================================

        elif (
            previous_status == self.STATUS_APPROVED
            and current_status != self.STATUS_APPROVED
        ):

            self.clear_field_if_exists(
                self.APPROVED_BY_FIELD
            )

            self.clear_field_if_exists(
                self.APPROVAL_DATE_FIELD
            )

    # =========================================================================
    # Set Field Helper
    # =========================================================================

    def set_field_if_exists(
        self,
        fieldname,
        value
    ):
        """
        Safely set a field if it exists.
        """

        if self.meta.has_field(
            fieldname
        ):

            setattr(
                self,
                fieldname,
                value
            )

    # =========================================================================
    # Clear Field Helper
    # =========================================================================

    def clear_field_if_exists(
        self,
        fieldname
    ):
        """
        Safely clear a field if it exists.
        """

        if self.meta.has_field(
            fieldname
        ):

            setattr(
                self,
                fieldname,
                None
            )

    # =========================================================================
    # Protect Audit Fields
    # =========================================================================

    def protect_audit_fields(self):
        """
        Prevent manual modification of:

            approved_by
            approval_date

        These values are controlled exclusively by the server.
        """

        previous_doc = self.get_doc_before_save()

        if not previous_doc:
            return

        protected_fields = (
            self.APPROVED_BY_FIELD,
            self.APPROVAL_DATE_FIELD,
        )

        # ---------------------------------------------------------------------
        # Determine Status Change
        # ---------------------------------------------------------------------

        status_changed = self.has_value_changed(
            self.STATUS_FIELD
        )

        previous_status = None
        current_status = None

        if status_changed:

            previous_status = previous_doc.get(
                self.STATUS_FIELD
            )

            current_status = self.get(
                self.STATUS_FIELD
            )

        # ---------------------------------------------------------------------
        # Protect Fields
        # ---------------------------------------------------------------------

        for fieldname in protected_fields:

            if not self.meta.has_field(
                fieldname
            ):
                continue

            if not self.has_value_changed(
                fieldname
            ):
                continue

            # -----------------------------------------------------------------
            # Allow server to populate approval fields
            # when Status changes to Approved.
            # -----------------------------------------------------------------

            if (
                status_changed
                and current_status == self.STATUS_APPROVED
                and previous_status != self.STATUS_APPROVED
            ):

                continue

            # -----------------------------------------------------------------
            # Restore original value
            # -----------------------------------------------------------------

            setattr(
                self,
                fieldname,
                previous_doc.get(
                    fieldname
                )
            )


# =============================================================================
# API
# =============================================================================

@frappe.whitelist()
def get_user_employee():
    """
    Return the active Employee linked to the currently
    logged-in User.

    This method is intended for the Overtime Request client script.

    Returns:

        {
            "employee": "EMP-00001"
        }

    or:

        {
            "employee": None
        }
    """

    current_user = frappe.session.user

    # -------------------------------------------------------------------------
    # Guest
    # -------------------------------------------------------------------------

    if not current_user or current_user == "Guest":

        return {
            "employee": None
        }

    # -------------------------------------------------------------------------
    # Administrator
    # -------------------------------------------------------------------------

    if current_user == "Administrator":

        return {
            "employee": None
        }

    # -------------------------------------------------------------------------
    # Find Active Employee
    # -------------------------------------------------------------------------

    employee = frappe.db.get_value(
        "Employee",
        {
            "user_id": current_user,
            "status": "Active",
        },
        "name"
    )

    return {
        "employee": employee or None
    }

def get_request_period(request):
    """
    When the request's overtime starts and ends. One that ends before
    it starts runs past midnight.
    """

    start = get_datetime(f"{request.overtime_date} {request.from_time}")
    end = get_datetime(f"{request.overtime_date} {request.to_time}")

    if end < start:
        end = add_days(end, 1)

    return start, end


def periods_overlap(first, second):
    """Whether two periods share any time; one may start as the other ends."""

    return first[0] < second[1] and second[0] < first[1]


def get_employee_cost_center(employee, company=None):
    """
    The employee's payroll cost center, else their department's,
    else the company's default.
    """

    row = frappe.db.get_value(
        "Employee",
        employee,
        ["payroll_cost_center", "department", "company"],
        as_dict=True,
    )
    if not row:
        return None

    cost_center = row.payroll_cost_center
    if not cost_center and row.department:
        cost_center = frappe.db.get_value(
            "Department", row.department, "payroll_cost_center"
        )
    if not cost_center:
        cost_center = frappe.get_cached_value(
            "Company", company or row.company, "cost_center"
        )
    return cost_center


@frappe.whitelist()
def get_cost_center(employee):
    """
    The cost center a new Overtime Request of this employee takes,
    shown read only in the app.
    """

    if frappe.db.get_value("Employee", employee, "user_id") != frappe.session.user:
        frappe.has_permission("Employee", "read", employee, throw=True)
    return get_employee_cost_center(employee)

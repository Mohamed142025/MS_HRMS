import frappe

from datetime import datetime, timedelta
from math import ceil, floor

from frappe import _
from frappe.model.document import Document
from frappe.utils import (
    add_days,
    cint,
    escape_html,
    flt,
    format_time,
    formatdate,
    get_datetime,
    get_time,
    getdate,
    now_datetime,
)
from frappe.utils.nestedset import get_descendants_of

from ms_hrms.permissions import real_filter

from erpnext.setup.doctype.holiday_list.holiday_list import is_holiday
from hrms.utils.holiday_list import get_holiday_list_for_employee

from ms_hrms.custom_hrms.doctype.overtime_request.overtime_request import (
    get_request_period,
    periods_overlap,
)

# What a detail row says of its request, when it is not simply paid (Issue Type):
# - Overlap: approved for the same hours as another of the employee's; not paid until
#   HR rejects the wrong one (reject_overlapping_request).
# - Skipped: the employee cannot be paid here; the other employees are.
# - Policy: the policy has no rule for some of its hours; no Additional Salary is
#   created until it has.
# - Rate: the employee has no valid hourly rate; no Additional Salary is created until
#   their salary data is corrected.
# - Note: paid, with something to know.
ISSUE_OVERLAP = "Overlap"
ISSUE_SKIPPED = "Skipped"
ISSUE_POLICY = "Policy"
ISSUE_RATE = "Rate"
ISSUE_NOTE = "Note"
# No Additional Salary is created for anyone while a row has one of these.
BLOCKING_ISSUES = (ISSUE_RATE, ISSUE_POLICY)

DAYS_OFF = ("Weekly Off", "Public Holiday")

# The field that Apply To names.
TARGET_FIELDS = {
    "Department": "department",
    "Designation": "designation",
    "Employee Group": "employee_group",
    "Employee": "employee",
}


class OvertimeCalculation(Document):

    def insert(self, *args, **kwargs):
        """A new calculation starts empty, a copy or an amendment too: the details and
        salaries of the one it was made from are not its own. Done before the links are
        checked, as an amendment's would be to cancelled Additional Salaries."""

        self.set(self.DETAIL_TABLE, [])
        self.status = self.STATUS_DRAFT
        self.processed_by = None
        self.processed_on = None

        return super().insert(*args, **kwargs)

    def before_validate(self):
        """Details belong to what they were collected for: when that changes they are
        cleared, and once Additional Salaries exist it cannot change."""

        previous = self.get_doc_before_save()

        if not previous or self.get_inputs() == previous.get_inputs():
            return

        if (
            previous.status == self.STATUS_PROCESSED
            or self.get_additional_salary_count()
        ):
            frappe.throw(
                _(
                    "The company, period, policy and employees cannot be changed "
                    "after Additional Salaries are created."
                )
            )

        if self.overtime_details:
            self.set(self.DETAIL_TABLE, [])
            frappe.msgprint(
                _("The Overtime Details were cleared. Collect Overtime again."),
                indicator="orange",
                alert=True,
            )

        self.status = self.STATUS_DRAFT

    def get_inputs(self):
        return (
            self.company,
            self.payroll_period,
            self.overtime_policy,
            self.apply_to,
            self.get(TARGET_FIELDS.get(self.apply_to) or "") or None,
        )

    def before_submit(self):
        if (
            self.status != self.STATUS_PROCESSED
            or not self.get_additional_salary_count()
        ):
            frappe.throw(
                _("Create the Additional Salaries before submitting.")
            )

    def on_submit(self):

        additional_salaries = self.get_connected_additional_salaries()

        for salary in additional_salaries:

            if salary.docstatus == 0:
                frappe.get_doc(
                    "Additional Salary",
                    salary.name,
                ).submit()

    def before_cancel(self):
        """Salaries already paid by a submitted Salary Slip stay: cancelled here, their
        requests could be collected and paid again."""

        salaries = [
            salary.name
            for salary in self.get_connected_additional_salaries()
        ]

        if not salaries:
            return

        slips = frappe.db.sql(
            """select distinct slip.name
            from `tabSalary Detail` detail
            join `tabSalary Slip` slip on slip.name = detail.parent
            where detail.parenttype = 'Salary Slip'
            and detail.additional_salary in %(salaries)s
            and slip.docstatus = 1
            order by slip.name""",
            {"salaries": salaries},
            pluck=True,
        )

        if slips:
            frappe.throw(
                _(
                    "This overtime was paid by these Salary Slips. "
                    "Cancel them first: {0}"
                ).format(
                    frappe.bold(", ".join(slips))
                )
            )

    def on_cancel(self):
        """Its Additional Salaries go with it, with the permission to cancel it: the
        submitted ones are cancelled, and drafts deleted so they cannot be submitted
        later."""

        additional_salaries = self.get_connected_additional_salaries()

        if additional_salaries:

            frappe.msgprint(
                _(
                    "The following Additional Salary records "
                    "will be cancelled: {0}"
                ).format(
                    frappe.bold(
                        ", ".join(
                            salary.name
                            for salary in additional_salaries
                        )
                    )
                ),
                title=_("Linked Documents Cancellation"),
                indicator="orange",
            )

        for salary in additional_salaries:

            if salary.docstatus == 1:

                additional_salary = frappe.get_doc(
                    "Additional Salary",
                    salary.name,
                )

                additional_salary.flags.ignore_links = True
                additional_salary.flags.ignore_permissions = True
                additional_salary.cancel()

            else:

                frappe.delete_doc(
                    "Additional Salary",
                    salary.name,
                    ignore_permissions=True,
                )

        self.db_set("status", self.STATUS_CANCELLED)

    # =========================================================================
    # Constants
    # =========================================================================

    STATUS_DRAFT = "Draft"
    STATUS_CALCULATED = "Calculated"
    STATUS_PROCESSED = "Processed"
    STATUS_CANCELLED = "Cancelled"

    APPLY_ALL = "All Employees"
    APPLY_DEPARTMENT = "Department"
    APPLY_DESIGNATION = "Designation"
    APPLY_EMPLOYEE_GROUP = "Employee Group"
    APPLY_EMPLOYEE = "Employee"

    APPROVED_STATUS = "Approved"
    PENDING_STATUS = "Pending Approval"

    DETAIL_TABLE = "overtime_details"

    # =========================================================================
    # Validate
    # =========================================================================

    def validate(self):

        self.validate_company()
        self.validate_apply_to()
        self.validate_payroll_period()
        self.validate_period()
        self.validate_duplicate_calculation()
        self.validate_policy()
        self.validate_status()

        self.populate_policy_information()

        self.update_summary()

    # =========================================================================
    # Company
    # =========================================================================

    def validate_company(self):

        if not self.company:
            frappe.throw(
                _("Company is mandatory.")
            )

    # =========================================================================
    # Apply To
    # =========================================================================

    def validate_apply_to(self):

        if not self.apply_to:
            frappe.throw(
                _("Apply To is mandatory.")
            )

        allowed_values = {
            self.APPLY_ALL,
            self.APPLY_DEPARTMENT,
            self.APPLY_DESIGNATION,
            self.APPLY_EMPLOYEE_GROUP,
            self.APPLY_EMPLOYEE,
        }

        if self.apply_to not in allowed_values:
            frappe.throw(
                _("Invalid Apply To value: {0}").format(
                    frappe.bold(self.apply_to)
                )
            )

        field_mapping = {
            self.APPLY_DEPARTMENT: "department",
            self.APPLY_DESIGNATION: "designation",
            self.APPLY_EMPLOYEE_GROUP: "employee_group",
            self.APPLY_EMPLOYEE: "employee",
        }

        selected_field = field_mapping.get(
            self.apply_to
        )

        if selected_field and not self.get(selected_field):

            frappe.throw(
                _(
                    "{0} is mandatory when Apply To is {1}."
                ).format(
                    frappe.bold(
                        self.meta.get_label(selected_field)
                    ),
                    frappe.bold(self.apply_to),
                )
            )

    # =========================================================================
    # Payroll Period
    # =========================================================================

    def validate_payroll_period(self):

        if not self.payroll_period:

            frappe.throw(
                _("Payroll Period is mandatory.")
            )

        payroll_period = frappe.get_cached_doc(
            "Payroll Period",
            self.payroll_period,
        )

        if not payroll_period:

            frappe.throw(
                _(
                    "Payroll Period {0} was not found."
                ).format(
                    frappe.bold(self.payroll_period)
                )
            )

        # ---------------------------------------------------------------------
        # Company Validation
        # ---------------------------------------------------------------------

        if (
            payroll_period.company
            and payroll_period.company != self.company
        ):

            frappe.throw(
                _(
                    "Payroll Period {0} belongs to Company {1}, "
                    "not Company {2}."
                ).format(
                    frappe.bold(self.payroll_period),
                    frappe.bold(payroll_period.company),
                    frappe.bold(self.company),
                )
            )

        if not payroll_period.start_date:

            frappe.throw(
                _(
                    "Payroll Period {0} does not have a Start Date."
                ).format(
                    frappe.bold(self.payroll_period)
                )
            )

        if not payroll_period.end_date:

            frappe.throw(
                _(
                    "Payroll Period {0} does not have an End Date."
                ).format(
                    frappe.bold(self.payroll_period)
                )
            )

        payroll_from_date = getdate(
            payroll_period.start_date
        )

        payroll_to_date = getdate(
            payroll_period.end_date
        )

        if payroll_to_date < payroll_from_date:

            frappe.throw(
                _(
                    "Payroll Period {0} has an invalid date range."
                ).format(
                    frappe.bold(self.payroll_period)
                )
            )

        # ---------------------------------------------------------------------
        # Automatically Synchronize Dates
        # ---------------------------------------------------------------------

        self.from_date = payroll_from_date
        self.to_date = payroll_to_date

    # =========================================================================
    # Validate Duplicate Overtime Calculation
    # =========================================================================

    def validate_duplicate_calculation(self):

        if not self.payroll_period:
            return

        if not self.apply_to:
            return

        target_field_map = {
            self.APPLY_EMPLOYEE: "employee",
            self.APPLY_EMPLOYEE_GROUP: "employee_group",
            self.APPLY_DESIGNATION: "designation",
            self.APPLY_DEPARTMENT: "department",
        }

        target_field = target_field_map.get(
            self.apply_to
        )

        # ---------------------------------------------------------------------
        # All Employees
        # ---------------------------------------------------------------------

        if self.apply_to == self.APPLY_ALL:

            filters = {
                "company": self.company,
                "payroll_period": self.payroll_period,
                "apply_to": self.APPLY_ALL,
                "docstatus": ["!=", 2],
                "status": ["!=", self.STATUS_CANCELLED],
            }

            if not self.is_new():
                filters["name"] = ["!=", self.name]

            existing = frappe.get_all(
                "Overtime Calculation",
                filters=filters,
                fields=[
                    "name",
                    "status",
                    "payroll_period",
                ],
                order_by="creation desc",
                limit_page_length=1,
            )

            if existing:

                self.throw_duplicate_error(
                    existing[0]
                )

            return

        # ---------------------------------------------------------------------
        # Target Field
        # ---------------------------------------------------------------------

        if not target_field:
            return

        target_value = self.get(
            target_field
        )

        if not target_value:
            return

        filters = {
            "company": self.company,
            "payroll_period": self.payroll_period,
            "apply_to": self.apply_to,
            target_field: target_value,
            "docstatus": ["!=", 2],
            "status": ["!=", self.STATUS_CANCELLED],
        }

        # ---------------------------------------------------------------------
        # Exclude Current Document
        # ---------------------------------------------------------------------

        if not self.is_new():
            filters["name"] = [
                "!=",
                self.name,
            ]

        existing = frappe.get_all(
            "Overtime Calculation",
            filters=filters,
            fields=[
                "name",
                "status",
                "payroll_period",
                "apply_to",
                target_field,
            ],
            order_by="creation desc",
            limit_page_length=1,
        )

        if existing:

            self.throw_duplicate_error(
                existing[0]
            )

    # =========================================================================
    # Duplicate Error
    # =========================================================================

    def throw_duplicate_error(
        self,
        existing,
    ):

        target_field_map = {
            self.APPLY_EMPLOYEE: "employee",
            self.APPLY_EMPLOYEE_GROUP: "employee_group",
            self.APPLY_DESIGNATION: "designation",
            self.APPLY_DEPARTMENT: "department",
        }

        target_field = target_field_map.get(
            self.apply_to
        )

        target_value = None

        if target_field:
            target_value = self.get(
                target_field
            )

        target_label = (
            self.meta.get_label(target_field)
            if target_field
            else self.apply_to
        )

        message = _(
            "An Overtime Calculation already exists for "
            "Payroll Period {0} and {1} {2}.<br><br>"
            "Existing Overtime Calculation: {3}<br>"
            "Status: {4}"
        ).format(
            frappe.bold(self.payroll_period),
            frappe.bold(target_label),
            frappe.bold(target_value or self.apply_to),
            frappe.bold(existing.name),
            frappe.bold(existing.status),
        )

        frappe.throw(
            message,
            title=_(
                "Duplicate Overtime Calculation"
            ),
        )

    # =========================================================================
    # Period
    # =========================================================================

    def validate_period(self):

        if not self.from_date:

            frappe.throw(
                _("From Date is mandatory.")
            )

        if not self.to_date:

            frappe.throw(
                _("To Date is mandatory.")
            )

        from_date = getdate(
            self.from_date
        )

        to_date = getdate(
            self.to_date
        )

        if not from_date:

            frappe.throw(
                _("Invalid From Date.")
            )

        if not to_date:

            frappe.throw(
                _("Invalid To Date.")
            )

        if to_date < from_date:

            frappe.throw(
                _("To Date cannot be earlier than From Date.")
            )

        # ---------------------------------------------------------------------
        # Payroll Period Must Match Dates
        # ---------------------------------------------------------------------

        if self.payroll_period:

            payroll_period = frappe.get_cached_doc(
                "Payroll Period",
                self.payroll_period,
            )

            payroll_from = getdate(
                payroll_period.start_date
            )

            payroll_to = getdate(
                payroll_period.end_date
            )

            if (
                from_date != payroll_from
                or to_date != payroll_to
            ):

                frappe.throw(
                    _(
                        "From Date and To Date must match the selected "
                        "Payroll Period {0}: {1} to {2}."
                    ).format(
                        frappe.bold(
                            self.payroll_period
                        ),
                        frappe.bold(
                            payroll_from
                        ),
                        frappe.bold(
                            payroll_to
                        ),
                    )
                )

    # =========================================================================
    # Policy
    # =========================================================================

    def validate_policy(self):

        if not self.overtime_policy:

            frappe.throw(
                _("Overtime Policy is mandatory.")
            )

        policy = frappe.get_cached_doc(
            "Overtime Policy",
            self.overtime_policy,
        )

        if policy.company != self.company:

            frappe.throw(
                _(
                    "Overtime Policy {0} belongs to Company {1}, "
                    "not Company {2}."
                ).format(
                    frappe.bold(self.overtime_policy),
                    frappe.bold(policy.company),
                    frappe.bold(self.company),
                )
            )

        if policy.status != "Active":

            frappe.throw(
                _(
                    "Overtime Policy {0} is not Active."
                ).format(
                    frappe.bold(self.overtime_policy)
                )
            )

        calculation_from = getdate(
            self.from_date
        )

        calculation_to = getdate(
            self.to_date
        )

        policy_from = (
            getdate(policy.effective_from)
            if policy.effective_from
            else None
        )

        if (
            policy_from
            and calculation_from < policy_from
        ):

            frappe.throw(
                _(
                    "Calculation period starts on {0}, "
                    "but the selected Overtime Policy starts on {1}."
                ).format(
                    calculation_from,
                    policy_from,
                )
            )

        policy_to = (
            getdate(policy.effective_to)
            if policy.effective_to
            else None
        )

        if (
            policy_to
            and calculation_to > policy_to
        ):

            frappe.throw(
                _(
                    "Calculation period ends on {0}, "
                    "but the selected Overtime Policy ends on {1}."
                ).format(
                    calculation_to,
                    policy_to,
                )
            )

    # =========================================================================
    # Status
    # =========================================================================

    def validate_status(self):

        allowed_statuses = {
            self.STATUS_DRAFT,
            self.STATUS_CALCULATED,
            self.STATUS_PROCESSED,
            self.STATUS_CANCELLED,
        }

        if (
            self.status
            and self.status not in allowed_statuses
        ):

            frappe.throw(
                _("Invalid Overtime Calculation Status.")
            )

    # =========================================================================
    # Policy Information
    # =========================================================================

    def populate_policy_information(self):

        if not self.overtime_policy:
            return

        policy = frappe.get_cached_doc(
            "Overtime Policy",
            self.overtime_policy,
        )

        self.policy_status = (
            policy.status
        )

        self.calculation_basis = (
            policy.calculation_basis
        )

    # =========================================================================
    # Get Target Employees
    # =========================================================================

    def get_target_employees(self):

        # Whatever their status: those who left during the period are paid, and the
        # others are listed as skipped (get_employee_issue).
        filters = {
            "company": self.company,
        }

        if self.apply_to == self.APPLY_DEPARTMENT:

            filters["department"] = [
                "in",
                get_departments(self.department),
            ]

        elif self.apply_to == self.APPLY_DESIGNATION:

            filters["designation"] = (
                self.designation
            )

        elif self.apply_to == self.APPLY_EMPLOYEE_GROUP:

            # An Employee has no group field: the Employee Group
            # lists its members.
            members = frappe.get_all(
                "Employee Group Table",
                filters={
                    "parenttype": "Employee Group",
                    "parent": self.employee_group,
                },
                pluck="employee",
            )

            if not members:
                return []

            filters["name"] = [
                "in",
                members,
            ]

        elif self.apply_to == self.APPLY_EMPLOYEE:

            filters["name"] = (
                self.employee
            )

        return frappe.get_all(
            "Employee",
            filters=filters,
            fields=[
                "name",
                "employee_name",
                "department",
                "designation",
                "company",
            ],
            order_by="name asc",
        )

    # =========================================================================
    # Collect Overtime Requests
    # =========================================================================

    def collect_overtime_requests(self):

        return self.get_requests(
            self.APPROVED_STATUS
        )

    def get_pending_requests(self):
        """Those still awaiting their approver, for HR to know of: not paid, and not in
        the details. A submitted one can no longer be approved or rejected."""

        return self.get_requests(
            self.PENDING_STATUS
        )

    def get_requests(self, status):
        """The period's requests of this status, of the company and employees that
        Apply To names."""

        filters = {
            "status": status,
            "overtime_date": [
                "between",
                [
                    self.from_date,
                    self.to_date,
                ],
            ],
            "company": self.company,
            "docstatus": ["!=", 2],
        }

        if self.apply_to == self.APPLY_EMPLOYEE:

            filters["employee"] = (
                self.employee
            )

        elif self.apply_to in {
            self.APPLY_DEPARTMENT,
            self.APPLY_DESIGNATION,
            self.APPLY_EMPLOYEE_GROUP,
        }:

            employees = (
                self.get_target_employees()
            )

            employee_names = [
                employee.name
                for employee in employees
            ]

            if not employee_names:
                return []

            filters["employee"] = [
                "in",
                employee_names,
            ]

        return frappe.get_all(
            "Overtime Request",
            filters=filters,
            fields=[
                "name",
                "employee",
                "employee_name",
                "department",
                "designation",
                "company",
                "overtime_date",
                "overtime_type",
                "from_time",
                "to_time",
                "requested_hours",
                "project",
                "cost_center",
                "docstatus",
            ],
            order_by="overtime_date asc, employee asc",
        )

    # =========================================================================
    # Details
    # =========================================================================

    def get_details(self, for_update=False):
        """The detail rows as they are now, and the requests left out because another
        calculation pays them (request: that calculation). Collecting saves the rows;
        creating the salaries works them out again, to pay nothing out of date."""

        requests = self.collect_overtime_requests()
        paid = get_paid_requests(
            [request.name for request in requests],
            for_update,
        )
        requests = [
            request
            for request in requests
            if request.name not in paid
        ]

        overlaps = get_overlapping_requests(requests)
        policy = frappe.get_cached_doc(
            "Overtime Policy",
            self.overtime_policy,
        )
        salary_component = self.get_salary_component()
        employee_issues = {}
        rate_issues = {}
        rows = []

        for request in requests:

            if request.employee not in employee_issues:
                employee_issues[request.employee] = (
                    self.get_employee_issue(request.employee, policy)
                )

            actual_hours = flt(self.calculate_actual_hours(request))

            row = frappe._dict(
                employee=request.employee,
                employee_name=request.employee_name,
                department=request.department,
                designation=request.designation,
                overtime_request=request.name,
                overtime_type=request.overtime_type,
                overtime_date=request.overtime_date,
                from_time=request.from_time,
                to_time=request.to_time,
                requested_hours=flt(request.requested_hours),
                actual_hours=actual_hours,
                dvertime_duration=round(actual_hours * 3600),
                calculated_hours=0,
                multiplier=0,
                hourly_rate=0,
                overtime_amount=0,
                salary_component=salary_component,
                processed=0,
                issue_type=None,
                issue=None,
            )
            rows.append(row)

            if employee_issues[request.employee]:
                row.issue_type = ISSUE_SKIPPED
                row.issue = employee_issues[request.employee]
                continue

            if request.name in overlaps:
                row.issue_type = ISSUE_OVERLAP
                row.issue = _("Overlaps approved request {0}.").format(
                    ", ".join(overlaps[request.name])
                )
                continue

            payable_hours = self.apply_policy_limits_and_rounding(
                actual_hours,
                policy,
            )

            if payable_hours > 0:

                (
                    row.calculated_hours,
                    row.overtime_amount,
                    row.multiplier,
                    row.hourly_rate,
                ) = self.calculate_request_amount(
                    request,
                    actual_hours,
                )

                if round(payable_hours - row.calculated_hours, 2) > 0:
                    row.issue_type = ISSUE_POLICY
                    row.issue = _(
                        "The policy's {0} rules cover {1} of {2} hours."
                    ).format(
                        _(request.overtime_type),
                        row.calculated_hours,
                        payable_hours,
                    )
                    continue

                if request.employee not in rate_issues:
                    rate_issues[request.employee] = (
                        self.get_rate_issue(request.employee, policy)
                    )

                if rate_issues[request.employee]:
                    row.hourly_rate = 0
                    row.overtime_amount = 0
                    row.issue_type = ISSUE_RATE
                    row.issue = rate_issues[request.employee]
                    continue

            note = self.get_day_off_note(request)

            if note:
                row.issue_type = ISSUE_NOTE
                row.issue = note

        return rows, paid

    def get_employee_issue(self, employee, policy):
        """Why this employee is not paid by this calculation, or None."""

        row = frappe.db.get_value(
            "Employee",
            employee,
            [
                "name",
                "status",
                "relieving_date",
                "department",
                "designation",
            ],
            as_dict=True,
        )

        if row.status not in ("Active", "Left"):
            return _("The employee is {0}.").format(_(row.status))

        relieving_date = (
            getdate(row.relieving_date)
            if row.relieving_date
            else None
        )

        if row.status == "Left" and not relieving_date:
            return _("The employee left, without a relieving date.")

        if relieving_date and relieving_date < getdate(self.from_date):
            return _("The employee left on {0}, before the period.").format(
                formatdate(relieving_date)
            )

        if relieving_date and relieving_date < getdate(self.to_date):

            # Paid on the relieving date, by the salary slip that covers it: one
            # still to be made or in draft.
            slips = frappe.get_all(
                "Salary Slip",
                filters={
                    "employee": employee,
                    "docstatus": ["<", 2],
                    "end_date": [">=", relieving_date],
                },
                fields=["name", "start_date", "docstatus"],
                order_by="docstatus desc, end_date desc",
            )

            if slips and (
                slips[0].docstatus == 1
                or all(
                    getdate(slip.start_date) > relieving_date
                    for slip in slips
                )
            ):
                return _(
                    "The employee left on {0}, and their last salary slip {1} "
                    "can no longer include this overtime."
                ).format(
                    formatdate(relieving_date),
                    slips[0].name,
                )

        if not policy_covers(policy, row):
            return _("Overtime Policy {0} does not apply to this employee.").format(
                policy.name
            )

        return None

    def get_payroll_date(self, employee):
        """The end of the period, or when the employee left if earlier."""

        relieving_date = frappe.db.get_value(
            "Employee",
            employee,
            "relieving_date",
        )

        if relieving_date and getdate(relieving_date) < getdate(self.to_date):
            return getdate(relieving_date)

        return getdate(self.to_date)

    def validate_details_are_current(self, for_update=False):
        """Nothing that decides the pay (requests, check-ins, employees, salaries, the
        policy) changed since the details were collected."""

        rows, _paid = self.get_details(for_update)

        if get_rows_to_compare(rows) != get_rows_to_compare(
            self.overtime_details
        ):
            frappe.throw(
                _(
                    "The overtime changed since it was collected. "
                    "Collect Overtime again, then create the salaries."
                ),
                title=_("Overtime Changed"),
            )

    def validate_no_blocking_issues(self):

        titles = get_issue_titles()
        parts = []

        for issue_type in BLOCKING_ISSUES:

            issues = [
                row
                for row in self.overtime_details
                if row.get("issue_type") == issue_type
            ]

            if issues:
                parts.append(
                    f"<b>{titles[issue_type]}</b>" + format_issues(issues)
                )

        if parts:
            frappe.throw(
                "".join(parts)
                + _("Correct them, then Collect Overtime again."),
                title=_("No Salaries Were Created"),
            )

    # =========================================================================
    # Calculate Actual Hours
    # =========================================================================

    @staticmethod
    def get_actual_check_out(employee, overtime_date):

        checkins = frappe.get_all(
            "Employee Checkin",
            filters={
                "employee": employee,
                "time": [
                    "between",
                    [
                        f"{overtime_date} 00:00:00",
                        f"{add_days(overtime_date, 1)} 23:59:59",
                    ],
                ],
                "log_type": "OUT",
                # Real check-ins only, not those permissions made.
                **real_filter(),
            },
            fields=["time", "shift", "shift_start", "shift_end"],
            order_by="time desc",
            limit_page_length=20,
        )

        for checkin in checkins:

            if (
                checkin.shift_end
                and checkin.shift_start
                and getdate(checkin.shift_start) == getdate(overtime_date)
            ):
                return checkin

        return None

    @staticmethod
    def get_first_check_in(employee, shift_start):
        """The employee's earliest IN of the shift that starts at shift_start. Found by the
        shift, not the day: a shift that starts just after midnight can have its IN on the
        day before."""

        return frappe.db.get_value(
            "Employee Checkin",
            {
                "employee": employee,
                "shift_start": shift_start,
                "log_type": "IN",
                **real_filter(),
            },
            "time",
            order_by="time asc",
        )

    @staticmethod
    def is_day_off(request, shift=None):
        """Whether a Weekly Off or Public Holiday request is on a holiday, by the list
        attendance goes by: the shift's, else the employee's. The employee chooses the
        type, so it alone does not make the day one; nor does a half holiday."""

        if request.overtime_type not in DAYS_OFF:
            return False

        date = getdate(request.overtime_date)
        holiday_list = (
            shift and frappe.get_cached_value("Shift Type", shift, "holiday_list")
        ) or get_holiday_list_for_employee(
            request.employee,
            raise_exception=False,
            as_on=date,
        )

        return is_holiday(holiday_list, date)

    @classmethod
    def get_day_off_note(cls, request):
        """Why a Weekly Off or Public Holiday request was not counted in full, or None."""

        if request.overtime_type not in DAYS_OFF:
            return None

        check_out = cls.get_actual_check_out(
            request.employee,
            getdate(request.overtime_date),
        )

        if not check_out:
            return _("No check-out of a shift was found on this day, so no hours were counted.")

        if not cls.is_day_off(request, check_out.shift):
            return _(
                "This day is not a holiday in the employee's Holiday List, so only the "
                "hours outside the shift were counted."
            )

        if not cls.get_first_check_in(
            request.employee,
            get_datetime(check_out.shift_start),
        ):
            return _(
                "No check-in of the shift was found on this day, so only the hours "
                "after the shift were counted."
            )

        return None

    @staticmethod
    def get_shift_end(employee, overtime_date):

        check_out = OvertimeCalculation.get_actual_check_out(
            employee,
            overtime_date,
        )

        if check_out:
            return get_datetime(check_out.shift_end)

        assignments = frappe.get_all(
            "Shift Assignment",
            filters={
                "employee": employee,
                "start_date": ["<=", overtime_date],
                "docstatus": 1,
            },
            or_filters=[
                ["end_date", ">=", overtime_date],
                ["end_date", "is", "not set"],
            ],
            fields=["shift_type"],
            order_by="start_date desc, creation desc",
            limit_page_length=1,
        )

        if assignments:
            shift = frappe.get_cached_doc(
                "Shift Type",
                assignments[0].shift_type,
            )
            shift_start = datetime.combine(
                getdate(overtime_date),
                get_time(shift.start_time),
            )
            shift_end = datetime.combine(
                getdate(overtime_date),
                get_time(shift.end_time),
            )
            if shift_end <= shift_start:
                shift_end += timedelta(days=1)
            return shift_end

        return None

    @classmethod
    def calculate_actual_hours(cls, request):
        """The request's hours worked outside the shift, before its start and after its end,
        within the employee's first IN and last OUT. Without an IN, only those after it.
        On a day off (is_day_off) there are no shift hours to leave out: all of them."""

        if (
            not request.overtime_date
            or not request.from_time
            or not request.to_time
        ):
            return 0

        start = get_datetime(
            f"{request.overtime_date} {request.from_time}"
        )

        end = get_datetime(
            f"{request.overtime_date} {request.to_time}"
        )

        if not start or not end:
            return 0

        if end < start:
            end = add_days(
                end,
                1
            )

        check_out = cls.get_actual_check_out(
            request.employee,
            getdate(request.overtime_date),
        )

        if not check_out:
            return 0

        shift_end = cls.get_shift_end(
            request.employee,
            getdate(request.overtime_date),
        )

        if shift_end:
            actual_end = get_datetime(check_out.time)
            overtime_start = max(start, shift_end)
            overtime_end = min(actual_end, end)
            hours = max(
                (overtime_end - overtime_start).total_seconds() / 3600,
                0,
            )

            shift_start = get_datetime(check_out.shift_start)
            check_in = cls.get_first_check_in(
                request.employee,
                shift_start,
            )

            if check_in and cls.is_day_off(request, check_out.shift):
                worked_start = max(start, get_datetime(check_in))
                hours = max(
                    (overtime_end - worked_start).total_seconds() / 3600,
                    0,
                )
            elif check_in:
                early_start = max(start, get_datetime(check_in))
                early_end = min(end, shift_start, actual_end)
                hours += max(
                    (early_end - early_start).total_seconds() / 3600,
                    0,
                )
        else:
            return 0

        return round(
            hours,
            2,
        )

    # =========================================================================
    # Calculate Request Amount
    # =========================================================================

    @staticmethod
    def apply_policy_limits_and_rounding(hours, policy):

        hours = max(flt(hours), 0)

        minimum = flt(policy.minimum_overtime)
        maximum = flt(policy.maximum_overtime)

        if minimum > 0 and hours < minimum:
            return 0

        if maximum > 0:
            hours = min(hours, maximum)

        if not policy.enable_rounding:
            return round(hours, 2)

        interval = flt(policy.rounding_interval)

        if interval <= 0:
            return round(hours, 2)

        units = hours / interval

        if policy.rounding_rule == "Round Up":
            units = ceil(units)
        elif policy.rounding_rule == "Round Down":
            units = floor(units)
        else:
            units = floor(units + 0.5)

        rounded_hours = round(units * interval, 2)

        if maximum > 0:
            rounded_hours = min(rounded_hours, maximum)

        return rounded_hours

    def calculate_request_amount(
        self,
        request,
        actual_hours,
    ):

        policy = frappe.get_cached_doc(
            "Overtime Policy",
            self.overtime_policy,
        )

        rules = []

        for rule in policy.overtime_policy_rule:

            if not rule.enabled:
                continue

            if (
                rule.overtime_type
                != request.overtime_type
            ):
                continue

            rules.append(rule)

        # Hours without a rule are not paid; get_details reports them.
        if not rules:
            return 0, 0, 0, 0

        rules.sort(
            key=lambda row: flt(
                row.from_hour
            )
        )

        actual_hours = self.apply_policy_limits_and_rounding(
            actual_hours,
            policy,
        )

        if actual_hours <= 0:
            return 0, 0, 0, 0

        hourly_rate = self.get_hourly_rate(
            request.employee,
            policy,
        )

        total_calculated_hours = 0
        total_amount = 0
        weighted_multiplier = 0

        for rule in rules:

            from_hour = flt(
                rule.from_hour
            )

            to_hour = flt(
                rule.to_hour
            )

            multiplier = flt(
                rule.multiplier
            )

            if to_hour <= from_hour:
                continue

            applicable_from = max(
                0,
                from_hour,
            )

            applicable_to = min(
                actual_hours,
                to_hour,
            )

            if applicable_to <= applicable_from:
                continue

            hours = (
                applicable_to
                - applicable_from
            )

            total_calculated_hours += (
                hours
            )

            total_amount += (
                hours
                * hourly_rate
                * multiplier
            )

            weighted_multiplier += (
                hours
                * multiplier
            )

        representative_multiplier = 0

        if total_calculated_hours:

            representative_multiplier = (
                weighted_multiplier
                / total_calculated_hours
            )

        return (
            round(
                total_calculated_hours,
                2,
            ),
            round(
                total_amount,
                2,
            ),
            round(
                representative_multiplier,
                4,
            ),
            round(
                hourly_rate,
                2,
            ),
        )

    # =========================================================================
    # Hourly Rate
    # =========================================================================

    def get_hourly_rate(
        self,
        employee,
        policy,
    ):

        basis = (
            policy.calculation_basis
        )

        if basis == "Fixed Hourly Rate":

            rate = flt(
                policy.fixed_hourly_rate
            )

            if rate <= 0:

                frappe.throw(
                    _(
                        "Fixed Hourly Rate must be greater than zero."
                    )
                )

            return rate

        salary, _issue = self.get_monthly_salary(
            employee,
            policy,
        )

        return (
            self.convert_monthly_to_hourly(
                salary
            )
        )

    def get_rate_issue(
        self,
        employee,
        policy,
    ):
        """Why the employee has no valid hourly rate, or None. Any of them needs a
        Salary Structure Assignment, as their Additional Salary does."""

        if policy.calculation_basis == "Fixed Hourly Rate":

            if self.get_salary_structure_assignment(employee):
                return None

            return self.get_missing_assignment_issue()

        return self.get_monthly_salary(
            employee,
            policy,
        )[1]

    def get_monthly_salary(
        self,
        employee,
        policy,
    ):
        """The salary the hourly rate comes from, and None; or 0, and what is missing
        in the employee's data. The basis is the policy's alone: another is never used
        in its place. What is wrong with the policy itself stops the calculation."""

        basis = policy.calculation_basis
        component = None

        if basis == "Salary Component":

            component = self.get_calculation_salary_component(
                policy
            )

        elif basis not in ("Basic Salary", "Gross Salary"):

            frappe.throw(
                _(
                    "Unsupported Calculation Basis: {0}"
                ).format(
                    frappe.bold(basis)
                )
            )

        assignment = self.get_salary_structure_assignment(
            employee
        )

        if not assignment:
            return 0, self.get_missing_assignment_issue()

        if basis == "Basic Salary":

            base = flt(assignment.base)

            if base > 0:
                return base, None

            return 0, _(
                "Base is not set in Salary Structure Assignment {0}. "
                "Make an assignment with the right Base."
            ).format(
                assignment.name
            )

        filters = {
            "parent": assignment.salary_structure,
            "parenttype": "Salary Structure",
            "parentfield": "earnings",
        }

        if basis == "Gross Salary":

            gross = sum(
                flt(amount)
                for amount in frappe.get_all(
                    "Salary Detail",
                    filters=filters,
                    pluck="amount",
                )
            )

            if gross > 0:
                return gross, None

            return 0, _(
                "The earnings in Salary Structure {0} have no fixed amounts. "
                "Set them there."
            ).format(
                assignment.salary_structure
            )

        rows = frappe.get_all(
            "Salary Detail",
            filters={
                **filters,
                "salary_component": component,
            },
            fields=["amount", "amount_based_on_formula"],
        )

        if not rows:
            return 0, _(
                "Salary Component {0} is not in the earnings of Salary Structure {1}. "
                "Add it there."
            ).format(
                component,
                assignment.salary_structure,
            )

        # Its amount is worked out on the salary slip, not here: the one saved with
        # the formula is not it.
        if any(row.amount_based_on_formula for row in rows):
            return 0, _(
                "Salary Component {0} is calculated by a formula in Salary Structure {1}, "
                "which overtime cannot use. Set a fixed amount there."
            ).format(
                component,
                assignment.salary_structure,
            )

        amount = flt(rows[0].amount)

        if amount <= 0:
            return 0, _(
                "Salary Component {0} has no amount in Salary Structure {1}. "
                "Set it there."
            ).format(
                component,
                assignment.salary_structure,
            )

        return amount, None

    def get_salary_structure_assignment(
        self,
        employee,
    ):

        return frappe.db.get_value(
            "Salary Structure Assignment",
            {
                "employee": employee,
                "docstatus": 1,
                "from_date": [
                    "<=",
                    self.to_date,
                ],
            },
            [
                "name",
                "salary_structure",
                "base",
            ],
            order_by="from_date desc",
            as_dict=True,
        )

    def get_missing_assignment_issue(self):

        return _(
            "No submitted Salary Structure Assignment starts on or before {0}. "
            "Make one for the employee."
        ).format(
            formatdate(self.to_date)
        )

    # =========================================================================
    # Calculation Salary Component
    # =========================================================================

    @staticmethod
    def get_calculation_salary_component(
        policy,
    ):

        component = getattr(
            policy,
            "calculation_salary_component",
            None,
        )

        if not component:

            component = getattr(
                policy,
                "salary_component",
                None,
            )

        if not component:

            frappe.throw(
                _(
                    "Calculation Salary Component is mandatory "
                    "when Calculation Basis is Salary Component."
                )
            )

        return component

    # =========================================================================
    # Monthly To Hourly
    # =========================================================================

    @staticmethod
    def convert_monthly_to_hourly(
        monthly_salary,
    ):

        if flt(monthly_salary) <= 0:
            return 0

        monthly_hours = 240

        return (
            flt(monthly_salary)
            / monthly_hours
        )

    # =========================================================================
    # Additional Salary Component
    # =========================================================================

    def get_salary_component(self):

        policy = frappe.get_cached_doc(
            "Overtime Policy",
            self.overtime_policy,
        )

        # Where the overtime is paid. The Calculation Salary Component is only what
        # the hourly rate comes from.
        if not policy.salary_component:
            frappe.throw(
                _(
                    "Please configure Salary Component in Overtime Policy before processing."
                )
            )

        return policy.salary_component

    # =========================================================================
    # Check Existing Additional Salaries
    # =========================================================================

    def get_existing_additional_salaries(
        self,
        employees=None,
    ):

        if self.is_new():
            return []

        if employees is None:

            employees = []

            for row in self.overtime_details or []:

                if row.employee:
                    employees.append(
                        row.employee
                    )

        employees = list(
            set(employees)
        )

        if not employees:
            return []

        return frappe.get_all(
            "Additional Salary",
            filters={
                "employee": [
                    "in",
                    employees,
                ],
                "ref_doctype": "Overtime Calculation",
                "ref_docname": self.name,
                "docstatus": ["!=", 2],
            },
            fields=[
                "name",
                "employee",
                "company",
                "salary_component",
                "amount",
                "payroll_date",
                "docstatus",
                "ref_doctype",
                "ref_docname",
            ],
            order_by="creation desc",
        )

    # =========================================================================
    # Validate Existing Additional Salaries
    # =========================================================================

    def validate_no_existing_additional_salaries(
        self,
        employees,
    ):

        if self.is_new():
            return

        employees = list(
            set(
                employee
                for employee in employees
                if employee
            )
        )

        if not employees:
            return

        existing = (
            self.get_existing_additional_salaries(
                employees
            )
        )

        if not existing:
            return

        existing_by_employee = {}

        for row in existing:

            existing_by_employee.setdefault(
                row.employee,
                []
            ).append(row)

        messages = []

        for employee, rows in (
            existing_by_employee.items()
        ):

            employee_name = (
                frappe.db.get_value(
                    "Employee",
                    employee,
                    "employee_name",
                )
                or employee
            )

            additional_names = ", ".join(
                row.name
                for row in rows
            )

            messages.append(
                _(
                    "Employee {0}: Additional Salary {1}"
                ).format(
                    frappe.bold(
                        employee_name
                    ),
                    frappe.bold(
                        additional_names
                    ),
                )
            )

        frappe.throw(
            _(
                "Additional Salary has already been created "
                "for this Overtime Calculation.<br><br>{0}"
            ).format(
                "<br>".join(messages)
            )
        )

    # =========================================================================
    # Get Connected Additional Salaries
    # =========================================================================

    def get_connected_additional_salaries(self):

        if self.is_new():
            return []

        return frappe.get_all(
            "Additional Salary",
            filters={
                "ref_doctype": "Overtime Calculation",
                "ref_docname": self.name,
                "docstatus": ["!=", 2],
            },
            fields=[
                "name",
                "employee",
                "company",
                "salary_component",
                "amount",
                "payroll_date",
                "docstatus",
                "creation",
            ],
            order_by="creation desc",
        )

    # =========================================================================
    # Get Connected Additional Salary Count
    # =========================================================================

    def get_additional_salary_count(self):

        if self.is_new():
            return 0

        return frappe.db.count(
            "Additional Salary",
            {
                "ref_doctype": "Overtime Calculation",
                "ref_docname": self.name,
                "docstatus": ["!=", 2],
            },
        )

    # =========================================================================
    # Summary
    # =========================================================================

    def update_summary(self):

        details = (
            self.get(
                self.DETAIL_TABLE
            )
            or []
        )

        employees = {
            row.employee
            for row in details
            if row.employee
        }

        requests = {
            row.overtime_request
            for row in details
            if row.overtime_request
        }

        self.total_employees = len(
            employees
        )

        self.total_requests = len(
            requests
        )

        self.total_requested_hours = round(
            sum(
                flt(
                    row.requested_hours
                )
                for row in details
            ),
            2,
        )

        self.total_actual_hours = round(
            sum(
                flt(
                    row.actual_hours
                )
                for row in details
            ),
            2,
        )

        self.total_calculated_hours = round(
            sum(
                flt(
                    row.calculated_hours
                )
                for row in details
            ),
            2,
        )

        self.total_overtime_amount = round(
            sum(
                flt(
                    row.overtime_amount
                )
                for row in details
            ),
            2,
        )

    # =========================================================================
    # Create Additional Salaries - Internal
    # =========================================================================

    def validate_can_create_salaries(
        self,
        status,
        for_update=False,
    ):
        """Checked for the summary, and again when the salaries are created."""

        if self.docstatus != 0:

            frappe.throw(
                _(
                    "Additional Salaries can only be created "
                    "before the calculation is submitted."
                )
            )

        if status != self.STATUS_CALCULATED or self.status != self.STATUS_CALCULATED:

            frappe.throw(
                _(
                    "Additional Salary can only be created "
                    "after calculation is completed."
                )
            )

        if not self.overtime_details:

            frappe.throw(
                _("There are no Overtime Details.")
            )

        self.validate_no_existing_additional_salaries(
            {
                row.employee
                for row in self.overtime_details
            }
        )
        self.validate()
        self.validate_details_are_current(for_update)

    def get_amounts_to_pay(self):
        """Each employee's Additional Salary."""

        amounts = {}

        for row in self.overtime_details:

            amount = flt(row.overtime_amount)

            if row.employee and not row.processed and amount > 0:
                amounts[row.employee] = amounts.get(row.employee, 0) + amount

        return {
            employee: round(amount, 2)
            for employee, amount in amounts.items()
        }

    def get_salary_summary(self):
        """What creating the salaries would do now, for HR to confirm: who is paid, and
        each request that is not, under one reason. Only read: creating them checks it
        all again."""

        self.check_permission("write")
        self.validate_can_create_salaries(self.status)

        titles = get_issue_titles()
        reasons = get_unpaid_reasons()
        blocked = {}
        unpaid = {}

        for row in self.overtime_details:

            issue_type = row.get("issue_type")

            if issue_type in BLOCKING_ISSUES:
                blocked.setdefault(issue_type, []).append(row)
                continue

            reason = get_unpaid_reason(row)

            if reason:
                unpaid.setdefault(reason, []).append(row)

        # Nothing is created for anyone while something blocks it.
        amounts = {} if blocked else self.get_amounts_to_pay()
        pending = self.get_pending_requests()

        return {
            "employees": len(amounts),
            "total": round(sum(amounts.values()), 2),
            "currency": frappe.get_cached_value(
                "Company",
                self.company,
                "default_currency",
            ),
            "blocked": [
                {
                    "title": titles[issue_type],
                    "requests": get_summary_rows(blocked[issue_type]),
                }
                for issue_type in BLOCKING_ISSUES
                if issue_type in blocked
            ],
            "unpaid": [
                {
                    "title": title,
                    "requests": get_summary_rows(unpaid[reason]),
                }
                for reason, title in reasons.items()
                if reason in unpaid
            ],
            "pending": [
                {
                    "request": request.name,
                    "employee": request.employee_name or request.employee,
                    "date": str(request.overtime_date),
                    "from_time": str(request.from_time),
                    "to_time": str(request.to_time),
                    "submitted": request.docstatus == 1,
                }
                for request in pending
            ],
            "next_step": (
                self.get_next_step()
                if unpaid or pending
                else None
            ),
        }

    def get_next_step(self):
        """How what is left is paid later: not by another calculation like this one,
        which the duplicate check refuses."""

        if self.apply_to == self.APPLY_EMPLOYEE:
            return _(
                "Resolve what you want to pay and Collect Overtime again before creating "
                "the salary: another calculation cannot be made for this employee and "
                "Payroll Period."
            )

        return _(
            "Once resolved, what is left is paid by a calculation for each employee "
            "(Apply To: Employee) in the same Payroll Period. What is paid now is not "
            "paid again."
        )

    def _create_additional_salaries(self):

        self.check_permission(
            "write"
        )

        # One at a time: a second click waits here, then finds it processed.
        status = frappe.db.get_value(
            "Overtime Calculation",
            self.name,
            "status",
            for_update=True,
        )

        self.reload()

        self.validate_can_create_salaries(
            status,
            for_update=True,
        )
        self.validate_no_blocking_issues()

        salary_component = (
            self.get_salary_component()
        )

        amounts = self.get_amounts_to_pay()

        if not amounts:

            frappe.throw(
                _("There is no overtime amount to pay.")
            )

        created = {}

        # =====================================================================
        # Create Additional Salary
        # =====================================================================

        for employee, amount in amounts.items():

            additional_salary = frappe.get_doc(
                {
                    "doctype": "Additional Salary",
                    "employee": employee,
                    "company": self.company,
                    "salary_component": salary_component,
                    "amount": amount,
                    "payroll_date": self.get_payroll_date(
                        employee
                    ),
                    "overwrite_salary_structure_amount": 0,

                    # ---------------------------------------------------------
                    # Connection
                    # ---------------------------------------------------------

                    "ref_doctype": "Overtime Calculation",
                    "ref_docname": self.name,
                }
            )

            additional_salary.insert(
                ignore_permissions=False
            )

            created[
                employee
            ] = additional_salary.name

        # =====================================================================
        # Mark Details As Processed
        # =====================================================================

        for row in self.overtime_details:

            if row.employee not in created:
                continue

            # Rows not paid (their issue says why) stay unprocessed, so another
            # calculation can still pay them.
            if row.processed or flt(row.overtime_amount) <= 0:
                continue

            row.processed = 1

            row.additional_salary = (
                created[row.employee]
            )

        self.status = (
            self.STATUS_PROCESSED
        )

        self.processed_by = (
            frappe.session.user
        )

        self.processed_on = (
            now_datetime()
        )

        self.save(
            ignore_permissions=False
        )

        frappe.db.commit()

        return list(
            created.values()
        )


# =============================================================================
# Helpers
# =============================================================================


def get_departments(department):
    """The department and the ones under it."""

    return [
        department,
        *get_descendants_of(
            "Department",
            department,
            ignore_permissions=True,
        ),
    ]


def policy_covers(policy, employee):
    """Whether the policy's Apply To includes the employee (their name, department and
    designation)."""

    if policy.apply_to == "Department":
        return employee.department in get_departments(policy.department)

    if policy.apply_to == "Designation":
        return employee.designation == policy.designation

    if policy.apply_to == "Employee Group":
        return bool(
            frappe.db.exists(
                "Employee Group Table",
                {
                    "parenttype": "Employee Group",
                    "parent": policy.employee_group,
                    "employee": employee.name,
                },
            )
        )

    if policy.apply_to == "Employee":
        return employee.name == policy.employee

    return True


def get_paid_requests(requests, for_update=False):
    """Those of these requests a calculation pays, with that calculation: processed, and
    its employee's Additional Salary not cancelled. Locked, they are read as they are
    now, after any calculation creating its salaries meanwhile."""

    if not requests:
        return {}

    values = {"requests": sorted(requests)}
    lock = "for update" if for_update else ""

    if for_update:
        frappe.db.sql(
            """select name from `tabOvertime Request`
            where name in %(requests)s order by name for update""",
            values,
        )

    return dict(
        frappe.db.sql(
            f"""select detail.overtime_request, detail.parent
            from `tabOvertime Calculation Detail` detail
            join `tabAdditional Salary` salary
                on salary.ref_doctype = 'Overtime Calculation'
                and salary.ref_docname = detail.parent
                and salary.employee = detail.employee
                and salary.docstatus < 2
            where detail.parenttype = 'Overtime Calculation'
            and detail.processed = 1
            and detail.overtime_amount > 0
            and detail.overtime_request in %(requests)s
            {lock}""",
            values,
        )
    )


def get_unpaid_reasons():
    """Why a request that blocks nothing is not paid, in the order they are shown."""

    return {
        ISSUE_OVERLAP: _("Overlapping requests"),
        ISSUE_SKIPPED: _("Employees skipped"),
        "Minimum": _("Below the policy's minimum, or rounded down to zero"),
        "No Hours": _("No actual hours"),
        ISSUE_NOTE: _("With a note"),
        "Multiplier": _("The policy's multiplier is zero"),
        "Zero": _("The amount is less than 0.01"),
    }


def get_unpaid_reason(row):
    """The row's one reason, or None when it is paid. What its issue says explains its
    hours, so it comes first."""

    if flt(row.overtime_amount) > 0:
        return None

    issue_type = row.get("issue_type")

    if issue_type in (ISSUE_OVERLAP, ISSUE_SKIPPED, ISSUE_NOTE):
        return issue_type

    if flt(row.actual_hours) <= 0:
        return "No Hours"

    if flt(row.calculated_hours) <= 0:
        return "Minimum"

    if flt(row.multiplier) <= 0:
        return "Multiplier"

    return "Zero"


def get_summary_rows(rows):

    return [
        {
            "request": row.overtime_request,
            "employee": row.employee_name or row.employee,
            "date": str(row.overtime_date),
            "from_time": str(row.from_time),
            "to_time": str(row.to_time),
            "hours": flt(row.actual_hours),
            "issue": row.get("issue") or "",
        }
        for row in rows
    ]


def get_approved_requests(requests, for_update=False):
    """The approved requests of these requests' employees around their dates, collected
    here or not, with their periods: {employee: rows}. Locked, they are read as they are
    now and stay so until the end."""

    if not requests:
        return {}

    dates = [getdate(request.overtime_date) for request in requests]
    lock = "for update" if for_update else ""
    by_employee = {}

    for row in frappe.db.sql(
        f"""select name, employee, overtime_date, from_time, to_time, docstatus
        from `tabOvertime Request`
        where employee in %(employees)s and status = %(status)s and docstatus < 2
        and from_time is not null and to_time is not null
        and overtime_date between %(from_date)s and %(to_date)s
        order by name {lock}""",
        {
            "employees": sorted({request.employee for request in requests}),
            "status": OvertimeCalculation.APPROVED_STATUS,
            # A request can run past midnight.
            "from_date": add_days(min(dates), -1),
            "to_date": add_days(max(dates), 1),
        },
        as_dict=True,
    ):
        row.period = get_request_period(row)
        by_employee.setdefault(row.employee, []).append(row)

    return by_employee


def get_overlapping_requests(requests):
    """Those of these requests approved for the same hours as others of their employee's,
    with the others' names."""

    return {
        name: [other["request"] for other in review["overlaps"]]
        for name, review in get_overlap_reviews(requests).items()
    }


def get_overlap_reviews(requests, for_update=False):
    """Those of these requests that overlap others, with each overlap and what rejecting
    the request would leave uncovered: its time that no other approved request covers.
    This is requested time, not hours worked. An overlap is full when the other request
    covers all of this one."""

    approved = get_approved_requests(requests, for_update)
    reviews = {}

    for request in requests:

        rows = approved.get(request.employee, [])
        period = next(
            (row.period for row in rows if row.name == request.name),
            None,
        )

        if not period:
            continue

        others = [
            row
            for row in rows
            if row.name != request.name
            and periods_overlap(period, row.period)
        ]

        if not others:
            continue

        overlaps = []

        for row in others:
            shared = (
                max(period[0], row.period[0]),
                min(period[1], row.period[1]),
            )
            overlaps.append(
                {
                    "request": row.name,
                    **format_period(row.period),
                    "overlap": format_period(shared),
                    "full": shared == period,
                }
            )

        uncovered = [
            format_period(part)
            for part in subtract_periods(
                period,
                [row.period for row in others],
            )
        ]

        reviews[request.name] = {
            **format_period(period),
            "overlaps": overlaps,
            "uncovered": uncovered,
            "uncovered_hours": round(
                sum(part["hours"] for part in uncovered),
                2,
            ),
        }

    return reviews


def subtract_periods(period, others):
    """The parts of the period that none of the others covers."""

    start, end = period
    parts = []

    for other_start, other_end in sorted(others):

        if other_start > start:
            parts.append((start, min(other_start, end)))

        start = max(start, other_end)

        if start >= end:
            return parts

    parts.append((start, end))

    return parts


def format_period(period):

    start, end = period

    return {
        "start": start.strftime("%Y-%m-%d %H:%M:%S"),
        "end": end.strftime("%Y-%m-%d %H:%M:%S"),
        "hours": round((end - start).total_seconds() / 3600, 2),
    }


def get_rows_to_compare(rows):
    """What the details pay, for validate_details_are_current."""

    return sorted(
        (
            row.overtime_request or "",
            row.employee or "",
            row.overtime_type or "",
            str(getdate(row.overtime_date)),
            row.salary_component or "",
            row.get("issue_type") or "",
            f"{flt(row.actual_hours):.2f}",
            f"{flt(row.calculated_hours):.2f}",
            f"{flt(row.overtime_amount):.2f}",
        )
        for row in rows
    )


def format_issues(rows):
    """A line for each employee and issue, with their requests."""

    requests = {}

    for row in rows:
        requests.setdefault(
            (row.employee_name or row.employee, row.get("issue") or ""),
            [],
        ).append(row.overtime_request)

    return "<ul>{0}</ul>".format(
        "".join(
            "<li>{0}: {1} ({2})</li>".format(
                escape_html(employee),
                escape_html(issue),
                escape_html(", ".join(names)),
            )
            for (employee, issue), names in requests.items()
        )
    )


def get_issue_titles():

    return {
        ISSUE_RATE: _(
            "Without a valid hourly rate. No salaries can be created until "
            "the employees' salary data is corrected:"
        ),
        ISSUE_POLICY: _(
            "Without a policy rule. No salaries can be created until it is added:"
        ),
        ISSUE_OVERLAP: _(
            "Overlapping requests, not paid until HR rejects the wrong one:"
        ),
        ISSUE_SKIPPED: _("Employees skipped, for HR to review:"),
        ISSUE_NOTE: _("To check:"),
    }


def format_pending(requests):
    """The requests awaiting approval (get_pending_requests), or nothing."""

    if not requests:
        return ""

    return "<br><br><b>{0}</b><ul>{1}</ul>".format(
        _("Awaiting approval, so not collected or paid:"),
        "".join(
            "<li>{0}: {1}, {2}, {3} - {4}{5}</li>".format(
                escape_html(request.name),
                escape_html(request.employee_name or request.employee),
                formatdate(request.overtime_date),
                format_time(request.from_time),
                format_time(request.to_time),
                " <b>({0})</b>".format(
                    _("Submitted: it can no longer be approved or rejected")
                )
                if request.docstatus == 1
                else "",
            )
            for request in requests
        ),
    )


def show_issues(rows, paid, pending=()):
    """After collecting: what is not simply paid, for HR to review."""

    parts = []

    for issue_type, title in get_issue_titles().items():

        issues = [
            row
            for row in rows
            if row.get("issue_type") == issue_type
        ]

        if issues:
            parts.append(
                f"<b>{title}</b>" + format_issues(issues)
            )

    if paid:
        parts.append(
            "<b>{0}</b><ul>{1}</ul>".format(
                _("Already paid by another calculation, so left out:"),
                "".join(
                    f"<li>{escape_html(request)}: {escape_html(calculation)}</li>"
                    for request, calculation in sorted(paid.items())
                ),
            )
        )

    if pending:
        parts.append(
            format_pending(pending).removeprefix("<br><br>")
        )

    if parts:
        frappe.msgprint(
            "".join(parts),
            title=_("Overtime to Review"),
            indicator="orange",
        )


# =============================================================================
# Review Overlapping Requests
# =============================================================================


@frappe.whitelist(methods=["GET"])
def get_overlaps_to_review(name):
    """The requests this calculation holds that still overlap others, for HR to choose
    the one to reject (get_overlap_reviews)."""

    doc = frappe.get_doc("Overtime Calculation", name)
    doc.check_permission("write")

    held = [
        row.overtime_request
        for row in doc.overtime_details
        if row.get("issue_type") == ISSUE_OVERLAP
    ]

    if not held:
        return []

    requests = frappe.get_all(
        "Overtime Request",
        filters={"name": ["in", held]},
        fields=[
            "name",
            "employee",
            "employee_name",
            "overtime_date",
            "docstatus",
        ],
        order_by="employee_name asc, overtime_date asc, from_time asc",
        limit_page_length=0,
    )
    reviews = get_overlap_reviews(requests)
    collected = {row.overtime_request for row in doc.overtime_details}

    for review in reviews.values():
        for other in review["overlaps"]:
            other["collected"] = other["request"] in collected

    return [
        {
            "request": request.name,
            "employee": request.employee,
            "employee_name": request.employee_name,
            "docstatus": request.docstatus,
            **reviews[request.name],
        }
        for request in requests
        if request.name in reviews
    ]


@frappe.whitelist(methods=["POST"])
def reject_overlapping_request(
    name,
    request,
    reason,
    uncovered=None,
    confirmed=0,
):
    """HR's review of requests approved for the same hours: reject the wrong one, which
    its approver no longer can. Only a request this calculation holds for an overlap
    that is still there, and not paid; a submitted one is cancelled. Collecting again
    then pays the other.

    When this leaves time that no other approved request covers, the user confirms it:
    uncovered is the [start, end] of each part they saw, which must still be so. The
    employee then requests that time themselves."""

    doc = frappe.get_doc("Overtime Calculation", name)
    doc.check_permission("write")

    reason = (reason or "").strip()

    if not reason:
        frappe.throw(_("Give the reason for rejecting the request."))

    if not any(
        row.overtime_request == request
        and row.get("issue_type") == ISSUE_OVERLAP
        for row in doc.overtime_details
    ):
        frappe.throw(_("This request is not held for an overlap in this calculation."))

    # Both of an overlap could otherwise be rejected at once, by two users: the second
    # waits here, and reads the requests as they are by then (for update).
    employee = frappe.db.get_value("Overtime Request", request, "employee")
    frappe.db.get_value("Employee", employee, "name", for_update=True)

    overtime_request = frappe.get_doc(
        "Overtime Request",
        request,
        for_update=True,
    )

    review = get_overlap_reviews(
        [overtime_request],
        for_update=True,
    ).get(request)

    if not review:
        frappe.throw(
            _("This request no longer overlaps another. Collect Overtime again.")
        )

    if get_paid_requests([request], for_update=True):
        frappe.throw(_("This request was already paid."))

    parts = [
        [part["start"], part["end"]]
        for part in review["uncovered"]
    ]

    if parts and not cint(confirmed):
        frappe.throw(
            _(
                "Rejecting this request leaves {0} hours that no other approved "
                "request covers. Confirm it first."
            ).format(
                review["uncovered_hours"]
            )
        )

    if parts != (frappe.parse_json(uncovered) or []):
        frappe.throw(
            _(
                "The time left uncovered changed since you reviewed it. "
                "Review the requests again."
            )
        )

    overtime_request.flags.ignore_permissions = True

    if overtime_request.docstatus == 1:
        overtime_request.add_comment("Comment", escape_html(reason))
        overtime_request.flags.ignore_links = True
        overtime_request.cancel()
    else:
        overtime_request.flags.hr_review = True
        # An old request may lack a field made mandatory since.
        overtime_request.flags.ignore_mandatory = True
        overtime_request.status = overtime_request.STATUS_REJECTED
        overtime_request.approval_remarks = reason
        overtime_request.save()

    return True


# =============================================================================
# Build Details
# =============================================================================

def clear_additional_salary_links(doc, method=None):

    if doc.ref_doctype != "Overtime Calculation" or not doc.ref_docname:
        return

    if not frappe.db.exists(
        "Overtime Calculation",
        doc.ref_docname,
    ):
        return

    frappe.db.set_value(
        "Overtime Calculation Detail",
        {
            "additional_salary": doc.name,
            "parent": doc.ref_docname,
            "parenttype": "Overtime Calculation",
        },
        "processed",
        0,
        update_modified=False,
    )

    frappe.db.set_value(
        "Overtime Calculation Detail",
        {
            "additional_salary": doc.name,
        },
        "additional_salary",
        None,
        update_modified=False,
    )

    remaining = frappe.db.count(
        "Additional Salary",
        {
            "ref_doctype": "Overtime Calculation",
            "ref_docname": doc.ref_docname,
            "name": ["!=", doc.name],
            "docstatus": ["!=", 2],
        },
    )

    parent = frappe.get_doc(
        "Overtime Calculation",
        doc.ref_docname,
    )

    if not remaining and parent.docstatus != 2:
        frappe.db.set_value(
            "Overtime Calculation",
            doc.ref_docname,
            {
                "status": OvertimeCalculation.STATUS_CALCULATED,
                "processed_by": None,
                "processed_on": None,
            },
            update_modified=False,
        )

@frappe.whitelist()
def build_details(name):

    if not name:

        frappe.throw(
            _("Overtime Calculation name is required.")
        )

    doc = frappe.get_doc(
        "Overtime Calculation",
        name,
    )

    doc.check_permission(
        "write"
    )

    if doc.docstatus == 1:

        frappe.throw(
            _(
                "Submitted Overtime Calculation "
                "cannot be recalculated."
            )
        )

    if doc.status in {
        OvertimeCalculation.STATUS_PROCESSED,
        OvertimeCalculation.STATUS_CANCELLED,
    }:

        frappe.throw(
            _(
                "Overtime Calculation with status {0} "
                "cannot be recalculated."
            ).format(
                frappe.bold(
                    doc.status
                )
            )
        )

    doc.validate()

    rows, paid = doc.get_details()
    pending = doc.get_pending_requests()

    if not rows:

        if paid:
            frappe.throw(
                _(
                    "Every approved request was already paid, "
                    "by Overtime Calculation {0}."
                ).format(
                    frappe.bold(
                        ", ".join(sorted(set(paid.values())))
                    )
                )
                + format_pending(pending)
            )

        frappe.throw(
            _(
                "No Approved Overtime Requests were found "
                "for the selected Employee / criteria "
                "and calculation period."
            )
            + format_pending(pending)
        )

    doc.set(
        OvertimeCalculation.DETAIL_TABLE,
        []
    )

    for row in rows:
        doc.append(
            OvertimeCalculation.DETAIL_TABLE,
            row,
        )

    # =========================================================================
    # Status
    # =========================================================================

    doc.status = (
        OvertimeCalculation.STATUS_CALCULATED
    )

    doc.update_summary()

    doc.save(
        ignore_permissions=True
    )

    frappe.db.commit()

    show_issues(
        doc.overtime_details,
        paid,
        pending,
    )

    return {
        "status": "success",
        "count": len(
            doc.overtime_details
        ),
        "name": doc.name,
        "employee": doc.employee,
        "total_employees": doc.total_employees,
        "total_requests": doc.total_requests,
        "total_requested_hours": doc.total_requested_hours,
        "total_actual_hours": doc.total_actual_hours,
        "total_calculated_hours": doc.total_calculated_hours,
        "total_overtime_amount": doc.total_overtime_amount,
    }


# =============================================================================
# Check Duplicate - Client Side
# =============================================================================

@frappe.whitelist()
def check_duplicate(
    name=None,
    company=None,
    payroll_period=None,
    apply_to=None,
    employee=None,
    employee_group=None,
    designation=None,
    department=None,
):

    frappe.has_permission(
        "Overtime Calculation",
        "read",
        throw=True,
    )

    if not company:
        return {
            "exists": False
        }

    if not payroll_period:
        return {
            "exists": False
        }

    if not apply_to:
        return {
            "exists": False
        }

    target_field_map = {
        OvertimeCalculation.APPLY_EMPLOYEE:
            "employee",

        OvertimeCalculation.APPLY_EMPLOYEE_GROUP:
            "employee_group",

        OvertimeCalculation.APPLY_DESIGNATION:
            "designation",

        OvertimeCalculation.APPLY_DEPARTMENT:
            "department",
    }

    target_field = (
        target_field_map.get(
            apply_to
        )
    )

    filters = {
        "company": company,
        "payroll_period": payroll_period,
        "apply_to": apply_to,
        "docstatus": ["!=", 2],
        "status": [
            "!=",
            OvertimeCalculation.STATUS_CANCELLED,
        ],
    }

    # -------------------------------------------------------------------------
    # Exclude Current Document
    # -------------------------------------------------------------------------

    if name:
        filters["name"] = [
            "!=",
            name,
        ]

    # -------------------------------------------------------------------------
    # All Employees
    # -------------------------------------------------------------------------

    if apply_to == OvertimeCalculation.APPLY_ALL:

        existing = frappe.get_all(
            "Overtime Calculation",
            filters=filters,
            fields=[
                "name",
                "status",
                "payroll_period",
            ],
            order_by="creation desc",
            limit_page_length=1,
        )

    # -------------------------------------------------------------------------
    # Specific Target
    # -------------------------------------------------------------------------

    elif target_field:

        target_value = locals().get(
            target_field
        )

        if not target_value:

            return {
                "exists": False
            }

        filters[target_field] = (
            target_value
        )

        existing = frappe.get_all(
            "Overtime Calculation",
            filters=filters,
            fields=[
                "name",
                "status",
                "payroll_period",
                target_field,
            ],
            order_by="creation desc",
            limit_page_length=1,
        )

    else:

        return {
            "exists": False
        }

    if not existing:

        return {
            "exists": False
        }

    row = existing[0]

    target_label = (
        frappe.get_meta(
            "Overtime Calculation"
        ).get_label(
            target_field
        )
        if target_field
        else apply_to
    )

    target_value = (
        row.get(target_field)
        if target_field
        else apply_to
    )

    message = _(
        "An Overtime Calculation already exists for "
        "Payroll Period {0} and {1} {2}.<br><br>"
        "Existing Overtime Calculation: {3}<br>"
        "Status: {4}"
    ).format(
        frappe.bold(
            payroll_period
        ),
        frappe.bold(
            target_label
        ),
        frappe.bold(
            target_value or apply_to
        ),
        frappe.bold(
            row.name
        ),
        frappe.bold(
            row.status
        ),
    )

    return {
        "exists": True,
        "name": row.name,
        "status": row.status,
        "message": message,
    }


# =============================================================================
# Get Additional Salaries
# =============================================================================

@frappe.whitelist()
def get_additional_salaries(name):

    if not name:

        frappe.throw(
            _("Overtime Calculation name is required.")
        )

    doc = frappe.get_doc(
        "Overtime Calculation",
        name,
    )

    doc.check_permission(
        "read"
    )

    salaries = (
        doc.get_connected_additional_salaries()
    )

    return {
        "count": len(salaries),
        "data": salaries,
    }


# =============================================================================
# Create Additional Salaries - PUBLIC WHITELISTED METHOD
# =============================================================================

@frappe.whitelist(methods=["GET"])
def get_salary_summary(name):
    """A GET, so nothing is saved."""

    return frappe.get_doc(
        "Overtime Calculation",
        name,
    ).get_salary_summary()


@frappe.whitelist()
def create_additional_salaries(name):

    if not name:

        frappe.throw(
            _("Overtime Calculation name is required.")
        )

    doc = frappe.get_doc(
        "Overtime Calculation",
        name,
    )

    doc.check_permission(
        "write"
    )

    created = (
        doc._create_additional_salaries()
    )

    return {
        "count": len(created),
        "names": created,
    }
app_name = "ms_hrms"
app_title = "Custom HR"
app_publisher = "Mohamed Sayed"
app_description = "it is app a custom Hrms"
app_email = "Mohameddbs53@gmail.com"
app_license = "mit"

# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
add_to_apps_screen = [
	{
		"name": "ms_hrms",
		"logo": "/assets/ms_hrms/images/ms_hrms-logo.svg",
		"title": "Custom HR",
		"route": "/desk/custom-hr",
		# Also decides who sees the "HR" desktop icon, which belongs to this app (hr_app).
		"has_permission": "hrms.hr.utils.check_app_permission",
	}
]

# The employee PWA at /hrms: ms_hrms' own build, served ahead of Frappe HR's, and the site's
# /favicon.ico (pwa.py).
page_renderer = ["ms_hrms.pwa.PWAPage", "ms_hrms.pwa.FaviconPage"]

after_migrate = [
	"ms_hrms.hr_app.after_migrate",
	"ms_hrms.shift_by_weekday.setup",
	"ms_hrms.custom_hrms.doctype.employee_evaluation.employee_evaluation.setup",
	"ms_hrms.request_history.setup",
	"ms_hrms.request_approvers.setup",
	"ms_hrms.request_duplicates.setup",
	"ms_hrms.attendance_watch.setup",
	"ms_hrms.web_push.setup",
	"ms_hrms.app_notifications.setup",
	"ms_hrms.advance_repayment.setup",
	"ms_hrms.checkin_guard.setup",
	"ms_hrms.hr_dashboard.setup",
	"ms_hrms.public_holiday_work.setup",
	"ms_hrms.sick_leave.setup",
	"ms_hrms.sales_incentive.setup",
]

# The desk's app switcher opens HR Setup for Frappe HR (hr_app).
boot_session = ["ms_hrms.hr_app.boot_session"]

# Employee requests: each employee sees their own and those of the employees they manage
# or approve (request_approvers).
permission_query_conditions = {
	"Permission Request": "ms_hrms.request_approvers.permission_request_condition",
	"Overtime Request": "ms_hrms.request_approvers.overtime_request_condition",
	"Leave Application": "ms_hrms.request_approvers.leave_application_condition",
	"Expense Claim": "ms_hrms.request_approvers.expense_claim_condition",
	"Shift Request": "ms_hrms.request_approvers.shift_request_condition",
	"Attendance Request": "ms_hrms.request_approvers.attendance_request_condition",
	"Employee Advance": "ms_hrms.request_approvers.employee_advance_condition",
	"Employee Evaluation": "ms_hrms.custom_hrms.doctype.employee_evaluation.employee_evaluation.get_permission_query_conditions",
}
has_permission = {
	"Permission Request": "ms_hrms.request_approvers.has_permission",
	"Overtime Request": "ms_hrms.request_approvers.has_permission",
	"Leave Application": "ms_hrms.request_approvers.has_permission",
	"Expense Claim": "ms_hrms.request_approvers.has_permission",
	"Shift Request": "ms_hrms.request_approvers.has_permission",
	"Attendance Request": "ms_hrms.request_approvers.has_permission",
	"Employee Advance": "ms_hrms.request_approvers.has_permission",
	"Employee Evaluation": "ms_hrms.custom_hrms.doctype.employee_evaluation.employee_evaluation.has_permission",
}

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/ms_hrms/css/ms_hrms.css"
# app_include_js = "/assets/ms_hrms/js/ms_hrms.js"

# include js, css files in header of web template
# web_include_css = "/assets/ms_hrms/css/ms_hrms.css"
# web_include_js = "/assets/ms_hrms/js/ms_hrms.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "ms_hrms/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
doctype_js = {
    "Attendance Penalty Processing": "custom_hrms/doctype/attendance_penalty_processing/attendance_penalty_processing.js",
    # Shifts by day of the week (shift_by_weekday).
    "Shift Assignment Tool": "public/js/shift_assignment_tool.js",
    # Repayment plans (advance_repayment).
    "Employee Advance": "public/js/employee_advance.js",
    # Resetting the phone an employee checks in from (checkin_guard).
    "Employee": "public/js/employee.js",
    # Monthly incentives filled from the target (sales_incentive).
    "Sales Person": "public/js/sales_person.js",
}
doctype_list_js = {"Employee Checkin": "public/js/employee_checkin_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "ms_hrms/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "ms_hrms.utils.jinja_methods",
# 	"filters": "ms_hrms.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "ms_hrms.install.before_install"
# after_install = "ms_hrms.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "ms_hrms.uninstall.before_uninstall"
# after_uninstall = "ms_hrms.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "ms_hrms.utils.before_app_install"
# after_app_install = "ms_hrms.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "ms_hrms.utils.before_app_uninstall"
# after_app_uninstall = "ms_hrms.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "ms_hrms.build.after_build"

fixtures = [
    {"doctype": "Custom Field", "filters": [
        ["dt", "in", ["Employee Checkin", "Department", "Employee"]],
        ["fieldname", "in", ["custom_permission_request", "custom_permission_approver", "custom_overtime_approver", "custom_biometric_import"]],
    ]},
]

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "ms_hrms.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# Document Events
# ---------------
# Hook on document methods and events

doc_events = {
	"Additional Salary": {
		"on_trash": [
			"ms_hrms.custom_hrms.doctype.overtime_calculation.overtime_calculation.clear_additional_salary_links",
			"ms_hrms.advance_repayment.on_additional_salary_trash",
		],
		# Advance installments (advance_repayment).
		"before_cancel": "ms_hrms.advance_repayment.ignore_schedule_links",
		"on_cancel": "ms_hrms.advance_repayment.on_additional_salary_cancel",
	},
	# The employee app's notifications (app_notifications), each pushed to the user's
	# devices (web_push).
	"PWA Notification": {
		"before_insert": "ms_hrms.app_notifications.rewrite_hrms_notification",
		"after_insert": "ms_hrms.web_push.on_notification",
	},
	"Permission Request": {
		"on_update": "ms_hrms.app_notifications.on_status_request_update",
		"on_cancel": "ms_hrms.app_notifications.on_request_cancel",
	},
	"Overtime Request": {
		"on_update": "ms_hrms.app_notifications.on_status_request_update",
		"on_cancel": "ms_hrms.app_notifications.on_request_cancel",
	},
	"Attendance Request": {
		"validate": "ms_hrms.request_duplicates.validate",
		"after_insert": "ms_hrms.app_notifications.on_request_insert",
		"on_submit": "ms_hrms.app_notifications.on_request_submit",
		"on_cancel": "ms_hrms.app_notifications.on_request_cancel",
	},
	"Employee Advance": {
		"onload": "ms_hrms.advance_repayment.onload",
		"after_insert": "ms_hrms.app_notifications.on_request_insert",
		"on_submit": "ms_hrms.app_notifications.on_request_submit",
		"on_cancel": "ms_hrms.app_notifications.on_request_cancel",
		# Repayment plans (advance_repayment).
		"before_update_after_submit": "ms_hrms.advance_repayment.validate_schedule",
		"on_update_after_submit": "ms_hrms.advance_repayment.on_schedule_update",
	},
	# The request's approver is set for the employee, not chosen (request_approvers).
	# Attendance with penalties changes only once they are cancelled (penalty_guard).
	"Attendance": {
		"before_cancel": "ms_hrms.penalty_guard.before_attendance_cancel",
		"before_change": "ms_hrms.penalty_guard.before_attendance_change",
	},
	"Leave Application": {
		"before_cancel": "ms_hrms.penalty_guard.before_leave_cancel",
		"before_validate": "ms_hrms.request_approvers.set_request_approver",
		# The same request twice (request_duplicates); Shift and Attendance Requests too.
		"validate": [
			"ms_hrms.request_duplicates.validate",
			# A sick leave with compensation tiers is taken in whole days (sick_leave).
			"ms_hrms.sick_leave.validate_leave_application",
		],
		"on_cancel": "ms_hrms.app_notifications.on_request_cancel",
	},
	# A sick leave's compensation tiers (sick_leave).
	"Leave Type": {"validate": "ms_hrms.sick_leave.validate_leave_type"},
	# Sales incentives by the target's achievement (sales_incentive).
	"Sales Person": {"validate": "ms_hrms.sales_incentive.validate_sales_person"},
	"Salary Component": {"validate": "ms_hrms.sales_incentive.validate_component"},
	"Payroll Entry": {"validate": "ms_hrms.sales_incentive.set_payroll_entry_month"},
	"Expense Claim": {
		"before_validate": "ms_hrms.request_approvers.set_request_approver",
		"on_submit": "ms_hrms.advance_repayment.on_expense_claim_submit",
		"on_cancel": [
			"ms_hrms.app_notifications.on_request_cancel",
			"ms_hrms.advance_repayment.on_expense_claim_cancel",
		],
	},
	"Shift Request": {
		"before_validate": "ms_hrms.request_approvers.set_request_approver",
		"validate": "ms_hrms.request_duplicates.validate",
		"on_cancel": "ms_hrms.app_notifications.on_request_cancel",
	},
	# The employee told their evaluation is ready (my_evaluations).
	"Employee Evaluation": {"on_submit": "ms_hrms.my_evaluations.on_submit"},
	# App check-ins at the site's time, from the employee's registered phone (checkin_guard).
	"Employee Checkin": {"before_insert": "ms_hrms.checkin_guard.before_insert"},
	# Advance installments go to payroll only for what was paid (advance_repayment).
	"Payment Entry": {
		"on_submit": "ms_hrms.advance_repayment.on_payment_submit",
		"on_cancel": "ms_hrms.advance_repayment.on_payment_cancel",
	},
	"Journal Entry": {
		"on_submit": "ms_hrms.advance_repayment.on_payment_submit",
		"on_cancel": "ms_hrms.advance_repayment.on_payment_cancel",
	},
	"Salary Slip": {
		# Public Holiday Working Days, before the components are calculated.
		"before_validate": [
			"ms_hrms.public_holiday_work.set_public_holiday_days",
			# Sick leave deduction days, by the leave type's compensation tiers (sick_leave).
			"ms_hrms.sick_leave.set_sick_leave",
			# The month's sales incentive, by the target's achievement (sales_incentive).
			"ms_hrms.sales_incentive.set_sales_incentive",
		],
		# A month's sales incentive is paid once (sales_incentive).
		"before_submit": "ms_hrms.sales_incentive.check_paid_once",
		"on_submit": [
			"ms_hrms.app_notifications.on_salary_slip_submit",
			"ms_hrms.advance_repayment.on_salary_slip_submit",
		],
		"before_cancel": "ms_hrms.advance_repayment.ignore_schedule_links",
		"on_cancel": "ms_hrms.advance_repayment.on_salary_slip_cancel",
	},
}
ignore_links_on_delete = ["Overtime Calculation Detail", "Attendance Penalty Detail", "Employee Advance Repayment"]
# An Attendance Penalty Processing is cancelled on its own, not along with an attendance.
auto_cancel_exempted_doctypes = ["Additional Salary", "Attendance Penalty Processing"]
# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# Every five minutes: tell HR, and managers of their teams, who has not checked in since
# their shift started (attendance_watch), remind those employees, remind those who have not
# checked out after their shift ended, and once a day at HR Settings' time send the
# occasions (app_notifications).
scheduler_events = {
	"cron": {
		"*/5 * * * *": [
			"ms_hrms.attendance_watch.notify_not_checked_in",
			"ms_hrms.app_notifications.remind_check_in",
			"ms_hrms.app_notifications.remind_check_out",
			"ms_hrms.app_notifications.send_occasions",
		],
	},
	# Advance installments of the month, to payroll.
	"daily": ["ms_hrms.advance_repayment.send_due"],
}

# scheduler_events = {
# 	"all": [
# 		"ms_hrms.tasks.all"
# 	],
# 	"daily": [
# 		"ms_hrms.tasks.daily"
# 	],
# 	"hourly": [
# 		"ms_hrms.tasks.hourly"
# 	],
# 	"weekly": [
# 		"ms_hrms.tasks.weekly"
# 	],
# 	"monthly": [
# 		"ms_hrms.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "ms_hrms.install.before_tests"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "ms_hrms.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
override_whitelisted_methods = {
	# Half days with penalties are not updated (penalty_guard).
	"hrms.hr.doctype.employee_attendance_tool.employee_attendance_tool.mark_employee_attendance": "ms_hrms.penalty_guard.mark_employee_attendance",
}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "ms_hrms.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["ms_hrms.utils.before_request"]
# after_request = ["ms_hrms.utils.after_request"]

# Job Events
# ----------
# before_job = ["ms_hrms.utils.before_job"]
# after_job = ["ms_hrms.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"ms_hrms.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []

# Shift Assignment Tool assigns shifts by day of the week as well (shift_by_weekday).
override_doctype_class = {
    "Shift Assignment Tool": "ms_hrms.shift_by_weekday.WeekdayShiftAssignmentTool",
    # The location is asked of an employee checking themselves in only (checkin_guard).
    "Employee Checkin": "ms_hrms.checkin_guard.EmployeeCheckin",
    # Attendance from check-ins with the day's approved permissions (shift_attendance).
    "Shift Type": "ms_hrms.shift_attendance.PermissionAwareShiftType",
}

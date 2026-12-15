"""Sales incentives by the achievement of a sales person's monthly target.

- Sales Person: the yearly targets of ERPNext (Targets, with a Monthly Distribution for the
  seasons), and the incentive: one value for every month, or a value for each month (which
  can be filled as a percentage of each month's target). A group sales person's incentive is
  on their own sales, theirs and their whole team's, or their team's only; the target is
  theirs.
- Salary Component > Sales Incentive by Target Achievement: the part of the incentive paid,
  by tiers of achievement or as the achievement itself, at most 100%. Its formula is set:
  custom_incentive_value * custom_incentive_payout_percent / 100.
- Salary Slip > Sales Incentive: the incentive month (the Payroll Entry's, or the month the
  period ends in), the employee's sales person, the month's target, the achieved sales (the
  submitted sales invoices of the month, paid or not, less returns, without taxes, by the
  sales person's share in each), the achievement, the incentive and the part paid, set
  before the components are calculated. A month's incentive is paid once.

Frappe HR evaluates the formulas on the Salary Structure Assignment too, with no slip: the
assignment carries the fields, hidden and 0.
"""

import frappe
from frappe import _
from frappe.query_builder.functions import Sum
from frappe.utils import add_months, flt, get_first_day, get_last_day, getdate

# Monthly Distribution's months, in English whatever the server's locale.
MONTH_NAMES = (
	"January", "February", "March", "April", "May", "June",
	"July", "August", "September", "October", "November", "December",
)  # fmt: skip
# Sales Person
AMOUNT_TYPE = "custom_incentive_amount_type"
FIXED, MONTHLY = "Fixed", "Monthly"
MONTHLY_INCENTIVE = "custom_monthly_incentive"
PERCENT_OF_TARGET = "custom_incentive_percent_of_target"
MONTHS = "custom_incentive_months"
BASED_ON = "custom_incentive_based_on"
OWN, OWN_AND_TEAM, TEAM = "Own Sales", "Own and Team Sales", "Team Sales Only"
# Salary Component
FLAG = "custom_sales_incentive"
METHOD = "custom_incentive_method"
TIERS_METHOD, ACHIEVEMENT_METHOD = "Tiers", "Achievement Percentage"
TIERS = "custom_incentive_tiers"
FORMULA = "custom_incentive_value * custom_incentive_payout_percent / 100"
# Salary Slip and Payroll Entry
MONTH = "custom_incentive_month"
SALES_PERSON = "custom_sales_person"
TARGET = "custom_sales_target"
ACHIEVED = "custom_sales_achieved"
ACHIEVEMENT = "custom_achievement_percent"
VALUE = "custom_incentive_value"
PAYOUT = "custom_incentive_payout_percent"
BASIS = "custom_incentive_basis"


def setup():
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	slip = frappe.get_meta("Salary Slip")
	# After the other sections of the Payment Days tab, where the slip has them.
	anchor = next(
		field
		for field in ("custom_sick_leave_note", "custom_public_holiday_days", "payment_days")
		if field == "payment_days" or slip.has_field(field)
	)
	group = "eval:doc.is_group"
	monthly = f"eval:doc.{AMOUNT_TYPE}=='{MONTHLY}'"
	ro = {"read_only": 1}
	create_custom_fields(
		{
			"Sales Person": [
				{
					"fieldname": "custom_incentive_section",
					"fieldtype": "Section Break",
					"label": "Sales Incentive",
					"insert_after": "targets",
				},
				{
					"fieldname": AMOUNT_TYPE,
					"fieldtype": "Select",
					"label": "Incentive Value",
					"options": f"{FIXED}\n{MONTHLY}",
					"default": FIXED,
					"insert_after": "custom_incentive_section",
					"description": "Fixed: the same incentive every month. Monthly: an incentive for each month.",
				},
				{
					"fieldname": MONTHLY_INCENTIVE,
					"fieldtype": "Currency",
					"label": "Monthly Incentive",
					"non_negative": 1,
					"depends_on": f"eval:doc.{AMOUNT_TYPE}!='{MONTHLY}'",
					"insert_after": AMOUNT_TYPE,
					"description": "Paid in full on achieving the month's target; the Salary Component says what part of it "
					"a lower achievement is paid.",
				},
				{
					"fieldname": BASED_ON,
					"fieldtype": "Select",
					"label": "Incentive Based On",
					"options": f"{OWN}\n{OWN_AND_TEAM}\n{TEAM}",
					"default": OWN,
					"depends_on": group,
					"insert_after": MONTHLY_INCENTIVE,
					"description": "The sales the target of this group sales person is measured by: their own, theirs and "
					"all the team's under them, or the team's only.",
				},
				{"fieldname": "custom_incentive_column", "fieldtype": "Column Break", "insert_after": BASED_ON},
				{
					"fieldname": PERCENT_OF_TARGET,
					"fieldtype": "Percent",
					"label": "Incentive as % of the Target",
					"depends_on": monthly,
					"insert_after": "custom_incentive_column",
					"description": "Fills each month's incentive as this percentage of the month's target.",
				},
				{
					"fieldname": "custom_fill_incentives",
					"fieldtype": "Button",
					"label": "Fill Incentives from the Target",
					"depends_on": monthly,
					"insert_after": PERCENT_OF_TARGET,
				},
				{
					"fieldname": "custom_incentive_months_section",
					"fieldtype": "Section Break",
					"depends_on": monthly,
					"insert_after": "custom_fill_incentives",
				},
				{
					"fieldname": MONTHS,
					"fieldtype": "Table",
					"label": "Monthly Incentives",
					"options": "Sales Incentive Month",
					"depends_on": monthly,
					"insert_after": "custom_incentive_months_section",
				},
			],
			"Salary Component": [
				{
					# A tab after Condition & Formula: a section there would be put at the form's end.
					"fieldname": "custom_sales_incentive_tab",
					"fieldtype": "Tab Break",
					"label": "Sales Incentive",
					"depends_on": "eval:doc.type=='Earning'",
					"insert_after": "help",
				},
				{
					"fieldname": FLAG,
					"fieldtype": "Check",
					"label": "Sales Incentive by Target Achievement",
					"insert_after": "custom_sales_incentive_tab",
					"description": "The incentive of the employee's Sales Person, paid by the achievement of the month's "
					"target on the salary slip. The formula is set.",
				},
				{
					"fieldname": METHOD,
					"fieldtype": "Select",
					"label": "Incentive Paid By",
					"options": f"{TIERS_METHOD}\n{ACHIEVEMENT_METHOD}",
					"default": TIERS_METHOD,
					"depends_on": f"eval:doc.{FLAG}",
					"insert_after": FLAG,
					"description": "Tiers: the part set for the tier the achievement is in. Achievement Percentage: the "
					"achievement itself, at most 100%.",
				},
				{
					"fieldname": TIERS,
					"fieldtype": "Table",
					"label": "Incentive Tiers",
					"options": "Sales Incentive Tier",
					"depends_on": f"eval:doc.{FLAG} && doc.{METHOD}=='{TIERS_METHOD}'",
					"insert_after": METHOD,
				},
			],
			"Payroll Entry": [
				{
					"fieldname": MONTH,
					"fieldtype": "Date",
					"label": "Incentive Month",
					"insert_after": "end_date",
					"description": "The month whose sales incentives the salary slips pay (any day of it). By default the "
					"month the period ends in.",
				}
			],
			"Salary Slip": [
				{
					"fieldname": "custom_sales_incentive_section",
					"fieldtype": "Section Break",
					"label": "Sales Incentive",
					"depends_on": f"eval:doc.{SALES_PERSON}",
					"insert_after": anchor,
				},
				{
					"fieldname": MONTH,
					"fieldtype": "Date",
					"label": "Incentive Month",
					"insert_after": "custom_sales_incentive_section",
					"description": "The month whose sales incentive is paid (any day of it): the Payroll Entry's, or the "
					"month the period ends in.",
				},
				{
					"fieldname": SALES_PERSON,
					"fieldtype": "Link",
					"label": "Sales Person",
					"options": "Sales Person",
					"insert_after": MONTH,
					**ro,
				},
				{"fieldname": BASIS, "fieldtype": "Data", "label": "Incentive Based On", "insert_after": SALES_PERSON, **ro},
				{"fieldname": VALUE, "fieldtype": "Currency", "label": "Incentive", "insert_after": BASIS, **ro},
				{"fieldname": "custom_sales_incentive_column", "fieldtype": "Column Break", "insert_after": VALUE},
				{"fieldname": TARGET, "fieldtype": "Currency", "label": "Sales Target", "insert_after": "custom_sales_incentive_column", **ro},
				{"fieldname": ACHIEVED, "fieldtype": "Currency", "label": "Achieved Sales", "insert_after": TARGET, **ro},
				{"fieldname": ACHIEVEMENT, "fieldtype": "Percent", "label": "Target Achievement", "insert_after": ACHIEVED, **ro},
				{"fieldname": PAYOUT, "fieldtype": "Percent", "label": "Incentive Paid (%)", "insert_after": ACHIEVEMENT, **ro},
			],
			"Salary Structure Assignment": [
				{"fieldname": VALUE, "fieldtype": "Currency", "label": "Incentive", "hidden": 1, "insert_after": "base", **ro},
				{"fieldname": PAYOUT, "fieldtype": "Percent", "label": "Incentive Paid (%)", "hidden": 1, "insert_after": VALUE, **ro},
			],
		},
		update=True,
	)


# Sales Person


def validate_sales_person(doc, method=None):
	seen = set()
	for row in doc.get(MONTHS) or []:
		row.month = get_first_day(row.month)
		if row.month in seen:
			frappe.throw(_("Row {0}: {1} is in the monthly incentives twice.").format(row.idx, month_label(row.month)))
		seen.add(row.month)
	doc.set(MONTHS, sorted(doc.get(MONTHS) or [], key=lambda row: getdate(row.month)))
	for index, row in enumerate(doc.get(MONTHS) or [], 1):
		row.idx = index
	if not doc.is_group:
		doc.set(BASED_ON, OWN)


@frappe.whitelist()
def get_incentives_from_target(sales_person: str, percent: float) -> list[dict]:
	"""Each month of the sales person's target years, its incentive as a percentage of its
	target."""
	frappe.has_permission("Sales Person", "read", sales_person, throw=True)
	percent = flt(percent)
	if percent <= 0:
		frappe.throw(_("Set the incentive as a percentage of the target."))
	years = {row.fiscal_year for row in get_target_rows(sales_person) if row.fiscal_year}
	if not years:
		frappe.throw(_("Set the targets of the sales person first, and save."))
	rows = []
	for year in sorted(years):
		start, end = frappe.db.get_value("Fiscal Year", year, ["year_start_date", "year_end_date"])
		month = get_first_day(start)
		while month <= getdate(end):
			target = get_monthly_target(sales_person, month, year).target
			rows.append({"month": month, "target": target, "incentive": flt(target * percent / 100, 2)})
			month = add_months(month, 1)
	return rows


# Salary Component


def validate_component(doc, method=None):
	if not doc.get(FLAG):
		return
	if doc.type != "Earning":
		frappe.throw(_("A sales incentive is an earning."))
	doc.amount_based_on_formula = 1
	# Frappe HR puts back the formula as it was given after saving (_formula): this one.
	doc.formula = doc._formula = FORMULA
	doc.depends_on_payment_days = 0
	doc.remove_if_zero_valued = 1
	if doc.get(METHOD) != TIERS_METHOD:
		return
	tiers = sorted(doc.get(TIERS) or [], key=lambda row: flt(row.from_percent))
	if not tiers:
		frappe.throw(_("Set the incentive tiers."))
	seen = set()
	for row in tiers:
		if flt(row.from_percent) in seen:
			frappe.throw(_("Row {0}: another tier starts from {1}%.").format(row.idx, flt(row.from_percent)))
		seen.add(flt(row.from_percent))
		if not 0 <= flt(row.payout_percent) <= 100:
			frappe.throw(_("Row {0}: the incentive paid is between 0% and 100%.").format(row.idx))
	for index, row in enumerate(tiers, 1):
		row.idx = index
	doc.set(TIERS, tiers)


def get_payout(component, achievement):
	"""The part of the incentive paid for an achievement, by the component."""
	achievement = flt(achievement)
	if component.get(METHOD) == ACHIEVEMENT_METHOD:
		return min(max(achievement, 0), 100)
	payout = 0
	for row in sorted(component.get(TIERS) or [], key=lambda row: flt(row.from_percent)):
		if achievement >= flt(row.from_percent):
			payout = flt(row.payout_percent)
	return payout


# Payroll Entry and Salary Slip


def set_payroll_entry_month(doc, method=None):
	if doc.meta.has_field(MONTH):
		doc.set(MONTH, get_first_day(doc.get(MONTH) or doc.end_date or doc.posting_date))


def set_sales_incentive(doc, method=None):
	"""Salary Slip before_validate: before the components are calculated."""
	if not doc.meta.has_field(VALUE) or not doc.employee or not doc.end_date:
		return
	sales_person = get_sales_person(doc.employee)
	month = doc.get(MONTH) or (doc.payroll_entry and frappe.db.get_value("Payroll Entry", doc.payroll_entry, MONTH)) or doc.end_date
	doc.set(MONTH, get_first_day(month))
	values = {SALES_PERSON: None, BASIS: None, TARGET: 0, ACHIEVED: 0, ACHIEVEMENT: 0, VALUE: 0, PAYOUT: 0}
	if sales_person:
		values.update(get_incentive(sales_person, doc.get(MONTH), doc.company, incentive_component(doc)))
	doc.update(values)


def get_incentive(sales_person, month, company=None, component=None):
	month = get_first_day(month)
	based_on = get_based_on(sales_person)
	target = get_monthly_target(sales_person, month, company=company)
	achieved = get_achieved(sales_person, month, based_on, target.item_groups, company)
	achievement = flt(achieved / target.target * 100, 2) if target.target else 0
	return {
		SALES_PERSON: sales_person,
		BASIS: _(based_on),
		TARGET: flt(target.target, 2),
		ACHIEVED: flt(achieved, 2),
		ACHIEVEMENT: achievement,
		VALUE: get_incentive_value(sales_person, month),
		PAYOUT: get_payout(component, achievement) if component else 0,
	}


def check_paid_once(doc, method=None):
	"""Salary Slip before_submit: a month's sales incentive is paid in one slip."""
	if not doc.meta.has_field(VALUE) or not paid(doc):
		return
	for other in frappe.get_all(
		"Salary Slip",
		filters={"employee": doc.employee, "docstatus": 1, MONTH: doc.get(MONTH), "name": ["!=", doc.name]},
		fields=["name", VALUE, PAYOUT],
	):
		if paid(other):
			frappe.throw(
				_("The sales incentive of {0} was paid in {1} already. Choose another Incentive Month.").format(
					month_label(doc.get(MONTH)), other.name
				)
			)


def paid(slip):
	return flt(slip.get(VALUE)) * flt(slip.get(PAYOUT)) > 0


def incentive_component(doc):
	"""The sales incentive component of the employee's salary structure at the period's end."""
	structure = doc.salary_structure or frappe.db.get_value(
		"Salary Structure Assignment",
		{"employee": doc.employee, "docstatus": 1, "from_date": ["<=", doc.end_date]},
		"salary_structure",
		order_by="from_date desc",
	)
	if not structure:
		return None
	for row in frappe.get_all(
		"Salary Detail",
		filters={"parenttype": "Salary Structure", "parent": structure, "parentfield": "earnings"},
		fields=["salary_component"],
		order_by="idx",
	):
		if frappe.get_cached_value("Salary Component", row.salary_component, FLAG):
			return frappe.get_cached_doc("Salary Component", row.salary_component)
	return None


# Targets and sales


def get_sales_person(employee):
	names = frappe.get_all("Sales Person", filters={"employee": employee, "enabled": 1}, pluck="name")
	if len(names) > 1:
		frappe.throw(
			_("Employee {0} is the employee of the sales persons {1}: only one may be theirs for the sales incentive.").format(
				employee, ", ".join(names)
			)
		)
	return names[0] if names else None


def get_based_on(sales_person):
	if not frappe.db.get_value("Sales Person", sales_person, "is_group"):
		return OWN
	return frappe.db.get_value("Sales Person", sales_person, BASED_ON) or OWN


def get_target_rows(sales_person, fiscal_year=None):
	filters = {"parenttype": "Sales Person", "parent": sales_person, "parentfield": "targets"}
	if fiscal_year:
		filters["fiscal_year"] = fiscal_year
	return frappe.get_all("Target Detail", filters=filters, fields=["fiscal_year", "item_group", "target_amount", "distribution_id"])


def get_monthly_target(sales_person, month, fiscal_year=None, company=None):
	"""The month's part of the yearly target: by the row's Monthly Distribution, or a twelfth.
	Its item groups: those the target is on (none: all)."""
	month = get_first_day(month)
	if not fiscal_year:
		from erpnext.accounts.utils import get_fiscal_year

		fiscal_year = get_fiscal_year(month, company=company, raise_on_missing=False)
		fiscal_year = fiscal_year[0] if fiscal_year else None
	result = frappe._dict(target=0, item_groups=[])
	if not fiscal_year:
		return result
	rows = get_target_rows(sales_person, fiscal_year)
	name = MONTH_NAMES[month.month - 1]
	for row in rows:
		percent = 100 / 12
		if row.distribution_id:
			percent = flt(
				frappe.db.get_value(
					"Monthly Distribution Percentage",
					{"parent": row.distribution_id, "parenttype": "Monthly Distribution", "month": name},
					"percentage_allocation",
				)
			)
		result.target += flt(row.target_amount) * percent / 100
	result.target = flt(result.target, 2)
	if rows and all(row.item_group for row in rows):
		result.item_groups = sorted({row.item_group for row in rows})
	return result


def get_sales_persons(sales_person, based_on):
	if based_on == OWN:
		return [sales_person]
	lft, rgt = frappe.db.get_value("Sales Person", sales_person, ["lft", "rgt"])
	names = frappe.get_all("Sales Person", filters={"lft": [">=", lft], "rgt": ["<=", rgt]}, pluck="name")
	if based_on == TEAM:
		names = [name for name in names if name != sales_person]
	return names


def get_achieved(sales_person, month, based_on=OWN, item_groups=None, company=None):
	"""The submitted sales invoices of the month (paid or not; returns less), without taxes,
	by the sales persons' shares in them."""
	persons = get_sales_persons(sales_person, based_on)
	if not persons:
		return 0
	invoice = frappe.qb.DocType("Sales Invoice")
	item = frappe.qb.DocType("Sales Invoice Item")
	team = frappe.qb.DocType("Sales Team")
	query = (
		frappe.qb.from_(invoice)
		.join(item)
		.on(item.parent == invoice.name)
		.join(team)
		.on((team.parent == invoice.name) & (team.parenttype == "Sales Invoice"))
		.select(Sum(item.base_net_amount * team.allocated_percentage / 100))
		.where(invoice.docstatus == 1)
		.where(invoice.posting_date[get_first_day(month) : get_last_day(month)])
		.where(team.sales_person.isin(persons))
	)
	if company:
		query = query.where(invoice.company == company)
	if item_groups:
		query = query.where(item.item_group.isin(get_item_groups(item_groups)))
	return flt(query.run()[0][0])


def get_item_groups(item_groups):
	"""The groups and all under them."""
	names = set()
	for group in item_groups:
		lft, rgt = frappe.db.get_value("Item Group", group, ["lft", "rgt"])
		names.update(frappe.get_all("Item Group", filters={"lft": [">=", lft], "rgt": ["<=", rgt]}, pluck="name"))
	return sorted(names)


def get_incentive_value(sales_person, month):
	amount_type, fixed = frappe.db.get_value("Sales Person", sales_person, [AMOUNT_TYPE, MONTHLY_INCENTIVE])
	if amount_type != MONTHLY:
		return flt(fixed)
	return flt(
		frappe.db.get_value(
			"Sales Incentive Month",
			{"parenttype": "Sales Person", "parent": sales_person, "parentfield": MONTHS, "month": get_first_day(month)},
			"incentive",
		)
	)


def month_label(value):
	from ms_hrms.advance_repayment import month_label as label

	return label(value)

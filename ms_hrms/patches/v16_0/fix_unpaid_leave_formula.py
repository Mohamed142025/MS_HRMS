"""The unpaid-leave deduction ("اجازات غير مدفوعة الاجر") took a day's pay times the absent
days divided by 30 for each day of leave without pay: one day of such leave on a pay of
15,000 came to 33.33, not 500, and nothing when the employee had no absent day. It is a
day's pay (the month's fixed pay over 30) for each day of leave without pay.

Only the formula exactly as it was set up is replaced, on the component and on salary
structures; one changed since is left as it is, and a site without this component is
left alone. Salary slips keep what they were made
with: one made with the old formula has to be made again.
"""

import frappe

COMPONENT = "اجازات غير مدفوعة الاجر"
OLD = "((BSS + AS1 + AS2 + AS3 + AS4 + AS5 + AS6 + AS7) / (30) * (2) * absent_days / 30) * leave_without_pay"
NEW = "(BSS + AS1 + AS2 + AS3 + AS4 + AS5 + AS6 + AS7) / (30) * leave_without_pay"


def execute():
	if not frappe.db.exists("Salary Component", COMPONENT):
		return
	if (frappe.db.get_value("Salary Component", COMPONENT, "formula") or "").strip() == OLD:
		frappe.db.set_value("Salary Component", COMPONENT, "formula", NEW, update_modified=False)

	for row in frappe.get_all(
		"Salary Detail",
		filters={"parenttype": "Salary Structure", "salary_component": COMPONENT},
		fields=["name", "formula"],
	):
		if (row.formula or "").strip() == OLD:
			frappe.db.set_value("Salary Detail", row.name, "formula", NEW, update_modified=False)

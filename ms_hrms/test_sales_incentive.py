"""Sales incentives by the monthly target's achievement, on sales invoices, sales persons and
item groups written straight to the tables (no ledger) and rolled back. November 2026: a
yearly target of 120,000 is 10,000 a month, or 24,000 with 20% of it in November."""

import frappe
from frappe.utils import getdate

from ms_hrms import sales_incentive as si
from ms_hrms.custom_hrms.doctype.attendance_penalty_processing.test_attendance_penalty_processing import (
	TO,
	AttendancePenaltyTestCase,
)

MONTH = "2026-11-01"
TIERS = [
	{"from_percent": 0, "payout_percent": 0},
	{"from_percent": 51, "payout_percent": 50},
	{"from_percent": 71, "payout_percent": 75},
	{"from_percent": 100, "payout_percent": 100},
]


class UnitTestSalesIncentive(AttendancePenaltyTestCase):
	def make_master_data(self):
		super().make_master_data()
		from erpnext.accounts.utils import get_fiscal_year

		self.fiscal_year = get_fiscal_year(MONTH)[0]
		self.employee = self.add_employee()
		self.next_lft = self.first_lft = (frappe.db.sql("select max(rgt) from `tabSales Person`")[0][0] or 0) + 1000
		self.person = self.add_sales_person(self.employee)

	def add_sales_person(self, employee=None, parent=None, is_group=0, targets=(), **values):
		"""Nested sets by hand: each new one within its parent, right of the ones before."""
		if parent:
			lft, rgt = frappe.db.get_value("Sales Person", parent, ["lft", "rgt"])
			# The parent and all above it make room.
			frappe.db.sql(
				"update `tabSales Person` set rgt = rgt + 2 where lft <= %s and rgt >= %s and lft >= %s", (lft, rgt, self.first_lft)
			)
			lft = rgt
		else:
			lft = self.next_lft
			self.next_lft += 100
		return self.add(
			"Sales Person",
			f"_Test SP {frappe.generate_hash(length=6)}",
			sales_person_name=frappe.generate_hash(length=6),
			employee=employee,
			parent_sales_person=parent,
			is_group=is_group,
			enabled=1,
			lft=lft,
			rgt=lft + 1,
			targets=[{"fiscal_year": self.fiscal_year, **row} for row in targets],
			**values,
		)

	def add_distribution(self, november):
		rest = (100 - november) / 11
		return self.add(
			"Monthly Distribution",
			distribution_id=frappe.generate_hash(length=6),
			percentages=[{"month": month, "percentage_allocation": november if month == "November" else rest} for month in si.MONTH_NAMES],
		)

	def add_item_group(self, parent=None):
		if parent:
			lft, rgt = frappe.db.get_value("Item Group", parent, ["lft", "rgt"])
			frappe.db.set_value("Item Group", parent, "rgt", rgt + 2, update_modified=False)
			lft = rgt
		else:
			lft = (frappe.db.sql("select max(rgt) from `tabItem Group`")[0][0] or 0) + 1000
		return self.add("Item Group", f"_Test IG {frappe.generate_hash(length=6)}", parent_item_group=parent, lft=lft, rgt=lft + 1)

	def invoice(self, amounts, team, day="2026-11-10", docstatus=1, item_group=None, **values):
		"""amounts: the items' net amounts; team: (sales person, share) pairs."""
		return self.add(
			"Sales Invoice",
			company=self.company,
			posting_date=day,
			docstatus=docstatus,
			items=[{"base_net_amount": amount, "item_group": item_group, "docstatus": docstatus} for amount in amounts],
			sales_team=[{"sales_person": person, "allocated_percentage": share, "docstatus": docstatus} for person, share in team],
			**values,
		)

	# Targets

	def test_the_month_s_target(self):
		self.assertEqual(si.get_monthly_target(self.add_sales_person(targets=[{"target_amount": 120000}]), MONTH).target, 10000)
		distribution = self.add_distribution(20)
		person = self.add_sales_person(targets=[{"target_amount": 120000, "distribution_id": distribution}])
		self.assertEqual(si.get_monthly_target(person, MONTH).target, 24000)
		self.assertEqual(si.get_monthly_target(person, "2027-01-15").target, 0)  # no target that year

	# Achieved sales

	def test_the_achieved_sales(self):
		other = self.add_sales_person()
		self.invoice([6000, 4000], [(self.person, 100)])
		self.invoice([4000], [(self.person, 50), (other, 50)])  # half of it
		self.invoice([-1000], [(self.person, 100)], is_return=1)  # a return
		self.invoice([9000], [(self.person, 100)], docstatus=0)  # draft
		self.invoice([9000], [(self.person, 100)], docstatus=2)  # cancelled
		self.invoice([9000], [(self.person, 100)], day="2026-12-01")  # next month
		self.invoice([9000], [(other, 100)])
		self.assertEqual(si.get_achieved(self.person, MONTH, company=self.company), 11000)

	def test_the_target_s_item_groups(self):
		group = self.add_item_group()
		child = self.add_item_group(group)
		self.invoice([3000], [(self.person, 100)], item_group=child)
		self.invoice([5000], [(self.person, 100)], item_group=self.add_item_group())
		self.assertEqual(si.get_achieved(self.person, MONTH, item_groups=[group]), 3000)
		person = self.add_sales_person(targets=[{"target_amount": 1200, "item_group": group}])
		self.assertEqual(si.get_monthly_target(person, MONTH).item_groups, [group])
		# A row on all items: the target is on all of them.
		person = self.add_sales_person(targets=[{"target_amount": 1200, "item_group": group}, {"target_amount": 1200}])
		self.assertEqual(si.get_monthly_target(person, MONTH).item_groups, [])

	def test_a_group_sales_person(self):
		manager = self.add_sales_person(is_group=1)
		member = self.add_sales_person(parent=manager, is_group=1)
		under = self.add_sales_person(parent=member)
		self.invoice([1000], [(manager, 100)])
		self.invoice([3000], [(member, 100)])
		self.invoice([500], [(under, 100)])
		for based_on, achieved in ((si.OWN, 1000), (si.OWN_AND_TEAM, 4500), (si.TEAM, 3500)):
			with self.subTest(based_on=based_on):
				self.assertEqual(si.get_achieved(manager, MONTH, based_on), achieved)
		# Not a group: its own sales, whatever was set.
		person = self.add_sales_person(**{si.BASED_ON: si.TEAM})
		self.assertEqual(si.get_based_on(person), si.OWN)

	# The incentive

	def test_the_incentive_s_value(self):
		fixed = self.add_sales_person(**{si.AMOUNT_TYPE: si.FIXED, si.MONTHLY_INCENTIVE: 5000})
		self.assertEqual(si.get_incentive_value(fixed, "2026-11-20"), 5000)
		monthly = self.add_sales_person(
			**{si.AMOUNT_TYPE: si.MONTHLY, si.MONTHLY_INCENTIVE: 5000, si.MONTHS: [{"month": MONTH, "incentive": 6000}]}
		)
		self.assertEqual(si.get_incentive_value(monthly, "2026-11-20"), 6000)
		self.assertEqual(si.get_incentive_value(monthly, "2026-10-01"), 0)

	def test_filled_from_the_target(self):
		distribution = self.add_distribution(20)
		person = self.add_sales_person(targets=[{"target_amount": 120000, "distribution_id": distribution}])
		rows = si.get_incentives_from_target(person, 2.5)
		self.assertEqual(len(rows), 12)
		november = next(row for row in rows if getdate(row["month"]) == getdate(MONTH))
		self.assertEqual((november["target"], november["incentive"]), (24000, 600))
		with self.assertRaisesRegex(frappe.ValidationError, "percentage"):
			si.get_incentives_from_target(person, 0)
		with self.assertRaisesRegex(frappe.ValidationError, "targets"):
			si.get_incentives_from_target(self.add_sales_person(), 2.5)

	def test_the_part_paid(self):
		tiers = frappe._dict({si.METHOD: si.TIERS_METHOD, si.TIERS: [frappe._dict(row) for row in TIERS]})
		for achievement, payout in ((0, 0), (50, 0), (50.99, 0), (51, 50), (70, 50), (71, 75), (99.9, 75), (100, 100), (130, 100)):
			with self.subTest(achievement=achievement):
				self.assertEqual(si.get_payout(tiers, achievement), payout)
		share = frappe._dict({si.METHOD: si.ACHIEVEMENT_METHOD})
		for achievement, payout in ((70, 70), (130, 100), (-5, 0)):
			with self.subTest(achievement=achievement):
				self.assertEqual(si.get_payout(share, achievement), payout)

	def test_the_component_is_checked(self):
		doc = frappe.get_doc(
			{"doctype": "Salary Component", "type": "Earning", si.FLAG: 1, si.METHOD: si.TIERS_METHOD, si.TIERS: list(reversed(TIERS))}
		)
		si.validate_component(doc)
		self.assertEqual(
			(doc.amount_based_on_formula, doc.formula, doc.depends_on_payment_days, doc.remove_if_zero_valued),
			(1, si.FORMULA, 0, 1),
		)
		self.assertEqual([row.from_percent for row in doc.get(si.TIERS)], [0, 51, 71, 100])
		for values, message in (
			({"type": "Deduction"}, "an earning"),
			({si.TIERS: []}, "Set the incentive tiers"),
			({si.TIERS: [TIERS[1], {"from_percent": 51, "payout_percent": 60}]}, "another tier starts"),
			({si.TIERS: [{"from_percent": 0, "payout_percent": 120}]}, "between 0% and 100%"),
		):
			with self.subTest(message=message), self.assertRaisesRegex(frappe.ValidationError, message):
				si.validate_component(
					frappe.get_doc({"doctype": "Salary Component", "type": "Earning", si.FLAG: 1, si.METHOD: si.TIERS_METHOD, si.TIERS: TIERS, **values})
				)
		# By the achievement: no tiers needed.
		si.validate_component(frappe.get_doc({"doctype": "Salary Component", "type": "Earning", si.FLAG: 1, si.METHOD: si.ACHIEVEMENT_METHOD}))

	def test_the_formula_is_saved(self):
		doc = frappe.get_doc(
			{
				"doctype": "Salary Component",
				"salary_component": f"_Test Saved Incentive {self.key}",
				"salary_component_abbr": f"SV{self.key}",
				"type": "Earning",
				"formula": "base",
				si.FLAG: 1,
				si.METHOD: si.ACHIEVEMENT_METHOD,
			}
		).insert()
		self.made.append(("Salary Component", doc.name))
		self.assertEqual(frappe.db.get_value("Salary Component", doc.name, ["formula", "amount_based_on_formula"]), (si.FORMULA, 1))

	def test_the_sales_person_is_checked(self):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Person",
				"is_group": 0,
				si.BASED_ON: si.TEAM,
				si.MONTHS: [{"month": "2026-12-15", "incentive": 1}, {"month": "2026-11-20", "incentive": 2}],
			}
		)
		si.validate_sales_person(doc)
		self.assertEqual([(str(row.month), row.idx) for row in doc.get(si.MONTHS)], [("2026-11-01", 1), ("2026-12-01", 2)])
		self.assertEqual(doc.get(si.BASED_ON), si.OWN)
		doc.append(si.MONTHS, {"month": "2026-11-30", "incentive": 3})
		with self.assertRaisesRegex(frappe.ValidationError, "twice"):
			si.validate_sales_person(doc)

	def test_an_employee_with_two_sales_persons(self):
		self.add_sales_person(self.employee)
		with self.assertRaisesRegex(frappe.ValidationError, "only one"):
			si.get_sales_person(self.employee)

	# On the salary slip

	def add_component(self, method=si.TIERS_METHOD):
		component = self.add(
			"Salary Component",
			f"_Test Incentive {self.key}",
			salary_component=f"_Test Incentive {self.key}",
			salary_component_abbr=f"SI{self.key}",
			type="Earning",
			depends_on_payment_days=0,
			amount_based_on_formula=1,
			formula=si.FORMULA,
			**{si.FLAG: 1, si.METHOD: method, si.TIERS: [dict(row) for row in TIERS]},
		)
		self.add(
			"Salary Detail",
			parent=self.structure,
			parenttype="Salary Structure",
			parentfield="earnings",
			salary_component=component,
			abbr=f"SI{self.key}",
			amount_based_on_formula=1,
			formula=si.FORMULA,
			docstatus=1,
		)
		return component

	def slip(self, **values):
		slip = frappe.new_doc("Salary Slip")
		slip.update(
			{
				"employee": self.employee,
				"company": self.company,
				"currency": "EGP",
				"exchange_rate": 1,
				"posting_date": TO,
				"start_date": "2026-10-26",
				"end_date": "2026-11-25",
				"payroll_frequency": "Monthly",
				**values,
			}
		)
		return slip

	def target_and_sales(self):
		frappe.db.set_value("Sales Person", self.person, si.MONTHLY_INCENTIVE, 5000)
		self.add("Target Detail", parent=self.person, parenttype="Sales Person", parentfield="targets", fiscal_year=self.fiscal_year, target_amount=120000)
		self.invoice([7000], [(self.person, 100)])  # 70% of 10,000

	def test_on_the_salary_slip(self):
		component = self.add_component()
		self.target_and_sales()
		slip = self.slip()
		slip.run_method("before_validate")  # the hooks, as on saving
		self.assertEqual(
			[slip.get(field) for field in (si.MONTH, si.SALES_PERSON, si.TARGET, si.ACHIEVED, si.ACHIEVEMENT, si.VALUE, si.PAYOUT)],
			[getdate(MONTH), self.person, 10000, 7000, 70, 5000, 50],
		)
		slip.salary_structure = self.structure
		slip._salary_structure_doc = frappe.get_doc("Salary Structure", self.structure)
		slip.set_salary_structure_assignment()
		slip.payment_days, slip.total_working_days = 20, 30  # not by payment days
		slip.calculate_component_amounts("earnings")
		self.assertEqual([row.amount for row in slip.earnings if row.salary_component == component], [2500])

	def test_the_incentive_month(self):
		self.add_component()
		self.target_and_sales()
		# The Payroll Entry's month: October has no sales.
		entry = self.add("Payroll Entry", company=self.company, start_date="2026-10-26", end_date="2026-11-25", **{si.MONTH: "2026-10-01"})
		slip = self.slip(payroll_entry=entry)
		slip.run_method("before_validate")
		self.assertEqual((slip.get(si.MONTH), slip.get(si.ACHIEVED)), (getdate("2026-10-01"), 0))
		# Chosen on the slip: kept.
		slip = self.slip(payroll_entry=entry, **{si.MONTH: "2026-11-17"})
		slip.run_method("before_validate")
		self.assertEqual((slip.get(si.MONTH), slip.get(si.ACHIEVED)), (getdate(MONTH), 7000))
		# The Payroll Entry's own default: the month its period ends in.
		doc = frappe.get_doc({"doctype": "Payroll Entry", "end_date": "2026-12-25", "posting_date": "2026-12-27"})
		si.set_payroll_entry_month(doc)
		self.assertEqual(doc.get(si.MONTH), getdate("2026-12-01"))
		doc.set(si.MONTH, "2026-11-20")  # chosen: its month
		si.set_payroll_entry_month(doc)
		self.assertEqual(doc.get(si.MONTH), getdate(MONTH))

	def test_without_a_sales_person(self):
		frappe.db.set_value("Sales Person", self.person, "employee", None)
		slip = self.slip(**{si.VALUE: 9, si.SALES_PERSON: self.person})
		slip.run_method("before_validate")
		self.assertEqual((slip.get(si.SALES_PERSON), slip.get(si.VALUE), slip.get(si.PAYOUT)), (None, 0, 0))

	def test_paid_once(self):
		self.add_component()
		self.target_and_sales()
		self.add("Salary Slip", employee=self.employee, docstatus=1, **{si.MONTH: MONTH, si.VALUE: 5000, si.PAYOUT: 0})
		slip = self.slip()
		slip.run_method("before_validate")
		si.check_paid_once(slip)  # nothing paid in the other
		paid = self.add("Salary Slip", employee=self.employee, docstatus=1, **{si.MONTH: MONTH, si.VALUE: 5000, si.PAYOUT: 50})
		with self.assertRaisesRegex(frappe.ValidationError, paid):
			si.check_paid_once(slip)
		slip.set(si.MONTH, "2026-12-01")
		si.check_paid_once(slip)

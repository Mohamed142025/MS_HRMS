from types import SimpleNamespace

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate

from ms_hrms.hr_dashboard import DEFAULTS, _decisions, classify, discipline_index, n

SETTINGS = frappe._dict(DEFAULTS)
MONTHS = [getdate("2026-09-01"), getdate("2026-10-01"), getdate("2026-11-01")]


def person(employee, performance, discipline, **values):
	row = {
		"employee": employee,
		"employee_name": employee,
		"department": "Sales",
		"designation": "Agent",
		"status": "Active",
		"performance": performance,
		"discipline": discipline,
		"monthly_performance": [performance] * 3,
		"monthly_discipline": [discipline] * 3,
		"recorded_days": 60,
		"service_months": 30,
		"performance_change": 0,
		"discipline_change": 0,
		"bradford": 0,
		"penalties": 0,
		"absences_rising": False,
		"overtime_per_month": 0,
		"months_since_raise": 6,
		"monthly_salary": 10000,
	}
	row.update(values)
	row.update(classify(row, SETTINGS))
	return row


def data(overtime=None, employees=()):
	"""The dashboard's data for these employees, as Data has it: every employee in the
	period has a Person, with no overtime unless given."""
	overtime = {**{name: [0] * len(MONTHS) for name in employees}, **(overtime or {})}
	people = {
		name: SimpleNamespace(monthly_overtime=dict(zip(MONTHS, hours)), overtime_cost=0)
		for name, hours in (overtime or {}).items()
	}
	return SimpleNamespace(months=MONTHS, from_date=MONTHS[0], people=people)


class TestHRDashboard(FrappeTestCase):
	def test_discipline_index_matches_the_app(self):
		self.assertIsNone(discipline_index(0, 0, 0, 0))
		self.assertEqual(discipline_index(20, 0, 0, 0), 100)
		# Attendance 40%, punctuality 50%, leaving on time 10%.
		self.assertEqual(discipline_index(18, 2, 9, 0), round(100 * (0.4 * 0.9 + 0.5 * 0.5 + 0.1)))
		self.assertEqual(discipline_index(0, 5, 0, 0), 0)

	def test_levels_and_quadrants(self):
		self.assertEqual(person("a", 90, 95)["quadrant"], "star")
		self.assertEqual(person("b", 70, 80)["quadrant"], "core")
		self.assertEqual(person("c", 50, 95)["quadrant"], "develop")
		self.assertEqual(person("d", 90, 60)["quadrant"], "discipline")
		self.assertEqual(person("e", 50, 60)["quadrant"], "risk")
		self.assertIsNone(person("f", None, 95)["quadrant"])
		# Too few recorded days: discipline is not judged.
		thin = person("g", 50, 60, recorded_days=5)
		self.assertFalse(thin["enough_data"])
		self.assertIsNone(thin["discipline_level"])

	def test_decisions(self):
		people = [
			person("star", 92, 96),
			person("weak", 50, 60, penalties=3),
			person("new_weak", 50, 60, service_months=1),
			person("slipping", 75, 82, discipline_change=-15),
			person("unrewarded", 88, 92, months_since_raise=30),
			person("single_low", 50, 85),
		]
		result = _decisions(people, data(employees=[e["employee"] for e in people]), SETTINGS, True)
		names = {key: [e["employee"] for e in value] for key, value in result.items() if key != "by_employee"}
		self.assertIn("star", names["reward"])
		self.assertEqual(names["review"], ["weak"])
		# Never review a new employee, and never for one low month on one side only.
		self.assertNotIn("new_weak", names["review"])
		self.assertIn("single_low", names["improve"])
		self.assertIn("slipping", names["improve"])
		# A star who has had no raise for long is a retention risk too.
		self.assertIn("unrewarded", names["reward"])
		self.assertIn("unrewarded", names["retain"])
		weak = next(e for e in result["review"] if e["employee"] == "weak")
		self.assertEqual(weak["replacement_cost"], 10000 * SETTINGS.replacement_cost_months)

	def test_review_needs_every_month_low(self):
		mixed = person("mixed", 50, 60, monthly_performance=[50, 72, 48])
		result = _decisions([mixed], data(employees=["mixed"]), SETTINGS, False)
		self.assertEqual(result["review"], [])
		self.assertNotIn("replacement_cost", (result["improve"] or [{}])[0])

	def test_hiring_need(self):
		people = [person("x", 80, 90), person("y", 80, 90)]
		busy = _decisions(people, data({"x": [30, 25, 28], "y": [26, 30, 22]}), SETTINGS, True)["hire"]
		self.assertEqual(len(busy), 1)
		self.assertEqual(busy[0]["department"], "Sales")
		calm = _decisions(people, data({"x": [2, 0, 1], "y": [0, 3, 0]}), SETTINGS, True)["hire"]
		self.assertEqual(calm, [])

	def test_numbers_in_sentences(self):
		self.assertEqual(n(23.0), 23)
		self.assertEqual(n(19.46), 19.5)

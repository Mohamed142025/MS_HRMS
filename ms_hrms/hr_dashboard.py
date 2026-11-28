"""The HR Dashboard (desk page hr-dashboard, in Custom HR): the workforce, discipline and
performance of the company, the employees on a performance x discipline matrix, and the
decisions they suggest. It suggests; HR decides.

Sources, for the employees of the chosen company and department over a period:
- discipline: submitted Attendance. The index is the employee app's (pwa_api): attendance
  40% (present over present and absent), punctuality 50% (arrivals not marked late) and
  leaving on time 10%. Bradford factor: spells of absence squared, times days absent;
- performance: submitted monthly Employee Evaluations (final score);
- work: approved Overtime Requests, Permission Requests and Leave Applications,
  Attendance Penalty Details of submitted processings;
- cost: submitted Salary Slips (gross pay) and Overtime Calculation amounts;
- raises: submitted Annual Increments, else a higher Salary Structure Assignment.

Decisions (each with its reasons and numbers):
- reward: high performance and high discipline;
- improvement plan: low performance or discipline, a decline, or a high Bradford factor;
- review of continuation: low performance and low discipline in every month of the
  period, with enough data and service (never for new employees);
- retention risk: a performer whose discipline declines, absences grow, overtime runs
  high, or who has had no raise for long;
- hiring need: a department whose overtime per employee stays high, with its monthly
  overtime cost next to a new employee's salary.

HR Dashboard Settings sets who sees it, who sees salaries and costs, and every level.
"""

from collections import Counter, defaultdict
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, flt, get_first_day, get_last_day, getdate, nowdate

PAGE = "hr-dashboard"
SETTINGS = "HR Dashboard Settings"
ALWAYS_SEES = "System Manager"
DEFAULT_VIEWERS = ("HR Manager", "System Manager")
DEFAULT_COST = ("HR Manager",)
PRESENT = ("Present", "Work From Home", "Half Day")
CACHE_SECONDS = 300
DEFAULTS = {
	"analysis_months": 3,
	"new_employee_months": 3,
	"min_attendance_days": 15,
	"decline_points": 10,
	"high_performance": 85,
	"low_performance": 60,
	"high_discipline": 90,
	"low_discipline": 75,
	"replacement_cost_months": 3,
	"bradford_review": 200,
	"overtime_hours_per_employee": 20,
	"months_without_raise": 18,
}


# Settings and access


def get_settings(fresh=False):
	doc = frappe.get_single(SETTINGS) if fresh else frappe.get_cached_doc(SETTINGS)
	values = frappe._dict({key: doc.get(key) if doc.get(key) not in (None, "") else default for key, default in DEFAULTS.items()})
	values.viewer_roles = [row.role for row in doc.get("viewer_roles") or []] or list(DEFAULT_VIEWERS)
	values.cost_roles = [row.role for row in doc.get("cost_roles") or []] or list(DEFAULT_COST)
	return values


def can_view(user=None):
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	return bool(set(frappe.get_roles(user)) & (set(get_settings().viewer_roles) | {ALWAYS_SEES}))


def can_see_cost(user=None):
	user = user or frappe.session.user
	return user == "Administrator" or bool(set(frappe.get_roles(user)) & set(get_settings().cost_roles))


def check_view():
	if not can_view():
		frappe.throw(_("You are not allowed to see the HR Dashboard."), frappe.PermissionError)


def setup():
	"""After migrate: the settings with their default roles the first time, and the page's
	roles kept to the settings (an app update re-imports the page with its own)."""
	doc = frappe.get_single(SETTINGS)
	if not doc.get("viewer_roles") and not doc.get("cost_roles"):
		for role in DEFAULT_VIEWERS:
			if frappe.db.exists("Role", role):
				doc.append("viewer_roles", {"role": role})
		for role in DEFAULT_COST:
			if frappe.db.exists("Role", role):
				doc.append("cost_roles", {"role": role})
		for key, value in DEFAULTS.items():
			if doc.get(key) in (None, ""):
				doc.set(key, value)
		doc.flags.ignore_permissions = True
		doc.save()
	else:
		sync_page_roles()


def sync_page_roles():
	"""The page opens for the roles in the settings (and the System Manager). Written to the
	page's roles directly: saving a standard page would rewrite its files."""
	if not frappe.db.exists("Page", PAGE):
		return
	# Read afresh: called while the settings are being saved, before their cache clears.
	roles = set(get_settings(fresh=True).viewer_roles) | {ALWAYS_SEES}
	frappe.db.delete("Has Role", {"parenttype": "Page", "parent": PAGE})
	for idx, role in enumerate(sorted(roles), 1):
		if frappe.db.exists("Role", role):
			frappe.get_doc(
				{"doctype": "Has Role", "parenttype": "Page", "parentfield": "roles", "parent": PAGE, "role": role, "idx": idx}
			).db_insert()
	frappe.clear_cache()


# The API


@frappe.whitelist()
def get_dashboard(company=None, department=None, from_date=None, to_date=None):
	check_view()
	from_date, to_date = resolve_period(from_date, to_date)
	see_cost = can_see_cost()
	key = f"ms_hrms:hr_dashboard:{company}:{department}:{from_date}:{to_date}:{int(see_cost)}:{frappe.local.lang}"
	cached = frappe.cache.get_value(key)
	if cached:
		return cached
	data = build(company, department, from_date, to_date, see_cost)
	frappe.cache.set_value(key, data, expires_in_sec=CACHE_SECONDS)
	return data


@frappe.whitelist()
def get_employee(employee, to_date=None):
	"""One employee over the twelve months to the date: monthly discipline, performance,
	overtime and cost, the events behind them, and where they stand among their peers."""
	check_view()
	to_date = getdate(to_date or nowdate())
	from_date = get_first_day(add_months(to_date, -11))
	row = frappe.db.get_value(
		"Employee",
		employee,
		["name", "employee_name", "department", "designation", "company", "date_of_joining", "relieving_date", "status", "image", "cell_number", "date_of_birth", "gender"],
		as_dict=True,
	)
	if not row:
		frappe.throw(_("Employee not found."))
	see_cost = can_see_cost()
	data = Data([row], from_date, to_date, see_cost)
	person = data.people[employee]
	months = data.months
	series = {
		"labels": [m.strftime("%Y-%m") for m in months],
		"discipline": [person.monthly_discipline.get(m) for m in months],
		"attendance": [person.monthly_attendance.get(m) for m in months],
		"punctuality": [person.monthly_punctuality.get(m) for m in months],
		"performance": [person.monthly_performance.get(m) for m in months],
		"overtime": [round(person.monthly_overtime.get(m, 0), 1) for m in months],
	}
	if see_cost:
		series["cost"] = [round(person.monthly_cost.get(m, 0)) for m in months]

	peers = _peers(row, to_date, see_cost)
	from ms_hrms.hours_balance import employee_months

	return {
		"hours": employee_months(employee, to_date),
		"employee": _public(row),
		"summary": person.summary(get_settings(), to_date, see_cost),
		"series": series,
		"events": _events(employee, from_date, to_date, see_cost),
		"peers": peers,
		"see_cost": see_cost,
		"currency": _currency(row.company),
	}


def resolve_period(from_date=None, to_date=None):
	to_date = getdate(to_date or nowdate())
	if from_date:
		from_date = getdate(from_date)
	else:
		from_date = get_first_day(add_months(to_date, -(cint(get_settings().analysis_months) - 1)))
	if from_date > to_date:
		frappe.throw(_("From Date cannot be after To Date."))
	return from_date, to_date


# Building the dashboard


def build(company, department, from_date, to_date, see_cost):
	settings = get_settings()
	employees = _employees(company, department)
	in_period = [e for e in employees if _employed(e, from_date, to_date)]
	data = Data(in_period, from_date, to_date, see_cost)

	people = []
	for employee in in_period:
		person = data.people[employee.name]
		summary = person.summary(settings, to_date, see_cost)
		summary.update(_public(employee))
		people.append(summary)

	decisions = _decisions(people, data, settings, see_cost)
	for person in people:
		person["decisions"] = decisions["by_employee"].get(person["employee"], [])

	return {
		"period": {"from_date": str(from_date), "to_date": str(to_date), "months": [m.strftime("%Y-%m") for m in data.months]},
		"currency": _currency(company),
		"see_cost": see_cost,
		"levels": {key: settings[key] for key in ("high_performance", "low_performance", "high_discipline", "low_discipline")},
		"overview": _overview(employees, in_period, people, data, from_date, to_date, see_cost),
		"discipline": _discipline(people, data),
		"performance": _performance(people, data),
		"departments": _departments(people, data, settings, see_cost),
		"people": people,
		"decisions": {key: value for key, value in decisions.items() if key != "by_employee"},
	}


def _employees(company, department):
	filters = {"status": ("in", ("Active", "Left", "Suspended"))}
	if company:
		filters["company"] = company
	if department:
		filters["department"] = ("in", _department_tree(department))
	return frappe.get_all(
		"Employee",
		filters=filters,
		fields=["name", "employee_name", "department", "designation", "company", "date_of_joining", "relieving_date", "status", "gender", "date_of_birth", "image", "default_shift"],
		order_by="employee_name",
	)


def _department_tree(department):
	bounds = frappe.db.get_value("Department", department, ["lft", "rgt"], as_dict=True)
	if not bounds:
		return [department]
	return frappe.get_all("Department", filters={"lft": (">=", bounds.lft), "rgt": ("<=", bounds.rgt)}, pluck="name")


def _left_on(employee):
	if employee.relieving_date:
		return getdate(employee.relieving_date)
	return None


def _employed(employee, from_date, to_date):
	joined = getdate(employee.date_of_joining) if employee.date_of_joining else None
	left = _left_on(employee)
	if employee.status == "Left" and not left:
		return False
	return (not joined or joined <= to_date) and (not left or left >= from_date)


def _employed_on(employee, day):
	joined = getdate(employee.date_of_joining) if employee.date_of_joining else None
	left = _left_on(employee)
	if employee.status == "Left" and not left:
		return False
	return (not joined or joined <= day) and (not left or left > day)


def _public(employee):
	return {
		"employee": employee.name,
		"employee_name": employee.employee_name,
		"department": employee.department,
		"designation": employee.designation,
		"image": employee.get("image"),
		"date_of_joining": str(employee.date_of_joining) if employee.get("date_of_joining") else None,
		"status": employee.get("status"),
	}


def _currency(company):
	if company:
		return frappe.get_cached_value("Company", company, "default_currency")
	return frappe.db.get_default("currency") or frappe.get_all("Company", pluck="default_currency", limit=1)[0]


def _month(day):
	return get_first_day(getdate(day))


def _months(from_date, to_date):
	months, month = [], get_first_day(from_date)
	while month <= to_date:
		months.append(month)
		month = add_months(month, 1)
	return months


def discipline_index(present, absent, late, early):
	"""0 to 100, as the employee app works it out (pwa_api._discipline_index)."""
	expected = present + absent
	if not expected:
		return None
	parts = [(0.4, present / expected)]
	if present:
		parts.append((0.5, 1 - late / present))
		parts.append((0.1, 1 - early / present))
	return round(100 * sum(weight * value for weight, value in parts) / sum(weight for weight, _value in parts))


class Person:
	"""One employee's figures over the period, and by month."""

	def __init__(self, employee, months):
		self.employee = employee
		self.months = months
		self.days = []
		self.evaluations = {}
		self.monthly_overtime = defaultdict(float)
		self.monthly_cost = defaultdict(float)
		self.overtime_cost = 0
		self.permissions = 0
		self.permission_hours = 0
		self.penalties = 0
		self.penalty_amount = 0
		self.leave_days = Counter()
		self.last_raise = None

	def finish(self, period_from):
		self.days.sort(key=lambda d: d.attendance_date)
		self.period_days = [d for d in self.days if getdate(d.attendance_date) >= period_from]
		self.monthly_discipline, self.monthly_attendance, self.monthly_punctuality = {}, {}, {}
		by_month = defaultdict(list)
		for day in self.days:
			by_month[_month(day.attendance_date)].append(day)
		for month, days in by_month.items():
			counts = self._counts(days)
			self.monthly_discipline[month] = discipline_index(counts.present, counts.absent, counts.late, counts.early)
			expected = counts.present + counts.absent
			self.monthly_attendance[month] = round(100 * counts.present / expected) if expected else None
			self.monthly_punctuality[month] = round(100 * (1 - counts.late / counts.present)) if counts.present else None
		self.monthly_performance = {month: round(score, 1) for month, score in self.evaluations.items()}

	@staticmethod
	def _counts(days):
		present = [d for d in days if d.status in PRESENT]
		return frappe._dict(
			present=len(present),
			absent=sum(1 for d in days if d.status == "Absent"),
			leave=sum(1 for d in days if d.status == "On Leave"),
			late=sum(1 for d in present if d.late_entry),
			early=sum(1 for d in present if d.early_exit),
		)

	def bradford(self):
		spells = absent = 0
		previous = None
		for day in self.period_days:
			if day.status == "Absent":
				absent += 1
				if previous != "Absent":
					spells += 1
			previous = day.status
		return spells * spells * absent

	def summary(self, settings, to_date, see_cost):
		counts = self._counts(self.period_days)
		discipline = discipline_index(counts.present, counts.absent, counts.late, counts.early)
		expected = counts.present + counts.absent
		scores = [self.monthly_performance[m] for m in self.period_months() if m in self.monthly_performance]
		performance = round(sum(scores) / len(scores), 1) if scores else None

		joined = getdate(self.employee.date_of_joining) if self.employee.get("date_of_joining") else None
		service_months = (to_date.year - joined.year) * 12 + to_date.month - joined.month if joined else None
		months_since_raise = None
		reference = self.last_raise or joined
		if reference:
			months_since_raise = (to_date.year - reference.year) * 12 + to_date.month - reference.month

		half = len(self.period_months()) // 2
		first, second = self.period_months()[:half], self.period_months()[half:]

		def mean(series, months):
			values = [series.get(m) for m in months if series.get(m) is not None]
			return sum(values) / len(values) if values else None

		def change(series):
			before, after = mean(series, first), mean(series, second)
			return round(after - before, 1) if before is not None and after is not None and first and second else None

		absences_first = sum(1 for d in self.period_days if d.status == "Absent" and _month(d.attendance_date) in first)
		absences_second = sum(1 for d in self.period_days if d.status == "Absent" and _month(d.attendance_date) in second)
		overtime = sum(self.monthly_overtime.get(m, 0) for m in self.period_months())
		row = {
			"discipline": discipline,
			"attendance_rate": round(100 * counts.present / expected) if expected else None,
			"punctuality": round(100 * (1 - counts.late / counts.present)) if counts.present else None,
			"present_days": counts.present,
			"absent_days": counts.absent,
			"leave_days": counts.leave,
			"late_days": counts.late,
			"early_exits": counts.early,
			"recorded_days": expected,
			"bradford": self.bradford(),
			"performance": performance,
			"evaluations": len(scores),
			"discipline_change": change(self.monthly_discipline),
			"performance_change": change(self.monthly_performance),
			"absences_rising": absences_second > absences_first and absences_second >= 2,
			"overtime_hours": round(overtime, 1),
			"overtime_per_month": round(overtime / max(len(self.period_months()), 1), 1),
			"permissions": self.permissions,
			"permission_hours": round(self.permission_hours, 1),
			"penalties": self.penalties,
			"leave_by_type": dict(self.leave_days),
			"service_months": service_months,
			"months_since_raise": months_since_raise,
			"last_raise": str(self.last_raise) if self.last_raise else None,
			"monthly_discipline": [self.monthly_discipline.get(m) for m in self.period_months()],
			"monthly_performance": [self.monthly_performance.get(m) for m in self.period_months()],
		}
		if see_cost:
			costs = [self.monthly_cost[m] for m in self.period_months() if self.monthly_cost.get(m)]
			row["monthly_salary"] = round(sum(costs) / len(costs)) if costs else None
			row["overtime_cost"] = round(self.overtime_cost)
			row["penalty_amount"] = round(self.penalty_amount)
		row.update(classify(row, settings))
		return row

	def period_months(self):
		return [m for m in self.months if m >= getattr(self, "period_start", self.months[0])]


class Data:
	"""Everything the dashboard reads, for these employees from the twelve months before
	the period (for trends) to its end."""

	def __init__(self, employees, from_date, to_date, see_cost):
		self.from_date, self.to_date = getdate(from_date), getdate(to_date)
		self.history_from = min(self.from_date, get_first_day(add_months(self.to_date, -11)))
		self.months = _months(self.history_from, self.to_date)
		self.employees = {e.name: e for e in employees}
		self.people = {e.name: Person(e, self.months) for e in employees}
		for person in self.people.values():
			person.period_start = _month(self.from_date)
		names = list(self.employees) or [""]
		self._attendance(names)
		self._evaluations(names)
		self._overtime(names)
		self._permissions(names)
		self._penalties(names)
		self._leaves(names)
		self._raises(names)
		if see_cost:
			self._salaries(names)
		for person in self.people.values():
			person.finish(self.from_date)

	def _attendance(self, names):
		self.attendance = frappe.db.sql(
			"""select employee, attendance_date, status, late_entry, early_exit, department
			from `tabAttendance` where docstatus = 1 and employee in %(names)s
			and attendance_date between %(from)s and %(to)s""",
			{"names": names, "from": self.history_from, "to": self.to_date},
			as_dict=True,
		)
		for day in self.attendance:
			self.people[day.employee].days.append(day)

	def _evaluations(self, names):
		if not frappe.db.exists("DocType", "Employee Evaluation"):
			return
		for row in frappe.db.sql(
			"""select employee, to_date, final_score from `tabEmployee Evaluation`
			where docstatus = 1 and employee in %(names)s and to_date between %(from)s and %(to)s""",
			{"names": names, "from": self.history_from, "to": self.to_date},
			as_dict=True,
		):
			self.people[row.employee].evaluations[_month(row.to_date)] = flt(row.final_score)

	def _overtime(self, names):
		for row in frappe.db.sql(
			"""select employee, overtime_date, requested_hours from `tabOvertime Request`
			where status = 'Approved' and docstatus < 2 and employee in %(names)s
			and overtime_date between %(from)s and %(to)s""",
			{"names": names, "from": self.history_from, "to": self.to_date},
			as_dict=True,
		):
			self.people[row.employee].monthly_overtime[_month(row.overtime_date)] += flt(row.requested_hours)
		for row in frappe.db.sql(
			"""select d.employee, sum(d.overtime_amount) amount from `tabOvertime Calculation Detail` d
			join `tabOvertime Calculation` c on c.name = d.parent
			where c.docstatus = 1 and d.employee in %(names)s and d.overtime_date between %(from)s and %(to)s
			group by d.employee""",
			{"names": names, "from": self.from_date, "to": self.to_date},
			as_dict=True,
		):
			self.people[row.employee].overtime_cost = flt(row.amount)

	def _permissions(self, names):
		for row in frappe.db.sql(
			"""select employee, count(*) n, sum(duration) seconds from `tabPermission Request`
			where status = 'Approved' and docstatus < 2 and employee in %(names)s
			and permission_date between %(from)s and %(to)s group by employee""",
			{"names": names, "from": self.from_date, "to": self.to_date},
			as_dict=True,
		):
			person = self.people[row.employee]
			person.permissions, person.permission_hours = cint(row.n), flt(row.seconds) / 3600

	def _penalties(self, names):
		for row in frappe.db.sql(
			"""select d.employee, count(*) n, sum(d.deduction_amount) amount from `tabAttendance Penalty Detail` d
			join `tabAttendance Penalty Processing` p on p.name = d.parent
			where p.docstatus = 1 and d.employee in %(names)s and d.attendance_date between %(from)s and %(to)s
			group by d.employee""",
			{"names": names, "from": self.from_date, "to": self.to_date},
			as_dict=True,
		):
			person = self.people[row.employee]
			person.penalties, person.penalty_amount = cint(row.n), flt(row.amount)

	def _leaves(self, names):
		for row in frappe.db.sql(
			"""select employee, leave_type, sum(total_leave_days) days from `tabLeave Application`
			where docstatus = 1 and status = 'Approved' and employee in %(names)s
			and from_date between %(from)s and %(to)s group by employee, leave_type""",
			{"names": names, "from": self.from_date, "to": self.to_date},
			as_dict=True,
		):
			self.people[row.employee].leave_days[row.leave_type] += flt(row.days)

	def _raises(self, names):
		if frappe.db.exists("DocType", "Annual Increment Employee"):
			for row in frappe.db.sql(
				"""select e.employee, max(a.effective_date) day from `tabAnnual Increment Employee` e
				join `tabAnnual Increment` a on a.name = e.parent
				where a.docstatus = 1 and e.employee in %(names)s and e.increase > 0 group by e.employee""",
				{"names": names},
				as_dict=True,
			):
				self.people[row.employee].last_raise = getdate(row.day)
		assignments = defaultdict(list)
		for row in frappe.db.sql(
			"""select employee, from_date, base from `tabSalary Structure Assignment`
			where docstatus = 1 and employee in %(names)s order by from_date""",
			{"names": names},
			as_dict=True,
		):
			assignments[row.employee].append(row)
		for employee, rows in assignments.items():
			person = self.people[employee]
			for before, after in zip(rows, rows[1:]):
				if flt(after.base) > flt(before.base):
					day = getdate(after.from_date)
					if not person.last_raise or day > person.last_raise:
						person.last_raise = day

	def _salaries(self, names):
		for row in frappe.db.sql(
			"""select employee, start_date, gross_pay from `tabSalary Slip`
			where docstatus = 1 and employee in %(names)s and start_date between %(from)s and %(to)s""",
			{"names": names, "from": self.history_from, "to": self.to_date},
			as_dict=True,
		):
			self.people[row.employee].monthly_cost[_month(row.start_date)] += flt(row.gross_pay)


# Levels and decisions


def n(value):
	"""A number for a sentence: no trailing .0."""
	value = flt(value, 1)
	return int(value) if value == int(value) else value



def classify(row, settings):
	"""Where an employee stands: performance and discipline levels, the matrix quadrant,
	and whether there is enough data to judge."""
	performance, discipline = row["performance"], row["discipline"]
	enough = (row["recorded_days"] or 0) >= cint(settings.min_attendance_days)
	new = row["service_months"] is not None and row["service_months"] < cint(settings.new_employee_months)

	def level(value, high, low):
		if value is None:
			return None
		return "high" if value >= flt(high) else "low" if value < flt(low) else "mid"

	performance_level = level(performance, settings.high_performance, settings.low_performance)
	discipline_level = level(discipline, settings.high_discipline, settings.low_discipline) if enough else None
	if performance_level is None or discipline_level is None:
		quadrant = None
	elif performance_level != "low" and discipline_level != "low":
		quadrant = "star" if performance_level == "high" and discipline_level == "high" else "core"
	elif performance_level == "low" and discipline_level == "low":
		quadrant = "risk"
	elif performance_level == "low":
		quadrant = "develop"
	else:
		quadrant = "discipline"
	return {
		"performance_level": performance_level,
		"discipline_level": discipline_level,
		"quadrant": quadrant,
		"enough_data": enough,
		"is_new": new,
	}


def _decisions(people, data, settings, see_cost):
	groups = {"reward": [], "improve": [], "review": [], "retain": []}
	by_employee = defaultdict(list)

	def add(group, person, reasons, extra=None):
		entry = {
			"employee": person["employee"],
			"employee_name": person["employee_name"],
			"department": person["department"],
			"designation": person["designation"],
			"discipline": person["discipline"],
			"performance": person["performance"],
			"reasons": reasons,
		}
		entry.update(extra or {})
		groups[group].append(entry)
		by_employee[person["employee"]].append(group)

	low_p, low_d = flt(settings.low_performance), flt(settings.low_discipline)
	decline = flt(settings.decline_points)
	for person in people:
		if person.get("status") == "Left":
			continue
		perf, disc = person["performance"], person["discipline"]
		reasons = []

		# Review of continuation: low on both, in every month, with enough data and service.
		months_perf = [v for v in person["monthly_performance"] if v is not None]
		months_disc = [v for v in person["monthly_discipline"] if v is not None]
		# At least two evaluated months (or every month of a shorter period).
		sustained = (
			person["enough_data"]
			and not person["is_new"]
			and len(months_perf) >= min(2, len(person["monthly_performance"]))
			and len(months_perf) > 0
			and all(v < low_p for v in months_perf)
			and months_disc
			and all(v < low_d for v in months_disc)
		)
		if sustained:
			reasons = [
				_("Performance below {0} in every evaluated month (average {1}).").format(n(low_p), n(perf)),
				_("Discipline below {0} in every month (average {1}).").format(n(low_d), n(disc)),
			]
			if person["penalties"]:
				reasons.append(_("{0} attendance penalties in the period.").format(person["penalties"]))
			if person["bradford"] >= cint(settings.bradford_review):
				reasons.append(_("Bradford factor {0}: frequent short absences.").format(person["bradford"]))
			extra = {}
			if see_cost and person.get("monthly_salary"):
				extra["replacement_cost"] = round(person["monthly_salary"] * flt(settings.replacement_cost_months))
				extra["monthly_salary"] = person["monthly_salary"]
			add("review", person, reasons, extra)
			continue

		# Reward: high on both (a star may also be a retention risk, below).
		if person["quadrant"] == "star" and not person["is_new"]:
			add("reward", person, [
				_("Performance {0}, among the highest (from {1}).").format(n(perf), n(settings.high_performance)),
				_("Discipline {0} (from {1}).").format(n(disc), n(settings.high_discipline)),
			])

		# Improvement plan: low on one, a decline, or frequent absences.
		improve = []
		if perf is not None and perf < low_p:
			improve.append(_("Performance {0}, below {1}.").format(n(perf), n(low_p)))
		if person["enough_data"] and disc is not None and disc < low_d:
			improve.append(_("Discipline {0}, below {1}.").format(n(disc), n(low_d)))
		if person["performance_change"] is not None and person["performance_change"] <= -decline:
			improve.append(_("Performance fell {0} points in the period.").format(n(abs(person["performance_change"]))))
		if person["discipline_change"] is not None and person["discipline_change"] <= -decline:
			improve.append(_("Discipline fell {0} points in the period.").format(n(abs(person["discipline_change"]))))
		if person["bradford"] >= cint(settings.bradford_review):
			improve.append(_("Bradford factor {0}: frequent short absences.").format(person["bradford"]))
		if improve and not person["is_new"] and person["quadrant"] != "star":
			add("improve", person, improve)
			continue

		# Retention risk: a performer showing signs of leaving.
		if perf is not None and perf >= low_p:
			signals = []
			if person["discipline_change"] is not None and person["discipline_change"] <= -decline / 2:
				signals.append(_("Discipline slipping ({0} points).").format(n(abs(person["discipline_change"]))))
			if person["absences_rising"]:
				signals.append(_("Absences rising in the second half of the period."))
			if person["overtime_per_month"] >= flt(settings.overtime_hours_per_employee):
				signals.append(_("{0} hours of overtime a month: risk of burnout.").format(n(person["overtime_per_month"])))
			if person["months_since_raise"] is not None and person["months_since_raise"] >= cint(settings.months_without_raise):
				signals.append(_("{0} months without a raise.").format(person["months_since_raise"]))
			if len(signals) >= 2 or (signals and person["performance_level"] == "high"):
				add("retain", person, signals)

	for group in groups.values():
		group.sort(key=lambda e: (e["performance"] if e["performance"] is not None else 101, e["discipline"] or 0))
	groups["reward"].reverse()
	groups["hire"] = _hiring_need(people, data, settings, see_cost)
	groups["by_employee"] = by_employee
	return groups


def _hiring_need(people, data, settings, see_cost):
	"""Departments whose overtime per employee stays above the level in most months."""
	months = [m for m in data.months if m >= _month(data.from_date)]
	threshold = flt(settings.overtime_hours_per_employee)
	needs = []
	by_department = defaultdict(list)
	for person in people:
		if person.get("status") != "Left":
			by_department[person["department"] or _("No Department")].append(person["employee"])
	for department, members in by_department.items():
		monthly = []
		for month in months:
			hours = sum(data.people[e].monthly_overtime.get(month, 0) for e in members)
			monthly.append(hours / len(members))
		high_months = sum(1 for value in monthly if value >= threshold)
		if not monthly or high_months < max(1, (len(monthly) + 1) // 2):
			continue
		average = sum(monthly) / len(monthly)
		need = {
			"department": department,
			"employees": len(members),
			"overtime_per_employee": round(average, 1),
			"overtime_hours": round(average * len(members), 1),
			"months_above": high_months,
			"months": len(monthly),
			"reasons": [
				_("{0} overtime hours per employee a month, above {1} in {2} of {3} months.").format(n(average), n(threshold), high_months, len(monthly)),
			],
		}
		# A full-time month taken as 22 days of 8 hours.
		extra_hours = average * len(members)
		if extra_hours >= 88:
			need["reasons"].append(
				_("About {0} extra hours a month: roughly {1} full-time employees.").format(n(round(extra_hours)), n(extra_hours / 176))
			)
		else:
			need["reasons"].append(
				_("About {0} extra hours a month: less than half a full-time employee; a part-time hire or redistributing the work may do.").format(n(round(extra_hours)))
			)
		if see_cost:
			salaries = [p.get("monthly_salary") for p in people if p["employee"] in members and p.get("monthly_salary")]
			overtime_cost = sum(data.people[e].overtime_cost for e in members)
			need["new_employee_cost"] = round(sum(salaries) / len(salaries)) if salaries else None
			# Only from Overtime Calculations: without them the cost is not known.
			need["overtime_cost_per_month"] = round(overtime_cost / len(months)) if months and overtime_cost else None
		needs.append(need)
	return sorted(needs, key=lambda n: -n["overtime_per_employee"])


# Sections


def _overview(employees, in_period, people, data, from_date, to_date, see_cost):
	active = [e for e in employees if _employed_on(e, to_date)]
	joiners = [e for e in employees if e.date_of_joining and from_date <= getdate(e.date_of_joining) <= to_date]
	leavers = [e for e in employees if _left_on(e) and from_date <= _left_on(e) <= to_date]
	start_count = sum(1 for e in employees if _employed_on(e, add_days(from_date, -1)))
	average = (start_count + len(active)) / 2 or 1
	months = len([m for m in data.months if m >= _month(from_date)]) or 1
	turnover = round(100 * len(leavers) / average * 12 / months, 1)

	def years(day, until):
		day = getdate(day)
		return (until - day).days / 365.25

	tenure = [years(e.date_of_joining, to_date) for e in active if e.date_of_joining]
	ages = [years(e.date_of_birth, to_date) for e in active if e.date_of_birth]

	def bands(values, edges, labels):
		counts = [0] * len(labels)
		for value in values:
			for index, edge in enumerate(edges):
				if value < edge:
					counts[index] += 1
					break
			else:
				counts[-1] += 1
		return {"labels": labels, "values": counts}

	trend_months = data.months[-12:]
	trend = {
		"labels": [m.strftime("%Y-%m") for m in trend_months],
		"headcount": [sum(1 for e in employees if _employed_on(e, get_last_day(m))) for m in trend_months],
		"joiners": [sum(1 for e in employees if e.date_of_joining and _month(e.date_of_joining) == m) for m in trend_months],
		"leavers": [sum(1 for e in employees if _left_on(e) and _month(_left_on(e)) == m) for m in trend_months],
	}
	overview = {
		"headcount": len(active),
		"joiners": len(joiners),
		"leavers": len(leavers),
		"turnover": turnover,
		"average_tenure": round(sum(tenure) / len(tenure), 1) if tenure else None,
		"average_age": round(sum(ages) / len(ages), 1) if ages else None,
		"gender": dict(Counter(e.gender or _("Not set") for e in active)),
		"tenure_bands": bands(tenure, [1, 3, 5, 10], ["<1", "1-3", "3-5", "5-10", "10+"]),
		"age_bands": bands(ages, [25, 35, 45, 55], ["<25", "25-34", "35-44", "45-54", "55+"]),
		"trend": trend,
		"departments": dict(Counter(e.department or _("No Department") for e in active)),
	}
	if see_cost:
		cost = [round(sum(p.monthly_cost.get(m, 0) for p in data.people.values())) for m in trend_months]
		trend["cost"] = cost
		period_costs = [c for m, c in zip(trend_months, cost) if m >= _month(from_date) and c]
		overview["monthly_payroll"] = round(sum(period_costs) / len(period_costs)) if period_costs else None
		overview["cost_per_employee"] = round(overview["monthly_payroll"] / len(active)) if period_costs and active else None
		overview["overtime_cost"] = round(sum(p.overtime_cost for p in data.people.values()))
		overview["penalty_amount"] = round(sum(p.penalty_amount for p in data.people.values()))
	return overview


def _discipline(people, data):
	period_months = [m for m in data.months if m >= _month(data.from_date)]
	trend_months = data.months[-12:]
	by_month = defaultdict(list)
	for day in data.attendance:
		by_month[_month(day.attendance_date)].append(day)

	def rates(days):
		counts = Person._counts(days)
		expected = counts.present + counts.absent
		return (
			round(100 * counts.present / expected, 1) if expected else None,
			round(100 * (1 - counts.late / counts.present), 1) if counts.present else None,
			discipline_index(counts.present, counts.absent, counts.late, counts.early),
		)

	trend = {"labels": [m.strftime("%Y-%m") for m in trend_months], "attendance": [], "punctuality": [], "index": []}
	for month in trend_months:
		attendance, punctuality, index = rates(by_month.get(month, []))
		trend["attendance"].append(attendance)
		trend["punctuality"].append(punctuality)
		trend["index"].append(index)

	# Lateness by department and weekday, over the period.
	weekdays = [_("Monday"), _("Tuesday"), _("Wednesday"), _("Thursday"), _("Friday"), _("Saturday"), _("Sunday")]
	cells = defaultdict(lambda: [0, 0])
	for day in data.attendance:
		if day.status in PRESENT and _month(day.attendance_date) in period_months:
			cell = cells[(day.department or _("No Department"), getdate(day.attendance_date).weekday())]
			cell[0] += 1
			cell[1] += 1 if day.late_entry else 0
	departments = sorted({key[0] for key in cells})
	used = sorted({key[1] for key in cells})
	heatmap = {
		"departments": departments,
		"weekdays": [weekdays[w] for w in used],
		"values": [[round(100 * cells[(d, w)][1] / cells[(d, w)][0], 1) if cells[(d, w)][0] else None for w in used] for d in departments],
	}

	judged = [p for p in people if p["enough_data"] and p["discipline"] is not None]
	present = sum(p["present_days"] for p in people)
	absent = sum(p["absent_days"] for p in people)
	late = sum(p["late_days"] for p in people)
	early = sum(p["early_exits"] for p in people)
	return {
		"index": discipline_index(present, absent, late, early),
		"attendance_rate": round(100 * present / (present + absent), 1) if present + absent else None,
		"punctuality": round(100 * (1 - late / present), 1) if present else None,
		"late_days": late,
		"early_exits": early,
		"absent_days": absent,
		"high_bradford": sum(1 for p in people if p["bradford"] >= cint(get_settings().bradford_review)),
		"overtime_hours": round(sum(p["overtime_hours"] for p in people), 1),
		"permissions": sum(p["permissions"] for p in people),
		"penalties": sum(p["penalties"] for p in people),
		"judged": len(judged),
		"trend": trend,
		"heatmap": heatmap,
	}


def _performance(people, data):
	scored = [p for p in people if p["performance"] is not None]
	trend_months = data.months[-12:]
	trend = {"labels": [m.strftime("%Y-%m") for m in trend_months], "average": []}
	for month in trend_months:
		values = [data.people[p["employee"]].monthly_performance.get(month) for p in people]
		values = [v for v in values if v is not None]
		trend["average"].append(round(sum(values) / len(values), 1) if values else None)
	buckets = ["<50", "50-60", "60-70", "70-80", "80-90", "90+"]
	counts = [0] * len(buckets)
	for person in scored:
		score = person["performance"]
		counts[min(5, max(0, int((score - 40) // 10)))] += 1
	return {
		"has_data": bool(scored),
		"evaluated": len(scored),
		"employees": len([p for p in people if p.get("status") != "Left"]),
		"average": round(sum(p["performance"] for p in scored) / len(scored), 1) if scored else None,
		"distribution": {"labels": buckets, "values": counts},
		"trend": trend,
	}


def _departments(people, data, settings, see_cost):
	rows = defaultdict(list)
	for person in people:
		if person.get("status") != "Left":
			rows[person["department"] or _("No Department")].append(person)
	result = []
	for department, members in rows.items():
		def mean(key):
			values = [m[key] for m in members if m.get(key) is not None]
			return round(sum(values) / len(values), 1) if values else None

		row = {
			"department": department,
			"employees": len(members),
			"discipline": mean("discipline"),
			"performance": mean("performance"),
			"absent_days": sum(m["absent_days"] for m in members),
			"late_days": sum(m["late_days"] for m in members),
			"overtime_hours": round(sum(m["overtime_hours"] for m in members), 1),
			"stars": sum(1 for m in members if m["quadrant"] == "star"),
			"at_risk": sum(1 for m in members if m["quadrant"] == "risk"),
		}
		if see_cost:
			row["monthly_salary"] = round(sum(m.get("monthly_salary") or 0 for m in members))
		result.append(row)
	return sorted(result, key=lambda r: -r["employees"])


# One employee


def _peers(row, to_date, see_cost):
	"""Where the employee stands among the active employees of the same designation."""
	if not row.designation:
		return None
	settings = get_settings()
	from_date = get_first_day(add_months(to_date, -(cint(settings.analysis_months) - 1)))
	peers = frappe.get_all(
		"Employee",
		filters={"designation": row.designation, "status": "Active", "company": row.company},
		fields=["name", "employee_name", "department", "designation", "company", "date_of_joining", "relieving_date", "status"],
	)
	if len(peers) < 2:
		return None
	data = Data(peers, from_date, to_date, False)
	summaries = {p.name: data.people[p.name].summary(settings, to_date, False) for p in peers}
	me = summaries.get(row.name)
	if not me:
		return None

	def rank(key):
		values = [s[key] for s in summaries.values() if s[key] is not None]
		if me[key] is None or len(values) < 2:
			return None
		below = sum(1 for v in values if v < me[key])
		return round(100 * below / (len(values) - 1))

	def mean(key):
		values = [s[key] for s in summaries.values() if s[key] is not None]
		return round(sum(values) / len(values), 1) if values else None

	return {
		"designation": row.designation,
		"count": len(peers),
		"discipline_rank": rank("discipline"),
		"performance_rank": rank("performance"),
		"discipline_average": mean("discipline"),
		"performance_average": mean("performance"),
	}


def _events(employee, from_date, to_date, see_cost):
	"""The employee's dated events over the twelve months, newest first."""
	events = []
	for row in frappe.get_all(
		"Leave Application",
		filters={"employee": employee, "docstatus": 1, "status": "Approved", "from_date": ("between", (from_date, to_date))},
		fields=["from_date", "to_date", "leave_type", "total_leave_days"],
	):
		events.append({"date": str(row.from_date), "kind": "leave", "text": _("{0}: {1} days").format(_(row.leave_type), flt(row.total_leave_days))})
	if frappe.db.exists("DocType", "Employee Evaluation"):
		for row in frappe.get_all(
			"Employee Evaluation",
			filters={"employee": employee, "docstatus": 1, "to_date": ("between", (from_date, to_date))},
			fields=["to_date", "final_score"],
		):
			events.append({"date": str(row.to_date), "kind": "evaluation", "text": _("Evaluation: {0}").format(flt(row.final_score, 1))})
	for row in frappe.db.sql(
		"""select d.attendance_date, d.penalty_type, d.deduction_amount from `tabAttendance Penalty Detail` d
		join `tabAttendance Penalty Processing` p on p.name = d.parent
		where p.docstatus = 1 and d.employee = %s and d.attendance_date between %s and %s""",
		(employee, from_date, to_date),
		as_dict=True,
	):
		text = _(row.penalty_type or "Penalty")
		if see_cost:
			text += f" · {flt(row.deduction_amount, 2)}"
		events.append({"date": str(row.attendance_date), "kind": "penalty", "text": text})
	if frappe.db.exists("DocType", "Annual Increment Employee"):
		for row in frappe.db.sql(
			"""select a.effective_date, e.increase from `tabAnnual Increment Employee` e
			join `tabAnnual Increment` a on a.name = e.parent where a.docstatus = 1 and e.employee = %s""",
			employee,
			as_dict=True,
		):
			text = _("Raise")
			if see_cost:
				text += f" · {flt(row.increase, 2)}"
			events.append({"date": str(row.effective_date), "kind": "raise", "text": text})
	for row in frappe.get_all(
		"Attendance",
		filters={"employee": employee, "docstatus": 1, "status": "Absent", "attendance_date": ("between", (from_date, to_date))},
		fields=["attendance_date"],
	):
		events.append({"date": str(row.attendance_date), "kind": "absent", "text": _("Absent")})
	return sorted(events, key=lambda e: e["date"], reverse=True)[:60]

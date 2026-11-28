// HR Dashboard (ms_hrms.hr_dashboard): the workforce, discipline and performance of the
// company, the performance x discipline matrix, and the decisions they suggest. Every
// number opens the employees behind it; every employee opens their file.

frappe.pages["hr-dashboard"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("HR Dashboard"), single_column: true });
	wrapper.hr_dashboard = new HRDashboard(page);
};

frappe.pages["hr-dashboard"].on_page_show = function (wrapper) {
	if (wrapper.hr_dashboard && wrapper.hr_dashboard.data) wrapper.hr_dashboard.draw_charts();
};

const HRD_TABS = [
	{ key: "decisions", label: "Decisions" },
	{ key: "matrix", label: "Performance x Discipline" },
	{ key: "overview", label: "Workforce" },
	{ key: "discipline", label: "Discipline" },
	{ key: "performance", label: "Performance" },
	{ key: "hours", label: "Hours" },
	{ key: "departments", label: "Departments" },
];

const HRD_QUADRANTS = {
	star: { label: "Stars", tone: "green" },
	core: { label: "Core", tone: "blue" },
	develop: { label: "Disciplined, needs development", tone: "orange" },
	discipline: { label: "Performs, discipline weak", tone: "yellow" },
	risk: { label: "Risk zone", tone: "red" },
};

// The monthly hours balance: where the official hours went (ms_hrms.hours_balance).
const HRD_HOURS = [
	{ key: "worked_in_shift", label: "Worked", color: "#1f9d55" },
	{ key: "leave", label: "Leave Hours", color: "#2490ef" },
	{ key: "permission", label: "Permissions", color: "#8a5cf5" },
	{ key: "grace", label: "Grace", color: "#b8c2cc" },
	{ key: "late", label: "Late", color: "#e0b100" },
	{ key: "early", label: "Early exit", color: "#f08a24" },
	{ key: "absent", label: "Absent", color: "#d93d3d" },
	{ key: "unexplained", label: "Unexplained", color: "#6b7280" },
];

// The 9-box grid, by performance and discipline level: what each box suggests.
const HRD_BOXES = {
	"high-high": { label: "Stars", tone: "green", action: "Promote, reward and keep" },
	"high-mid": { label: "High performers", tone: "green", action: "Reward; work on punctuality" },
	"high-low": { label: "Performs, discipline weak", tone: "yellow", action: "A firm talk about attendance" },
	"mid-high": { label: "Reliable", tone: "blue", action: "Develop toward higher performance" },
	"mid-mid": { label: "Core", tone: "blue", action: "Keep developing" },
	"mid-low": { label: "Discipline weak", tone: "orange", action: "Attendance improvement plan" },
	"low-high": { label: "Disciplined, needs development", tone: "orange", action: "Training and a performance plan" },
	"low-mid": { label: "Needs development", tone: "orange", action: "Performance improvement plan" },
	"low-low": { label: "Risk zone", tone: "red", action: "Improvement plan, then review of continuation" },
};

const HRD_DECISIONS = {
	reward: { label: "Promote or reward", tone: "green", hint: "High performance and high discipline." },
	improve: { label: "Improvement plan", tone: "orange", hint: "Low performance or discipline, a decline, or frequent absences." },
	review: { label: "Review of continuation", tone: "red", hint: "Low performance and low discipline in every month of the period." },
	retain: { label: "Retention risk", tone: "purple", hint: "Performers showing signs of leaving." },
	hire: { label: "Hiring need", tone: "blue", hint: "Departments whose overtime stays high." },
};

class HRDashboard {
	constructor(page) {
		this.page = page;
		this.tab = localStorage.getItem("hrd-tab") || "decisions";
		this.charts = [];
		this.$body = $(`<div class="hrd" dir="${frappe.utils.is_rtl() ? "rtl" : "ltr"}"></div>`).appendTo(page.main);
		this.make_filters();
		page.set_secondary_action(__("Refresh"), () => this.load(true), "refresh");
		if (frappe.user.has_role(["HR Manager", "System Manager"]) || frappe.session.user === "Administrator") {
			page.add_menu_item(__("Dashboard Settings"), () => frappe.set_route("Form", "HR Dashboard Settings"));
		}
		this.load();
	}

	// Filters

	make_filters() {
		const today = frappe.datetime.get_today();
		this.company = this.page.add_field({
			fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company",
			change: () => this.load(),
		});
		this.department = this.page.add_field({
			fieldname: "department", label: __("Department"), fieldtype: "Link", options: "Department",
			get_query: () => (this.company.get_value() ? { filters: { company: this.company.get_value() } } : {}),
			change: () => this.load(),
		});
		this.period = this.page.add_field({
			fieldname: "period", label: __("Period"), fieldtype: "Select",
			options: [
				{ value: "", label: __("Default period") },
				{ value: "1", label: __("This month") },
				{ value: "3", label: __("Last 3 months") },
				{ value: "6", label: __("Last 6 months") },
				{ value: "12", label: __("Last 12 months") },
				{ value: "year", label: __("This year") },
				{ value: "custom", label: __("Custom range") },
			],
			change: () => this.apply_period(),
		});
		this.from_date = this.page.add_field({ fieldname: "from_date", label: __("From Date"), fieldtype: "Date", change: () => this.custom_changed() });
		this.to_date = this.page.add_field({ fieldname: "to_date", label: __("To Date"), fieldtype: "Date", default: today, change: () => this.custom_changed() });
		this.toggle_dates(false);
	}

	toggle_dates(show) {
		this.from_date.$wrapper.toggle(show);
		this.to_date.$wrapper.toggle(show);
	}

	apply_period() {
		const value = this.period.get_value();
		this.toggle_dates(value === "custom");
		if (value === "custom") return;
		const today = frappe.datetime.get_today();
		let from = "";
		if (value === "year") from = moment(today).startOf("year").format("YYYY-MM-DD");
		else if (value) from = moment(today).subtract(cint(value) - 1, "months").startOf("month").format("YYYY-MM-DD");
		this.range = value ? { from_date: from, to_date: today } : {};
		this.load();
	}

	custom_changed() {
		if (this.period.get_value() !== "custom") return;
		const from_date = this.from_date.get_value();
		const to_date = this.to_date.get_value();
		if (from_date && to_date) {
			this.range = { from_date, to_date };
			this.load();
		}
	}

	load(fresh) {
		const args = {
			company: this.company.get_value() || undefined,
			department: this.department.get_value() || undefined,
			...(this.range || {}),
		};
		const key = JSON.stringify(args);
		if (!fresh && key === this.loaded_key) return;
		this.loaded_key = key;
		this.$body.html(`<div class="hrd-loading">${__("Loading…")}</div>`);
		frappe.call({
			method: "ms_hrms.hr_dashboard.get_dashboard",
			args,
			freeze: false,
			callback: (r) => {
				this.data = r.message;
				this.render();
			},
			error: () => this.$body.html(`<div class="hrd-empty">${__("Could not load the dashboard.")}</div>`),
		});
	}

	// Layout

	render() {
		const d = this.data;
		const period = `${frappe.datetime.str_to_user(d.period.from_date)} – ${frappe.datetime.str_to_user(d.period.to_date)}`;
		this.$body.html(`
			<div class="hrd-head">
				<div class="hrd-period">${__("Period")}: <b>${period}</b> · ${__("{0} employees", [d.people.length])}</div>
				<div class="hrd-tabs">${HRD_TABS.map((t) => `<button class="hrd-tab ${t.key === this.tab ? "active" : ""}" data-tab="${t.key}">${__(t.label)}${this.tab_badge(t.key)}</button>`).join("")}</div>
			</div>
			<div class="hrd-content"></div>`);
		this.$body.find(".hrd-tab").on("click", (e) => {
			this.tab = $(e.currentTarget).data("tab");
			localStorage.setItem("hrd-tab", this.tab);
			this.$body.find(".hrd-tab").removeClass("active");
			$(e.currentTarget).addClass("active");
			this.render_tab();
		});
		this.render_tab();
	}

	tab_badge(key) {
		if (key !== "decisions") return "";
		const d = this.data.decisions;
		const n = (d.review || []).length + (d.improve || []).length + (d.retain || []).length + (d.hire || []).length;
		return n ? ` <span class="hrd-badge">${n}</span>` : "";
	}

	render_tab() {
		this.charts = [];
		const $c = this.$body.find(".hrd-content").empty();
		this[`render_${this.tab}`]($c);
		this.draw_charts();
		$c.find("[data-employee]").on("click", (e) => {
			e.preventDefault();
			this.open_employee($(e.currentTarget).data("employee"));
		});
	}

	// Pieces

	esc(v) {
		return frappe.utils.escape_html(v == null ? "" : String(v));
	}

	num(v, digits = 0) {
		if (v == null) return "—";
		return format_number(v, null, Number.isInteger(v) ? 0 : digits);
	}

	money(v) {
		return v == null ? "—" : format_currency(v, this.data.currency, 0);
	}

	pct(v) {
		return v == null ? "—" : `${format_number(v, null, v % 1 ? 1 : 0)}%`;
	}

	kpi(label, value, sub = "", tone = "") {
		return `<div class="hrd-kpi ${tone}"><div class="hrd-kpi-label">${label}</div><div class="hrd-kpi-value">${value}</div>${sub ? `<div class="hrd-kpi-sub">${sub}</div>` : ""}</div>`;
	}

	score(v, kind) {
		if (v == null) return `<span class="hrd-score none">—</span>`;
		const levels = this.data.levels;
		const high = kind === "performance" ? levels.high_performance : levels.high_discipline;
		const low = kind === "performance" ? levels.low_performance : levels.low_discipline;
		const tone = v >= high ? "good" : v < low ? "bad" : "mid";
		return `<span class="hrd-score ${tone}">${this.num(v, v % 1 ? 1 : 0)}</span>`;
	}

	person_link(p) {
		return `<a class="hrd-person" data-employee="${this.esc(p.employee)}">${this.esc(p.employee_name || p.employee)}</a>`;
	}

	chart(id, title, options, extra = "") {
		this.charts.push({ id, options });
		return `<div class="hrd-card ${extra}"><div class="hrd-card-title">${title}</div><div id="${id}" class="hrd-chart"></div></div>`;
	}

	draw_charts() {
		for (const c of this.charts) {
			const el = document.getElementById(c.id);
			if (!el) continue;
			el.innerHTML = "";
			try {
				new frappe.Chart(el, Object.assign({ height: 220, truncateLegends: true, axisOptions: { xIsSeries: 1 } }, c.options));
			} catch (e) {
				el.innerHTML = `<div class="hrd-empty small">${__("No data")}</div>`;
			}
		}
	}

	// Series with their empty months dropped (Frappe Charts draws no gaps).
	series(labels, sets) {
		const keep = labels.map((_l, i) => sets.some((s) => s.values[i] != null));
		return {
			labels: labels.filter((_l, i) => keep[i]),
			datasets: sets.map((s) => ({ ...s, values: s.values.filter((_v, i) => keep[i]).map((v) => (v == null ? 0 : v)) })),
		};
	}

	table(columns, rows, empty) {
		if (!rows.length) return `<div class="hrd-empty">${empty || __("Nothing to show.")}</div>`;
		const id = `hrd-t-${Math.random().toString(36).slice(2, 8)}`;
		setTimeout(() => this.sortable(id, columns, rows), 0);
		return `<div class="hrd-table-wrap"><table class="hrd-table" id="${id}"><thead><tr>${columns
			.map((c, i) => `<th data-col="${i}" class="${c.num ? "num" : ""}">${c.label}</th>`)
			.join("")}</tr></thead><tbody>${this.rows(columns, rows)}</tbody></table></div>`;
	}

	rows(columns, rows) {
		return rows.map((r) => `<tr>${columns.map((c) => `<td class="${c.num ? "num" : ""}">${c.html(r)}</td>`).join("")}</tr>`).join("");
	}

	sortable(id, columns, rows) {
		const $t = $(`#${id}`);
		let state = { col: null, dir: 1 };
		$t.find("th").on("click", (e) => {
			const col = cint($(e.currentTarget).data("col"));
			const c = columns[col];
			if (!c.sort) return;
			state = { col, dir: state.col === col ? -state.dir : c.num ? -1 : 1 };
			const sorted = [...rows].sort((a, b) => {
				const x = c.sort(a), y = c.sort(b);
				if (x == null) return 1;
				if (y == null) return -1;
				return (x > y ? 1 : x < y ? -1 : 0) * state.dir;
			});
			$t.find("tbody").html(this.rows(columns, sorted));
			$t.find("th").removeClass("asc desc");
			$(e.currentTarget).addClass(state.dir > 0 ? "asc" : "desc");
			$t.find("[data-employee]").on("click", (ev) => {
				ev.preventDefault();
				this.open_employee($(ev.currentTarget).data("employee"));
			});
		});
	}

	// Decisions

	render_decisions($c) {
		const d = this.data.decisions;
		const perf = this.data.performance;
		let notes = `<div class="hrd-note">${__("These are suggestions worked out from the data, with their reasons. HR decides: review each case, talk to the employee and their manager, and document the decision.")}</div>`;
		if (!perf.has_data) {
			notes += `<div class="hrd-note warn">${__("No approved monthly evaluations in this period: decisions that need performance (reward, review of continuation, retention) wait for evaluations. Discipline is judged now.")}</div>`;
		}
		const counts = Object.keys(HRD_DECISIONS)
			.map((k) => `<a class="hrd-count ${HRD_DECISIONS[k].tone}" href="#hrd-${k}"><span><i class="hrd-mark"></i>${__(HRD_DECISIONS[k].label)}</span><b>${(d[k] || []).length}</b></a>`)
			.join("");
		const sections = ["review", "improve", "retain", "hire", "reward"].map((k) => this.decision_section(k, d[k] || [])).join("");
		$c.html(`${notes}<div class="hrd-counts">${counts}</div>${sections}`);
	}

	decision_section(key, items) {
		const def = HRD_DECISIONS[key];
		const body = items.length
			? `<div class="hrd-decisions">${items.map((i) => (key === "hire" ? this.hire_card(i) : this.decision_card(key, i))).join("")}</div>`
			: `<div class="hrd-empty small">${__("None in this period.")}</div>`;
		return `<section class="hrd-section" id="hrd-${key}"><h4 class="hrd-section-title ${def.tone}"><i class="hrd-mark"></i>${__(def.label)} <span class="text-muted">(${items.length})</span></h4><div class="hrd-section-hint">${__(def.hint)}</div>${body}</section>`;
	}

	decision_card(key, i) {
		let cost = "";
		if (key === "review" && i.replacement_cost) {
			cost = `<div class="hrd-cost"><div>${__("Monthly salary")}: <b>${this.money(i.monthly_salary)}</b></div><div>${__("Estimated replacement cost")}: <b>${this.money(i.replacement_cost)}</b></div></div>`;
		}
		return `<div class="hrd-decision ${HRD_DECISIONS[key].tone}">
			<div class="hrd-decision-head">${this.person_link(i)}<span class="hrd-scores">${__("Performance")} ${this.score(i.performance, "performance")} · ${__("Discipline")} ${this.score(i.discipline, "discipline")}</span></div>
			<div class="hrd-decision-sub">${this.esc(i.designation || "")}${i.department ? ` · ${this.esc(i.department)}` : ""}</div>
			<ul class="hrd-reasons">${i.reasons.map((r) => `<li>${this.esc(r)}</li>`).join("")}</ul>${cost}
			<button class="btn btn-xs btn-default" data-employee="${this.esc(i.employee)}">${__("Open file")}</button>
		</div>`;
	}

	hire_card(i) {
		let cost = "";
		if (i.new_employee_cost != null || i.overtime_cost_per_month != null) {
			cost = `<div class="hrd-cost">${i.overtime_cost_per_month != null ? `<div>${__("Overtime cost a month")}: <b>${this.money(i.overtime_cost_per_month)}</b></div>` : ""}${i.new_employee_cost != null ? `<div>${__("A new employee's salary")}: <b>${this.money(i.new_employee_cost)}</b></div>` : ""}</div>`;
		}
		return `<div class="hrd-decision blue">
			<div class="hrd-decision-head"><b>${this.esc(i.department)}</b><span class="hrd-scores">${__("{0} employees", [i.employees])}</span></div>
			<ul class="hrd-reasons">${i.reasons.map((r) => `<li>${this.esc(r)}</li>`).join("")}</ul>${cost}
		</div>`;
	}

	// Matrix

	render_matrix($c) {
		const levels = this.data.levels;
		const people = this.data.people.filter((p) => p.status !== "Left");
		const placed = people.filter((p) => p.performance_level && p.discipline_level);
		const unplaced = people.filter((p) => !(p.performance_level && p.discipline_level));
		// The monthly hours balance: where the official hours went (ms_hrms.hours_balance).
const HRD_HOURS = [
	{ key: "worked_in_shift", label: "Worked", color: "#1f9d55" },
	{ key: "leave", label: "Leave Hours", color: "#2490ef" },
	{ key: "permission", label: "Permissions", color: "#8a5cf5" },
	{ key: "grace", label: "Grace", color: "#b8c2cc" },
	{ key: "late", label: "Late", color: "#e0b100" },
	{ key: "early", label: "Early exit", color: "#f08a24" },
	{ key: "absent", label: "Absent", color: "#d93d3d" },
	{ key: "unexplained", label: "Unexplained", color: "#6b7280" },
];

// The 9-box grid: discipline from high (top) to low, performance from low to high.
		const rows = ["high", "mid", "low"], cols = ["low", "mid", "high"];
		const range = (level, kind) => {
			const low = kind === "performance" ? levels.low_performance : levels.low_discipline;
			const high = kind === "performance" ? levels.high_performance : levels.high_discipline;
			return level === "high" ? `≥ ${high}` : level === "low" ? `< ${low}` : `${low}–${high}`;
		};
		const cell = (d, p) => {
			const box = HRD_BOXES[`${p}-${d}`];
			const members = placed
				.filter((x) => x.discipline_level === d && x.performance_level === p)
				.sort((x, y) => y.performance + y.discipline - (x.performance + x.discipline));
			const chips = members
				.map((x) => `<a class="hrd-chip" data-employee="${this.esc(x.employee)}" title="${__("Performance")} ${x.performance} · ${__("Discipline")} ${x.discipline}">${this.esc(x.employee_name)}<small>${this.num(x.performance, 1)} · ${this.num(x.discipline)}</small></a>`)
				.join("");
			return `<div class="hrd-box ${box.tone}">
				<div class="hrd-box-head"><b>${__(box.label)}</b><span class="hrd-box-count">${members.length}</span></div>
				<div class="hrd-box-hint">${__(box.action)}</div>
				<div class="hrd-chips">${chips || `<span class="text-muted small">—</span>`}</div></div>`;
		};
		const grid = placed.length
			? `<div class="hrd-ninebox">
				<div class="hrd-nb-y">${__("Discipline")}</div>
				${rows.map((d) => `<div class="hrd-nb-row"><div class="hrd-nb-label">${__(d === "high" ? "High" : d === "mid" ? "Medium" : "Low")}<small>${range(d, "discipline")}</small></div>${cols.map((p) => cell(d, p)).join("")}</div>`).join("")}
				<div class="hrd-nb-row foot"><div></div>${cols.map((p) => `<div class="hrd-nb-label">${__(p === "high" ? "High" : p === "mid" ? "Medium" : "Low")}<small>${range(p, "performance")}</small></div>`).join("")}</div>
				<div class="hrd-nb-x">${__("Performance")}</div>
				<div class="hrd-nb-note">${__("Under each name: performance · discipline. Click a name to open the employee's file.")}</div></div>`
			: `<div class="hrd-empty">${__("The matrix needs approved monthly evaluations: no employee has one in this period.")}</div>`;
		const columns = [
			{ label: __("Employee"), html: (p) => this.person_link(p), sort: (p) => p.employee_name },
			{ label: __("Department"), html: (p) => this.esc(p.department || ""), sort: (p) => p.department },
			{ label: __("Discipline"), num: 1, html: (p) => this.score(p.discipline, "discipline"), sort: (p) => p.discipline },
			{ label: __("Why not on the matrix"), html: (p) => this.esc(p.performance == null ? __("No evaluation") : !p.enough_data ? __("Not enough attendance") : "") },
		];
		$c.html(`${grid}
			<div class="hrd-card"><div class="hrd-card-title">${__("Not on the matrix")} (${unplaced.length})</div>${this.table(columns, unplaced, __("Every employee is on the matrix."))}</div>`);
	}

	// Workforce

	render_overview($c) {
		const o = this.data.overview;
		const see = this.data.see_cost;
		const kpis = [
			this.kpi(__("Headcount"), this.num(o.headcount)),
			this.kpi(__("Joined"), this.num(o.joiners), __("in the period")),
			this.kpi(__("Leavers"), this.num(o.leavers), __("in the period")),
			this.kpi(__("Turnover"), this.pct(o.turnover), __("a year"), o.turnover > 20 ? "bad" : ""),
			this.kpi(__("Average service"), o.average_tenure == null ? "—" : __("{0} years", [this.num(o.average_tenure, 1)])),
			this.kpi(__("Average age"), o.average_age == null ? "—" : __("{0} years", [this.num(o.average_age, 1)])),
		];
		if (see) {
			kpis.push(this.kpi(__("Monthly payroll"), this.money(o.monthly_payroll), __("gross, average")));
			kpis.push(this.kpi(__("Cost per employee"), this.money(o.cost_per_employee), __("a month")));
			kpis.push(this.kpi(__("Overtime cost"), this.money(o.overtime_cost), __("in the period")));
			kpis.push(this.kpi(__("Attendance deductions"), this.money(o.penalty_amount), __("in the period")));
		}
		const t = o.trend;
		let html = `<div class="hrd-kpis">${kpis.join("")}</div><div class="hrd-grid">`;
		html += this.chart("hrd-c-head", __("Headcount"), { type: "line", data: { labels: t.labels, datasets: [{ name: __("Headcount"), values: t.headcount }] }, colors: ["#197B57"], lineOptions: { regionFill: 1 } });
		html += this.chart("hrd-c-flow", __("Joined and left"), { type: "bar", data: { labels: t.labels, datasets: [{ name: __("Joined"), values: t.joiners }, { name: __("Leavers"), values: t.leavers }] }, colors: ["#2490EF", "#E24C4C"] });
		if (see && t.cost) {
			html += this.chart("hrd-c-cost", __("Payroll cost (gross)"), { type: "bar", data: this.series(t.labels, [{ name: __("Payroll"), values: t.cost }]), colors: ["#0E3B2E"] }, "wide");
		}
		const depts = Object.entries(o.departments).sort((a, b) => b[1] - a[1]);
		html += this.chart("hrd-c-dept", __("Employees by department"), { type: "bar", data: { labels: depts.map((x) => x[0]), datasets: [{ name: __("Employees"), values: depts.map((x) => x[1]) }] }, colors: ["#5E64FF"], barOptions: { spaceRatio: 0.4 } }, "wide");
		html += this.chart("hrd-c-tenure", __("Years of service"), { type: "bar", data: { labels: o.tenure_bands.labels, datasets: [{ name: __("Employees"), values: o.tenure_bands.values }] }, colors: ["#29CD42"] });
		html += this.chart("hrd-c-age", __("Age"), { type: "bar", data: { labels: o.age_bands.labels, datasets: [{ name: __("Employees"), values: o.age_bands.values }] }, colors: ["#FFA00A"] });
		const genders = Object.entries(o.gender);
		html += this.chart("hrd-c-gender", __("Gender"), { type: "donut", data: { labels: genders.map((g) => __(g[0])), datasets: [{ values: genders.map((g) => g[1]) }] }, colors: ["#2490EF", "#F683AE", "#B8C2CC"] });
		$c.html(html + "</div>");
	}

	// Discipline

	render_discipline($c) {
		const d = this.data.discipline;
		const kpis = [
			this.kpi(__("Discipline index"), this.num(d.index), __("out of 100"), d.index != null && d.index < this.data.levels.low_discipline ? "bad" : ""),
			this.kpi(__("Attendance rate"), this.pct(d.attendance_rate)),
			this.kpi(__("Punctuality"), this.pct(d.punctuality)),
			this.kpi(__("Late days"), this.num(d.late_days)),
			this.kpi(__("Early exits"), this.num(d.early_exits)),
			this.kpi(__("Absent days"), this.num(d.absent_days)),
			this.kpi(__("Frequent absences"), this.num(d.high_bradford), __("Bradford factor above the level"), d.high_bradford ? "bad" : ""),
			this.kpi(__("Overtime hours"), this.num(d.overtime_hours, 1)),
			this.kpi(__("Permissions"), this.num(d.permissions)),
			this.kpi(__("Penalties"), this.num(d.penalties)),
		];
		const t = d.trend;
		let html = `<div class="hrd-kpis">${kpis.join("")}</div><div class="hrd-grid">`;
		html += this.chart("hrd-c-disc", __("Monthly trend"), {
			type: "line",
			data: this.series(t.labels, [{ name: __("Attendance rate"), values: t.attendance }, { name: __("Punctuality"), values: t.punctuality }, { name: __("Discipline index"), values: t.index }]),
			colors: ["#2490EF", "#FFA00A", "#197B57"],
		}, "wide");
		html += `<div class="hrd-card wide"><div class="hrd-card-title">${__("Late arrivals by department and weekday (% of days present)")}</div>${this.heatmap(d.heatmap)}</div></div>`;
		const people = this.data.people.filter((p) => p.status !== "Left");
		const columns = [
			{ label: __("Employee"), html: (p) => this.person_link(p), sort: (p) => p.employee_name },
			{ label: __("Department"), html: (p) => this.esc(p.department || ""), sort: (p) => p.department },
			{ label: __("Discipline"), num: 1, html: (p) => this.score(p.discipline, "discipline"), sort: (p) => p.discipline },
			{ label: __("Attendance"), num: 1, html: (p) => this.pct(p.attendance_rate), sort: (p) => p.attendance_rate },
			{ label: __("Punctuality"), num: 1, html: (p) => this.pct(p.punctuality), sort: (p) => p.punctuality },
			{ label: __("Late"), num: 1, html: (p) => this.num(p.late_days), sort: (p) => p.late_days },
			{ label: __("Absent"), num: 1, html: (p) => this.num(p.absent_days), sort: (p) => p.absent_days },
			{ label: __("Bradford"), num: 1, html: (p) => this.num(p.bradford), sort: (p) => p.bradford },
			{ label: __("Overtime"), num: 1, html: (p) => this.num(p.overtime_hours, 1), sort: (p) => p.overtime_hours },
			{ label: __("Change"), num: 1, html: (p) => this.change(p.discipline_change), sort: (p) => p.discipline_change },
		];
		html += `<div class="hrd-card"><div class="hrd-card-title">${__("Employees")} <span class="text-muted small">${__("click a heading to sort")}</span></div>${this.table(columns, people)}</div>`;
		$c.html(html);
	}

	change(v) {
		if (v == null) return "—";
		const tone = v > 0 ? "good" : v < 0 ? "bad" : "";
		return `<span class="hrd-change ${tone}">${v > 0 ? "▲" : v < 0 ? "▼" : ""} ${this.num(Math.abs(v), 1)}</span>`;
	}

	heatmap(h) {
		if (!h.departments.length) return `<div class="hrd-empty small">${__("No data")}</div>`;
		const max = Math.max(1, ...h.values.flat().filter((v) => v != null));
		const cell = (v) => {
			if (v == null) return `<td class="hrd-heat none">—</td>`;
			const a = Math.min(1, v / Math.max(max, 10));
			return `<td class="hrd-heat" style="--a:${a.toFixed(2)}">${this.num(v, v % 1 ? 1 : 0)}%</td>`;
		};
		return `<div class="hrd-table-wrap"><table class="hrd-table hrd-heatmap"><thead><tr><th>${__("Department")}</th>${h.weekdays.map((w) => `<th class="num">${this.esc(w)}</th>`).join("")}</tr></thead><tbody>${h.departments
			.map((dep, i) => `<tr><td>${this.esc(dep)}</td>${h.values[i].map(cell).join("")}</tr>`)
			.join("")}</tbody></table></div>`;
	}

	// Performance

	render_performance($c) {
		const p = this.data.performance;
		if (!p.has_data) {
			$c.html(`<div class="hrd-empty big">${__("No approved monthly evaluations in this period.")}<br><span class="text-muted">${__("Performance comes from the monthly Employee Evaluation. Once evaluations are approved, this tab, the matrix and the performance decisions fill in.")}</span><br><a class="btn btn-sm btn-default" href="/app/employee-evaluation">${__("Employee Evaluation")}</a></div>`);
			return;
		}
		const kpis = [
			this.kpi(__("Average score"), this.num(p.average, 1), __("out of 100")),
			this.kpi(__("Evaluated"), `${p.evaluated} / ${p.employees}`, __("employees")),
		];
		let html = `<div class="hrd-kpis">${kpis.join("")}</div><div class="hrd-grid">`;
		html += this.chart("hrd-c-pdist", __("Score distribution"), { type: "bar", data: { labels: p.distribution.labels, datasets: [{ name: __("Employees"), values: p.distribution.values }] }, colors: ["#5E64FF"] });
		html += this.chart("hrd-c-ptrend", __("Average score by month"), { type: "line", data: this.series(p.trend.labels, [{ name: __("Average score"), values: p.trend.average }]), colors: ["#197B57"] });
		html += "</div>";
		const people = this.data.people.filter((x) => x.performance != null);
		const columns = [
			{ label: __("Employee"), html: (x) => this.person_link(x), sort: (x) => x.employee_name },
			{ label: __("Department"), html: (x) => this.esc(x.department || ""), sort: (x) => x.department },
			{ label: __("Performance"), num: 1, html: (x) => this.score(x.performance, "performance"), sort: (x) => x.performance },
			{ label: __("Evaluations"), num: 1, html: (x) => this.num(x.evaluations), sort: (x) => x.evaluations },
			{ label: __("Change"), num: 1, html: (x) => this.change(x.performance_change), sort: (x) => x.performance_change },
			{ label: __("Discipline"), num: 1, html: (x) => this.score(x.discipline, "discipline"), sort: (x) => x.discipline },
		];
		html += `<div class="hrd-card"><div class="hrd-card-title">${__("Employees")}</div>${this.table(columns, people)}</div>`;
		$c.html(html);
	}

	// Hours

	render_hours($c) {
		this.hours_month = this.hours_month || moment(this.data.period.to_date).format("YYYY-MM");
		const months = [];
		for (let i = 0; i < 12; i++) months.push(moment(this.data.period.to_date).subtract(i, "months").format("YYYY-MM"));
		$c.html(`<div class="hrd-hours-head">
				<label>${__("Month")}</label>
				<select class="form-control input-sm hrd-month">${months.map((m) => `<option value="${m}" ${m === this.hours_month ? "selected" : ""}>${new Date(`${m}-01T00:00:00`).toLocaleDateString(frappe.boot.lang || "en", { month: "long", year: "numeric" })}</option>`).join("")}</select>
			</div><div class="hrd-hours-body"><div class="hrd-loading">${__("Loading…")}</div></div>`);
		$c.find(".hrd-month").on("change", (e) => {
			this.hours_month = e.target.value;
			this.load_hours($c);
		});
		this.load_hours($c);
	}

	load_hours($c) {
		const $body = $c.find(".hrd-hours-body").html(`<div class="hrd-loading">${__("Loading…")}</div>`);
		frappe.call({
			method: "ms_hrms.hours_balance.get_hours",
			args: { company: this.company.get_value() || undefined, department: this.department.get_value() || undefined, month: `${this.hours_month}-01` },
			callback: (r) => this.render_hours_body($body, r.message),
		});
	}

	hours_bar(r) {
		const total = Math.max(r.official, HRD_HOURS.reduce((sum, h) => sum + Math.max(0, r[h.key] || 0), 0)) || 1;
		return `<div class="hrd-hbar">${HRD_HOURS.filter((h) => r[h.key] > 0.05)
			.map((h) => `<i style="width:${(100 * r[h.key]) / total}%;background:${h.color}" title="${__(h.label)}: ${this.num(r[h.key], 1)}"></i>`)
			.join("")}</div>`;
	}

	render_hours_body($body, d) {
		const t = d.total;
		const share = (v) => (t.official ? ` (${this.num((100 * v) / t.official, 1)}%)` : "");
		const kpis = [
			this.kpi(__("Official hours"), this.num(t.official, 1), __("{0} working days", [t.working_days])),
			this.kpi(__("Worked"), this.num(t.worked_in_shift, 1), __("within the shift") + share(t.worked_in_shift)),
			this.kpi(__("Leave Hours"), this.num(t.leave, 1), share(t.leave)),
			this.kpi(__("Absent"), this.num(t.absent, 1), __("{0} days", [t.absent_days]) + share(t.absent), t.absent ? "bad" : ""),
			this.kpi(__("Late"), this.num(t.late, 1), __("{0} days", [t.late_days])),
			this.kpi(__("Early exit"), this.num(t.early, 1), __("{0} days", [t.early_days])),
			this.kpi(__("Permissions"), this.num(t.permission, 1), __("{0} requests", [t.permissions])),
			this.kpi(__("Overtime"), this.num(t.overtime, 1), __("approved")),
		];
		const legend = HRD_HOURS.map((h) => `<span class="hrd-hlegend"><i style="background:${h.color}"></i>${__(h.label)}</span>`).join("");
		let notes = "";
		if (t.no_shift_days) notes += `<div class="hrd-note warn">${__("{0} working days have no shift: counted at {1} hours a day, and lateness by the days marked late only.", [t.no_shift_days, d.default_hours])}</div>`;
		if (t.unrecorded_days) notes += `<div class="hrd-note warn">${__("{0} working days have no attendance, check-in or leave: counted as absent.", [t.unrecorded_days])}</div>`;
		if (t.unpunched_days) notes += `<div class="hrd-note">${__("{0} days present without check-ins: counted as worked in full.", [t.unpunched_days])}</div>`;
		const h = (key) => ({ label: __(HRD_HOURS.find((x) => x.key === key)?.label || key), num: 1, html: (r) => this.num(r[key], 1), sort: (r) => r[key] });
		const columns = [
			{ label: __("Employee"), html: (r) => this.person_link(r), sort: (r) => r.employee_name },
			{ label: __("Department"), html: (r) => this.esc(r.department || ""), sort: (r) => r.department },
			{ label: __("Days"), num: 1, html: (r) => this.num(r.working_days), sort: (r) => r.working_days },
			{ label: __("Official"), num: 1, html: (r) => `<b>${this.num(r.official, 1)}</b>`, sort: (r) => r.official },
			h("worked_in_shift"), h("leave"), h("absent"),
			{ label: __("Late"), num: 1, html: (r) => this.num(r.late, 1) + (r.late_days ? ` <small class="text-muted">(${r.late_days})</small>` : ""), sort: (r) => r.late },
			h("early"), h("grace"), h("permission"),
			{ label: __("Overtime"), num: 1, html: (r) => this.num(r.overtime, 1), sort: (r) => r.overtime },
			{ label: __("Unexplained"), num: 1, html: (r) => (Math.abs(r.unexplained) >= 4 ? `<span class="hrd-score bad">${this.num(r.unexplained, 1)}</span>` : this.num(r.unexplained, 1)), sort: (r) => Math.abs(r.unexplained) },
			{ label: __("Where the hours went"), html: (r) => this.hours_bar(r) },
		];
		const dept_columns = [
			{ label: __("Department"), html: (r) => this.esc(r.department), sort: (r) => r.department },
			{ label: __("Employees"), num: 1, html: (r) => this.num(r.employees), sort: (r) => r.employees },
			{ label: __("Official"), num: 1, html: (r) => this.num(r.official, 1), sort: (r) => r.official },
			h("worked_in_shift"), h("leave"), h("absent"), h("late"), h("early"), h("permission"),
			{ label: __("Overtime"), num: 1, html: (r) => this.num(r.overtime, 1), sort: (r) => r.overtime },
			{ label: __("Where the hours went"), html: (r) => this.hours_bar(r) },
		];
		$body.html(`<div class="hrd-kpis">${kpis.join("")}</div>${notes}
			<div class="hrd-card"><div class="hrd-card-title">${__("Where the official hours went")}</div>${this.hours_bar(t)}<div class="hrd-hlegends">${legend}</div></div>
			<div class="hrd-card"><div class="hrd-card-title">${__("Employees")} <span class="text-muted small">${__("hours; click a heading to sort")}</span></div>${this.table(columns, d.rows)}</div>
			<div class="hrd-card"><div class="hrd-card-title">${__("Departments")}</div>${this.table(dept_columns, d.departments)}</div>`);
		$body.find("[data-employee]").on("click", (e) => {
			e.preventDefault();
			this.open_employee($(e.currentTarget).data("employee"));
		});
	}

	// Departments

	render_departments($c) {
		const see = this.data.see_cost;
		const columns = [
			{ label: __("Department"), html: (r) => this.esc(r.department), sort: (r) => r.department },
			{ label: __("Employees"), num: 1, html: (r) => this.num(r.employees), sort: (r) => r.employees },
			{ label: __("Discipline"), num: 1, html: (r) => this.score(r.discipline, "discipline"), sort: (r) => r.discipline },
			{ label: __("Performance"), num: 1, html: (r) => this.score(r.performance, "performance"), sort: (r) => r.performance },
			{ label: __("Absent days"), num: 1, html: (r) => this.num(r.absent_days), sort: (r) => r.absent_days },
			{ label: __("Late days"), num: 1, html: (r) => this.num(r.late_days), sort: (r) => r.late_days },
			{ label: __("Overtime hours"), num: 1, html: (r) => this.num(r.overtime_hours, 1), sort: (r) => r.overtime_hours },
			{ label: __("Stars"), num: 1, html: (r) => this.num(r.stars), sort: (r) => r.stars },
			{ label: __("Risk zone"), num: 1, html: (r) => (r.at_risk ? `<span class="hrd-score bad">${r.at_risk}</span>` : "0"), sort: (r) => r.at_risk },
		];
		if (see) columns.push({ label: __("Monthly salaries"), num: 1, html: (r) => this.money(r.monthly_salary), sort: (r) => r.monthly_salary });
		const rows = this.data.departments;
		let html = `<div class="hrd-grid">`;
		html += this.chart("hrd-c-ddisc", __("Discipline by department"), {
			type: "bar",
			data: { labels: rows.map((r) => r.department), datasets: [{ name: __("Discipline"), values: rows.map((r) => r.discipline || 0) }] },
			colors: ["#197B57"],
		}, "wide");
		html += `</div><div class="hrd-card">${this.table(columns, rows)}</div>`;
		$c.html(html);
	}

	// One employee

	open_employee(employee) {
		frappe.call({
			method: "ms_hrms.hr_dashboard.get_employee",
			args: { employee, to_date: this.data.period.to_date },
			callback: (r) => this.show_employee(r.message),
		});
	}

	employee_hours(months) {
		const rows = (months || []).filter((m) => m.working_days).reverse();
		if (!rows.length) return `<div class="hrd-empty small">${__("No working days in the last 12 months.")}</div>`;
		const cell = (v) => `<td class="num">${this.num(v, 1)}</td>`;
		return `<div class="hrd-table-wrap"><table class="hrd-table"><thead><tr>
			<th>${__("Month")}</th><th class="num">${__("Official")}</th>${["worked_in_shift", "leave", "absent", "late", "early", "grace", "permission"].map((k) => `<th class="num">${__(HRD_HOURS.find((h) => h.key === k).label)}</th>`).join("")}
			<th class="num">${__("Overtime")}</th><th class="num">${__("Unexplained")}</th><th>${__("Where the hours went")}</th></tr></thead><tbody>${rows
			.map((m) => `<tr><td>${new Date(`${m.month}-01T00:00:00`).toLocaleDateString(frappe.boot.lang || "en", { month: "short", year: "numeric" })}</td><td class="num"><b>${this.num(m.official, 1)}</b></td>${["worked_in_shift", "leave", "absent", "late", "early", "grace", "permission"].map((k) => cell(m[k])).join("")}${cell(m.overtime)}${cell(m.unexplained)}<td>${this.hours_bar(m)}</td></tr>`)
			.join("")}</tbody></table></div>`;
	}

	show_employee(e) {
		const s = e.summary;
		const emp = e.employee;
		const dialog = new frappe.ui.Dialog({ title: emp.employee_name, size: "extra-large" });
		const service = s.service_months == null ? "—" : s.service_months >= 12 ? __("{0} years", [this.num(s.service_months / 12, 1)]) : __("{0} months", [s.service_months]);
		const quadrant = s.quadrant ? `<span class="hrd-pill ${HRD_QUADRANTS[s.quadrant].tone}">${__(HRD_QUADRANTS[s.quadrant].label)}</span>` : "";
		const decisions = (this.data.people.find((p) => p.employee === emp.employee) || {}).decisions || [];
		const decision_pills = decisions.map((k) => `<span class="hrd-pill ${HRD_DECISIONS[k].tone}">${__(HRD_DECISIONS[k].label)}</span>`).join("");
		const peers = e.peers
			? `<div class="hrd-peers">${__("Among {0} {1}", [e.peers.count, this.esc(e.peers.designation)])}:
				${e.peers.discipline_rank != null ? `<span>${__("discipline better than {0}% (average {1})", [e.peers.discipline_rank, this.num(e.peers.discipline_average, 1)])}</span>` : ""}
				${e.peers.performance_rank != null ? `<span>${__("performance better than {0}% (average {1})", [e.peers.performance_rank, this.num(e.peers.performance_average, 1)])}</span>` : ""}</div>`
			: "";
		const kpis = [
			this.kpi(__("Discipline"), this.score(s.discipline, "discipline"), this.change(s.discipline_change)),
			this.kpi(__("Performance"), this.score(s.performance, "performance"), s.evaluations ? __("{0} evaluations", [s.evaluations]) : __("No evaluation")),
			this.kpi(__("Attendance"), this.pct(s.attendance_rate)),
			this.kpi(__("Punctuality"), this.pct(s.punctuality)),
			this.kpi(__("Absent days"), this.num(s.absent_days), `${__("Bradford")} ${this.num(s.bradford)}`),
			this.kpi(__("Overtime"), this.num(s.overtime_hours, 1), __("{0} a month", [this.num(s.overtime_per_month, 1)])),
			this.kpi(__("Service"), service),
			this.kpi(__("Since last raise"), s.months_since_raise == null ? "—" : __("{0} months", [s.months_since_raise])),
		];
		if (e.see_cost) kpis.push(this.kpi(__("Monthly salary"), format_currency(s.monthly_salary, e.currency, 0)));
		const ids = { disc: `hrd-e-d-${emp.employee}`, perf: `hrd-e-p-${emp.employee}`, ot: `hrd-e-o-${emp.employee}`, cost: `hrd-e-c-${emp.employee}` };
		const events = e.events.length
			? `<ul class="hrd-events">${e.events.map((ev) => `<li class="${ev.kind}"><span>${frappe.datetime.str_to_user(ev.date)}</span>${this.esc(ev.text)}</li>`).join("")}</ul>`
			: `<div class="hrd-empty small">${__("No events in the last 12 months.")}</div>`;
		dialog.$body.html(`<div class="hrd hrd-employee" dir="${frappe.utils.is_rtl() ? "rtl" : "ltr"}">
			<div class="hrd-e-head">
				<div><b>${this.esc(emp.designation || "")}</b>${emp.department ? ` · ${this.esc(emp.department)}` : ""} · <a href="/app/employee/${encodeURIComponent(emp.employee)}">${this.esc(emp.employee)}</a></div>
				<div class="hrd-pills">${quadrant}${decision_pills}</div>
			</div>
			${peers}
			<div class="hrd-kpis small">${kpis.join("")}</div>
			<div class="hrd-grid">
				<div class="hrd-card wide"><div class="hrd-card-title">${__("Discipline over 12 months")}</div><div id="${ids.disc}" class="hrd-chart"></div></div>
				<div class="hrd-card"><div class="hrd-card-title">${__("Monthly evaluation")}</div><div id="${ids.perf}" class="hrd-chart"></div></div>
				<div class="hrd-card"><div class="hrd-card-title">${__("Overtime hours")}</div><div id="${ids.ot}" class="hrd-chart"></div></div>
				${e.see_cost ? `<div class="hrd-card wide"><div class="hrd-card-title">${__("Gross pay")}</div><div id="${ids.cost}" class="hrd-chart"></div></div>` : ""}
				<div class="hrd-card wide"><div class="hrd-card-title">${__("Monthly hours balance")}</div>${this.employee_hours(e.hours)}</div>
				<div class="hrd-card wide"><div class="hrd-card-title">${__("Events")}</div>${events}</div>
			</div></div>`);
		dialog.show();
		const t = e.series;
		const draw = (id, options) => {
			const el = document.getElementById(id);
			if (!el) return;
			try {
				new frappe.Chart(el, Object.assign({ height: 200, axisOptions: { xIsSeries: 1 } }, options));
			} catch (err) {
				el.innerHTML = `<div class="hrd-empty small">${__("No data")}</div>`;
			}
		};
		setTimeout(() => {
			draw(ids.disc, { type: "line", data: this.series(t.labels, [{ name: __("Discipline index"), values: t.discipline }, { name: __("Attendance rate"), values: t.attendance }, { name: __("Punctuality"), values: t.punctuality }]), colors: ["#197B57", "#2490EF", "#FFA00A"] });
			if (t.performance.some((v) => v != null)) draw(ids.perf, { type: "line", data: this.series(t.labels, [{ name: __("Score"), values: t.performance }]), colors: ["#5E64FF"] });
			else $(`#${ids.perf}`).html(`<div class="hrd-empty small">${__("No evaluation")}</div>`);
			draw(ids.ot, { type: "bar", data: { labels: t.labels, datasets: [{ name: __("Hours"), values: t.overtime }] }, colors: ["#FFA00A"] });
			if (e.see_cost) draw(ids.cost, { type: "bar", data: this.series(t.labels, [{ name: __("Gross pay"), values: t.cost.map((v) => v || null) }]), colors: ["#0E3B2E"] });
		}, 300);
	}
}

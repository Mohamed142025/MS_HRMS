frappe.query_reports["Monthly Hours Balance"] = {
	filters: [
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			default: frappe.datetime.month_start(),
			reqd: 1,
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			default: frappe.datetime.month_end(),
			reqd: 1,
			description: __("Counted up to yesterday"),
		},
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company" },
		{ fieldname: "department", label: __("Department"), fieldtype: "Link", options: "Department" },
	],
	formatter(value, row, column, data, default_formatter) {
		// Hours as hours and minutes: 1.9 is 1:54.
		if (column.hours_minutes && value !== null && value !== undefined && value !== "") {
			const minutes = Math.round(Math.abs(value) * 60);
			const sign = value < 0 && minutes ? "-" : "";
			value = `${sign}${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}`;
			value = `<div style="text-align: right">${value}</div>`;
		} else {
			value = default_formatter(value, row, column, data);
		}
		if (column.fieldname === "unexplained" && data && Math.abs(data.unexplained) >= 4) {
			value = `<span style="color: var(--red-600); font-weight: 600">${value}</span>`;
		}
		return value;
	},
};

// Sales incentives (sales_incentive): each month's incentive filled as a percentage of the
// month's target.
frappe.ui.form.on("Sales Person", {
	custom_fill_incentives(frm) {
		if (frm.is_new() || frm.is_dirty()) {
			frappe.msgprint(__("Save the sales person first."));
			return;
		}
		frappe.call({
			method: "ms_hrms.sales_incentive.get_incentives_from_target",
			args: { sales_person: frm.doc.name, percent: frm.doc.custom_incentive_percent_of_target },
			freeze: true,
			callback({ message }) {
				frm.clear_table("custom_incentive_months");
				(message || []).forEach((row) => frm.add_child("custom_incentive_months", row));
				frm.refresh_field("custom_incentive_months");
				frm.dirty();
				frappe.show_alert({ message: __("Monthly incentives filled: save to keep them."), indicator: "green" });
			},
		});
	},
});

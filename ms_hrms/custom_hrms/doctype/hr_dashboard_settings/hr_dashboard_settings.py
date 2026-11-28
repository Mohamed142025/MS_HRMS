"""Access, periods and levels of the HR Dashboard (ms_hrms.hr_dashboard)."""

import frappe
from frappe import _
from frappe.model.document import Document


class HRDashboardSettings(Document):
	def validate(self):
		if self.low_performance >= self.high_performance:
			frappe.throw(_("Low performance must be below high performance."))
		if self.low_discipline >= self.high_discipline:
			frappe.throw(_("Low discipline must be below high discipline."))

	def on_update(self):
		from ms_hrms.hr_dashboard import sync_page_roles

		sync_page_roles()

# Copyright (c) 2026 Lumen Solutions. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
# Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions.

import frappe
from frappe import _
from frappe.model.document import Document

from lumen_reports import schedules


class LumenReportSchedule(Document):
	def validate(self):
		if bool(self.dashboard) == bool(self.report_key):
			frappe.throw(_("Choose a dashboard or a registered report, one of the two"))

		# whoever sets up the schedule must be able to see what it sends
		# themselves; each recipient is checked again at send time
		if self.report_key:
			schedules.prepare_report(self)
		elif not frappe.has_permission("Lumen Dashboard", "read", self.dashboard):
			frappe.throw(_("You cannot read this dashboard"), frappe.PermissionError)

		readers = schedules.readers(self.report_key) if self.report_key else set()
		seen = set()
		for row in list(self.recipients or []):
			if row.user in seen:
				self.remove(row)
				continue
			seen.add(row.user)
			if not self.enabled:
				# a schedule that is off sends to nobody. Judging its list anyway
				# meant that once someone on it had left, it could not be
				# switched off at all
				continue
			enabled, user_type = frappe.db.get_value("User", row.user, ["enabled", "user_type"]) or (0, None)
			# someone whose only role is the report's own has no desk, so Frappe
			# files them as a website user. Lumen Auditor is exactly that
			if not enabled or (user_type != "System User" and row.user not in readers):
				frappe.throw(
					_("{0} cannot receive reports: only active users of this site can").format(row.user)
				)
		if not self.recipients:
			frappe.throw(_("Add at least one recipient"))

		if self.frequency == "Monthly":
			self.day_of_month = max(1, min(28, int(self.day_of_month or 1)))

		self.next_run = schedules.next_run(self) if self.enabled else None

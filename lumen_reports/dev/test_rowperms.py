# Copyright (c) 2026 Lumen Solutions. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
# Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions.
"""Does a row restriction reach BOTH engines?

query_engine runs through frappe.get_list, which applies User Permissions and
permission query conditions. report_engine builds its own query with frappe.qb
and checks only `frappe.has_permission(doctype, "read")`. If a User Permission
narrows someone to one customer, a line-item widget must narrow with it, or the
listing's claim that nobody sees more than their role allows is not true.

Two passes. `run_probe` makes three small doctypes of its own and drops them
after, so it runs on any bench and any Frappe version, ERPNext or not. `run`
does that first, then asks the same of real invoices where there are any.

bench --site <site> execute lumen_reports.dev.test_rowperms.run
bench --site <site> execute lumen_reports.dev.test_rowperms.cleanup
"""

import json

import frappe

from lumen_reports import query_engine, report_engine
from lumen_reports.dev.test_perms import _user

VIEWER = "rowperm.viewer@test.local"
PARENT = "Sales Invoice"
CHILD = "Sales Invoice Item"


GROUP, LINE, NOTE = "Lumen Row Group", "Lumen Row Line", "Lumen Row Note"


def _probe_fields(*fields):
	return [{"fieldname": f, "fieldtype": kind, "label": f.title(), **extra} for f, kind, extra in fields]


def _make_probe():
	_drop_probe()
	reads = [{"role": "System Manager", "read": 1, "write": 1, "create": 1, "delete": 1}, {"role": "Lumen Viewer", "read": 1}]
	link = ("Link", {"options": GROUP})
	for doc in (
		{"name": GROUP, "autoname": "field:title", "permissions": reads,
		 "fields": _probe_fields(("title", "Data", {"unique": 1, "reqd": 1}), ("secret", "Data", {}))},
		{"name": LINE, "istable": 1, "fields": _probe_fields(("qty", "Int", {}))},
		{"name": NOTE, "autoname": "hash", "permissions": reads,
		 # `second` points at the same doctype as `first` and is exempt from User
		 # Permissions itself, so only the restriction on the group it leads to
		 # can keep that group's fields out of sight
		 "fields": _probe_fields(
			("first", *link), ("second", "Link", {"options": GROUP, "ignore_user_permissions": 1}),
			("lines", "Table", {"options": LINE}))},
	):
		frappe.get_doc({"doctype": "DocType", "module": "Lumen Reports", "custom": 1, **doc}).insert(ignore_permissions=True)
	for title in ("Mine", "Theirs"):
		frappe.get_doc({"doctype": GROUP, "title": title, "secret": f"{title} only"}).insert()
	# two of mine, one of them leading on to a group that is not, and three of theirs
	for first, second, lines in (("Mine", "Mine", 1), ("Mine", "Theirs", 2), *[("Theirs", "Theirs", 3)] * 3):
		frappe.get_doc({"doctype": NOTE, "first": first, "second": second, "lines": [{"qty": 1}] * lines}).insert()


def _drop_probe():
	frappe.db.delete("User Permission", {"allow": GROUP})
	for doctype in (NOTE, LINE, GROUP):
		if frappe.db.exists("DocType", doctype):
			frappe.delete_doc("DocType", doctype, force=True, ignore_permissions=True)
		frappe.db.sql_ddl(f"drop table if exists `tab{doctype}`")
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- dropping a table commits by itself anyway


def run_probe():
	out = {}
	_user(VIEWER, ["Lumen Viewer"])
	_make_probe()
	try:
		frappe.get_doc(
			{"doctype": "User Permission", "user": VIEWER, "allow": GROUP, "for_value": "Mine"}
		).insert(ignore_permissions=True)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- fixtures must survive the reads below

		count = {"aggregate": {"function": "count"}}
		lines = {"doctype": LINE, "parent_doctype": NOTE, **count}

		def through(*links):
			"""The secrets on show when a list pulls them through these links."""
			fields = [{"field": "secret", "via": {"link_field": link, "doctype": GROUP}} for link in links]
			got = report_engine.execute({"doctype": NOTE, "fields": fields, "limit": 50})
			return {v for row in got["rows"] for v in row.values() if str(v).endswith(" only")}

		out["everyone_else_sees_all"] = (
			query_engine.execute({"doctype": NOTE, **count})["value"] == 5
			and report_engine.execute(lines)["value"] == 12
			and through("first", "second") == {"Mine only", "Theirs only"}
		)
		frappe.set_user(VIEWER)
		try:
			out["documents"] = query_engine.execute({"doctype": NOTE, **count})["value"] == 2
			out["their_lines"] = report_engine.execute(lines)["value"] == 3
			out["their_lines_through_the_front"] = query_engine.execute(lines)["value"] == 3
			out["one_link"] = through("second") == {"Mine only"}
			out["two_links_to_one_doctype"] = through("first", "second") == {"Mine only"}
		finally:
			frappe.set_user("Administrator")
	finally:
		_drop_probe()
	out["failed"] = [k for k, v in out.items() if v is False]
	print(json.dumps(out, indent=1, default=str))
	return out


def _pick_customer():
	if not frappe.db.exists("DocType", PARENT):
		return None
	rows = frappe.db.sql(
		"""select customer, count(name) as n from `tabSales Invoice`
		   where docstatus = 1 group by customer order by n desc limit 1""",
		as_dict=True,
	)
	return rows[0].customer if rows else None


def run():
	out = {"probe_failed": run_probe()["failed"]}
	out["probe"] = not out["probe_failed"]
	customer = _pick_customer()
	if not customer:
		print(json.dumps({**out, "invoices": "no submitted Sales Invoices on this bench", "all_ok": out["probe"]}))
		return
	out["customer"] = customer

	_user(VIEWER, ["Lumen Viewer"])
	# the viewer must be able to read invoices at all, or both engines refuse
	for role in ("Accounts User",):
		if frappe.db.exists("Role", role):
			user = frappe.get_doc("User", VIEWER)
			user.add_roles(role)

	# restrict them to ONE customer
	frappe.db.delete("User Permission", {"user": VIEWER})
	frappe.get_doc(
		{"doctype": "User Permission", "user": VIEWER, "allow": "Customer", "for_value": customer}
	).insert(ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- fixtures must survive the reads below

	totals = {}
	totals["all_invoices"] = frappe.db.count(PARENT, {"docstatus": 1})
	totals["their_invoices"] = frappe.db.count(PARENT, {"docstatus": 1, "customer": customer})
	out["totals"] = totals
	if totals["their_invoices"] >= totals["all_invoices"]:
		out["note"] = "only one customer has invoices, the test cannot tell the engines apart"

	frappe.set_user(VIEWER)
	try:
		# document grain, through get_list
		doc_level = query_engine.execute(
			{"doctype": PARENT, "aggregate": {"function": "count"}, "filters": [["docstatus", "=", 1]]}
		)["value"]
		# line grain, through report_engine
		line_level = report_engine.execute(
			{
				"doctype": CHILD,
				"parent_doctype": PARENT,
				"aggregate": {"function": "count"},
				"filters": [["docstatus", "=", 1]],
			}
		)["value"]
		# the same line grain reached through the public entry point
		via_engine = query_engine.execute(
			{
				"doctype": CHILD,
				"parent_doctype": PARENT,
				"aggregate": {"function": "count"},
				"filters": [["docstatus", "=", 1]],
			}
		)["value"]
	finally:
		frappe.set_user("Administrator")

	out["doc_grain_seen"] = doc_level
	out["line_grain_seen"] = line_level
	out["line_grain_via_query_engine"] = via_engine

	all_lines = frappe.db.sql(
		"""select count(c.name) as n from `tabSales Invoice Item` c
		   join `tabSales Invoice` p on p.name = c.parent where p.docstatus = 1""",
	)[0][0]
	their_lines = frappe.db.sql(
		"""select count(c.name) as n from `tabSales Invoice Item` c
		   join `tabSales Invoice` p on p.name = c.parent
		   where p.docstatus = 1 and p.customer = %(c)s""",
		{"c": customer},
	)[0][0]
	out["all_lines"] = all_lines
	out["their_lines"] = their_lines

	out["doc_grain_restricted"] = doc_level == totals["their_invoices"]
	out["line_grain_restricted"] = line_level == their_lines
	out["line_grain_via_engine_restricted"] = via_engine == their_lines
	out["no_leak"] = not (line_level == all_lines and all_lines != their_lines)
	# the check can only prove anything when more than one customer has invoices
	out["meaningful"] = their_lines < all_lines and totals["their_invoices"] < totals["all_invoices"]

	out["all_ok"] = all(v for v in out.values() if isinstance(v, bool))
	print(json.dumps(out, indent=1, default=str))


def cleanup():
	frappe.set_user("Administrator")
	frappe.db.delete("User Permission", {"user": VIEWER})
	if frappe.db.exists("User", VIEWER):
		frappe.delete_doc("User", VIEWER, force=True, ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- dev cleanup run from bench execute
	print("cleaned")

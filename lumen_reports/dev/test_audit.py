# Copyright (c) 2026 Lumen Solutions. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
# Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions.
"""The consolidated audit trail, against whatever changes this bench holds.

It runs unchanged on a bare Frappe site and on one with ERPNext data. Anything
that needs evidence the bench does not have is reported as absent rather than
asserted, so the check never passes by accident and never fails for having less
data than the machine next door.

bench --site <site> execute lumen_reports.dev.test_audit.run
bench --site <site> execute lumen_reports.dev.test_audit.cleanup
"""

import json
from unittest.mock import patch

import frappe
from frappe.model.delete_doc import delete_dynamic_links

from lumen_reports import audit
from lumen_reports.dev.test_perms import _user
from lumen_reports.integrations import sources

AUDITOR = "audit.auditor@test.local"  # holds Lumen Auditor and nothing else
OUTSIDER = "audit.outsider@test.local"  # holds a Lumen role, but not the auditor one

WIDE = {"from_date": "2000-01-01", "to_date": "2099-01-01"}

KEY = "lumen_reports.audit_trail"
PROBE = "Lumen Audit Probe"  # a submittable doctype made for this check and dropped after


def _as(user, fn, *args, **kwargs):
	frappe.set_user(user)
	try:
		return fn(*args, **kwargs)
	finally:
		frappe.set_user("Administrator")


def _busiest_doctype():
	"""Whichever doctype this bench has the most recorded changes for."""
	rows = frappe.db.sql(
		"""select ref_doctype, count(name) as n from `tabVersion`
		   group by ref_doctype order by n desc limit 1""",
		as_dict=True,
	)
	return rows[0].ref_doctype if rows else None


def _throws(fn):
	try:
		fn()
		return False
	except Exception:
		frappe.clear_last_message()
		return True



def _http_refusal(path: str, verb: str) -> str:
	"""What frappe.handler.is_valid_http_method says to a request of this verb.

	Empty means it got through. This is the gate that runs before the function
	does, and it answers in the same words as a permission error, which is why
	a wrong verb is so easy to mistake for a missing role."""
	from frappe import handler

	class _Request:
		method = verb

	fn = frappe.get_attr(path)
	was = getattr(frappe.local, "request", None)
	frappe.local.request = _Request()
	try:
		handler.is_valid_http_method(fn)
		return ""
	except Exception as e:
		msg = frappe.utils.strip_html(str(e))
		frappe.clear_last_message()
		return msg or "refused"
	finally:
		frappe.local.request = was


def _make_probe():
	"""One document through its whole life, and one thrown away.

	Nothing on a development bench is ever cancelled or amended by accident, so
	the two actions an auditor asks about first had never met real rows here."""
	_drop_probe()
	frappe.get_doc(
		{
			"doctype": "DocType", "name": PROBE, "module": "Lumen Reports", "custom": 1,
			"is_submittable": 1, "track_changes": 1, "autoname": "hash",
			"fields": [
				{"fieldname": "title", "fieldtype": "Data", "label": "Probe Title"},
				{"fieldname": "branch", "fieldtype": "Data", "label": "Branch"},
				{"fieldname": "amended_from", "fieldtype": "Link", "label": "Amended From",
				 "options": PROBE, "read_only": 1, "no_copy": 1},
			],
			"permissions": [
				{"role": "System Manager", "read": 1, "write": 1, "create": 1, "submit": 1,
				 "cancel": 1, "amend": 1, "delete": 1}
			],
		}
	).insert(ignore_permissions=True)

	first = frappe.get_doc({"doctype": PROBE, "title": "one", "branch": "North"}).insert()
	first.title = "two"
	first.save()
	first.submit()
	first.cancel()
	again = frappe.copy_doc(first)
	again.amended_from = first.name
	again.docstatus = 0
	again.insert()
	again.submit()
	gone = frappe.get_doc({"doctype": PROBE, "title": "draft", "branch": "North"}).insert()
	gone.title = "about to go"
	gone.save()
	# Frappe erases a deleted document's history in a background job. Run it here
	# and now, or the answer depends on whether a worker got to it first
	with patch.object(frappe, "enqueue", lambda *args, **kwargs: None):
		gone.delete()
	delete_dynamic_links(PROBE, gone.name)
	other = frappe.get_doc({"doctype": PROBE, "title": "elsewhere", "branch": "South"}).insert()
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the report reads what was really saved
	return first.name, again.name, gone.name, other.name


def _drop_probe():
	if frappe.db.exists("DocType", PROBE):
		frappe.delete_doc("DocType", PROBE, force=True, ignore_permissions=True)
	# deleting a doctype leaves its table behind, rows and all, and the next run
	# would find the documents of this one
	frappe.db.sql_ddl(f"drop table if exists `tab{PROBE}`")
	for doctype, field in (("Version", "ref_doctype"), ("Deleted Document", "deleted_doctype")):
		frappe.db.delete(doctype, {field: PROBE})
	frappe.db.delete("Deleted Document", {"deleted_doctype": "DocType", "deleted_name": PROBE})
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- dropping a table commits by itself anyway


def _identity(rows):
	return [
		tuple(r[k] for k in ("change_on", "doctype", "document", "version_id", "action", "field", "old_value", "new_value"))
		for r in rows
	]


def _walked(size, **filters):
	"""Every page, end to end, the way someone pressing Older reads them."""
	rows, cursor, pages = [], None, 0
	while pages < 2000:
		page = audit.trail(cursor=cursor, page_length=size, **filters)
		assert len(page["rows"]) <= size
		rows += page["rows"]
		pages += 1
		cursor = page["next"]
		if not cursor:
			return rows, pages
	raise AssertionError("the walk never reached the end")


def _whole(**filters):
	"""The same answer with nothing to stitch: one batch larger than the site."""
	with patch.multiple(audit, SMALLEST_BATCH=10**7, LARGEST_BATCH=10**7, MAX_ROWS=10**7):
		return audit.trail(**filters)["rows"]


def _lifecycle(out):
	first, again, gone, other = _make_probe()
	try:
		scope = {**WIDE, "doctype": [PROBE]}
		rows = _whole(**scope)
		said = {}
		for r in rows:
			said.setdefault(r["document"], []).append(r["action"])
		out["cancel_is_reported"] = said.get(first, []).count("Cancelled") == 1
		out["submit_is_reported"] = said[first].count("Submitted") == 1 and said[again].count("Submitted") == 1
		out["creation_is_reported"] = said[first].count("Created") == 1
		out["amendment_is_reported"] = said[again].count("Amended") == 1 and "Created" not in said[again]
		out["deletion_is_reported"] = said[gone] == ["Deleted"]
		out["erased_history_is_admitted"] = any("erases the earlier changes" in n for n in audit.trail(**scope)["notes"])
		untouched = audit.trail(**{**scope, "from_date": "2029-01-01"})["notes"]
		out["and_only_when_there_is_some"] = not any("erases the earlier changes" in n for n in untouched)
		out["newest_first"] = [r["change_on"] for r in rows] == sorted((r["change_on"] for r in rows), reverse=True)

		title = [r for r in rows if r["document"] == first and r["field"] == "title"]
		out["old_and_new_value"] = [(r["old_value"], r["new_value"]) for r in title] == [("one", "two")]
		out["amendment_is_numbered"] = {r["amendment_no"] for r in rows if r["document"] == again} == {1}
		out["status_is_current"] = {
			(r["document"], r["document_status"]) for r in rows
		} == {(first, "Cancelled"), (again, "Submitted"), (gone, "Deleted"), (other, "Draft")}

		# a filter on the document must still find the document that is gone
		north = _whole(**scope, branch="North")
		out["filter_keeps_the_deleted"] = any(r["action"] == "Deleted" for r in north)
		out["filter_drops_the_rest"] = other not in {r["document"] for r in north}
		for action in ("Cancelled", "Amended", "Deleted", "Created"):
			only = _whole(**scope, action=[action])
			out[f"action_{action.lower()}"] = bool(only) and {r["action"] for r in only} == {action}
		named = _whole(**scope, field="title")
		out["field_filter"] = bool(named) and {r["field"] for r in named} == {"title"}

		# ---- pages. Tiny batches, so that every seam there can be is crossed
		whole = _identity(rows)
		with patch.multiple(audit, SMALLEST_BATCH=2, LARGEST_BATCH=3):
			for size in (1, 2, 3, 5):
				got, pages = _walked(size, **scope)
				out[f"pages_of_{size}_lose_nothing"] = _identity(got) == whole and pages >= len(whole) // size
			# a request that ran out of time hands back a cursor, not a short answer
			with patch.object(audit, "MAX_SECONDS", -1):
				page = audit.trail(page_length=1000, **scope)
				out["out_of_time_says_so"] = bool(page["next"]) and any("Looked back" in n for n in page["notes"])
				out["out_of_time_loses_nothing"] = _identity(_walked(1000, **scope)[0]) == whole
			# a bulk import writes many documents in one instant, and a page
			# boundary has to be able to fall inside it
			frappe.db.sql("update `tabVersion` set creation = '2030-01-01 10:00:00.5' where ref_doctype = %s", PROBE)
			tied = _identity(_whole(**scope))
			out["one_instant_loses_nothing"] = all(
				_identity(_walked(size, **scope)[0]) == tied for size in (1, 2, 4)
			)
			frappe.db.rollback()

		first_page = audit.trail(page_length=2, **scope)
		out["part_of_a_walk_gives_no_total"] = first_page["total"] is None and first_page["next"]
		out["a_complete_answer_gives_one"] = audit.trail(page_length=1000, **scope)["total"] == len(whole)
		out["a_forged_cursor_is_refused"] = _throws(lambda: audit.trail(cursor="2030-01-01' or 1=1|0", page_length=5, **scope))

		# ---- the file carries every row, not the page on screen
		with patch.object(sources, "CSV_PAGE", 3):
			sources.download_csv(KEY, json.dumps(scope))
		text = frappe.local.response.filecontent.decode("utf-8-sig")
		out["csv_has_every_row"] = len(text.strip().splitlines()) == len(whole) + 1
		out["csv_is_a_download"] = frappe.local.response.type == "download" and frappe.local.response.filename.endswith(".csv")
		with patch.multiple(sources, CSV_PAGE=3, CSV_ROWS=3):
			sources.download_csv(KEY, json.dumps(scope))
		out["csv_says_when_it_stops"] = "This file stops after 3 rows" in frappe.local.response.filecontent.decode("utf-8-sig")
		frappe.local.response = frappe._dict({"docs": []})
	finally:
		frappe.db.rollback()
		_drop_probe()


def _pickers(out):
	"""Each picker, sent exactly as the page sends it.

	The page wraps one chosen value in a list, and the contract used to turn that
	list into the text "['Core']", which nothing could read back. Every one of the
	six raised, on every site, and no check saw it because they all ran on dates."""
	choices = audit.options()
	for name, source in (
		("company", "companies"), ("module", "modules"), ("doctype", "doctypes"),
		("user", "users"), ("action", "actions"), ("status", "statuses"),
	):
		if not choices[source]:
			out[f"picker_{name}"] = "nothing to choose on this bench"
			continue
		chosen = choices[source][0]
		answer = sources.run_report(KEY, json.dumps({**WIDE, name: [chosen]}), page_length=50)
		out[f"picker_{name}"] = answer["status"] == "ok" and answer["filters_used"][name] == [chosen]
		column = {"user": "changed_by", "status": "document_status"}.get(name, name)
		out[f"picker_{name}_filters"] = all(r[column] == chosen for r in answer["result"]["rows"])
	page = sources.run_report(KEY, json.dumps(WIDE), page_length=audit.PAGE)["result"]
	out["page_is_a_page"] = len(page["rows"]) <= audit.PAGE
	out["page_kilobytes"] = len(json.dumps(page, default=str)) // 1024
	out["page_is_light"] = out["page_kilobytes"] < 150


def _in_arabic(report) -> dict:
	"""The Arabic copy, read the way its reader would.

	The first one printed had Arabic headings over English wording of our own,
	"From date" above "(whole document)", and Frappe's scratch notes in the
	values. A name out of the data (a field, a doctype, a module) stays as it is."""
	from lumen_reports import audit
	from lumen_reports.integrations import sources

	wide = {**WIDE, "module": ["Core"], "action": ["Modified"], "status": ["Draft"]}
	with sources._speaking("ar"):
		res = audit.trail(**wide)
		markup = report.render_source_html("x", res, {"header": 1, "lang": "ar"}, filters=wide)
		by_arabic = len(audit.trail(**{**wide, "field": "أضيف صف"})["rows"])
		by_english = len(audit.trail(**{**wide, "field": "row added"})["rows"])
		head = markup[markup.index('<div class="rsub"') :].split("</div>")[0]
	english = len(audit.trail(**{**wide, "field": "row added"})["rows"])
	values = [str(r.get(k) or "") for r in res["rows"] for k in ("old_value", "new_value")]
	return {
		"arabic_filters_line": all(w in head for w in ("من تاريخ", "إلى تاريخ", "الإجراء: تعديل", "حالة المستند: مسودة")),
		"arabic_leaves_no_wording_of_ours": not any(w in markup for w in ("row added", "row removed", "whole document")),
		"arabic_finds_added_rows_by_either_name": by_arabic == by_english == english,
		"arabic_added_rows": english,
		"no_scratch_notes": not any("__" in v for v in values),
		"time_to_the_second": all(
			len(r["change_time"]) == 8 and "." not in f"{r['created_on']}{r['modified_on']}" for r in res["rows"]
		),
	}


def run():
	out = {}
	_user(AUDITOR, [audit.ROLE])
	_user(OUTSIDER, ["Lumen Viewer"])
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- fixtures must survive the deny paths

	out["role_exists"] = bool(frappe.db.exists("Role", audit.ROLE))

	res = audit.trail(**WIDE)
	rows = res["rows"]
	out["returns_rows"] = len(rows) > 0
	out["row_count"] = len(rows)
	out["column_count_is_22"] = len(res["columns"]) == 22

	kinds = {}
	for r in rows:
		kinds[r["action"]] = kinds.get(r["action"], 0) + 1
	out["actions_seen"] = kinds

	fields = [r["field"] or "" for r in rows]
	out["plain_field_changes"] = any("[" not in f and "(" not in f for f in fields)

	# ---- shapes that need the right kind of history to exist here
	out["child_row_changes"] = (
		any("[" in f and "]." in f for f in fields) or "no child row edits on this bench"
	)
	out["row_added_or_removed"] = (
		any("(row added)" in f or "(row removed)" in f for f in fields)
		or "no child rows added or removed on this bench"
	)
	out["submitted_detected"] = (
		kinds.get("Submitted", 0) > 0 or "nothing submitted on this bench"
	)
	out["deleted_detected"] = kinds.get("Deleted", 0) > 0 or "nothing deleted on this bench"

	# ---- enrichment and filters, against a doctype this bench actually has
	target = _busiest_doctype()
	out["target_doctype"] = target
	if target:
		scoped = audit.trail(doctype=[target], **WIDE)
		srows = scoped["rows"]
		out["doctype_filter"] = srows != [] and all(r["doctype"] == target for r in srows)
		out["creations_appear_when_scoped"] = (
			any(r["action"] == "Created" for r in srows) or "none created in range"
		)
		enriched = [r for r in srows if r["created_by"]]
		out["enriched_from_document"] = bool(enriched) or "the documents are gone"
		if enriched:
			s = enriched[0]
			out["sample"] = {
				k: s[k] for k in ("doctype", "document", "action", "field", "old_value", "new_value")
			}
			out["has_link"] = bool(s["link"])
			out["has_timestamp"] = bool(s["change_date"]) and bool(s["change_time"])

	out["unfiltered_spans_doctypes"] = len({r["doctype"] for r in rows}) > 1

	if kinds.get("Submitted"):
		acted = audit.trail(action=["Submitted"], **WIDE)
		out["action_filter"] = acted["rows"] != [] and all(
			r["action"] == "Submitted" for r in acted["rows"]
		)
	else:
		out["action_filter"] = "nothing submitted to filter for"

	out["date_filter_excludes"] = audit.trail(from_date="2099-01-01", to_date="2099-01-02")["rows"] == []
	out["dates_are_required"] = _throws(lambda: audit.trail())

	# ---- the cap announces itself rather than silently cutting
	out["cap_is_reported"] = (
		(res["truncated"] and any("most recent" in n for n in res["notes"]))
		if res["truncated"]
		else "under the cap on this bench"
	)
	# ---- and the one thing the report cannot do declares itself
	out["creations_limit_declared"] = any("Creations are listed only" in n for n in res["notes"])

	# ---- the gate
	listed = _as(AUDITOR, sources.list_reports)
	entry = [r for r in listed["reports"] if r["key"] == "lumen_reports.audit_trail"]
	out["registered"] = len(entry) == 1
	out["auditor_can_run"] = bool(entry) and entry[0]["can_run"] is True

	answer = _as(AUDITOR, sources.run_report, "lumen_reports.audit_trail", WIDE)
	out["runs_through_contract"] = answer["status"] == "ok" and answer["result"]["rows"] != []

	refused = _as(OUTSIDER, sources.run_report, "lumen_reports.audit_trail", WIDE)
	out["lumen_role_alone_refused"] = refused["status"] == "not_permitted"
	out["outsider_told_in_list"] = not [
		r
		for r in _as(OUTSIDER, sources.list_reports)["reports"]
		if r["key"] == "lumen_reports.audit_trail" and r["can_run"]
	]

	# ---- the printed edition, on the organization's own paper
	from lumen_reports import report

	if report.reports_supported():
		markup = report.render_source_html(
			"Consolidated Audit Trail", res, {"header": 1},
			filters=WIDE, notes=res["notes"],
		)
		out["print_names_the_report"] = "Consolidated Audit Trail" in markup
		out["print_credits_lumen"] = f'content: "{report.CREDIT}"' in markup
		out["print_shows_the_filters"] = "From date" in markup
		out["print_carries_the_notes"] = all(n[:30] in markup for n in res["notes"])
		# the page carries the columns the report named for print, not all 22:
		# the rest would fall off the edge, and they are the ones that matter
		# least on paper. "<thead>" also begins with "<th", so count the cells
		printed = len(res["print_columns"])
		out["print_trims_to_named_columns"] = markup.count('<th class=') == printed
		out["print_columns_are_fewer"] = printed < len(res["columns"])
		out["print_keeps_the_values"] = "Old Value" in markup and "New Value" in markup
		out["screen_keeps_all_22"] = len(res["columns"]) == 22
		out |= _in_arabic(report)
		pdf = report.render_source_pdf(
			"Consolidated Audit Trail", res, {"header": 1}, filters=WIDE, notes=res["notes"]
		)
		out["pdf_renders"] = len(pdf) > 2000
		out["pdf_bytes"] = len(pdf)
	else:
		out["printing"] = "WeasyPrint absent, as on v14"

	# The page fetches its filter choices with frappe-ui's call(), which always
	# sends POST. options() was whitelisted GET-only, so Frappe refused it with
	# "Not permitted" and the page read that as a missing role: it told every
	# visitor, auditor or not, to go and ask an administrator for a role they
	# already had. This drives the real server gate rather than reading the
	# decorator, so it would catch the same mistake made any other way.
	out["options_reachable_by_post"] = _http_refusal("lumen_reports.audit.options", "POST") == ""
	out["options_reachable_by_get"] = _http_refusal("lumen_reports.audit.options", "GET") == ""
	out["options_offers_pickers"] = sorted(audit.options().keys()) != []

	_pickers(out)
	_lifecycle(out)

	out["failed"] = [k for k, v in out.items() if v is False or v is None]
	out["all_ok"] = not out["failed"]
	print(json.dumps(out, indent=1, default=str))
	return out["all_ok"]


def cleanup():
	frappe.set_user("Administrator")
	_drop_probe()
	for email in (AUDITOR, OUTSIDER):
		if frappe.db.exists("User", email):
			frappe.delete_doc("User", email, force=True, ignore_permissions=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- dev cleanup run from bench execute
	print("cleaned")

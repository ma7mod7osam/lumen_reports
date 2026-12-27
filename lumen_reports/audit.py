# Copyright (c) 2026 Lumen Solutions. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
# Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions.

"""The consolidated audit trail: one row per change, across the whole site.

Asked for by an auditor, so it reads other people's documents by design. That is
the opposite of every other read in this app, and it is why it sits behind a role
of its own, Lumen Auditor, closed by default. Granting that role is a decision
about who may see everything, and the design note says so out loud.

Where the facts come from, each checked against real rows rather than the docs:

- `Version` holds one record per save of a tracked document: who in `owner`, when
  in `creation`, and the changes as JSON in `data`. Track Changes is on for about
  400 doctypes on a stock ERPNext site, so in practice this covers the ledger.
- That JSON holds FOUR kinds of change, not one. Roughly half the entries on a
  real site are child table edits, which is exactly what an auditor looks for on
  an invoice, so all four are flattened into the same row shape here.
- `docstatus` moving 0 to 1 is a submission and 1 to 2 a cancellation, so those
  two actions are evidence, not inference.
- `Deleted Document` holds deletions.
- A creation leaves no Version, so those rows come from the documents themselves.

Two columns the customer asked for have no source anywhere and are not invented:
an IP address is never stored against a document change (Activity Log keeps one
for sign-ins, which cannot be tied to an edit), and nothing ever asks a user why
they made a change.
"""

import datetime
import json
import re
import time

import frappe
from frappe import _

ROLE = "Lumen Auditor"

ACTIONS = ("Created", "Modified", "Submitted", "Cancelled", "Amended", "Deleted")
STATUSES = {"Draft": 0, "Submitted": 1, "Cancelled": 2}
GONE = "Deleted"  # what a document's status reads once the document is gone

# A year of a busy shop is hundreds of thousands of rows, so nothing here reads
# "the period". The history is walked backwards in batches from a cursor until
# the page is full, and every way of stopping short is said out loud.
#
# It used to read the newest 5000 saves and filter those, which meant a filter on
# a company or a field silently lost whatever was older than that. In an audit,
# a short answer that looks complete is worse than no answer.
PAGE = 100
MAX_PAGE = 1000
MAX_ROWS = 1000  # one unpaged answer: as many as report.MAX_SOURCE_ROWS prints
SMALLEST_BATCH = 50
LARGEST_BATCH = 2000
MAX_SECONDS = 12  # how long one request may keep looking before it reports back
MAX_AMEND_DEPTH = 20


# ---------------------------------------------------------------- helpers


def _meta(doctype, cache):
	if doctype not in cache:
		try:
			cache[doctype] = frappe.get_meta(doctype)
		except Exception:
			cache[doctype] = None
	return cache[doctype]


def _label(doctype, parentfield, fieldname, cache):
	"""The human label for a field, following a child table when there is one."""
	meta = _meta(doctype, cache)
	if not meta:
		return fieldname
	if parentfield:
		df = meta.get_field(parentfield)
		child = _meta(df.options, cache) if df and df.options else None
		if child:
			target = child.get_field(fieldname)
			return target.label if target and target.label else fieldname
		return fieldname
	target = meta.get_field(fieldname)
	return target.label if target and target.label else fieldname


def _row_summary(row):
	"""A whole child row, short enough to read in a cell.

	An auditor needs to see what the row WAS, not every system field it carried,
	so the bookkeeping columns are left out."""
	if not isinstance(row, dict):
		return str(row)[:140]
	skip = {
		"name", "owner", "creation", "modified", "modified_by", "docstatus", "idx",
		"parent", "parentfield", "parenttype", "doctype",
	}
	# a name that begins with two underscores is Frappe's own scratch note, such
	# as __unsaved, and says nothing about the document
	parts = [
		f"{k}={v}"
		for k, v in row.items()
		if k not in skip and not str(k).startswith("__") and v not in (None, "", 0)
	]
	return ", ".join(parts)[:140]


def _clean(values, allowed):
	"""A multi-select filter, reduced to the values we recognise."""
	if not values:
		return []
	if isinstance(values, str):
		text = values.strip()
		try:
			values = json.loads(text) if text.startswith("[") else [text]
		except ValueError:
			values = [text]
	if not isinstance(values, (list, tuple)):
		values = [values]
	out = [str(v).strip() for v in values if str(v).strip()]
	return [v for v in out if v in allowed] if allowed else out


# ---------------------------------------------------------------- scope


def _allowed_companies():
	"""Companies this auditor is scoped to, empty when they are scoped to none.

	A group with one auditor per company sets a User Permission on Company, and
	the trail has to respect it even though the role itself is broad."""
	if not frappe.db.exists("DocType", "Company"):
		return []
	perms = frappe.permissions.get_user_permissions(frappe.session.user) or {}
	rows = perms.get("Company") or []
	return [r.get("doc") for r in rows if r.get("doc")]


def _doctypes_in_scope(modules, doctypes, cache):
	"""Which doctypes the trail should look at, and which of them are untracked."""
	if doctypes:
		names = doctypes
	elif modules:
		names = frappe.get_all(
			"DocType", filters={"module": ["in", modules], "istable": 0}, pluck="name",
			limit_page_length=0,
		)
	else:
		names = None  # every tracked doctype

	if names is None:
		return None, []

	tracked, untracked = [], []
	for name in names:
		meta = _meta(name, cache)
		if meta and meta.track_changes:
			tracked.append(name)
		elif meta:
			untracked.append(name)
	return tracked, untracked


def _doctypes_with(fieldname):
	"""Every doctype that carries a field, standard or added on this site."""
	names = set(
		frappe.get_all(
			"DocField", filters={"fieldname": fieldname, "parenttype": "DocType"},
			pluck="parent", limit_page_length=0, ignore_permissions=True,
		)
	)
	names.update(
		frappe.get_all(
			"Custom Field", filters={"fieldname": fieldname},
			pluck="dt", limit_page_length=0, ignore_permissions=True,
		)
	)
	return names


# ---------------------------------------------------------------- the report


def trail(
	from_date=None,
	to_date=None,
	company=None,
	module=None,
	doctype=None,
	document=None,
	user=None,
	action=None,
	field=None,
	status=None,
	branch=None,
	cost_center=None,
	cursor=None,
	page_length=None,
):
	"""One row per field level change in the period. See the module docstring.

	With `page_length` this is one page, newest first, and `next` is the cursor
	that continues it, or None at the end of the period. Without it this is the
	single answer a printed copy is made from, up to MAX_ROWS."""
	if not from_date or not to_date:
		frappe.throw(_("The audit trail needs a start and an end date."))

	scope = _scope(
		from_date, to_date, company, module, doctype, document, user, action, field,
		status, branch, cost_center,
	)
	paged = page_length is not None
	want = max(1, min(frappe.utils.cint(page_length) or PAGE, MAX_PAGE)) if paged else MAX_ROWS
	rows, following, reached = _walk(scope, cursor, want)

	notes = list(scope.notes)
	if _anything_deleted(scope):
		notes.append(
			_("Some documents were deleted after this period began. Frappe erases the earlier changes of a deleted document, so only its deletion is listed.")
		)
	if scope.unread:
		notes.append(_("Could not be read, so not listed: {0}").format(", ".join(sorted(scope.unread)[:12])))
	if reached:
		stamp = str(reached)[:16]
		notes.append(
			_("Looked back as far as {0} so far. Go on to older changes to keep looking.").format(stamp)
			if paged
			else _("This copy goes back only as far as {0}. Narrow the filters to see the rest.").format(stamp)
		)
	elif following and not paged:
		notes.append(
			_("Showing the {0} most recent changes. Narrow the dates or the doctype to see the rest.").format(want)
		)

	return {
		"result_type": "rows",
		"columns": _columns(),
		# what a printed page should carry: when, who, which document, which
		# field, and what it went from and to. The rest stay on screen and in
		# the CSV, where there is room for them
		"print_columns": [
			"change_date", "change_time", "changed_by", "doctype", "document",
			"action", "field", "old_value", "new_value",
		],
		"rows": rows,
		# a count is given only when it is one. Part way through a walk nobody
		# knows how many changes the period holds, and a page's own length
		# printed as the total would read as the whole story
		"total": len(rows) if not cursor and not following else None,
		"truncated": bool(following),
		"next": following,
		"notes": notes,
	}


def _anything_deleted(scope) -> bool:
	"""Whether some of the history asked for has been erased.

	Deleting a document makes Frappe delete its Version rows too, in a background
	job a moment later. Nothing here can bring them back, but an auditor who is
	not told would read the gap as a document nobody ever touched. Deletions after
	the period count as well, since they emptied it just the same."""
	filters = {"creation": [">=", scope.since]}
	if scope.doctypes is not None:
		if not scope.doctypes:
			return False
		filters["deleted_doctype"] = ["in", list(scope.doctypes)]
	return bool(frappe.db.exists("Deleted Document", filters))


def _scope(from_date, to_date, company, module, doctype, document, user, action, field, status, branch, cost_center):
	"""Everything a walk needs to know, worked out once from the filters."""
	cache = {}
	modules = _clean(module, None)
	doctypes = _clean(doctype, None)
	companies = _clean(company, None)
	actions = set(_clean(action, set(ACTIONS)))
	notes = []

	scoped = _allowed_companies()
	if scoped:
		companies = [c for c in companies if c in scoped] if companies else scoped
		# asked only for companies outside the permission: match nothing at all,
		# since an empty list further down means "no company filter"
		companies = companies or [""]
		notes.append(_("Only documents of {0} are listed.").format(", ".join(sorted(scoped)[:6])))

	in_scope, untracked = _doctypes_in_scope(modules, doctypes, cache)
	chosen = in_scope is not None
	if untracked:
		notes.append(
			_("Not tracked, so nothing is recorded for them: {0}").format(", ".join(sorted(untracked)[:12]))
		)

	wanted_field = str(field or "").strip().lower()
	creations = not wanted_field and (not actions or bool(actions & {"Created", "Amended"}))
	if creations and not chosen:
		# a creation leaves no Version, so the only way to find one is to read
		# the documents themselves, and with no doctype chosen that is every
		# doctype on the site. Say so rather than quietly listing none.
		notes.append(
			_("Creations are listed only when you choose a module or a doctype. Everything else in the period is listed.")
		)

	# a document without the field can never match a filter on it, so there is
	# no reason to read its history and throw it away afterwards
	for fieldname, on in (("company", companies), ("branch", branch), ("cost_center", cost_center)):
		if on:
			carrying = _doctypes_with(fieldname)
			in_scope = [d for d in in_scope if d in carrying] if in_scope is not None else sorted(carrying)

	return frappe._dict(
		since=datetime.datetime.combine(frappe.utils.getdate(from_date), datetime.time.min),
		until=datetime.datetime.combine(frappe.utils.getdate(to_date), datetime.time.max),
		doctypes=in_scope,
		document=str(document or "").strip(),
		users=_clean(user, None),
		companies=companies,
		statuses=set(_clean(status, {*STATUSES, GONE})),
		branch=branch,
		cost_center=cost_center,
		actions=actions,
		field=wanted_field,
		creations=creations and chosen,
		deletions=not wanted_field and (not actions or "Deleted" in actions),
		notes=notes,
		unread=set(),
		cache=cache,
		amendments={},
		facts={},
	)


# ---------------------------------------------------------------- the walk


CURSOR = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{6})\|(\d{1,9})$")


def _cursor(moment, seen):
	"""Where the next page starts: an instant, and how many rows of that very
	instant were already handed over. One save of a long invoice is hundreds of
	rows sharing a single timestamp, so the instant alone would repeat or lose
	whatever a page boundary happened to cut through."""
	return f"{moment.strftime('%Y-%m-%d %H:%M:%S.%f')}|{seen}"


def _read_cursor(cursor, until):
	if not cursor:
		return until, 0
	found = CURSOR.match(str(cursor))
	try:
		moment = datetime.datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S.%f")
	except (AttributeError, ValueError):
		frappe.throw(_("That page could not be found. Run the report again."))
	# a cursor only ever moves back inside the period that was asked for
	return (moment, int(found.group(2))) if moment <= until else (until, 0)


def _walk(scope, cursor, want):
	"""Newest first, back from the cursor, until `want` rows are in hand.

	Three separate histories are merged here, and each is read a batch at a time.
	A batch that came back full stops somewhere, and past that instant its source
	is known only in part, so nothing at or before the latest such instant is
	used: it is read again on the next step, whole. That is what keeps a deletion
	from being listed above a change the same page has not reached yet.

	Returns the rows, the cursor that continues them, and, when it was time and
	not the page that ran out, how far back it got."""
	started = time.monotonic()
	upto, seen = _read_cursor(cursor, scope.until)
	first, carried = upto, seen
	batch = max(SMALLEST_BATCH, min(want // 2, LARGEST_BATCH))
	kept = []

	while True:
		rows, horizon = _slice(scope, upto, batch)
		if horizon is not None and horizon >= upto:
			# a whole batch written in one instant, so there is no earlier point
			# to stop at yet: widen until the instant is covered
			batch *= 2
			continue

		settled = rows if horizon is None else [r for r in rows if r["_on"] > horizon]
		for row in _enrich(settled, scope):
			if seen and row["_on"] == first:
				seen -= 1
				continue
			kept.append(row)

		if len(kept) > want:
			kept = kept[:want]
			last = kept[-1]["_on"]
			already = sum(1 for r in kept if r["_on"] == last) + (carried if last == first else 0)
			return _public(kept), _cursor(last, already), None
		if horizon is None:
			return _public(kept), None, None
		if time.monotonic() - started > MAX_SECONDS:
			return _public(kept), _cursor(horizon, 0), horizon

		upto = horizon
		batch = min(batch * 2, LARGEST_BATCH)


def _slice(scope, upto, batch):
	"""One batch of each history at or before an instant, merged, with the
	instant before which it can no longer be trusted to be complete."""
	rows, horizons = [], []
	for read in (_version_rows, _deleted_rows, _created_rows):
		found, stopped_at = read(scope, upto, batch)
		rows += found
		if stopped_at is not None:
			horizons.append(stopped_at)
	# the order has to come out the same on every request, or a cursor that
	# counts rows inside one instant would count different ones
	rows.sort(key=lambda r: (r["doctype"] or "", r["document"] or "", r["version_id"] or "", r["action"]))
	rows.sort(key=lambda r: r["_on"], reverse=True)
	return rows, max(horizons) if horizons else None


def _public(rows):
	for row in rows:
		row.pop("_on", None)
	return rows


def _period(scope, upto):
	return [["creation", ">=", scope.since], ["creation", "<=", upto]]


def _columns():
	# The context keeps these words to this report. Frappe has its own Arabic for
	# "Action" and "Module", written for its own screens, and translating the bare
	# word here would change it on every form of the site.
	#
	# `words` marks a column whose values come from a fixed list. They leave here
	# in English, because a filter or another app compares them, and a printed or
	# exported copy says them in the reader's language.
	return [
		{"fieldname": "company", "label": _("Company", context="Audit Trail")},
		{"fieldname": "module", "label": _("Module", context="Audit Trail")},
		{"fieldname": "doctype", "label": _("DocType", context="Audit Trail")},
		{"fieldname": "document", "label": _("Document No.", context="Audit Trail")},
		{"fieldname": "document_status", "label": _("Document Status", context="Audit Trail"), "words": "Audit Status", "filter": "status"},
		{"fieldname": "action", "label": _("Action", context="Audit Trail"), "words": "Audit Action"},
		{"fieldname": "field", "label": _("Changed Field", context="Audit Trail")},
		{"fieldname": "field_label", "label": _("Field Label", context="Audit Trail")},
		{"fieldname": "old_value", "label": _("Old Value", context="Audit Trail")},
		{"fieldname": "new_value", "label": _("New Value", context="Audit Trail")},
		{"fieldname": "changed_by", "label": _("Changed By", context="Audit Trail"), "filter": "user"},
		{"fieldname": "changed_by_name", "label": _("User Full Name", context="Audit Trail")},
		{"fieldname": "change_date", "label": _("Change Date", context="Audit Trail")},
		{"fieldname": "change_time", "label": _("Change Time", context="Audit Trail")},
		{"fieldname": "created_on", "label": _("Created On", context="Audit Trail")},
		{"fieldname": "created_by", "label": _("Created By", context="Audit Trail")},
		{"fieldname": "modified_on", "label": _("Last Modified", context="Audit Trail")},
		{"fieldname": "modified_by", "label": _("Last Modified By", context="Audit Trail")},
		{"fieldname": "amended_from", "label": _("Amended From", context="Audit Trail")},
		{"fieldname": "amendment_no", "label": _("Amendment No.", context="Audit Trail")},
		{"fieldname": "version_id", "label": _("Audit Record", context="Audit Trail")},
		{"fieldname": "link", "label": _("Document Link", context="Audit Trail")},
	]


def _base(ref_doctype, docname, changed_by, changed_on, version_id, action, cache):
	meta = _meta(ref_doctype, cache)
	stamp = str(changed_on or "")
	# an autoincrement doctype names its documents 1, 2, 3 as numbers, while the
	# history holds the same names as text
	docname = str(docname) if docname is not None else None
	version_id = str(version_id) if version_id is not None else None
	return {
		"company": None,
		"module": meta.module if meta else None,
		"doctype": ref_doctype,
		"document": docname,
		"document_status": None,
		"action": action,
		"field": None,
		"field_label": None,
		"old_value": None,
		"new_value": None,
		"changed_by": changed_by,
		"changed_by_name": None,
		"change_date": stamp[:10],
		"change_time": stamp[11:19],
		"change_on": stamp,
		"_on": changed_on,
		"created_on": None,
		"created_by": None,
		"modified_on": None,
		"modified_by": None,
		"amended_from": None,
		"amendment_no": None,
		"version_id": version_id,
		"link": f"/app/{frappe.scrub(ref_doctype).replace('_', '-')}/{docname}" if docname else None,
	}


def _version_rows(scope, upto, batch):
	"""Every change recorded in Version, flattened to one row each."""
	cache = scope.cache
	if scope.doctypes is not None and not scope.doctypes:
		return [], None
	if scope.actions and not scope.actions & {"Modified", "Submitted", "Cancelled"}:
		return [], None

	filters = _period(scope, upto)
	if scope.doctypes is not None:
		filters.append(["ref_doctype", "in", scope.doctypes])
	if scope.document:
		filters.append(["docname", "=", scope.document])
	if scope.users:
		filters.append(["owner", "in", scope.users])
	# These two only spare the reading: every row is still judged on its own
	# below. A submission is always a docstatus move, and a field that was
	# changed is always named in the record. "row added" is our wording, not
	# the record's, so a search for it cannot be narrowed this way.
	added = _("row added", context="Audit Trail")
	removed = _("row removed", context="Audit Trail")
	if scope.actions and "Modified" not in scope.actions:
		filters.append(["data", "like", "%docstatus%"])
	if re.fullmatch(r"[a-z0-9_]+", scope.field) and scope.field not in f"row added row removed {added} {removed}".lower():
		filters.append(["data", "like", f"%{scope.field}%"])

	versions = frappe.get_all(
		"Version",
		filters=filters,
		fields=["name", "ref_doctype", "docname", "owner", "creation", "data"],
		order_by="creation desc",
		limit_page_length=batch,
		ignore_permissions=True,
	)

	out = []
	for v in versions:
		data = frappe.parse_json(v.data or "{}") or {}

		for entry in data.get("changed") or []:
			if not isinstance(entry, (list, tuple)) or len(entry) < 3:
				continue
			name, old, new = entry[0], entry[1], entry[2]
			act = _docstatus_action(name, old, new)
			row = _base(v.ref_doctype, v.docname, v.owner, v.creation, v.name, act, cache)
			row["field"] = name
			row["field_label"] = _label(v.ref_doctype, None, name, cache)
			row["old_value"] = _value(old)
			row["new_value"] = _value(new)
			out.append(row)

		for entry in data.get("row_changed") or []:
			if not isinstance(entry, (list, tuple)) or len(entry) < 4:
				continue
			parentfield, index, _rowname, changes = entry[0], entry[1], entry[2], entry[3]
			for change in changes or []:
				if not isinstance(change, (list, tuple)) or len(change) < 3:
					continue
				name = f"{parentfield}[{index}].{change[0]}"
				row = _base(v.ref_doctype, v.docname, v.owner, v.creation, v.name, "Modified", cache)
				row["field"] = name
				row["field_label"] = _label(v.ref_doctype, parentfield, change[0], cache)
				row["old_value"] = _value(change[1])
				row["new_value"] = _value(change[2])
				out.append(row)

		for kind, key in ((added, "added"), (removed, "removed")):
			for entry in data.get(key) or []:
				if not isinstance(entry, (list, tuple)) or len(entry) < 2:
					continue
				parentfield, rowdata = entry[0], entry[1]
				row = _base(v.ref_doctype, v.docname, v.owner, v.creation, v.name, "Modified", cache)
				row["field"] = f"{parentfield} ({kind})"
				row["field_label"] = _label(v.ref_doctype, None, parentfield, cache)
				summary = _row_summary(rowdata)
				if key == "added":
					row["new_value"] = summary
				else:
					row["old_value"] = summary
				out.append(row)

	if scope.field:
		# a schedule keeps the words its author typed and may print in the other
		# language, so our own wording is found under either name
		def written(field):
			return f"{field} {field.replace(f'({added})', '(row added)').replace(f'({removed})', '(row removed)')}".lower()

		out = [r for r in out if scope.field in written(r["field"] or "")]
	if scope.actions:
		out = [r for r in out if r["action"] in scope.actions]
	return out, versions[-1].creation if len(versions) >= batch else None


def _docstatus_action(fieldname, old, new):
	"""A docstatus move is the only evidence of a submission or a cancellation."""
	if fieldname != "docstatus":
		return "Modified"
	try:
		old_i, new_i = int(old), int(new)
	except (TypeError, ValueError):
		return "Modified"
	if old_i == 0 and new_i == 1:
		return "Submitted"
	if old_i == 1 and new_i == 2:
		return "Cancelled"
	return "Modified"


def _value(value):
	if value is None:
		return None
	if isinstance(value, (dict, list)):
		return json.dumps(value, default=str)[:140]
	return str(value)[:140]


def _deleted_rows(scope, upto, batch):
	if not scope.deletions or (scope.doctypes is not None and not scope.doctypes):
		return [], None
	filters = _period(scope, upto)
	if scope.doctypes is not None:
		filters.append(["deleted_doctype", "in", scope.doctypes])
	if scope.document:
		filters.append(["deleted_name", "=", scope.document])
	if scope.users:
		filters.append(["owner", "in", scope.users])

	found = frappe.get_all(
		"Deleted Document",
		filters=filters,
		fields=["name", "deleted_doctype", "deleted_name", "owner", "creation"],
		order_by="creation desc",
		limit_page_length=batch,
		ignore_permissions=True,
	)
	out = []
	for d in found:
		row = _base(d.deleted_doctype, d.deleted_name, d.owner, d.creation, d.name, "Deleted", scope.cache)
		row["field"] = _("(whole document)", context="Audit Trail")
		out.append(row)
	return out, found[-1].creation if len(found) >= batch else None


def _created_rows(scope, upto, batch):
	"""A creation leaves no Version, so it is read off the documents themselves.

	An amendment is one of these too: it is a new document that names the
	cancelled one it replaces."""
	if not scope.creations:
		return [], None  # every tracked doctype would mean a query per doctype on the site
	out, stops = [], []
	for dt in scope.doctypes:
		meta = _meta(dt, scope.cache)
		if not meta or meta.issingle or meta.get("is_virtual"):
			continue
		filters = _period(scope, upto)
		if scope.document:
			filters.append(["name", "=", scope.document])
		if scope.users:
			filters.append(["owner", "in", scope.users])
		amends = bool(meta.get_field("amended_from"))
		try:
			docs = frappe.get_all(
				dt, filters=filters,
				fields=["name", "owner", "creation", *(["amended_from"] if amends else [])],
				order_by="creation desc", limit_page_length=batch, ignore_permissions=True,
			)
		except Exception:
			scope.unread.add(dt)
			continue
		for d in docs:
			action = "Amended" if d.get("amended_from") else "Created"
			if scope.actions and action not in scope.actions:
				continue
			row = _base(dt, d.name, d.owner, d.creation, None, action, scope.cache)
			row["field"] = _("(whole document)", context="Audit Trail")
			out.append(row)
		if len(docs) >= batch:
			stops.append(docs[-1].creation)
	return out, max(stops) if stops else None


# ---------------------------------------------------------------- enrichment

FACTS = ("company", "amended_from", "branch", "cost_center")


def _learn(rows, scope):
	"""What each document says about itself, one query per doctype.

	A deleted document cannot be asked, but Frappe keeps the whole of it, so its
	company and its author come from there. Without that a filter on a company
	hid every deletion in it, which is the change an auditor least wants hidden."""
	missing = {}
	for row in rows:
		key = (row["doctype"], row["document"])
		if key not in scope.facts and row["document"]:
			missing.setdefault(row["doctype"], set()).add(row["document"])

	for dt, names in missing.items():
		meta = _meta(dt, scope.cache)
		if meta and not meta.issingle and not meta.get("is_virtual"):
			fields = ["name", "owner", "creation", "modified", "modified_by", "docstatus"]
			fields += [f for f in FACTS if meta.get_field(f)]
			try:
				for d in frappe.get_all(
					dt, filters={"name": ["in", list(names)]}, fields=fields,
					limit_page_length=0, ignore_permissions=True,
				):
					scope.facts[(dt, str(d.name))] = d
			except Exception:
				scope.unread.add(dt)

		gone = [n for n in names if (dt, n) not in scope.facts]
		if gone:
			for d in frappe.get_all(
				"Deleted Document",
				filters={"deleted_doctype": dt, "deleted_name": ["in", gone]},
				fields=["deleted_name", "data"],
				order_by="creation asc", limit_page_length=0, ignore_permissions=True,
			):
				try:
					was = json.loads(d.data or "{}")
				except ValueError:
					was = {}
				scope.facts[(dt, str(d.deleted_name))] = {**(was if isinstance(was, dict) else {}), "_gone": True}
		for n in names:
			scope.facts.setdefault((dt, n), None)  # asked, and nothing is known


def _enrich(rows, scope):
	"""Fill the columns that live on the document, and apply the filters that
	can only be judged once they are filled."""
	_learn(rows, scope)

	people = {r["changed_by"] for r in rows if r["changed_by"]} - set(scope.cache.get("_people") or {})
	known = scope.cache.setdefault("_people", {})
	if people:
		for u in frappe.get_all(
			"User", filters={"name": ["in", list(people)]}, fields=["name", "full_name"],
			limit_page_length=0, ignore_permissions=True,
		):
			known[u.name] = u.full_name

	status_by_value = {v: k for k, v in STATUSES.items()}
	out = []
	for row in rows:
		doc = scope.facts.get((row["doctype"], row["document"])) or {}
		row["changed_by_name"] = known.get(row["changed_by"])
		if doc:
			row["company"] = doc.get("company")
			row["created_on"] = str(doc.get("creation") or "")[:19]
			row["created_by"] = doc.get("owner")
			row["modified_on"] = str(doc.get("modified") or "")[:19]
			row["modified_by"] = doc.get("modified_by")
			row["amended_from"] = doc.get("amended_from")
			row["document_status"] = GONE if doc.get("_gone") else status_by_value.get(doc.get("docstatus"))

		if scope.companies and row["company"] not in scope.companies:
			continue
		if scope.statuses and row["document_status"] not in scope.statuses:
			continue
		if scope.branch and doc.get("branch") != scope.branch:
			continue
		if scope.cost_center and doc.get("cost_center") != scope.cost_center:
			continue
		if row["amended_from"]:
			row["amendment_no"] = _amendment_no(row["doctype"], row["document"], row["amended_from"], scope.amendments)
		out.append(row)
	return out


def _amendment_no(doctype, name, amended_from, known):
	"""How many times this document has been amended, by walking the chain.

	`known` belongs to one request. It used to be kept for the life of the
	process, where another site on the same bench has invoices of the same name."""
	key = (doctype, name)
	if key in known:
		return known[key]
	count, current, seen = 0, amended_from, {name}
	while current and current not in seen and count < MAX_AMEND_DEPTH:
		seen.add(current)
		count += 1
		current = frappe.db.get_value(doctype, current, "amended_from")
	known[key] = count or None
	return known[key]


# ---------------------------------------------------------------- pickers


# GET and POST both, not GET alone. This reads and changes nothing, and the
# browser clients that call it go through frappe-ui's call(), which always
# sends POST. Frappe then refuses a GET-only method with a bare "Not
# permitted", which reads exactly like a missing role and sent a real
# auditor to his administrator for a fault that was ours.
@frappe.whitelist(methods=["GET", "POST"])
def options():
	"""What the filters on the page should offer.

	Drawn from the trail itself rather than from the site's own lists. An auditor
	often holds nothing but the audit role, so asking for every User or every
	Company would be refused for want of read permission, and it would offer
	values that appear nowhere in the history anyway."""
	if frappe.session.user == "Guest":
		frappe.throw(_("Please log in"), frappe.PermissionError)
	if not can_see():
		frappe.throw(_("You need the {0} role to read the audit trail.").format(ROLE), frappe.PermissionError)

	seen = frappe.db.sql(
		"""select ref_doctype as name, count(name) as n from `tabVersion`
		   group by ref_doctype order by n desc limit 200""",
		as_dict=True,
	)
	doctypes = [r.name for r in seen]
	if frappe.db.exists("DocType", "Deleted Document"):
		for r in frappe.db.sql(
			"""select distinct deleted_doctype as name from `tabDeleted Document` limit 200""",
			as_dict=True,
		):
			if r.name and r.name not in doctypes:
				doctypes.append(r.name)

	modules = sorted(
		{
			m
			for m in frappe.get_all(
				"DocType", filters={"name": ["in", doctypes]}, pluck="module",
				limit_page_length=0, ignore_permissions=True,
			)
			if m
		}
	)

	users = [
		r.name
		for r in frappe.db.sql(
			"""select distinct owner as name from `tabVersion` order by owner limit 200""",
			as_dict=True,
		)
		if r.name
	]

	companies = _allowed_companies()
	if not companies and frappe.db.exists("DocType", "Company"):
		companies = frappe.get_all(
			"Company", pluck="name", limit_page_length=0, ignore_permissions=True
		)

	return {
		"doctypes": sorted(doctypes),
		"modules": modules,
		"users": users,
		"companies": sorted(companies or []),
		"actions": list(ACTIONS),
		"statuses": [*STATUSES, GONE],
		"max_rows": MAX_ROWS,
		"page_length": PAGE,
	}


# ---------------------------------------------------------------- registration


def sources():
	"""Registered through this app's own reports contract, so it gets the filter
	rules, the refusal states and, from phase two, PDF and scheduled delivery."""
	return [
		{
			"key": "lumen_reports.audit_trail",
			"label": "Consolidated Audit Trail",
			"method": "lumen_reports.audit.trail",
			"filters": [
				"from_date", "to_date", "company", "module", "doctype", "document",
				"user", "action", "field", "status", "branch", "cost_center",
			],
			"list_filters": ["company", "module", "doctype", "user", "action", "status"],
			"paged": True,
			"roles": [ROLE],
			"capability": "lumen_reports.audit.can_see",
		}
	]


def can_see():
	user = frappe.session.user
	return user == "Administrator" or ROLE in frappe.get_roles(user)

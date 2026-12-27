# Copyright (c) 2026 Lumen Solutions. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
# Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions.

"""Reports another app computes, served through Lumen Reports.

Some numbers cannot be written as a dashboard widget. The cost of goods sold
reads a stock ledger, expands a bundle into its parts and estimates what has not
been posted yet; a cash count compares a drawer against a shift. That knowledge
belongs to the app that owns the subject, not to a general reporting tool, and
this app runs no raw SQL by design.

So the owning app keeps the arithmetic and registers it here, and Lumen Reports
becomes the way it is reached: it holds the entry point, the licence state, the
role gate and the filter contract, and the owning app's own permission rule is
asked before its code runs. An app that registers nothing loses nothing, and
Lumen Reports never imports the other app.

Registering, from the other app's hooks.py:

    lumen_report_sources = ["lumenpos.reporting.sources"]

That path is a callable returning one definition or a list of them:

    {
        "key": "lumenpos.sales_summary",      # <app>.<report>
        "label": "Sales summary",
        "method": "lumenpos.api.reports.sales_summary",
        "filters": ["from_date", "to_date", "pos_profile", "outlet"],
        "capability": "lumenpos.api.reports.can_see_sales_reports",   # optional
        "roles": ["LumenPOS Manager", "LumenPOS Reports"],            # optional
        "list_filters": ["outlet"],                                   # optional
        "paged": True,                                                # optional
    }

`method` and `capability` are dotted paths into the registering app, and must
start with the app the key names: a hook cannot reach into a third app, and no
path ever comes from the caller. Only the filters a definition declares are
forwarded, so a caller cannot smuggle an argument past the owning app.

`roles` names roles that stand in for a Lumen role FOR THAT REPORT ONLY. A shop
manager who runs the till should not have to be given a reporting role as well to
read the till's own numbers, which is what the owner decided on 2026-10-27. It
opens nothing else: not a dashboard, not the studio, not another app's report.
The owning app's `capability` still decides, and without `roles` a Lumen role is
required as before.

`list_filters` names the filters that may carry several values, and those arrive
as a list of strings. A filter not named there only ever arrives as one plain
value. The owning app has to ask for a list, because handed one it did not
expect it may well pass it to the database, where a pair like ["!=", ""] reads
as an operator and opens what the filter was meant to close.

`paged` says the method takes `cursor` and `page_length` and answers with `next`,
the cursor of the following page, or None at the end. A long report then travels
a page at a time, and the CSV is written by walking it to the end.

In the answer, a column may also carry two optional names. `words` is the
translation context its values are kept under, for a column of a few fixed words
such as a status: the PDF and the CSV then say them in the reader's language,
while the rows the page receives keep the original. `filter` is the filter the
column answers to when the two are not called the same, so the line of filters on
the printed page can use the column's own label.

A person may schedule a registered report by email only if they can run it and
hold a role that may create schedules here. `roles` stands in for reading, not
for that. Each copy is made as its recipient, and one who may not run the report
is sent nothing.

The licence is reported, never enforced: reads are not blocked here, the same way
they are not blocked anywhere else in this app.

Contract version 3. Refusals come back as a status and a message, never as an
exception, so the caller can show them as they are.
"""

import csv
import io
import re
import time
from contextlib import contextmanager

import frappe
from frappe import _

from lumen_reports import licensing
from lumen_reports.www.lumen import APP_ROLES

CONTRACT_VERSION = 3
HOOK = "lumen_report_sources"

KEY = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
FILTER_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
ROLE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9 _()./-]{0,58}$")
DOTTED = re.compile(r"^[a-z][a-z0-9_]*(\.[a-zA-Z_][a-zA-Z0-9_]*)+$")

MAX_FILTERS = 12
MAX_ROLES = 8
MAX_VALUE = 140
MAX_LABEL = 120
MAX_LIST = 50

# a CSV is one request holding a worker, so it has an end; the file says where
CSV_PAGE = 1000
CSV_ROWS = 50000
CSV_SECONDS = 60


# ---------------------------------------------------------------- registry


def _owned_by(path: str, app: str) -> bool:
	"""A dotted path that lives inside the app the key names."""
	return bool(DOTTED.match(path)) and path.split(".")[0] == app


def _clean_source(raw, installed: set) -> dict | None:
	"""One definition, or None if it is not something worth calling.

	A malformed definition is dropped rather than thrown, so one bad entry in
	one app cannot take the whole registry down with it."""
	if not isinstance(raw, dict):
		return None

	key = str(raw.get("key") or "")
	if not KEY.match(key):
		return None
	app = key.split(".")[0]
	if app not in installed:
		return None

	method = str(raw.get("method") or "")
	if not _owned_by(method, app):
		return None

	capability = str(raw.get("capability") or "")
	if capability and not _owned_by(capability, app):
		return None

	names = raw.get("filters") or []
	if not isinstance(names, (list, tuple)):
		return None
	filters = [str(n) for n in names if FILTER_NAME.match(str(n))][:MAX_FILTERS]

	declared = raw.get("roles") or []
	if not isinstance(declared, (list, tuple)):
		return None
	# Guest never counts: nobody signed in is Guest, and naming it would read
	# like a way to publish a report, which this is not
	roles = [str(r).strip() for r in declared]
	roles = [r for r in roles if ROLE_NAME.match(r) and r != "Guest"][:MAX_ROLES]

	several = raw.get("list_filters") or []
	if not isinstance(several, (list, tuple)):
		return None

	return {
		"key": key,
		"app": app,
		"list_filters": [n for n in filters if n in several],
		"paged": raw.get("paged") is True,
		"label": str(raw.get("label") or key)[:MAX_LABEL],
		"method": method,
		"capability": capability,
		"filters": filters,
		"roles": roles,
	}


def _registry() -> dict:
	"""Every registered report, by key. Reads hooks, never the caller."""
	out = {}
	installed = set(frappe.get_installed_apps())
	for path in frappe.get_hooks(HOOK) or []:
		try:
			defs = frappe.get_attr(path)() or []
		except Exception:
			# one app's broken hook must not hide every other app's reports
			frappe.log_error(
				title="Lumen Reports: a report source could not be read",
				message=f"{HOOK}: {path}",
			)
			continue
		if isinstance(defs, dict):
			defs = [defs]
		if not isinstance(defs, (list, tuple)):
			continue
		for raw in defs:
			source = _clean_source(raw, installed)
			if source:
				out[source["key"]] = source
	return out


# ---------------------------------------------------------------- gates


def _require_login():
	if frappe.session.user == "Guest":
		frappe.throw(_("Please log in"), frappe.PermissionError)


def _has_app_role() -> bool:
	user = frappe.session.user
	return user == "Administrator" or bool(APP_ROLES & set(frappe.get_roles(user)))


def _may_reach(source: dict) -> bool:
	"""Whether this person may reach this report at all.

	A Lumen role opens every registered report. A report may also name roles of
	its own app that stand in for one, and they count for that report and for
	nothing else: this is not a way into dashboards, the studio, or another
	app's reports."""
	if _has_app_role():
		return True
	if not source["roles"]:
		return False
	return bool(set(source["roles"]) & set(frappe.get_roles()))


def _allowed(source: dict) -> bool:
	"""The owning app's own permission rule. No rule means the app did not ask
	for one; a rule that cannot be read or that raises counts as a refusal."""
	if not source["capability"]:
		return True
	try:
		return bool(frappe.get_attr(source["capability"])())
	except Exception:
		return False


def _refusal(status: str, message: str) -> dict:
	return {"status": status, "contract": CONTRACT_VERSION, "message": message, "result": None}


# ---------------------------------------------------------------- filters


def _filters(source: dict, raw) -> dict:
	"""Only what the definition declares, flattened to plain values.

	Anything the owning app did not name is dropped, so the caller cannot reach
	an argument the app never meant to expose."""
	raw = frappe.parse_json(raw) if isinstance(raw, str) else (raw or {})
	if not isinstance(raw, dict):
		frappe.throw(_("Filters must be an object"))

	out = {}
	for name in source["filters"]:
		if name not in raw:
			continue
		value = raw[name]
		if value is None or value == "":
			continue
		if name in source["list_filters"] and isinstance(value, (list, tuple)):
			several = [str(v).strip()[:MAX_VALUE] for v in value if isinstance(v, (str, int, float))]
			several = [v for v in several if v][:MAX_LIST]
			if several:
				out[name] = several
		elif isinstance(value, bool) or isinstance(value, (int, float)):
			out[name] = value
		else:
			out[name] = str(value)[:MAX_VALUE]
	return out


# ---------------------------------------------------------------- contract


# GET and POST both, not GET alone. This reads and changes nothing, and the
# browser clients that call it go through frappe-ui's call(), which always
# sends POST. Frappe then refuses a GET-only method with a bare "Not
# permitted", which reads exactly like a missing role and sent a real
# auditor to his administrator for a fault that was ours.
@frappe.whitelist(methods=["GET", "POST"])
def list_reports() -> dict:
	"""What is registered on this site, and what this person may run."""
	_require_login()
	has_role = _has_app_role()
	reports = [
		{
			"key": s["key"],
			"label": s["label"],
			"app": s["app"],
			"filters": s["filters"],
			"list_filters": s["list_filters"],
			"paged": s["paged"],
			"roles": s["roles"],
			"can_run": _may_reach(s) and _allowed(s),
		}
		for s in _registry().values()
	]
	reports.sort(key=lambda r: r["key"])
	return {
		"contract": CONTRACT_VERSION,
		"license": licensing.get_status().get("status"),
		"has_role": has_role,
		"reports": reports,
	}


def resolve(key: str):
	"""The registered report behind a key, or a refusal, with every gate applied.

	run_report and the printed edition must agree about who may see what, so they
	ask the same question here rather than each deciding for itself."""
	source = _registry().get(str(key or ""))
	if not source:
		return None, _refusal("unknown_report", _("No report is registered as {0}.").format(str(key or "")[:60]))
	if not _may_reach(source):
		return None, _refusal(
			"needs_role",
			_("You need a Lumen Reports role to see this. Ask your administrator for Lumen Restricted Viewer."),
		)
	if not _allowed(source):
		return None, _refusal("not_permitted", _("You do not have permission to see this report."))
	try:
		frappe.get_attr(source["method"])
	except Exception:
		return None, _refusal(
			"not_available",
			_("{0} is registered but its code could not be loaded.").format(source["label"]),
		)
	return source, None


def _run(source: dict, values: dict, cursor=None, page_length=None):
	"""Call the owning app. A page is asked for only from a report that has them."""
	method = frappe.get_attr(source["method"])
	if source["paged"] and page_length:
		return method(**values, cursor=str(cursor or "") or None, page_length=frappe.utils.cint(page_length))
	return method(**values)


@contextmanager
def _speaking(lang):
	"""The column heads and the notes are written while the report runs, in the
	language of the session. A printed edition has a language of its own, and an
	Arabic page under English heads is neither."""
	was = frappe.local.lang
	frappe.local.lang = lang
	try:
		yield
	finally:
		frappe.local.lang = was


def _in_words(result: dict) -> list:
	"""The rows of a copy someone will read, with the values that come from a
	fixed list said in their language. A column asks for it with `words`, the
	context its translations are kept under."""
	named = [(c["fieldname"], c["words"]) for c in result.get("columns") or [] if c.get("words")]
	rows = result.get("rows") or []
	if not named:
		return rows
	return [
		{**row, **{f: _(row[f], context=context) for f, context in named if isinstance(row.get(f), str) and row[f]}}
		for row in rows
	]


def filename(source: dict, extension: str) -> str:
	return f"{source['key'].replace('.', '-')}-{frappe.utils.nowdate()}.{extension}"


def print_pdf(source: dict, filters, options) -> tuple:
	"""One registered report on the organization's paper: its title and the PDF.

	The copy someone downloads and the copy a schedule mails both come from here,
	so the two cannot drift apart. The caller has already been through resolve()."""
	from lumen_reports import report

	with _speaking(report._options(options)["lang"]):
		title = _(source["label"])
		values = _filters(source, filters)
		result = _run(source, values)
		if not isinstance(result, dict) or result.get("result_type") != "rows":
			frappe.throw(_("Only a report that returns rows can be printed, and {0} does not.").format(title))
		result = {**result, "rows": _in_words(result)}
		pdf = report.render_source_pdf(title, result, options, filters=values, notes=result.get("notes"))
	return title, pdf


def _cell(value):
	"""One CSV cell. A text that begins like a formula is one to a spreadsheet,
	and these rows carry whatever anyone ever typed into a field, so it is marked
	as text. A plain negative number is left alone."""
	if value is None:
		return ""
	if not isinstance(value, str):
		return value
	if value[:1] in ("=", "+", "-", "@", "\t", "\r"):
		try:
			float(value)
		except ValueError:
			return "'" + value
	return value


@frappe.whitelist(methods=["GET", "POST"])
def download_csv(key: str, filters: str | dict | None = None):
	"""Every row of a registered report, not only the page that is on screen."""
	_require_login()
	source, refusal = resolve(key)
	if refusal:
		frappe.throw(refusal["message"], frappe.PermissionError)
	values = _filters(source, filters)

	started = time.monotonic()
	out = io.StringIO()
	write = csv.writer(out).writerow
	columns, cursor, count, stopped = None, None, 0, False
	while True:
		result = _run(source, values, cursor, CSV_PAGE)
		if not isinstance(result, dict) or result.get("result_type") != "rows":
			frappe.throw(_("Only a report that returns rows can be exported, and {0} does not.").format(source["label"]))
		if columns is None:
			columns = result.get("columns") or []
			write([c.get("label") or c.get("fieldname") for c in columns])
		for row in _in_words(result):
			write([_cell(row.get(c.get("fieldname"))) for c in columns])
			count += 1
		cursor = result.get("next") if source["paged"] else None
		if not cursor:
			break
		if count >= CSV_ROWS or time.monotonic() - started > CSV_SECONDS:
			stopped = True
			break
	if stopped:
		# inside the file, because the file is what gets passed on
		write([_("This file stops after {0} rows and the report has more. Narrow the dates to get the rest.").format(count)])

	frappe.local.response.filename = filename(source, "csv")
	# the mark at the front is what makes Excel read Arabic as Arabic
	frappe.local.response.filecontent = ("\ufeff" + out.getvalue()).encode("utf-8")
	frappe.local.response.type = "download"


@frappe.whitelist(methods=["GET", "POST"])
def download_report(
	key: str, filters: str | dict | None = None, options: str | dict | None = None, inline: int | str = 0
):
	"""The same report as a PDF, on the organization's own paper.

	It is rendered here rather than by the owning app so that every registered
	report comes out looking like the rest of this product, with the identity,
	the footer line and the two fonts the site chose."""
	from lumen_reports import report

	_require_login()
	if not report.reports_supported():
		frappe.throw(_("PDF reports need Frappe version 15 or newer."), title=_("Not available"))

	source, refusal = resolve(key)
	if refusal:
		frappe.throw(refusal["message"], frappe.PermissionError)

	_title, pdf = print_pdf(source, filters, options)
	frappe.local.response.filename = filename(source, "pdf")
	frappe.local.response.filecontent = pdf
	frappe.local.response.type = "pdf" if frappe.utils.cint(inline) else "download"


@frappe.whitelist(methods=["GET", "POST"])
def run_report(
	key: str,
	filters: str | dict | None = None,
	cursor: str | None = None,
	page_length: int | str | None = None,
) -> dict:
	"""Run one registered report and hand back what its app returned.

	`cursor` and `page_length` reach only a report registered as paged.

	The owning app's result is passed through untouched under `result`: this app
	does not know what the numbers mean and must not reshape them."""
	_require_login()

	# the report is resolved first: which roles open it is now the report's own
	# business, so there is nothing to check until we know which one it is
	source, refusal = resolve(key)
	if refusal:
		return refusal

	values = _filters(source, filters)
	# the owning app raises its own errors, and they travel as they are: a
	# refusal it wrote is clearer than anything this app could invent
	result = _run(source, values, cursor, page_length)

	return {
		"status": "ok",
		"contract": CONTRACT_VERSION,
		"key": source["key"],
		"label": source["label"],
		"app": source["app"],
		"filters_used": values,
		"generated_at": frappe.utils.now(),
		"message": None,
		"result": result,
	}

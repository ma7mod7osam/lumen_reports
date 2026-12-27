# Copyright (c) 2026 Lumen Solutions. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
# Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions.

"""Scheduled report delivery.

A schedule names a dashboard, or a report an app registered through
integrations.sources, with a cadence and a list of people on the site.
When it comes due, every recipient gets their own PDF, rendered while the
job runs as that person, so the permission rules that decide what they see
on screen decide what is printed for them. Someone who cannot open the
dashboard or the report is skipped, not sent a copy made with someone else's
access. For a registered report that means the owning app's own rule is asked
again for every recipient on every run, so a role taken away stops the mail.

Recipients are limited to active users of the site for the same reason: an
outside address has no permissions to apply.
"""

import datetime
import json

import frappe
from frappe import _

from lumen_reports import api, licensing, report
from lumen_reports.integrations import sources

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
TEST_COOLDOWN_SECONDS = 30

MAIL = {
	"en": {
		"subject": "Scheduled report: {0}",
		"body": (
			"<p>Your scheduled report <b>{0}</b> is attached.</p>"
			"<p>It was generated on {1} with your own access rights, so it only includes data "
			"you are allowed to see.</p>"
		),
		"test_subject": "Test report: {0}",
	},
	"ar": {
		"subject": "تقرير مجدول: {0}",
		"body": (
			'<div dir="rtl"><p>مرفق تقريرك المجدول <b>{0}</b>.</p>'
			"<p>تم إنشاؤه في {1} وفق صلاحياتك، لذلك لا يتضمن إلا البيانات المسموح لك بالاطلاع عليها.</p></div>"
		),
		"test_subject": "تقرير تجريبي: {0}",
	},
}


# ---------------------------------------------------------------- timing


def next_run(schedule, after=None):
	"""The next moment this schedule is due, strictly after `after`."""
	now = after or frappe.utils.now_datetime()
	at = frappe.utils.get_time(schedule.send_time or "08:00:00")
	today = datetime.datetime.combine(now.date(), at)
	if schedule.frequency == "Daily":
		return today if today > now else today + datetime.timedelta(days=1)
	if schedule.frequency == "Monthly":
		day = max(1, min(28, int(schedule.day_of_month or 1)))
		candidate = datetime.datetime.combine(now.date().replace(day=day), at)
		if candidate > now:
			return candidate
		year, month = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
		return datetime.datetime.combine(datetime.date(year, month, day), at)
	target = WEEKDAYS.index(schedule.day_of_week or "Monday")
	candidate = datetime.datetime.combine(now.date() + datetime.timedelta(days=(target - now.weekday()) % 7), at)
	return candidate if candidate > now else candidate + datetime.timedelta(days=7)


# What a scheduled report covers. Each one is made of whole days that are over,
# so consecutive runs meet with no gap and no overlap: a week that included the
# morning it was sent on would lose the rest of that day for good. This Month is
# the one exception, a running total by its nature.
PERIODS = ("Yesterday", "Previous 7 Days", "Last Month", "This Month")
PERIOD_FOR = {"Daily": "Yesterday", "Weekly": "Previous 7 Days", "Monthly": "Last Month"}


def period_dates(period, today=None):
	today = today or frappe.utils.getdate(frappe.utils.nowdate())
	day = datetime.timedelta(days=1)
	if period == "Previous 7 Days":
		return today - 7 * day, today - day
	if period == "Last Month":
		last = today.replace(day=1) - day
		return last.replace(day=1), last
	if period == "This Month":
		return today.replace(day=1), today
	return today - day, today - day


def prepare_report(doc):
	"""Check and tidy the report half of a schedule before it is saved.

	Switching a schedule off is always allowed: whoever lost access to a report
	should not also have to leave its mail running."""
	if not doc.enabled and not doc.is_new():
		return
	source, refusal = sources.resolve(doc.report_key)
	if refusal:
		frappe.throw(refusal["message"], frappe.PermissionError)
	values = sources._filters(source, doc.report_filters or "{}")
	if _dated(source):
		# the dates come from the period on the day it is sent. Fixed ones would
		# mail the same report for ever
		values.pop("from_date", None)
		values.pop("to_date", None)
		if doc.report_period not in PERIODS:
			doc.report_period = PERIOD_FOR.get(doc.frequency, "Previous 7 Days")
	else:
		doc.report_period = None
	doc.report_filters = json.dumps(values, ensure_ascii=False)


def readers(report_key) -> set:
	"""Active people holding a role that opens this report. Not a promise that
	they may read it: the owning app is asked for each of them on every run."""
	source = sources._registry().get(report_key)
	if not source:
		return set()
	holders = frappe.get_all(
		"Has Role",
		filters={"parenttype": "User", "role": ["in", source["roles"] or sorted(sources.APP_ROLES)]},
		pluck="parent", limit_page_length=0, ignore_permissions=True,
	)
	if not holders:
		return set()
	return set(
		frappe.get_all(
			"User", filters={"enabled": 1, "name": ["in", [h for h in holders if h != "Guest"]]},
			pluck="name", limit_page_length=0, ignore_permissions=True,
		)
	)


def _dated(source):
	return {"from_date", "to_date"} <= set(source["filters"])


def run_due():
	"""Scheduler tick: hand every schedule that has come due to a job."""
	if not report.reports_supported():
		return  # no WeasyPrint (v14): nothing can be rendered to send
	now = frappe.utils.now_datetime()
	for name in frappe.get_all(
		"Lumen Report Schedule",
		filters={"enabled": 1, "next_run": ["<=", now]},
		pluck="name",
	):
		doc = frappe.get_doc("Lumen Report Schedule", name)
		# step next_run forward before the job starts, so a slow render can
		# never be picked up a second time by the next tick
		doc.db_set("next_run", next_run(doc, after=now), update_modified=False)
		frappe.enqueue(
			"lumen_reports.schedules.deliver",
			queue="long",
			name=name,
			job_id=f"lumen_report_{name}",
			deduplicate=True,
			enqueue_after_commit=True,
		)


# ---------------------------------------------------------------- sending


def _options_for(schedule):
	return {
		"lang": "ar" if schedule.language == "Arabic" else "en",
		"paper": schedule.paper or "A4",
		"summary": bool(schedule.include_summary),
	}


NO_OUTGOING = "Not sent: this site has no outgoing email account set up"


def outgoing_ready() -> bool:
	"""Whether this site can send mail at all. Without an outgoing account
	Frappe refuses every message, so there is no point rendering PDFs."""
	from frappe.email.doctype.email_account.email_account import EmailAccount

	try:
		return bool(EmailAccount.find_outgoing())
	except Exception:
		frappe.clear_last_message()
		return False


def _mail(title, filename, user, options, pdf, test=False, reference=None) -> bool:
	"""Queue the message. Returns False when Frappe queued nothing, which it
	does quietly for addresses it will not deliver to (admin@example.com)."""
	lang = options.get("lang") or "en"
	strings = MAIL[lang]
	stamp = report._fmt_date(frappe.utils.now_datetime(), lang)
	subject_key = "test_subject" if test else "subject"
	address = frappe.db.get_value("User", user, "email") or user
	started = frappe.utils.now_datetime()
	queued = frappe.sendmail(
		recipients=[address],
		subject=strings[subject_key].format(title),
		message=strings["body"].format(frappe.utils.escape_html(title), stamp),
		attachments=[{"fname": filename, "fcontent": pdf}],
		reference_doctype=reference[0] if reference else None,
		reference_name=reference[1] if reference else None,
	)
	if queued:
		return True
	# v14 queues the message and returns nothing, so ask the queue itself. Read
	# as a failure, every copy on v14 was logged as undeliverable after it left
	return bool(
		frappe.db.exists("Email Queue Recipient", {"recipient": address, "creation": [">=", started]})
	)


def _mail_dashboard(dashboard, user, options, pdf, test=False) -> bool:
	return _mail(
		dashboard.dashboard_title, report._filename(dashboard, options), user, options, pdf, test,
		reference=("Lumen Dashboard", dashboard.name),
	)


def _mail_report(source, filters, user, options, test=False, reference=None) -> bool:
	"""Run, print and send one registered report as whoever the session is."""
	options = {
		**options,
		# a table this wide has nowhere to go on a portrait page
		"paper": f"{str(options.get('paper') or 'A4').split(' ')[0]} Landscape",
		"prepared_for": frappe.utils.get_fullname(user),
	}
	title, pdf = sources.print_pdf(source, filters, options)
	return _mail(title, sources.filename(source, "pdf"), user, options, pdf, test, reference)


def _send_as(dashboard_name, user, options) -> str:
	"""Render and send one person's copy while running as that person.
	Returns sent, no_access or undeliverable."""
	frappe.set_user(user)  # nosemgrep: frappe-setuser -- each copy must carry its recipient's own permissions
	if not frappe.has_permission("Lumen Dashboard", "read", dashboard_name):
		return "no_access"
	dashboard = frappe.get_doc("Lumen Dashboard", dashboard_name)
	pdf = report.render_pdf(dashboard, {**options, "prepared_for": frappe.utils.get_fullname(user)})
	return "sent" if _mail_dashboard(dashboard, user, options, pdf) else "undeliverable"


def _send_report_as(schedule, user, options) -> str:
	"""The same for a registered report. Every gate the screen has is asked
	again here, as the recipient: the roles, then the owning app's own rule."""
	frappe.set_user(user)  # nosemgrep: frappe-setuser -- each copy must carry its recipient's own permissions
	source, refusal = sources.resolve(schedule.report_key)
	if refusal:
		if refusal["status"] in ("needs_role", "not_permitted"):
			return "no_access"
		frappe.throw(refusal["message"])
	filters = frappe.parse_json(schedule.report_filters or "{}")
	if _dated(source):
		since, until = period_dates(schedule.report_period)
		filters = {**filters, "from_date": str(since), "to_date": str(until)}
	sent = _mail_report(source, filters, user, options, reference=("Lumen Report Schedule", schedule.name))
	return "sent" if sent else "undeliverable"


def deliver(name):
	"""Background job: one PDF per recipient, each under their own access."""
	schedule = frappe.get_doc("Lumen Report Schedule", name)
	outcome = {"sent": [], "no_access": [], "undeliverable": [], "failed": []}
	if not outgoing_ready():
		schedule.db_set(
			{"last_sent_on": frappe.utils.now_datetime(), "last_status": NO_OUTGOING},
			update_modified=False,
		)
		outcome["failed"] = [row.user for row in schedule.recipients]
		outcome["reason"] = NO_OUTGOING
		return outcome

	if schedule.report_key and schedule.report_key not in sources._registry():
		# the app that owned it was removed, or renamed the report. Say that
		# once, rather than an error for every person on the list
		reason = f"Not sent: no report is registered as {schedule.report_key} on this site"
		schedule.db_set({"last_sent_on": frappe.utils.now_datetime(), "last_status": reason}, update_modified=False)
		outcome["failed"] = [row.user for row in schedule.recipients]
		outcome["reason"] = reason
		return outcome

	options = _options_for(schedule)
	started_as = frappe.session.user
	try:
		for row in schedule.recipients:
			try:
				status = (
					_send_report_as(schedule, row.user, options)
					if schedule.report_key
					else _send_as(schedule.dashboard, row.user, options)
				)
				outcome[status].append(row.user)
			except Exception:
				frappe.log_error(
					title=f"Lumen report {name}: could not send to {row.user}",
					message=frappe.get_traceback(),
				)
				outcome["failed"].append(row.user)
	finally:
		frappe.set_user(started_as)  # nosemgrep: frappe-setuser -- restore the job's own user

	parts = [f"Sent to {len(outcome['sent'])}"]
	if outcome["no_access"]:
		what = "report" if schedule.report_key else "dashboard"
		parts.append(f"skipped, cannot open the {what}: " + ", ".join(outcome["no_access"]))
	if outcome["undeliverable"]:
		parts.append("not delivered, address refused by Frappe: " + ", ".join(outcome["undeliverable"]))
	if outcome["failed"]:
		parts.append("failed, see Error Log: " + ", ".join(outcome["failed"]))
	schedule.db_set(
		{"last_sent_on": frappe.utils.now_datetime(), "last_status": ". ".join(parts)},
		update_modified=False,
	)
	return outcome


# ---------------------------------------------------------------- endpoints


def _schedule_row(doc):
	# a Time field reads back as a timedelta ("8:00:00"), so format it rather
	# than slicing the string
	at = frappe.utils.get_time(doc.send_time or "08:00:00")
	return {
		"name": doc.name,
		"report_key": doc.report_key,
		"report_period": doc.report_period,
		"report_filters": frappe.parse_json(doc.report_filters or "{}") if doc.report_key else {},
		"enabled": doc.enabled,
		"frequency": doc.frequency,
		"day_of_week": doc.day_of_week,
		"day_of_month": doc.day_of_month,
		"send_time": at.strftime("%H:%M"),
		"language": doc.language,
		"paper": doc.paper,
		"include_summary": doc.include_summary,
		"recipients": [r.user for r in doc.recipients],
		"next_run": doc.next_run,
		"last_sent_on": doc.last_sent_on,
		"last_status": doc.last_status,
		"can_edit": doc.has_permission("write"),
	}


@frappe.whitelist()
def get_schedules(slug: str | None = None, report_key: str | None = None):
	"""The schedules on one dashboard, or on one registered report."""
	if report_key:
		source, refusal = sources.resolve(report_key)
		if refusal:
			frappe.throw(refusal["message"], frappe.PermissionError)
		filters = {"report_key": source["key"]}
	else:
		filters = {"dashboard": api._get_dashboard_doc(slug or "").name}
	names = frappe.get_list(
		"Lumen Report Schedule",
		filters=filters,
		pluck="name",
		order_by="creation asc",
	)
	return {
		"schedules": [_schedule_row(frappe.get_doc("Lumen Report Schedule", n)) for n in names],
		"can_schedule": frappe.has_permission("Lumen Report Schedule", "create"),
		# the UI warns before anyone sets up a schedule that could never send
		"email_ready": outgoing_ready(),
		"reports_supported": report.reports_supported(),
	}


@frappe.whitelist()
def get_report_readers(report_key: str):
	"""Who a schedule of this report could usefully name."""
	if not frappe.has_permission("Lumen Report Schedule", "create"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	_source, refusal = sources.resolve(report_key)
	if refusal:
		frappe.throw(refusal["message"], frappe.PermissionError)
	names = readers(report_key) | {frappe.session.user}
	return frappe.get_all(
		"User", filters={"name": ["in", sorted(names)]}, fields=["name", "full_name"],
		order_by="full_name", limit_page_length=0, ignore_permissions=True,
	)


@frappe.whitelist()
def save_schedule(payload: str | dict):
	licensing.require_license()
	if not report.reports_supported():
		frappe.throw(_("Scheduled reports need Frappe version 15 or newer."), title=_("Not available"))
	data = frappe.parse_json(payload)
	if data.get("name"):
		doc = frappe.get_doc("Lumen Report Schedule", data["name"])
	else:
		doc = frappe.new_doc("Lumen Report Schedule")
		if data.get("report_key"):
			doc.report_key = str(data["report_key"])
		else:
			doc.dashboard = api._get_dashboard_doc(data.get("slug") or "").name
	for field in (
		"enabled",
		"frequency",
		"day_of_week",
		"day_of_month",
		"send_time",
		"language",
		"paper",
		"include_summary",
		"report_period",
	):
		if field in data:
			doc.set(field, data[field])
	if "report_filters" in data and doc.report_key:
		doc.report_filters = json.dumps(frappe.parse_json(data["report_filters"]) or {}, ensure_ascii=False)
	if "recipients" in data:
		doc.set("recipients", [{"user": u} for u in data.get("recipients") or [] if isinstance(u, str) and u])
	doc.save()  # frappe enforces create/write, the controller validates the rest
	return _schedule_row(doc)


@frappe.whitelist()
def delete_schedule(name: str):
	frappe.delete_doc("Lumen Report Schedule", name)  # permission checked by frappe
	return {"ok": True}


@frappe.whitelist()
def send_test(
	slug: str | None = None,
	options: str | dict | None = None,
	report_key: str | None = None,
	filters: str | dict | None = None,
):
	"""Send the report to the person asking, now, rendered as themselves."""
	user = frappe.session.user
	if user == "Guest":
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if not report.reports_supported():
		frappe.throw(_("Scheduled reports need Frappe version 15 or newer."), title=_("Not available"))
	if not outgoing_ready():
		frappe.throw(
			_(
				"This site has no outgoing email account yet, so nothing can be sent. Set one up in the "
				"desk under Email Account, then send the test again. Downloading the PDF works without it."
			),
			title=_("Email is not set up"),
		)
	# asked before the cooldown starts, so a refusal does not cost a wait too
	if report_key:
		source, refusal = sources.resolve(report_key)
		if refusal:
			frappe.throw(refusal["message"], frappe.PermissionError)
	else:
		dashboard = api._get_dashboard_doc(slug or "")  # read permission enforced here

	key = f"lumen_report_test|{user}"
	# expires=True reads redis directly. The plain read caches a miss in the
	# request-local cache, which then hides the value set just below
	if frappe.cache().get_value(key, expires=True):
		frappe.throw(_("A test was just sent. Wait a few seconds before sending another."))
	frappe.cache().set_value(key, 1, expires_in_sec=TEST_COOLDOWN_SECONDS)

	opts = report._options(options)
	opts["prepared_for"] = frappe.utils.get_fullname(user)
	address = frappe.db.get_value("User", user, "email") or user
	if report_key:
		queued = _mail_report(source, filters, user, opts, test=True)
	else:
		queued = _mail_dashboard(dashboard, user, opts, report.render_pdf(dashboard, opts), test=True)
	if not queued:
		frappe.throw(_("Frappe will not deliver to {0}. Set a real email address on your user.").format(address))
	return {"sent_to": address}

# Copyright (c) 2026 Lumen Solutions. All rights reserved.
# SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
# Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions.
# Copyright (c) 2026, Lumen and contributors
# Dev test: scheduled report delivery.
# bench --site <site> execute lumen_reports.dev.test_schedules.run
# Uses the test users created by lumen_reports.dev.test_perms.run.

import datetime
import json
from unittest import mock

import frappe

from lumen_reports import audit, report, schedules
from lumen_reports.dev.test_perms import _user

SLUG = "retail-sales"
BUILDER = "lumen.builder@test.local"
# holds Lumen Builder and nothing else. Not the user above, whose sales roles the
# dashboard half depends on and which other checks share
BARE = "lumen.schedules@test.local"
RESTRICTED = "lumen.restricted@test.local"
VIEWER = "lumen.viewer@test.local"
AUDITOR = "schedule.auditor@test.local"  # the audit role and nothing else
BOTH = "schedule.both@test.local"  # may set up schedules, and may read the audit trail
KEY = "lumen_reports.audit_trail"


def _at(text):
	return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M")


def _timing():
	s = frappe._dict(frequency="Daily", send_time="08:00:00", day_of_week="Monday", day_of_month=1)
	out = {}
	out["daily_before_time"] = str(schedules.next_run(s, _at("2026-09-11 07:00")))
	out["daily_after_time"] = str(schedules.next_run(s, _at("2026-09-11 09:00")))
	s.frequency = "Weekly"
	# 2026-09-11 is a Friday
	out["weekly_monday"] = str(schedules.next_run(s, _at("2026-09-11 09:00")))
	out["weekly_same_day_later"] = str(schedules.next_run(frappe._dict(s, day_of_week="Friday"), _at("2026-09-11 07:00")))
	out["weekly_same_day_passed"] = str(schedules.next_run(frappe._dict(s, day_of_week="Friday"), _at("2026-09-11 09:00")))
	s.frequency = "Monthly"
	out["monthly_this_month"] = str(schedules.next_run(frappe._dict(s, day_of_month=20), _at("2026-09-11 09:00")))
	out["monthly_rolls_year"] = str(schedules.next_run(frappe._dict(s, day_of_month=1), _at("2026-12-05 09:00")))
	return out


def _refused(user, fn, *args, **kwargs):
	"""The words a refusal came in, or False when there was none."""
	frappe.set_user(user)
	try:
		fn(*args, **kwargs)
		return False
	except frappe.ValidationError as e:
		return str(e) or type(e).__name__
	except frappe.PermissionError as e:
		return str(e) or type(e).__name__
	finally:
		frappe.set_user("Administrator")
		frappe.clear_messages()


def _pages(pdf):
	from io import BytesIO

	try:
		from pypdf import PdfReader
	except ImportError:  # its name on v14
		from PyPDF2 import PdfReader

	return PdfReader(BytesIO(pdf)).pages


def _through_the_queue():
	"""One message composed and queued by Frappe itself, then taken back."""
	from frappe.utils.jinja_globals import bundled_asset

	out = {}
	try:
		bundled_asset("email.bundle.css")
	except AttributeError:
		return {"real_queue_carries_a_pdf": "no built assets on this bench, so Frappe cannot compose any mail"}

	# and one message through the real queue, with a server that does not
	# exist. Nothing is committed, so nothing can be picked up and sent
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- everything above stays, the queue rows below do not
	frappe.cache().delete_value("lumen_report_test|Administrator")
	conf = {"mail_server": "mail.invalid", "auto_email_id": "reports@example.invalid", "mail_login": "x"}
	address = frappe.db.get_value("User", "Administrator", "email")
	frappe.db.set_value("User", "Administrator", "email", "someone@lumen.invalid", update_modified=False)
	with mock.patch.dict(frappe.local.conf, conf), mock.patch.object(schedules, "outgoing_ready", return_value=True):
		schedules.send_test(options={"lang": "ar"}, report_key=KEY, filters={"from_date": "2026-01-01", "to_date": "2026-12-31", "module": ["Core"]})
	queued = frappe.get_all("Email Queue", fields=["name", "message"], order_by="creation desc", limit=1)
	out["real_queue_carries_a_pdf"] = bool(queued) and "lumen_reports-audit_trail-" in queued[0].message and "application/pdf" in queued[0].message
	frappe.db.rollback()
	out["queue_left_clean"] = bool(queued) and not frappe.db.exists("Email Queue", queued[0].name)
	out["address_untouched"] = frappe.db.get_value("User", "Administrator", "email") == address
	return out


def _reports():
	"""A registered report by mail: whose rules, which days, and what is sent."""
	out = {}
	day = datetime.date
	dates = schedules.period_dates
	out["yesterday"] = dates("Yesterday", day(2027, 1, 1)) == (day(2026, 12, 31), day(2026, 12, 31))
	out["last_month"] = dates("Last Month", day(2027, 1, 15)) == (day(2026, 12, 1), day(2026, 12, 31))
	out["last_month_leap"] = dates("Last Month", day(2028, 3, 1)) == (day(2028, 2, 1), day(2028, 2, 29))
	out["this_month"] = dates("This Month", day(2027, 1, 15)) == (day(2027, 1, 1), day(2027, 1, 15))
	# one week's report has to end the day before the next one begins
	a, b = dates("Previous 7 Days", day(2026, 12, 21)), dates("Previous 7 Days", day(2026, 12, 28))
	out["weeks_meet"] = a[1] + datetime.timedelta(days=1) == b[0] and (b[1] - b[0]).days == 6

	_user(AUDITOR, [audit.ROLE])
	_user(BOTH, [audit.ROLE, "Lumen Manager"])
	made = []

	def new(user=BOTH, **extra):
		payload = {
			"report_key": KEY, "frequency": "Weekly", "day_of_week": "Monday", "send_time": "08:00:00",
			"recipients": [BOTH, AUDITOR, BARE],
			"report_filters": {"module": ["Core"], "from_date": "2020-01-01", "to_date": "2020-01-02", "x": 1},
			**extra,
		}
		frappe.set_user(user)
		try:
			row = schedules.save_schedule(payload)
			made.append(row["name"])
			return row
		finally:
			frappe.set_user("Administrator")

	try:
		row = new()
		out["fixed_dates_are_dropped"] = row["report_filters"] == {"module": ["Core"]}
		out["period_follows_the_cadence"] = row["report_period"] == "Previous 7 Days"
		out["daily_covers_yesterday"] = new(frequency="Daily")["report_period"] == "Yesterday"
		out["chosen_period_is_kept"] = new(report_period="This Month")["report_period"] == "This Month"

		# someone holding only the report's own role has no desk, and Frappe calls
		# them a website user. They are who the report is for
		out["auditor_has_no_desk"] = frappe.db.get_value("User", AUDITOR, "user_type") == "Website User"
		frappe.set_user(BOTH)
		offered = [u.name for u in schedules.get_report_readers(KEY)]
		frappe.set_user("Administrator")
		out["picker_offers_who_can_read"] = AUDITOR in offered and BOTH in offered and BARE not in offered
		out["guest_is_still_refused"] = bool(_refused(BOTH, new, recipients=["Guest"]))
		out["picker_asks_the_gates"] = bool(_refused(BARE, schedules.get_report_readers, KEY)) and bool(
			_refused(AUDITOR, schedules.get_report_readers, KEY)
		)

		# the right to set up schedules is not the right to this report, nor the reverse
		out["builder_cannot_schedule_the_audit"] = bool(_refused(BARE, new, BARE))
		out["auditor_alone_cannot_schedule"] = bool(_refused(AUDITOR, new, AUDITOR))
		out["builder_cannot_list_them"] = bool(_refused(BARE, schedules.get_schedules, report_key=KEY))
		frappe.set_user(BOTH)
		listed = schedules.get_schedules(report_key=KEY)
		frappe.set_user("Administrator")
		out["listed_on_the_report"] = row["name"] in [s["name"] for s in listed["schedules"]]

		doc = frappe.get_doc("Lumen Report Schedule", row["name"])
		doc.dashboard = "any dashboard"
		out["not_both_targets"] = "one of the two" in str(_refused("Administrator", doc.validate))
		doc.dashboard = doc.report_key = None
		out["not_neither_target"] = "one of the two" in str(_refused("Administrator", doc.validate))

		sent = []

		def fake_sendmail(**kwargs):
			pdf = kwargs["attachments"][0]["fcontent"]
			pages = _pages(pdf)
			sent.append(
				{
					"as": frappe.session.user,
					"text": "".join(p.extract_text() or "" for p in pages),
					"wide": pages[0].mediabox.width > pages[0].mediabox.height,
					"file": kwargs["attachments"][0]["fname"],
					"subject": kwargs["subject"],
				}
			)
			return ["queued"]

		since, until = dates("Previous 7 Days")
		with (
			mock.patch.object(schedules, "outgoing_ready", return_value=True),
			mock.patch.object(frappe, "sendmail", side_effect=fake_sendmail),
		):
			outcome = schedules.deliver(row["name"])
		out["sent_as_each_person"] = [s["as"] for s in sent] == outcome["sent"] == [BOTH, AUDITOR]
		out["no_role_no_mail"] = outcome["no_access"] == [BARE] and outcome["failed"] == []
		out["printed_wide"] = all(s["wide"] for s in sent)
		out["prints_the_right_days"] = all(str(since) in s["text"] and str(until) in s["text"] for s in sent)
		out["names_the_report"] = all("Consolidated Audit Trail" in s["subject"] for s in sent)
		status = frappe.db.get_value("Lumen Report Schedule", row["name"], "last_status")
		out["status_names_who_was_skipped"] = "cannot open the report" in status and BARE in status
		out["session_restored"] = frappe.session.user == "Administrator"

		# a role taken away stops the mail on the next run, with nothing to edit
		frappe.get_doc("User", AUDITOR).remove_roles(audit.ROLE)
		sent.clear()
		with (
			mock.patch.object(schedules, "outgoing_ready", return_value=True),
			mock.patch.object(frappe, "sendmail", side_effect=fake_sendmail),
		):
			outcome = schedules.deliver(row["name"])
		out["revoked_role_stops_the_mail"] = AUDITOR in outcome["no_access"] and [s["as"] for s in sent] == [BOTH]

		# whoever lost the report can still switch its mail off, and not back on
		frappe.get_doc("User", BOTH).remove_roles(audit.ROLE)
		frappe.set_user(BOTH)
		out["can_switch_off_without_access"] = not schedules.save_schedule({"name": row["name"], "enabled": 0})["enabled"]
		out["cannot_switch_on_without_access"] = bool(
			_refused(BOTH, schedules.save_schedule, {"name": row["name"], "enabled": 1})
		)

		# the app that owned the report was removed
		frappe.db.set_value("Lumen Report Schedule", row["name"], "report_key", "gone_app.report")
		with mock.patch.object(schedules, "outgoing_ready", return_value=True):
			outcome = schedules.deliver(row["name"])
		out["missing_report_says_so"] = "no report is registered" in outcome["reason"]

		out.update(_through_the_queue())
	finally:
		frappe.set_user("Administrator")
		frappe.db.rollback()
		frappe.cache().delete_value("lumen_report_test|Administrator")
		for name in made:
			frappe.delete_doc("Lumen Report Schedule", name, force=True)
		for user in (AUDITOR, BOTH, BARE):
			frappe.delete_doc("User", user, force=True, ignore_permissions=True)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- dev cleanup run from bench execute
	out["failed"] = [k for k, v in out.items() if v is False]
	return out


def run_reports():
	"""Only the registered report half. It needs no demo dashboard."""
	frappe.set_user("Administrator")
	_user(BARE, ["Lumen Builder"])
	out = _reports() if report.reports_supported() else {"skipped": "no WeasyPrint here", "failed": []}
	print(json.dumps(out, indent=1, default=str, ensure_ascii=False))
	return not out["failed"]


def run():
	frappe.set_user("Administrator")
	_user(BUILDER, ["Lumen Builder", "Sales User", "Accounts User"])
	results = {"timing": _timing()}
	dashboard = frappe.db.get_value("Lumen Dashboard", {"route_slug": SLUG})
	started = frappe.utils.now_datetime()
	created = []

	try:
		# a disabled or outside recipient is refused at save time
		try:
			bad = frappe.get_doc(
				{
					"doctype": "Lumen Report Schedule",
					"dashboard": dashboard,
					"frequency": "Daily",
					"send_time": "08:00:00",
					"recipients": [{"user": "Guest"}],
				}
			)
			bad.insert()
			created.append(bad.name)
			results["guest_recipient_refused"] = False
		except frappe.ValidationError:
			results["guest_recipient_refused"] = True

		# a viewer cannot create schedules at all
		frappe.set_user(VIEWER)
		try:
			frappe.get_doc(
				{
					"doctype": "Lumen Report Schedule",
					"dashboard": dashboard,
					"frequency": "Daily",
					"send_time": "08:00:00",
					"recipients": [{"user": VIEWER}],
				}
			).insert()
			results["viewer_cannot_schedule"] = False
		except frappe.PermissionError:
			results["viewer_cannot_schedule"] = True
		finally:
			frappe.set_user("Administrator")

		# the real thing: three recipients, one of whom cannot open the board
		doc = frappe.get_doc(
			{
				"doctype": "Lumen Report Schedule",
				"dashboard": dashboard,
				"frequency": "Weekly",
				"day_of_week": "Monday",
				"send_time": "08:00:00",
				"language": "Arabic",
				"recipients": [{"user": "Administrator"}, {"user": BUILDER}, {"user": RESTRICTED}, {"user": BUILDER}],
			}
		)
		doc.insert()
		created.append(doc.name)
		results["duplicate_recipient_dropped"] = [r.user for r in doc.recipients]
		results["next_run_set"] = str(doc.next_run)

		# without an outgoing email account nothing is rendered or claimed as sent
		if not schedules.outgoing_ready():
			outcome = schedules.deliver(doc.name)
			doc.reload()
			results["no_email_account_status"] = doc.last_status
			results["no_email_account_sent"] = outcome["sent"]
			try:
				schedules.send_test(SLUG, {"lang": "en"})
				results["no_email_account_test_refused"] = False
			except frappe.ValidationError as e:
				results["no_email_account_test_refused"] = "no outgoing email account" in str(e)

		# with one: every copy is rendered while running as its recipient. The
		# fake sendmail records who the session belonged to at that moment and
		# what the attached PDF actually says
		captured = []

		def fake_sendmail(**kwargs):
			from io import BytesIO

			from pypdf import PdfReader

			attachment = kwargs["attachments"][0]
			text = "".join(page.extract_text() or "" for page in PdfReader(BytesIO(attachment["fcontent"])).pages)
			captured.append(
				{
					"to": kwargs["recipients"],
					"session_user": frappe.session.user,
					"file": attachment["fname"],
					"is_pdf": attachment["fcontent"][:4] == b"%PDF",
					"prepared_for_line": "مخصص لـ" in text,
					"revenue_on_page": "1,090,597" in text,
				}
			)
			if "1,090,597" not in text:
				# a widget that fails prints its reason, so the page itself is the
				# evidence: this once meant only that another check had taken the
				# sales roles away from this user
				captured[-1]["what_the_page_said"] = text[:1500]
			# Frappe returns nothing for an address it will not deliver to
			return [] if "example.com" in kwargs["recipients"][0] else ["queued"]

		with (
			mock.patch.object(schedules, "outgoing_ready", return_value=True),
			mock.patch.object(frappe, "sendmail", side_effect=fake_sendmail),
		):
			outcome = schedules.deliver(doc.name)
		_user(BARE, ["Lumen Builder"])
		frappe.set_user(BARE)
		markup = report.render_html(frappe.get_doc("Lumen Dashboard", dashboard), {"lang": "en"})
		frappe.set_user("Administrator")
		results["no_access_is_said"] = (
			"You do not have permission to see this data" in markup and "1,090,597" not in markup
		)
		results["sent"] = outcome["sent"]
		results["skipped_no_access"] = outcome["no_access"]
		results["undeliverable"] = outcome["undeliverable"]
		results["failed"] = outcome["failed"]
		results["copies"] = captured
		results["each_rendered_as_its_recipient"] = all(
			c["session_user"] in (u for u in ("Administrator", BUILDER)) for c in captured
		) and len({c["session_user"] for c in captured}) == len(captured)
		doc.reload()
		results["last_status"] = doc.last_status

		# the scheduler tick hands due schedules to a job and moves next_run on
		frappe.db.set_value("Lumen Report Schedule", doc.name, "next_run", started - datetime.timedelta(minutes=5))
		with mock.patch.object(frappe, "enqueue") as enqueue:
			schedules.run_due()
		results["tick_enqueued"] = [
			c.kwargs.get("name") for c in enqueue.call_args_list if c.kwargs.get("name") == doc.name
		]
		results["tick_moved_next_run_forward"] = frappe.db.get_value("Lumen Report Schedule", doc.name, "next_run") > started

		# a test send goes only to the person asking, with a cooldown
		frappe.cache().delete_value(f"lumen_report_test|{BUILDER}")
		frappe.set_user(BUILDER)
		with (
			mock.patch.object(schedules, "outgoing_ready", return_value=True),
			mock.patch.object(frappe, "sendmail", return_value=["queued"]) as sendmail,
		):
			out = schedules.send_test(SLUG, {"lang": "en"})
			results["test_sent_to"] = out["sent_to"]
			results["test_only_to_asker"] = sendmail.call_args.kwargs["recipients"] == [out["sent_to"]]
			try:
				schedules.send_test(SLUG, {"lang": "en"})
				results["test_cooldown"] = False
			except frappe.ValidationError:
				results["test_cooldown"] = True
		frappe.set_user("Administrator")
		frappe.cache().delete_value(f"lumen_report_test|{BUILDER}")
	finally:
		frappe.set_user("Administrator")
		for name in created:
			frappe.delete_doc("Lumen Report Schedule", name, force=True)
		for q in frappe.get_all(
			"Email Queue",
			filters={"reference_doctype": "Lumen Dashboard", "reference_name": dashboard, "creation": [">=", started]},
			pluck="name",
		):
			frappe.delete_doc("Email Queue", q, force=True)
		frappe.delete_doc("User", BARE, force=True, ignore_permissions=True, ignore_missing=True)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- dev cleanup run from bench execute

	print(json.dumps(results, indent=1, default=str, ensure_ascii=False))
	return results

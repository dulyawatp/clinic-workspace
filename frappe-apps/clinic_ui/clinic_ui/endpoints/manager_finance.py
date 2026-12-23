"""Selected workspace gates for native manager finance publication."""

import hmac
import re
from collections.abc import Mapping

from clinic_ui.core import write_fence
from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime import finance_publication as publication
from clinic_ui.runtime import manager_finance as collector


def _authorize(gateway, publisher):
    roles = ("CAS",) if publisher else ("MGR",)
    selected = production_read.authorize_if_selected(
        gateway, roles, begun=True, strict_selection=True, include_roles=True,
    )
    if not selected:
        gateway.deny()
    settings, view, _, native_roles = selected
    needed = publication.PUBLISHER if publisher else publication.READER
    frappe = gateway.frappe
    actor, company = view.user, gateway.setting("clinic_ui_manager_finance_company")
    if (needed not in native_roles or actor != frappe.session.user or actor == write_fence.LATCH_ACTOR
            or not publication.identifier(company)):
        gateway.deny()

    # A restricted list cannot reliably identify the newest publication.
    collector._prove_hooks(frappe, (publication.SUMMARY,))
    meta = frappe.get_meta(publication.SUMMARY)
    if (meta.istable or meta.issingle or meta.is_virtual or meta.get_table_fields(include_computed=True)
            or [(field.fieldname, field.options) for field in meta.get_link_fields()] != [("company", "Company")]):
        gateway.deny()
    rights = frappe.permissions.get_role_permissions(meta, user=actor, is_owner=False)
    for right in ("read", "create") if publisher else ("read",):
        if (not rights.get(right) or right in rights["if_owner"]
                or frappe.has_permission(publication.SUMMARY, ptype=right, user=actor,
                                         ignore_share_permissions=True) is not True):
            gateway.deny()
    if not gateway._fields_readable(meta, publication.FIELDS):
        gateway.deny()

    if publisher:
        # Reuse the collector's ordinary authority proof without querying
        # source rows in preview. Collection rechecks at the point of use.
        collector._prove_scope(gateway, actor, company)
    else:
        permissions = frappe.permissions.get_user_permissions(actor)
        if not isinstance(permissions, Mapping) or permissions.get(publication.SUMMARY):
            gateway.deny()
        scopes = permissions.get("Company", [])
        if not isinstance(scopes, list) or any(not isinstance(rule, Mapping) for rule in scopes):
            gateway.deny()
        applicable = [rule.get("doc") for rule in scopes
                      if rule.get("applicable_for") in (None, "", publication.SUMMARY)]
        if applicable != [company]:
            gateway.deny()
        doc = frappe.get_doc("Company", company)
        if (doc.get("doctype") != "Company" or doc.get("name") != company
                or doc.get("is_group") != 0 or doc.get("default_currency") != "THB"
                or frappe.has_permission("Company", ptype="read", user=actor, doc=doc,
                                         ignore_share_permissions=True) is not True):
            gateway.deny()
    return settings, view, company


def _period(gateway, params, writing):
    today = publication.day(gateway.frappe.utils.today())
    expected = {"start", "end", "revision"} if writing else {"start", "end"}
    if set(params) == expected:
        if not all(isinstance(params[key], str) for key in ("start", "end")):
            gateway.deny()
        start, end = publication.day(params["start"]), publication.day(params["end"])
    elif not params and not writing:
        start = end = today
    else:
        gateway.deny()
    if not (start <= end <= today and (end - start).days < 366):
        gateway.deny()
    return today, start, end


def _respond(gateway, *, publisher, body=None, csrf_token=None):
    common.begin(gateway)
    try:
        writing = body is not None
        settings, view, company = _authorize(gateway, publisher)
        frappe = gateway.frappe
        if writing:
            if not gateway.csrf_token_valid(csrf_token) or not isinstance(body, dict):
                gateway.deny()
            params = body
        else:
            params = frappe.local.request.args
            if hasattr(params, "getlist") and any(len(params.getlist(key)) != 1 for key in params):
                gateway.deny()
        today, start, end = _period(gateway, params, writing)
        state, generation, row = publication.publication_state(frappe, company, start, end, publisher=publisher)

        def response(state, generation):
            revision = publication.revision(settings.epoch_secret, "publish" if publisher else "report",
                                            company, start, end, generation, sid=view.sid if publisher else None)
            return {"state": state, "today": today.isoformat(), "start": start.isoformat(),
                    "end": end.isoformat(), "revision": revision}

        result = response(state, generation)
        if not writing:
            if not publisher and state == "ready":
                result.update(publication.report_data(gateway, view.user, row, start, end))
            return result

        supplied = body["revision"]
        if not isinstance(supplied, str) or not re.fullmatch(r"[a-f0-9]{64}", supplied):
            gateway.deny()
        if not hmac.compare_digest(supplied, result["revision"]):
            return response("stale", generation)
        try:
            collected = collector.collect_summary(gateway, company, start, end, label_secret=settings.epoch_secret)
        except collector.FinanceSummaryUnavailable:
            return response("incomplete", generation)
        ready = response("ready", generation + 1)
        if publication.append(frappe, company, start, end, generation + 1, frappe.utils.now_datetime(), collected):
            return ready
        return response("stale", generation)
    except Exception:
        gateway.deny()
    finally:
        gateway.strip_message_channels()


def report(gateway):
    return _respond(gateway, publisher=False)


def preview(gateway):
    return _respond(gateway, publisher=True)


def publish(gateway, body, csrf_token):
    if body is None:
        common.begin(gateway)
        gateway.deny()
    return _respond(gateway, publisher=True, body=body, csrf_token=csrf_token)

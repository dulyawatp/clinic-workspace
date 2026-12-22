"""Purpose-scoped, company-bound manager appointment aggregate."""
import calendar
import re
from datetime import date, timedelta

from clinic_ui.endpoints import common, production_read

STATUSES = ("Scheduled", "Open", "Confirmed", "Checked In", "Checked Out",
            "Closed", "Cancelled", "No Show")
LIMIT = 25


def report(gateway):
    common.begin(gateway)
    production = production_read.authorize_if_selected(
        gateway, ("MGR",), begun=True, strict_selection=True)
    if production is None:
        gateway.deny()
    frappe = gateway.frappe
    args = frappe.local.request.args
    if (set(args) - {"period", "anchor", "status", "offset"}
            or (hasattr(args, "getlist") and any(len(args.getlist(key)) != 1 for key in args))):
        gateway.deny()
    period, anchor, status, offset = (args.get(key) for key in ("period", "anchor", "status", "offset"))
    if period not in ("week", "month") or status not in (None, "", *STATUSES):
        gateway.deny()
    if offset in (None, ""):
        offset = "0"
    if not isinstance(offset, str) or not re.fullmatch(r"(0|[1-9][0-9]{0,15})", offset) or int(offset) > 9007199254740991:
        gateway.deny()
    offset = int(offset)
    try:
        anchor = anchor or frappe.utils.today()
        if not isinstance(anchor, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", anchor):
            gateway.deny()
        day = date.fromisoformat(anchor)
        if period == "week":
            start = day - timedelta(days=day.weekday())
            end = start + timedelta(days=6)
        else:
            start = day.replace(day=1)
            end = day.replace(day=calendar.monthrange(day.year, day.month)[1])
    except (ValueError, OverflowError):
        gateway.deny()

    actor = production[1].user
    scopes = frappe.get_all("User Permission", filters={"user": actor, "allow": "Company"},
                            fields=["user", "allow", "for_value", "apply_to_all_doctypes", "applicable_for"])
    if not isinstance(scopes, (list, tuple)):
        gateway.deny()
    companies = []
    for scope in scopes:
        if (not isinstance(scope, dict) or scope.get("user") != actor
                or scope.get("allow") != "Company" or not _scope_text(scope.get("for_value"))
                or type(scope.get("apply_to_all_doctypes")) is not int):
            gateway.deny()
        all_doctypes = scope["apply_to_all_doctypes"]
        applies_to = scope.get("applicable_for")
        if all_doctypes == 1 and applies_to in (None, ""):
            companies.append(scope["for_value"])
        elif all_doctypes != 0 or not _scope_text(applies_to):
            gateway.deny()
        elif applies_to == "Patient Appointment":
            companies.append(scope["for_value"])
    if len(companies) != 1:
        gateway.deny()
    company, = companies
    served_company = gateway.setting("clinic_ui_manager_appointments_company")
    if (not isinstance(served_company, str) or not served_company
            or served_company != served_company.strip()
            or re.search(r"[\x00-\x1f\x7f]", served_company)
            or company != served_company):
        gateway.deny()
    doc = frappe.get_doc("Company", company)
    if (doc.name != company or doc.is_group != 0
            or frappe.has_permission("Company", ptype="read", doc=doc, user=actor,
                                     ignore_share_permissions=True) is not True):
        gateway.deny()

    return _project(gateway, company, start, end, status, offset)


def _scope_text(value):
    return (isinstance(value, str) and 0 < len(value) <= 140 and value == value.strip()
            and not re.search(r"[\x00-\x1f\x7f]", value))


def _status(value):
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return "Other"
    return value if value in STATUSES else "Other"


def _project(gateway, company, start, end, status, offset):
    params = (company, company, start.isoformat(), end.isoformat())
    where_status = " AND BINARY status = BINARY %s" if status else ""
    row_params = params + ((status,) if status else ()) + (LIMIT, offset)
    result = gateway.frappe.db.sql(
        "SELECT 'count' AS kind, BINARY status AS status, COUNT(*) AS count, NULL AS reference, "
        "NULL AS date, NULL AS practitioner FROM `tabPatient Appointment` "
        "WHERE company = %s AND BINARY company = BINARY %s "
        "AND appointment_date BETWEEN %s AND %s GROUP BY BINARY status "
        "UNION ALL SELECT 'row' AS kind, page.status, NULL AS count, page.reference, "
        "page.date, NULL AS practitioner FROM (SELECT name AS reference, "
        "appointment_date AS date, BINARY status AS status FROM `tabPatient Appointment` "
        "WHERE company = %s AND BINARY company = BINARY %s "
        "AND appointment_date BETWEEN %s AND %s" + where_status +
        " ORDER BY appointment_date ASC, name ASC LIMIT %s OFFSET %s) AS page",
        params + row_params, as_dict=True)
    normalized = {}
    for item in (item for item in result if item["kind"] == "count"):
        key = _status(item["status"])
        normalized[key] = normalized.get(key, 0) + item["count"]
    total = sum(normalized.values())
    filtered_total = normalized.get(status, 0) if status else total
    rows = sorted((item for item in result if item["kind"] == "row"),
                  key=lambda item: (item["date"], item["reference"]))
    if len(rows) != min(LIMIT, max(0, filtered_total - offset)):
        gateway.deny()
    return {
        "start": start.isoformat(), "end": end.isoformat(), "total": total,
        "status_counts": [{"status": key, "count": normalized[key]}
                          for key in (*STATUSES, "Other") if key in normalized],
        "rows": [{"reference": row["reference"], "date": str(row["date"]),
                  "status": _status(row["status"]), "practitioner": None} for row in rows],
        "offset": offset, "limit": LIMIT, "filtered_total": filtered_total,
    }

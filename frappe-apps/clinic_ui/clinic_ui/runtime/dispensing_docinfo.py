"""Private read of native dispensing release evidence."""

from clinic_ui.core.text import is_valid_text


_DOCTYPE = "Medication Request"


def release_docinfo(frappe, request):
    """Return the original share and Version rows, never the native response."""
    try:
        return _read_docinfo(frappe, request)
    except Exception:
        pass
    raise ValueError("dispensing release evidence unavailable") from None


def _read_docinfo(frappe, request):
    name = request.name
    status = request.docstatus
    if (
        request.doctype != _DOCTYPE or not is_valid_text(name, 140) or name != name.strip()
        or not isinstance(status, int) or isinstance(status, bool) or status != 1
    ):
        raise ValueError()

    from frappe.desk.form.load import get_docinfo

    local = frappe.local
    temporary = {
        "response": frappe._dict(),
        "response_headers": type(local.response_headers)(),
        "message_log": [],
        "error_log": [],
        "debug_log": [],
        "flags": frappe._dict(
            local.flags, mute_messages=True, error_message=None, has_permission_check_logs=None,
        ),
    }
    # Save concrete request-local objects, not the module-level proxies.
    original = {key: getattr(local, key) for key in temporary}
    try:
        for key, value in temporary.items():
            setattr(local, key, value)
        if not frappe.has_permission(_DOCTYPE, ptype="read", doc=request):
            raise ValueError()
        # Supplying a doc would skip native get_docinfo's checked lazy load.
        get_docinfo(doctype=_DOCTYPE, name=name)
        docinfo = local.response["docinfo"]
        if not isinstance(docinfo, dict) or docinfo.get("doctype") != _DOCTYPE or docinfo.get("name") != name:
            raise ValueError()
        shares, versions = docinfo["shared"], docinfo["versions"]
        if (
            not isinstance(shares, list) or not isinstance(versions, list)
            or any(not isinstance(row, dict) or row.get("share_doctype") != _DOCTYPE
                   or row.get("share_name") != name for row in shares)
            or any(not isinstance(row, dict) for row in versions)
        ):
            raise ValueError()
        return shares, versions
    finally:
        for key, value in original.items():
            setattr(local, key, value)

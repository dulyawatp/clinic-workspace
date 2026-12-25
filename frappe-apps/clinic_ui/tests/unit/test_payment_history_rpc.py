"""Exercise the actual Frappe JSON boundary without a bench or receipt data."""

from importlib import import_module
import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest


@pytest.fixture
def rpc():
    body = {"query": "INV-1", "date": "", "offset": 0}
    request = NS(method="POST", args={}, form={}, is_json=True, get_json=lambda **_: body)
    local = NS(response_headers={}, flags=NS(), message_log=[])
    frappe = NS(
        local=local, request=request, PermissionError=PermissionError,
        whitelist=lambda **_: lambda method: method,
        get_request_header=lambda key: "header-token" if key == "X-Frappe-CSRF-Token" else None,
    )
    with patch.dict(sys.modules, {
        "frappe": frappe,
        "frappe.core.doctype.access_log.access_log": NS(make_access_log=Mock()),
        "frappe.www.printview": NS(validate_print_permission=Mock()),
        "werkzeug.wrappers": NS(Response=Mock()),
    }):
        for module in ("clinic_ui.api.patients", "clinic_ui.api.payment_receipt"):
            sys.modules.pop(module, None)
        api = import_module("clinic_ui.api.payment_receipt")
        with patch.object(api.payment_history, "history", return_value={"items": [], "has_more": False}) as read:
            yield api, frappe, body, read


def test_history_uses_json_and_header_not_form_token(rpc):
    api, frappe, body, read = rpc
    assert api.history(**body, csrf_token="body-token") == {"items": [], "has_more": False}
    assert read.call_args.args[1:] == (body, "header-token")
    assert frappe.local.response_headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("changes", [
    {"args": {"query": "other"}}, {"form": {"query": "other"}}, {"method": "GET"},
    {"is_json": False}, {"get_json": lambda **_: {"query": "other"}},
])
def test_history_refuses_mixed_sources_before_search(rpc, changes):
    api, frappe, body, read = rpc
    vars(frappe.request).update(changes)
    with pytest.raises(PermissionError):
        api.history(**body)
    read.assert_not_called()
    assert frappe.local.response_headers["Cache-Control"] == "no-store"

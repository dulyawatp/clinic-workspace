"""Traceback suppression for clinic API responses.

Frappe v16 includes the full exception in the JSON error body when
``frappe.utils.response.is_traceback_allowed()`` is true
(``frappe/utils/response.py:68-79``, ``_make_logs_v1`` and ``report_error``).
That condition holds on a site with ``allow_error_traceback`` for a System User,
or on a dev server. The clinic API must return only the status, the generic
exception type and a generic message.

The ``before_request`` hook runs for every request, including a guest that
Frappe refuses before a non-guest whitelisted method is called
(``frappe/app.py:219-220``). Tests inject a fake ``frappe`` module: no site,
database or HTTP layer is claimed.
"""

import importlib
import json
import sys
import types
import unittest
from unittest import mock

from clinic_ui.runtime import traceback as traceback_module

CLINIC_PATH = "/api/method/clinic_ui.api.patients.view"
DIRECTORY_SEARCH_PATH = "/api/method/clinic_ui.api.directory.search_patients"
OVER_RECEIPT_FLAG = "clinic_ui_receipt_error_code"
OVER_RECEIPT_CODE = "OVER_RECEIPT_ALLOWANCE"
OVER_RECEIPT_PATHS = (
    "/api/method/clinic_ui.api.po_receipts.submit",
    "/api/method/clinic_ui.api.purchase_receipts.submit_lot_draft",
)


class FakeFlags(types.SimpleNamespace):
    pass


class RaisingFlags:
    def __setattr__(self, name, value):
        raise RuntimeError("flags unavailable")


class FakeResponse:
    def __init__(self, body, status=403, mimetype="application/json"):
        self.status_code = status
        self.mimetype = mimetype
        self._body = body

    def get_data(self, as_text=False):
        if as_text:
            return self._body
        return self._body.encode("utf-8")

    def set_data(self, value):
        self._body = value


def install_fake_frappe(path=CLINIC_PATH, flags=None, cmd=None, method="POST"):
    local = types.SimpleNamespace(
        request=types.SimpleNamespace(path=path, method=method),
        flags=FakeFlags() if flags is None else flags,
    )
    module = types.SimpleNamespace(local=local)
    if cmd is not None:
        module.form_dict = types.SimpleNamespace(cmd=cmd)
    previous = sys.modules.get("frappe")
    sys.modules["frappe"] = module
    return local, previous


def restore_frappe(previous):
    if previous is None:
        sys.modules.pop("frappe", None)
    else:
        sys.modules["frappe"] = previous


class TracebackSuppressionTests(unittest.TestCase):
    def test_clinic_api_path_disables_error_tracebacks(self):
        local, previous = install_fake_frappe()
        try:
            traceback_module.suppress_api_tracebacks()
        finally:
            restore_frappe(previous)
        self.assertTrue(local.flags.disable_traceback)

    def test_every_clinic_api_method_is_covered(self):
        for path in (
            "/api/method/clinic_ui.api.session.bootstrap",
            "/api/method/clinic_ui.api.directory.synthetic_patients",
            CLINIC_PATH,
        ):
            with self.subTest(path=path):
                local, previous = install_fake_frappe(path)
                try:
                    traceback_module.suppress_api_tracebacks()
                finally:
                    restore_frappe(previous)
                self.assertTrue(local.flags.disable_traceback)

    def test_other_paths_are_not_modified(self):
        for path in (
            "/api/method/frappe.client.get_list",
            "/api/resource/Patient",
            "/clinic/patients/WS-1",
            "/api/method/clinic_uix.evil",
        ):
            with self.subTest(path=path):
                local, previous = install_fake_frappe(path)
                try:
                    traceback_module.suppress_api_tracebacks()
                finally:
                    restore_frappe(previous)
                self.assertFalse(getattr(local.flags, "disable_traceback", False))

    def test_supported_api_versions_are_covered(self):
        for path in (
            "/api/v1/method/clinic_ui.api.patients.view",
            "/api/v2/method/clinic_ui.api.directory.synthetic_patients",
        ):
            with self.subTest(path=path):
                local, previous = install_fake_frappe(path)
                try:
                    traceback_module.suppress_api_tracebacks()
                finally:
                    restore_frappe(previous)
                self.assertTrue(local.flags.disable_traceback)

    def test_legacy_cmd_dispatch_is_covered(self):
        local, previous = install_fake_frappe(
            "/api", cmd="clinic_ui.api.patients.view"
        )
        try:
            traceback_module.suppress_api_tracebacks()
        finally:
            restore_frappe(previous)
        self.assertTrue(local.flags.disable_traceback)

    def test_other_cmd_dispatch_is_not_modified(self):
        local, previous = install_fake_frappe("/api", cmd="frappe.client.get_list")
        try:
            traceback_module.suppress_api_tracebacks()
        finally:
            restore_frappe(previous)
        self.assertFalse(getattr(local.flags, "disable_traceback", False))

    def test_missing_request_or_flags_is_safe(self):
        for local in (
            types.SimpleNamespace(),
            types.SimpleNamespace(request=None, flags=FakeFlags()),
            types.SimpleNamespace(
                request=types.SimpleNamespace(path=None), flags=FakeFlags()
            ),
        ):
            with self.subTest(local=local):
                previous = sys.modules.get("frappe")
                sys.modules["frappe"] = types.SimpleNamespace(local=local)
                try:
                    traceback_module.suppress_api_tracebacks()
                finally:
                    restore_frappe(previous)
                self.assertFalse(
                    getattr(getattr(local, "flags", None), "disable_traceback", False)
                )

    def test_flag_write_failure_is_safe(self):
        local = types.SimpleNamespace(
            request=types.SimpleNamespace(path=CLINIC_PATH),
            flags=RaisingFlags(),
        )
        previous = sys.modules.get("frappe")
        sys.modules["frappe"] = types.SimpleNamespace(local=local)
        try:
            traceback_module.suppress_api_tracebacks()
        finally:
            restore_frappe(previous)


class ErrorEnvelopeSanitizerTests(unittest.TestCase):
    """Model Frappe v16 serialized error bodies.

    v1 adds ``exc``/``_exc_source``/``_server_messages``/``_error_message``;
    v2 adds ``errors[].type/message/title/exception`` and ``messages``. The
    sanitiser must replace the whole body with a fixed generic envelope, not
    trust a denylist or the incoming parse.
    """

    def setUp(self):
        self.local, self.previous = install_fake_frappe()
        self.local.initialised = True
        self.json = __import__("json")

    def tearDown(self):
        restore_frappe(self.previous)

    def body(self):
        return self.json.loads(self.response.get_data(as_text=True))

    def v1_body(self):
        return self.json.dumps(
            {
                "exc_type": "PermissionError",
                "exception": "frappe.exceptions.PermissionError: Not permitted",
                "exc": "Traceback (most recent call last):\n  File \"apps/frappe/frappe/app.py\"",
                "_exc_source": "clinic_ui (app)",
                "_server_messages": '["sensitive server message"]',
                "_error_message": "sensitive error message",
                "message_log": ["sensitive log"],
                "unknown_field": "leak",
            }
        )

    def test_v1_error_body_becomes_a_fixed_generic_envelope(self):
        self.response = FakeResponse(self.v1_body())
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.response.status_code, 403)
        self.assertEqual(self.body(), {"code": "FORBIDDEN"})
        raw = self.response.get_data(as_text=True)
        for leaked in ("Traceback", "sensitive", "clinic_ui", "PermissionError"):
            self.assertNotIn(leaked, raw)

    def test_v2_merged_messages_and_unknown_keys_are_replaced(self):
        body = self.json.dumps(
            {
                "errors": [
                    {
                        "type": "ValidationError",
                        "message": "sensitive throw message",
                        "title": "sensitive title",
                        "exception": "frappe.exceptions.ValidationError: secret",
                    }
                ],
                "messages": ["sensitive message"],
                "extra": {"nested": "leak"},
            }
        )
        self.response = FakeResponse(body, status=417)
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.body(), {"code": "VALIDATION"})
        self.assertNotIn("sensitive", self.response.get_data(as_text=True))

    def test_status_classification_is_preserved(self):
        cases = {
            400: "VALIDATION",
            401: "AUTH_EXPIRED",
            403: "FORBIDDEN",
            404: "UNSUPPORTED",
            405: "UNSUPPORTED",
            409: "CONFLICT_STALE",
            413: "FILE_TOO_LARGE",
            415: "UNSUPPORTED",
            417: "VALIDATION",
            422: "VALIDATION",
            429: "RATE_LIMITED",
            500: "UPSTREAM_UNAVAILABLE",
            503: "UPSTREAM_UNAVAILABLE",
            418: "UNKNOWN",
        }
        for status, code in cases.items():
            with self.subTest(status=status):
                self.response = FakeResponse("{}", status=status)
                traceback_module.sanitize_api_error_response(response=self.response)
                self.assertEqual(self.response.status_code, status)
                self.assertEqual(self.body(), {"code": code})

    def test_server_set_write_codes_are_preserved_for_409(self):
        for code in ("WRITE_LOCKED", "OPERATION_CONFLICT", "STALE_VERSION", "STALE_REVIEW"):
            with self.subTest(code=code):
                self.local.flags.clinic_ui_write_error_code = code
                self.response = FakeResponse('{"code": "client-forged"}', status=409)
                traceback_module.sanitize_api_error_response(response=self.response)
                self.assertEqual(self.body(), {"code": code})
                self.assertIsNone(self.local.flags.clinic_ui_write_error_code)

    def test_slot_unavailable_round_trips_gateway_and_sanitizer(self):
        from clinic_ui.runtime.frappe_gateway import Gateway

        self.local.response = {}
        gateway = Gateway(types.SimpleNamespace(local=self.local))
        message = gateway.respond_write(409, {"code": "SLOT_UNAVAILABLE"})
        self.response = FakeResponse(
            self.json.dumps({"message": message, "_server_messages": ["private"]}),
            status=self.local.response["http_status_code"],
        )
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.response.status_code, 409)
        self.assertEqual(self.body(), {"code": "SLOT_UNAVAILABLE"})

    def test_unknown_or_missing_write_code_falls_back_to_status(self):
        for value in (None, "FORGED", "", 5):
            with self.subTest(value=value):
                if value is not None:
                    self.local.flags.clinic_ui_write_error_code = value
                self.response = FakeResponse("{}", status=409)
                traceback_module.sanitize_api_error_response(response=self.response)
                self.assertEqual(self.body(), {"code": "CONFLICT_STALE"})

    def test_write_code_flag_does_not_change_non_409(self):
        self.local.flags.clinic_ui_write_error_code = "WRITE_LOCKED"
        self.response = FakeResponse("{}", status=422)
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.body(), {"code": "VALIDATION"})

    def test_procedure_codes_require_417_on_exact_linked_write_paths(self):
        for prefix in ("/api/method", "/api/v1/method", "/api/v2/method"):
            for action in ("save_linked", "complete_linked"):
                with self.subTest(prefix=prefix, action=action):
                    self.local.request.path = f"{prefix}/clinic_ui.api.encounters.{action}"
                    self.local.flags.clinic_ui_procedure_error_code = "PROCEDURE_ORDER_UNVERIFIED"
                    self.response = FakeResponse('{"code":"FORGED","detail":"private"}', status=417)
                    traceback_module.sanitize_api_error_response(response=self.response)
                    self.assertEqual(self.response.status_code, 417)
                    self.assertEqual(self.body(), {"code": "PROCEDURE_ORDER_UNVERIFIED"})
                    self.assertIsNone(self.local.flags.clinic_ui_procedure_error_code)

    def test_procedure_codes_ignore_wrong_routes_unknown_flags_and_forged_input(self):
        save = "/api/method/clinic_ui.api.encounters.save_linked"
        known = "PROCEDURE_TEMPLATE_UNAVAILABLE"
        sys.modules["frappe"].form_dict = types.SimpleNamespace(
            cmd="clinic_ui.api.encounters.save_linked",
            clinic_ui_procedure_error_code=known,
            reason=known,
        )
        for path, status, flag in (
            (CLINIC_PATH, 417, known),
            (save + "_extra", 417, known),
            (save, 417, "FORGED"),
            (save, 417, None),
            (save, 422, known),
        ):
            with self.subTest(path=path, status=status, flag=flag):
                self.local.request.path = path
                self.local.flags.clinic_ui_procedure_error_code = flag
                self.response = FakeResponse(self.json.dumps({"code": known}), status=status)
                traceback_module.sanitize_api_error_response(response=self.response)
                self.assertEqual(self.response.status_code, status)
                self.assertEqual(self.body(), {"code": "VALIDATION"})

    def test_over_receipt_code_requires_417_on_both_exact_receipt_submit_paths(self):
        for path in OVER_RECEIPT_PATHS:
            with self.subTest(path=path):
                self.local.request.path = path
                self.local.flags.clinic_ui_receipt_error_code = OVER_RECEIPT_CODE
                self.response = FakeResponse(
                    self.json.dumps({
                        "code": "FORGED",
                        "exception": "private allowance detail",
                        "_server_messages": ["private stock detail"],
                    }),
                    status=417,
                )
                traceback_module.sanitize_api_error_response(response=self.response)
                self.assertEqual(self.response.status_code, 417)
                self.assertEqual(self.body(), {"code": OVER_RECEIPT_CODE})
                raw = self.response.get_data(as_text=True)
                for leaked in ("private", "FORGED", "_server_messages"):
                    self.assertNotIn(leaked, raw)
                self.assertIsNone(self.local.flags.clinic_ui_receipt_error_code)

    def test_over_receipt_code_rejects_wrong_path_status_and_forged_missing_or_cleared_flag(self):
        po_path = OVER_RECEIPT_PATHS[0]
        lot_path = OVER_RECEIPT_PATHS[1]
        for path, status in (
            (po_path, 422),
            (lot_path, 400),
            (po_path, 409),
            (po_path, 500),
        ):
            with self.subTest(path=path, status=status):
                self.local.request.path = path
                self.local.flags.clinic_ui_receipt_error_code = OVER_RECEIPT_CODE
                self.response = FakeResponse("{}", status=status)
                traceback_module.sanitize_api_error_response(response=self.response)
                self.assertEqual(self.response.status_code, status)
                self.assertEqual(
                    self.body(), {"code": traceback_module.generic_error_code(status)},
                )
                self.assertIsNone(self.local.flags.clinic_ui_receipt_error_code)
        for path in (
            "/api/method/clinic_ui.api.purchase_receipts.submit",
            po_path + "_extra",
            "/api/v1/method/clinic_ui.api.po_receipts.submit",
            "/api/v2/method/clinic_ui.api.purchase_receipts.submit_lot_draft",
            "/api/method/clinic_ui.api.encounters.save_linked",
        ):
            with self.subTest(wrong_path=path):
                self.local.request.path = path
                self.local.flags.clinic_ui_receipt_error_code = OVER_RECEIPT_CODE
                self.response = FakeResponse(
                    self.json.dumps({"code": OVER_RECEIPT_CODE, "detail": "private"}),
                    status=417,
                )
                traceback_module.sanitize_api_error_response(response=self.response)
                self.assertEqual(self.body(), {"code": "VALIDATION"})
                self.assertNotIn("private", self.response.get_data(as_text=True))
                self.assertIsNone(self.local.flags.clinic_ui_receipt_error_code)
        for flag in (None, "FORGED", True, OVER_RECEIPT_CODE + "_EXTRA"):
            with self.subTest(forged_flag=flag):
                self.local.request.path = po_path
                if flag is None:
                    if hasattr(self.local.flags, "clinic_ui_receipt_error_code"):
                        del self.local.flags.clinic_ui_receipt_error_code
                else:
                    self.local.flags.clinic_ui_receipt_error_code = flag
                self.response = FakeResponse(
                    self.json.dumps({
                        "code": OVER_RECEIPT_CODE,
                        "message": f"private {flag}",
                    }),
                    status=417,
                )
                traceback_module.sanitize_api_error_response(response=self.response)
                self.assertEqual(self.body(), {"code": "VALIDATION"})
                self.assertNotIn("private", self.response.get_data(as_text=True))
                self.assertIsNone(
                    getattr(self.local.flags, "clinic_ui_receipt_error_code", None),
                )

        self.local.request.path = lot_path
        self.local.flags.clinic_ui_receipt_error_code = OVER_RECEIPT_CODE
        first = FakeResponse("{}", status=417)
        traceback_module.sanitize_api_error_response(response=first)
        self.assertEqual(json.loads(first.get_data(as_text=True)), {"code": OVER_RECEIPT_CODE})
        cleared = FakeResponse("{}", status=417)
        traceback_module.sanitize_api_error_response(response=cleared)
        self.assertEqual(json.loads(cleared.get_data(as_text=True)), {"code": "VALIDATION"})

    def test_receipt_submit_marks_only_exact_native_over_allowance_error(self):
        from clinic_ui.runtime import purchase_receipts

        class OverAllowanceError(Exception):
            pass

        class ImpostorOverAllowanceError(Exception):
            pass

        class SubclassOverAllowanceError(OverAllowanceError):
            pass

        erpnext = types.ModuleType("erpnext")
        controllers = types.ModuleType("erpnext.controllers")
        status_updater = types.ModuleType("erpnext.controllers.status_updater")
        status_updater.OverAllowanceError = OverAllowanceError
        erpnext.controllers = controllers
        controllers.status_updater = status_updater
        with mock.patch.dict(sys.modules, {
            "frappe": sys.modules["frappe"],
            "erpnext": erpnext,
            "erpnext.controllers": controllers,
            "erpnext.controllers.status_updater": status_updater,
        }):
            for error, marked in (
                (OverAllowanceError("exact"), True),
                (ImpostorOverAllowanceError("same name elsewhere"), False),
                (SubclassOverAllowanceError("subclass"), False),
                (RuntimeError("other submit error"), False),
            ):
                with self.subTest(error=type(error).__name__, marked=marked):
                    self.local.flags.clinic_ui_receipt_error_code = None
                    doc = mock.Mock()
                    doc.submit.side_effect = error
                    with self.assertRaises(Exception) as raised:
                        purchase_receipts.post_receipt(doc)
                    self.assertIs(raised.exception, error)
                    self.assertEqual(
                        self.local.flags.clinic_ui_receipt_error_code,
                        OVER_RECEIPT_CODE if marked else None,
                    )

    def test_linked_write_api_sets_only_exact_procedure_reasons_and_still_raises(self):
        from clinic_ui.endpoints import linked_encounter

        class ValidationError(Exception):
            http_status_code = 417

        def throw(message, error):
            raise error(message)

        frappe = sys.modules["frappe"]
        frappe.whitelist = lambda **kwargs: lambda fn: fn
        frappe.ValidationError = ValidationError
        frappe.throw = throw
        with mock.patch.dict(sys.modules):
            sys.modules.pop("clinic_ui.api.encounters", None)
            api = importlib.import_module("clinic_ui.api.encounters")
            for action, reasons in (
                ("save_linked", (
                    ("procedure template unavailable", "PROCEDURE_TEMPLATE_UNAVAILABLE"),
                    ("procedure template unavailable: secret", "VALIDATION"),
                )),
                ("complete_linked", (
                    ("procedure prescriptions require one session", "PROCEDURE_SESSION_COUNT"),
                    ("procedure order unavailable", "PROCEDURE_ORDER_UNVERIFIED"),
                    ("stale encounter", "VALIDATION"),
                )),
                ("procedure_choices", (
                    ("procedure template unavailable", "VALIDATION"),
                )),
            ):
                self.local.request.path = f"/api/method/clinic_ui.api.encounters.{action}"
                for reason, code in reasons:
                    self.local.flags.clinic_ui_procedure_error_code = None
                    with self.subTest(action=action, reason=reason), mock.patch.object(
                        linked_encounter, action,
                        side_effect=linked_encounter.LinkedEncounterError(reason),
                    ), self.assertRaises(ValidationError) as raised:
                        getattr(api, action)(appointment_ref="APT-1")
                    self.assertEqual(str(raised.exception), reason)
                    self.assertEqual(
                        self.local.flags.clinic_ui_procedure_error_code,
                        None if code == "VALIDATION" else code,
                    )
                    self.response = FakeResponse(
                        self.json.dumps({"_server_messages": [reason]}),
                        status=raised.exception.http_status_code,
                    )
                    traceback_module.sanitize_api_error_response(response=self.response)
                    self.assertEqual(self.response.status_code, 417)
                    self.assertEqual(self.body(), {"code": code})

    def test_malformed_non_json_and_empty_bodies_are_replaced(self):
        for body in ("not json", "<html>traceback secret</html>", "", "[]", "null"):
            with self.subTest(body=body):
                self.response = FakeResponse(body, mimetype="text/html")
                traceback_module.sanitize_api_error_response(response=self.response)
                self.assertEqual(self.body(), {"code": "FORBIDDEN"})

    def test_non_clinic_error_is_untouched(self):
        body = self.v1_body()
        self.response = FakeResponse(body)
        sys.modules["frappe"].local.request.path = "/api/method/frappe.client.get_list"
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.response.get_data(as_text=True), body)

    def test_success_response_is_untouched(self):
        body = self.json.dumps({"message": {"items": []}})
        self.response = FakeResponse(body, status=200)
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.response.get_data(as_text=True), body)

    def test_directory_search_success_has_canonical_metadata_only(self):
        self.local.request.path = DIRECTORY_SEARCH_PATH
        self.local.flags.clinic_ui_directory_search_success = True
        items = [
            {"workspace_patient_id": "cpr1_opaque", "display_name": "Patient One"}
        ]
        self.response = FakeResponse(
            self.json.dumps(
                {
                    "message": {"items": items, "has_more": True},
                    "_server_messages": '["denied row"]',
                    "_error_message": "denied row",
                    "message_log": ["denied row"],
                    "unknown": {"detail": "denied row"},
                }
            ),
            status=200,
        )
        self.response.headers = {"Cache-Control": "no-store"}
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(
            self.body(), {"message": {"items": items, "has_more": True}}
        )
        self.assertEqual(self.response.status_code, 200)
        self.assertEqual(self.response.headers, {"Cache-Control": "no-store"})

    def test_directory_search_success_does_not_scrub_unrelated_endpoint(self):
        body = self.json.dumps(
            {
                "message": {"items": [], "has_more": False},
                "_server_messages": '["unrelated"]',
            }
        )
        self.response = FakeResponse(body, status=200)
        self.local.request.path = DIRECTORY_SEARCH_PATH
        self.local.request.path += "/"
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.response.get_data(as_text=True), body)

    def test_marked_trailing_alias_uses_native_v2_data_envelope(self):
        self.local.request.path = DIRECTORY_SEARCH_PATH.replace(
            "/api/method/", "/api/v2/method/"
        ) + "/"
        self.local.flags.clinic_ui_directory_search_success = True
        self.local.request.method = "POST"
        self.response = FakeResponse(
            self.json.dumps(
                {
                    "data": {"items": [], "has_more": False},
                    "_server_messages": '["metadata"]',
                    "messages": ["denied row"],
                    "errors": [{"message": "denied row"}],
                }
            ),
            status=200,
        )
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.body(), {"data": {"items": [], "has_more": False}})

    def test_mixed_native_envelopes_are_rejected_without_messages(self):
        self.local.flags.clinic_ui_directory_search_success = True
        self.response = FakeResponse(
            self.json.dumps(
                {
                    "message": {"items": [], "has_more": False},
                    "data": {"items": [], "has_more": False},
                    "_server_messages": '["secret"]',
                }
            ),
            status=200,
        )
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.body(), {"code": "UPSTREAM_UNAVAILABLE"})
        self.assertNotIn("secret", self.response.get_data(as_text=True))

    def test_unmarked_search_looking_requests_are_untouched(self):
        for path in (
            DIRECTORY_SEARCH_PATH,
            DIRECTORY_SEARCH_PATH + "/",
            "/api/v2/method/clinic_ui.api.directory.search_patients/",
        ):
            with self.subTest(path=path):
                self.local.request.path = path
                self.local.flags.clinic_ui_directory_search_success = False
                body = self.json.dumps(
                    {
                        "data": {"items": [], "has_more": False},
                        "_server_messages": '["untouched"]',
                    }
                )
                self.response = FakeResponse(body, status=200)
                traceback_module.sanitize_api_error_response(response=self.response)
                self.assertEqual(self.response.get_data(as_text=True), body)

    def test_directory_search_errors_still_use_existing_error_sanitizer(self):
        self.local.request.path = DIRECTORY_SEARCH_PATH
        self.local.flags.clinic_ui_directory_search_success = True
        self.response = FakeResponse(self.v1_body(), status=403)
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.body(), {"code": "FORBIDDEN"})

    def test_actual_api_wrapper_sets_request_local_marker_only_after_success(self):
        import importlib

        flags = types.SimpleNamespace()
        fake_frappe = types.SimpleNamespace(
            whitelist=lambda **_kwargs: lambda function: function,
            request=types.SimpleNamespace(
                get_json=lambda silent: {"query": "name", "page": 0}
            ),
            local=types.SimpleNamespace(flags=flags),
        )
        module_name = "clinic_ui.api.directory"
        previous_frappe = sys.modules.get("frappe")
        previous_module = sys.modules.pop(module_name, None)
        sys.modules["frappe"] = fake_frappe
        try:
            api = importlib.import_module(module_name)
            with mock.patch.object(api, "Gateway", return_value=object()), mock.patch.object(
                api.directory_endpoint,
                "search_patients",
                return_value={"items": [], "has_more": False},
            ):
                result = api.search_patients()
            self.assertEqual(result, {"items": [], "has_more": False})
            self.assertIs(flags.clinic_ui_directory_search_success, True)

            flags.clinic_ui_directory_search_success = True
            with mock.patch.object(api, "Gateway", return_value=object()), mock.patch.object(
                api.directory_endpoint,
                "search_patients",
                side_effect=RuntimeError("projection failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "projection failed"):
                    api.search_patients()
            self.assertIs(flags.clinic_ui_directory_search_success, False)
        finally:
            sys.modules.pop(module_name, None)
            if previous_module is not None:
                sys.modules[module_name] = previous_module
            if previous_frappe is None:
                sys.modules.pop("frappe", None)
            else:
                sys.modules["frappe"] = previous_frappe

    def test_malformed_directory_search_success_is_non_sensitive_and_not_fabricated(self):
        self.local.request.path = DIRECTORY_SEARCH_PATH
        self.local.flags.clinic_ui_directory_search_success = True
        self.response = FakeResponse(
            self.json.dumps(
                {
                    "message": {"items": [{"unexpected": "secret"}], "has_more": True},
                    "_server_messages": '["secret"]',
                }
            ),
            status=200,
        )
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.body(), {"code": "UPSTREAM_UNAVAILABLE"})
        self.assertNotIn("secret", self.response.get_data(as_text=True))

    def test_uninitialised_request_is_not_claimed(self):
        body = self.v1_body()
        self.local.initialised = False
        self.response = FakeResponse(body)
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.response.get_data(as_text=True), body)

    def test_missing_or_immutable_response_is_safe(self):
        for response in (None, FakeResponse("raw")):
            if response is not None:
                response.set_data = lambda value: (_ for _ in ()).throw(
                    RuntimeError("immutable")
                )
            with self.subTest(response=response):
                traceback_module.sanitize_api_error_response(response=response)

    def test_cmd_dispatch_error_is_replaced(self):
        self.response = FakeResponse(self.v1_body())
        sys.modules["frappe"].local.request.path = "/api"
        sys.modules["frappe"].form_dict = types.SimpleNamespace(
            cmd="clinic_ui.api.patients.view"
        )
        traceback_module.sanitize_api_error_response(response=self.response)
        self.assertEqual(self.body(), {"code": "FORBIDDEN"})

    def test_hook_entry_point_uses_the_request_argument(self):
        self.response = FakeResponse(self.v1_body())
        traceback_module.sanitize_api_error_response(
            response=self.response,
            request=types.SimpleNamespace(path=CLINIC_PATH),
        )
        self.assertEqual(self.body(), {"code": "FORBIDDEN"})


if __name__ == "__main__":
    unittest.main()

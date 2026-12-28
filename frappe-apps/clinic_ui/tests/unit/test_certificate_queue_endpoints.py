import importlib
import importlib.util
import os
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.runtime.certificate_access import UnverifiedAccess
from clinic_ui.runtime.frappe_gateway import Gateway

from . import test_clinical_master_forms as master_tests


class QueueSearchTooBroad(Exception):
    pass


class QueueUnavailable(Exception):
    pass


class CertificateQueueEndpointTests(unittest.TestCase):
    _gateway = master_tests.ClinicalMasterProductionAuthorizationTests._gateway
    actor = "cashier@example.test"
    certificate = "a1" * 16
    file_id = "b2" * 16
    pdf = b"%PDF-1.7\nfixture"

    def setUp(self):
        self.gateway, self.settings = self._gateway()
        roles = ("Cashier Role", "Pharmacy Role")
        self.settings["clinic_ui_production_role_map"] = {"CAS": [roles[0]], "PHA": [roles[1]]}
        self.gateway.current_session = replace(self.gateway.current_session, user=self.actor, roles=roles)
        self.gateway.fresh_user_roles.return_value = roles
        self.f = self.gateway.frappe
        self.f.session = SimpleNamespace(user=self.actor)
        self.f.PermissionError = master_tests.Denied
        self.f.DoesNotExistError = type("NativeMissing", (Exception,), {})
        self.headers = self.f.local.request.headers
        self.headers["X-Clinic-Workspace"] = "CAS"
        self.gateway.strip_message_channels = Mock()
        self.gateway.respond_write = lambda status, body: (status, body)
        self.f.db.sql = Mock(side_effect=AssertionError("unexpected SQL"))
        self.f.db.commit = Mock(side_effect=AssertionError("unexpected commit"))
        self.f.get_doc = Mock(side_effect=AssertionError("unexpected business document"))
        self.result = {"page": 2, "items": [{
            "certificate": self.certificate, "releasedAt": "2026-12-23 08:09:10",
        }], "hasNext": False}
        self.queue = SimpleNamespace(
            QueueSearchTooBroad=QueueSearchTooBroad,
            QueueUnavailable=QueueUnavailable,
            list_queue=Mock(return_value=self.result),
            open_pdf=Mock(return_value=(self.file_id, self.pdf)),
        )
        self.audit = Mock()
        self.werkzeug_response = Mock(
            side_effect=lambda data, **kwargs: SimpleNamespace(data=data, **kwargs),
        )
        self.f.whitelist = lambda **_: lambda fn: fn
        self.f.get_request_header = {"X-Frappe-CSRF-Token": "csrf"}.get
        modules = patch.dict(sys.modules, {
            "clinic_ui.runtime.certificate_queue": self.queue,
            "frappe": self.f,
            "frappe.core.doctype.access_log.access_log": SimpleNamespace(make_access_log=self.audit),
            "werkzeug.wrappers": SimpleNamespace(Response=self.werkzeug_response),
        })
        modules.start()
        self.addCleanup(modules.stop)
        gateway = patch("clinic_ui.runtime.frappe_gateway.Gateway", return_value=self.gateway)
        gateway.start()
        self.addCleanup(gateway.stop)
        patients = importlib.import_module("clinic_ui.api.patients")
        request_api = patch.object(patients, "frappe", self.f)
        request_api.start()
        self.addCleanup(request_api.stop)

    def api(self):
        # Import in isolation so the stubs cannot change any other API tests.
        path = Path(__file__).resolve().parents[2] / "clinic_ui" / "api" / "certificate_queue.py"
        spec = importlib.util.spec_from_file_location("isolated_certificate_queue_api", path)
        if not path.is_file():
            self.fail("Certificate queue API not implemented")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_cas_plus_pha_may_list_in_cas_and_filters_are_normalized(self):
        api = self.api()
        self.assertEqual(api.list_queue(page=2, query="aB1", date="2024-02-29"), self.result)
        self.queue.list_queue.assert_called_once_with(self.gateway, self.actor, 2, "ab1", "2024-02-29")
        self.assertEqual(api.list_queue(page=2), self.result)
        self.queue.list_queue.assert_called_with(self.gateway, self.actor, 2, "", "")
        self.audit.assert_not_called()

    def test_list_rejects_invalid_body_before_runtime_access(self):
        api = self.api()
        for body in (
            {}, {"page": False}, {"page": 0}, {"page": "1"}, {"page": 1, "extra": "x"},
            {"page": 1, "query": ""}, {"page": 1, "query": "abc "},
            {"page": 1, "query": "f" * 33}, {"page": 1, "query": "xyz"},
            {"page": 1, "date": ""}, {"page": 1, "date": "2025-02-29"},
            {"page": 1, "date": "2026-2-03"}, {"page": 1, "date": "20261223"},
            {"page": 1, "date": None},
        ):
            with self.subTest(body=body):
                self.assertEqual(api.list_queue(**body), (422, {"code": "VALIDATION"}))
        self.queue.list_queue.assert_not_called()

    def test_open_returns_private_pdf_and_logs_file_only(self):
        self.gateway.mark_no_store.side_effect = lambda: Gateway.mark_no_store(self.gateway)
        response = self.api().open_pdf(certificate=self.certificate)
        self.queue.open_pdf.assert_called_once_with(self.gateway, self.actor, self.certificate)
        self.assertEqual(response.data, self.pdf)
        self.assertEqual(response.content_type, "application/pdf")
        # Installed Frappe app.process_response uses this exact merge.
        response.headers.update(self.f.local.response_headers)
        self.assertEqual(response.headers["Cache-Control"], "no-store, private")
        self.assertEqual(response.headers["Pragma"], "no-cache")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["Content-Disposition"], f'inline; filename="{self.certificate}.pdf"')
        self.audit.assert_called_once_with(
            doctype="File", document=self.file_id, file_type="PDF",
            method="Download", page="Clinic Certificate Queue",
        )
        self.f.get_doc.assert_not_called()
        self.f.db.sql.assert_not_called()
        self.f.db.commit.assert_not_called()

    def test_open_rejects_noncanonical_certificate_or_extra_input(self):
        api = self.api()
        for body in (
            {}, {"certificate": self.certificate.upper()}, {"certificate": "a1"},
            {"certificate": self.certificate + "\n"}, {"certificate": None},
            {"certificate": self.certificate, "file": self.file_id},
        ):
            with self.subTest(body=body):
                self.assertEqual(api.open_pdf(**body), (422, {"code": "VALIDATION"}))
        self.queue.open_pdf.assert_not_called()
        self.audit.assert_not_called()
        self.werkzeug_response.assert_not_called()

    def test_both_endpoints_deny_stale_or_unscoped_sessions_before_native_access(self):
        api = self.api()
        for override in (
            patch.dict(self.headers, {"X-Clinic-Workspace": "PHA"}),
            patch.dict(self.headers, {"X-Clinic-Session-Epoch": "stale"}),
            patch.dict(self.headers, {}, clear=True),
            patch.dict(self.headers, {"Authorization": "token example"}),
            patch.dict(self.f.local.request.cookies, {"sid": "different"}),
            patch.object(self.f, "get_request_header", lambda _: "stale"),
            patch.object(self.gateway, "fresh_user_roles", return_value=("Pharmacy Role",)),
        ):
            with override:
                with self.assertRaises(self.f.PermissionError):
                    api.list_queue(page=1)
                with self.assertRaises(self.f.PermissionError):
                    api.open_pdf(certificate=self.certificate)
        with patch.dict(os.environ):
            os.environ.pop("CLINIC_UI_PRODUCTION_MARKER_PATH", None)
            self.settings["clinic_ui_production_read_enabled"] = False
            with self.assertRaises(self.f.PermissionError):
                api.list_queue(page=1)
            with self.assertRaises(self.f.PermissionError):
                api.open_pdf(certificate=self.certificate)
        self.queue.list_queue.assert_not_called()
        self.queue.open_pdf.assert_not_called()
        self.audit.assert_not_called()

    def test_unverified_or_missing_pdf_has_no_binary_and_no_audit(self):
        api = self.api()
        for error in (UnverifiedAccess, self.f.PermissionError, self.f.DoesNotExistError):
            self.queue.open_pdf.side_effect = error("private details")
            with self.subTest(error=error), self.assertRaises(self.f.PermissionError):
                api.open_pdf(certificate=self.certificate)
        self.audit.assert_not_called()
        self.werkzeug_response.assert_not_called()

    def test_unexpected_runtime_or_audit_failure_is_sanitized(self):
        api = self.api()
        self.queue.list_queue.side_effect = RuntimeError("private list detail")
        self.audit.side_effect = RuntimeError("private log detail")
        self.assertEqual(api.list_queue(page=1), (503, {"code": "UNAVAILABLE"}))
        self.assertEqual(api.open_pdf(certificate=self.certificate), (503, {"code": "UNAVAILABLE"}))
        self.werkzeug_response.assert_not_called()
        self.gateway.strip_message_channels.assert_called()

    def test_broad_search_is_distinct_from_invalid_input_on_list_only(self):
        api = self.api()
        self.queue.list_queue.side_effect = QueueSearchTooBroad("private details")
        self.queue.open_pdf.side_effect = QueueSearchTooBroad("private details")
        self.assertEqual(api.list_queue(page=0), (422, {"code": "VALIDATION"}))
        self.queue.list_queue.assert_not_called()
        self.assertEqual(api.list_queue(page=2), {"page": 2, "narrowSearch": True})
        self.gateway.strip_message_channels.assert_called()
        self.assertEqual(api.open_pdf(certificate=self.certificate), (503, {"code": "UNAVAILABLE"}))
        self.audit.assert_not_called()

    def test_unavailable_on_either_endpoint_is_not_a_permission_denial(self):
        api = self.api()
        self.queue.list_queue.side_effect = QueueUnavailable("internal key state")
        self.queue.open_pdf.side_effect = QueueUnavailable("internal key state")
        self.assertEqual(api.list_queue(page=1), (503, {"code": "UNAVAILABLE"}))
        self.assertEqual(api.open_pdf(certificate=self.certificate), (503, {"code": "UNAVAILABLE"}))
        self.audit.assert_not_called()

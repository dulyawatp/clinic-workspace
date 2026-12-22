import base64
import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core import production_enrollment
from clinic_ui.core.epoch import session_epoch
from clinic_ui.runtime.frappe_gateway import Gateway
from .fake_gateway import SECRET


SITE = "client.example"
SID = "cashier-sid"
ACTOR = "cashier@example.test"
CORE_FIELDS = ["name", "customer", "posting_date", "currency", "grand_total",
               "outstanding_amount", "docstatus"]


class PayableInvoiceSearchTests(unittest.TestCase):
    def setUp(self):
        enrollment = patch.object(
            production_enrollment, "verify_production_enrollment", return_value=True)
        enrollment.start()
        self.addCleanup(enrollment.stop)
        self.settings = {
            "clinic_ui_production_read_enabled": True,
            "clinic_ui_production_site": SITE,
            "clinic_ui_production_marker_sha256": "a" * 64,
            "clinic_ui_production_epoch_secret": SECRET,
            "clinic_ui_production_role_map": {"CAS": ["Cashier"], "REC": ["Reception"]},
            "clinic_ui_production_patient_ref_key": base64.urlsafe_b64encode(
                bytes(range(64))).rstrip(b"=").decode("ascii"),
        }
        self.body = {"search": "Somchai", "offset": 0}
        self.request = SimpleNamespace(
            method="POST", is_json=True, args={}, form={}, cookies={"sid": SID},
            headers={
                "X-Clinic-Workspace": "CAS",
                "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), SITE, SID),
                "X-Frappe-CSRF-Token": "csrf",
            },
            get_json=Mock(side_effect=lambda **_: self.body),
        )
        session = SimpleNamespace(user=ACTOR, sid=SID, data={"csrf_token": "csrf"})
        self.field_levels = {field: 0 for field in [*CORE_FIELDS[1:-1], "customer_name"]}
        self.meta = SimpleNamespace(
            get_field=lambda field: (
                SimpleNamespace(permlevel=self.field_levels[field])
                if field in self.field_levels else None
            ),
            get_permlevel_access=Mock(return_value=[0]),
            get_masked_fields=Mock(return_value=[]),
        )
        self.row = {
            "name": "INV-1", "customer": "CUST-1", "customer_name": "Somchai",
            "posting_date": "2026-12-22", "currency": "THB", "grand_total": 120,
            "outstanding_amount": 100, "docstatus": 1,
        }
        self.frappe = SimpleNamespace(
            PermissionError=PermissionError, request=self.request, session=session,
            local=SimpleNamespace(site=SITE, request=self.request, session=session,
                                  flags=SimpleNamespace(), response={}, message_log=[]),
            get_site_path=lambda *parts: f"sites/{SITE}/{'/'.join(parts)}",
            db=SimpleNamespace(
                get_value=lambda dt, user, field: {"full_name": "Cashier", "enabled": 1}[field],
                get_all=Mock(return_value=["Cashier", "Reception", "System Manager"]),
            ),
            get_roles=Mock(return_value=["Cashier", "Reception", "System Manager"]),
            get_meta=Mock(return_value=self.meta),
            has_permission=Mock(return_value=True),
            get_list=Mock(return_value=[self.row]),
            whitelist=lambda **_: lambda fun: fun,
        )

    def search(self, **form):
        path = Path(__file__).resolve().parents[2] / "clinic_ui/api/payable_invoice.py"
        self.assertTrue(path.exists(), "Payable invoice search API is not implemented")
        spec = importlib.util.spec_from_file_location("clinic_ui.api.payable_invoice", path)
        api = importlib.util.module_from_spec(spec)
        with patch.dict("sys.modules", {"frappe": self.frappe}), \
                patch.object(Gateway, "setting", lambda _, key: self.settings.get(key)):
            spec.loader.exec_module(api)
            return api.search(**form)

    def test_literal_visible_name_search_uses_native_list_with_lookahead(self):
        self.body = {"search": r"S%_\ไทย", "offset": 25, "currency": "THB"}
        pattern = r"%S\%\_\\ไทย%"
        rows = [dict(self.row, name=f"INV-{i}") for i in range(26)]
        self.frappe.get_list.return_value = rows
        self.assertEqual(self.search(), {"data": rows, "customerNameSearch": True})
        self.frappe.has_permission.assert_called_once_with("Sales Invoice", ptype="read")
        self.frappe.get_list.assert_called_once_with(
            "Sales Invoice", fields=[*CORE_FIELDS[:2], "customer_name", *CORE_FIELDS[2:]],
            filters=[["docstatus", "=", 1], ["outstanding_amount", ">", 0],
                     ["currency", "=", "THB"]],
            or_filters=[[key, "like", pattern] for key in ("name", "customer", "customer_name")],
            order_by="posting_date desc, name desc", limit_start=25, limit_page_length=26,
        )
        self.assertEqual(self.frappe.session.user, ACTOR)
        self.assertEqual(self.frappe.local.response_headers["Cache-Control"], "no-store")

    def test_unreadable_or_masked_name_is_neither_projected_nor_searched(self):
        del self.row["customer_name"]
        for level, masks in ((1, []), (0, [SimpleNamespace(fieldname="customer_name")])):
            with self.subTest(level=level, masks=masks):
                self.field_levels["customer_name"] = level
                self.meta.get_masked_fields.return_value = masks
                self.assertEqual(self.search(), {"data": [self.row], "customerNameSearch": False})
                query = self.frappe.get_list.call_args.kwargs
                self.assertEqual(query["fields"], CORE_FIELDS)
                self.assertEqual(query["filters"], [["docstatus", "=", 1],
                                                    ["outstanding_amount", ">", 0]])
                self.assertEqual(query["or_filters"], [["name", "like", "%Somchai%"],
                                                       ["customer", "like", "%Somchai%"]])

    def test_rejects_unreadable_core_fields_before_query(self):
        self.field_levels["customer"] = 1
        with self.assertRaisesRegex(PermissionError, "^Not permitted$"):
            self.search()
        self.frappe.get_list.assert_not_called()

    def test_rejects_rows_missing_core_fields(self):
        del self.row["docstatus"]
        with self.assertRaisesRegex(PermissionError, "^Not permitted$"):
            self.search()

    def test_strict_workspace_epoch_cookie_and_csrf_gate_native_query(self):
        originals = dict(self.request.headers)
        for header, wrong in (("X-Clinic-Workspace", "REC"),
                              ("X-Clinic-Session-Epoch", "stale"),
                              ("X-Frappe-CSRF-Token", "other-session"),
                              ("Authorization", "token")):
            for value in (None, wrong) if header != "Authorization" else (wrong,):
                with self.subTest(header=header, value=value):
                    self.request.headers = dict(originals)
                    if value is None:
                        del self.request.headers[header]
                    else:
                        self.request.headers[header] = value
                    with self.assertRaises(PermissionError):
                        self.search()
        self.request.headers = originals
        self.request.cookies = {"sid": "other-session"}
        with self.assertRaises(PermissionError):
            self.search()
        self.frappe.has_permission.assert_not_called()
        self.frappe.get_list.assert_not_called()

    def test_requires_native_read_permission(self):
        self.frappe.has_permission.return_value = False
        with self.assertRaises(PermissionError):
            self.search()
        self.frappe.get_list.assert_not_called()

    def test_invalid_inputs_never_reach_native_list(self):
        for body in (
            None, [], {"search": "Somchai"}, {"search": "", "offset": 0},
            {"search": " name", "offset": 0}, {"search": "name ", "offset": 0},
            {"search": "x" * 1025, "offset": 0}, {"search": 123, "offset": 0},
            {"search": "a", "offset": True}, {"search": "a", "offset": -1},
            {"search": "a", "offset": "0"}, {"search": "a", "offset": 1.0},
            {"search": "a", "offset": 0, "currency": "thb"},
            {"search": "a", "offset": 0, "currency": None},
            {"search": "a", "offset": 0, "currency": "THBX"},
            {"search": "a", "offset": 0, "fields": ["*"]},
        ):
            with self.subTest(body=body):
                self.body = body
                with self.assertRaises(PermissionError):
                    self.search()
        self.frappe.get_list.assert_not_called()

    def test_rejects_url_and_form_input(self):
        self.request.args = {"search": "private"}
        with self.assertRaises(PermissionError):
            self.search(search="private", offset=0)
        self.request.args = {}
        self.request.is_json = False
        self.request.form = {"search": "private", "offset": 0}
        with self.assertRaises(PermissionError):
            self.search(search="private", offset=0)
        self.request.get_json.assert_not_called()
        self.frappe.get_list.assert_not_called()

    def test_native_failure_clears_private_message_channels(self):
        def fail(*args, **kwargs):
            self.frappe.local.message_log.append("private details")
            self.frappe.local.response["_server_messages"] = "private details"
            raise RuntimeError("private details")

        self.frappe.get_list.side_effect = fail
        with self.assertRaisesRegex(PermissionError, "^Not permitted$") as error:
            self.search()
        self.assertIsNone(error.exception.__context__)
        self.assertTrue(self.frappe.local.flags.disable_traceback)
        self.assertEqual(self.frappe.local.message_log, [])
        self.assertNotIn("_server_messages", self.frappe.local.response)

    def test_optional_metadata_failure_falls_back_without_native_messages(self):
        del self.row["customer_name"]

        def fail_optional_lookup(field):
            if field == "customer_name":
                self.frappe.local.message_log.append("private details")
                raise RuntimeError("private details")
            return SimpleNamespace(permlevel=self.field_levels[field])

        self.meta.get_field = fail_optional_lookup
        self.assertEqual(self.search(), {"data": [self.row], "customerNameSearch": False})
        self.assertEqual(self.frappe.local.message_log, [])

    def use_legacy_cashier(self):
        environment = patch.dict("os.environ", {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        legacy_secret = "legacy-" + SECRET
        self.settings.update({
            "clinic_ui_production_read_enabled": False,
            "clinic_ui_enabled": True,
            "clinic_ui_synthetic_site": SITE,
            "clinic_ui_epoch_secret": legacy_secret,
            "clinic_ui_role_map": {"CAS": ["Cashier"], "REC": ["Reception"]},
            "clinic_ui_synthetic_patients": [],
        })
        self.request.headers["X-Clinic-Session-Epoch"] = session_epoch(
            legacy_secret.encode(), SITE, SID,
        )
        self.frappe.get_roles.return_value = ["Cashier"]
        self.frappe.db.get_all.return_value = ["Cashier"]

    def test_legacy_cashier_searches_invoice_id_when_customer_name_is_masked(self):
        self.use_legacy_cashier()
        self.body = {"search": "INV-1", "offset": 0}
        self.meta.get_masked_fields.return_value = [SimpleNamespace(fieldname="customer_name")]
        del self.row["customer_name"]
        self.assertEqual(self.search(), {"data": [self.row], "customerNameSearch": False})
        self.frappe.has_permission.assert_called_once_with("Sales Invoice", ptype="read")
        self.frappe.get_list.assert_called_once()
        query = self.frappe.get_list.call_args.kwargs
        self.assertEqual(query["fields"], CORE_FIELDS)
        self.assertEqual(query["or_filters"], [["name", "like", "%INV-1%"],
                                               ["customer", "like", "%INV-1%"]])

    def test_legacy_rejects_missing_or_wrong_workspace_epoch_and_csrf(self):
        self.use_legacy_cashier()
        originals = dict(self.request.headers)
        for header, wrong in (("X-Clinic-Workspace", "REC"),
                              ("X-Clinic-Session-Epoch", session_epoch(SECRET.encode(), SITE, SID)),
                              ("X-Frappe-CSRF-Token", "other-session")):
            for value in (None, wrong):
                with self.subTest(header=header, value=value):
                    self.request.headers = dict(originals)
                    if value is None:
                        del self.request.headers[header]
                    else:
                        self.request.headers[header] = value
                    with self.assertRaises(PermissionError):
                        self.search()
        self.request.headers = {"X-Frappe-CSRF-Token": "csrf"}
        with self.assertRaises(PermissionError):
            self.search()
        self.frappe.has_permission.assert_not_called()
        self.frappe.get_list.assert_not_called()

    def test_legacy_requires_browser_cookie_and_live_authorized_cashier(self):
        self.use_legacy_cashier()
        self.request.cookies = {"sid": "other-session"}
        with self.assertRaises(PermissionError):
            self.search()
        self.request.cookies = {"sid": SID}
        self.frappe.db.get_all.return_value = ["Reception"]
        with self.assertRaises(PermissionError):
            self.search()
        self.frappe.db.get_all.return_value = ["Cashier"]
        self.frappe.get_roles.return_value = ["Reception"]
        with self.assertRaises(PermissionError):
            self.search()
        self.frappe.get_roles.return_value = ["Cashier"]
        self.frappe.db.get_value = lambda *_: 0
        with self.assertRaises(PermissionError):
            self.search()
        self.frappe.has_permission.assert_not_called()
        self.frappe.get_list.assert_not_called()

    def test_production_denial_does_not_fall_through_to_valid_legacy_gate(self):
        self.use_legacy_cashier()
        self.settings["clinic_ui_production_read_enabled"] = True
        # Legacy epoch is valid but wrong for configured production authority.
        with self.assertRaises(PermissionError):
            self.search()
        self.frappe.has_permission.assert_not_called()
        self.frappe.get_list.assert_not_called()

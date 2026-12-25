import base64
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from clinic_ui.core import production_enrollment
from clinic_ui.core.epoch import session_epoch
from clinic_ui.core.write_fence import LATCH_ACTOR
from clinic_ui.endpoints import payment_receipt
from .fake_gateway import Denied, FakeGateway, SECRET, session_view


ACTOR = "cashier@example.test"
COLLECTOR = "previous-shift@example.test"


def payment():
    return SimpleNamespace(
        doctype="Payment Entry", name="PAY-1", docstatus=1, payment_type="Receive",
        party_type="Customer", party="CUST-1", company="Clinic", owner=COLLECTOR,
        mode_of_payment="Cash", posting_date="2026-11-29",
        paid_from_account_currency="THB", paid_to_account_currency="THB",
        paid_amount=100, received_amount=100, unallocated_amount=0, difference_amount=0,
        references=[SimpleNamespace(
            doctype="Payment Entry Reference", name="ROW-1", docstatus=1,
            parent="PAY-1", parenttype="Payment Entry", parentfield="references",
            reference_doctype="Sales Invoice", reference_name="INV-1",
            allocated_amount=100, outstanding_amount=0,
        )],
    )


def settlement_fixture(gateway, pe):
    invoice = SimpleNamespace(
        doctype="Sales Invoice", name="INV-1", docstatus=1, status="Paid",
        company="Clinic", customer="CUST-1", patient="PAT-1", currency="THB",
        party_account_currency="THB", is_return=0, return_against=None,
        outstanding_amount=0, grand_total=100, rounded_total=0, disable_rounded_total=1,
        items=[SimpleNamespace(
            doctype="Sales Invoice Item", name="ITEM-1", docstatus=1,
            parent="INV-1", parenttype="Sales Invoice", parentfield="items",
            reference_dt="Patient Appointment", reference_dn="VISIT-1",
        )],
    )
    visit = dict(name="VISIT-1", patient="PAT-1", company="Clinic", docstatus=0,
                 invoiced=1, ref_sales_invoice="INV-1")
    customer = SimpleNamespace(doctype="Customer", name="CUST-1", disabled=1)
    company = SimpleNamespace(doctype="Company", name="Clinic")
    docs = {("Payment Entry", "PAY-1"): pe, ("Sales Invoice", "INV-1"): invoice,
            ("Customer", "CUST-1"): customer, ("Company", "Clinic"): company}
    rows = {("Patient Appointment", "VISIT-1"): visit,
            ("Patient", "PAT-1"): {"name": "PAT-1", "customer": "CUST-1"}}
    frappe = gateway.frappe
    frappe.get_doc.side_effect = lambda dt, name, **kw: docs[dt, name]
    frappe.db.get_value.side_effect = lambda dt, name, fields, **kw: (
        1 if isinstance(fields, str) and (dt, name, fields) == ("Currency", "THB", "enabled")
        else rows.get((dt, name))
    )
    frappe.get_meta = Mock(return_value=SimpleNamespace(get_masked_fields=lambda **kw: []))
    gateway._linked_fields = Mock()
    gateway._fields_readable = Mock(return_value=True)
    return docs, visit


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.doc = payment()
        self.gateway = Mock()
        self.gateway.site = "clinic.example.test"
        self.gateway.frappe.flags.ignore_print_permissions = False
        self.gateway.frappe.local.request.headers = {}
        self.gateway.frappe.session = SimpleNamespace(user=ACTOR, sid="sid", data={})
        self.gateway.frappe.permissions.get_roles.return_value = ["Cashier"]
        self.gateway.frappe.has_permission.return_value = True
        self.docs, self.visit = settlement_fixture(self.gateway, self.doc)
        self.gateway.deny.side_effect = PermissionError
        self.render = Mock()
        self.audit = Mock()
        self.gateway.frappe.DoesNotExistError = KeyError
        self.auth = patch.object(payment_receipt.production_read, "authorize_if_selected",
                                  return_value=(None, SimpleNamespace(sid="sid", user=ACTOR), "CAS", ("Cashier",)))
        self.browser = patch.object(payment_receipt.production_read, "require_browser_session")
        self.auth.start()
        self.browser.start()
        self.addCleanup(self.auth.stop)
        self.addCleanup(self.browser.stop)

    def run_receipt(self, name="PAY-1"):
        return payment_receipt.render_receipt(self.gateway, name, self.render, self.audit)

    def test_peer_cashier_print(self):
        # Explicit Print is not needed: native printview accepts Read or Print.
        self.gateway.frappe.has_permission.side_effect = lambda dt, **kw: kw["ptype"] == "read"
        logged_users = []
        self.audit.side_effect = lambda **kw: logged_users.append(self.gateway.frappe.session.user)
        result = self.run_receipt()
        self.assertIn("PAY-1", result)
        self.assertIn("INV-1", result)
        self.gateway.mark_no_store.assert_called_once()
        self.gateway.suppress_traceback.assert_called_once()
        self.assertEqual(len(self.gateway.frappe.get_doc.call_args_list), 4)
        self.assertTrue(all(not kwargs.get("for_update")
                            for _, kwargs in self.gateway.frappe.get_doc.call_args_list))
        self.assertEqual(self.gateway.frappe.has_permission.call_args_list, [
            call(dt, ptype="read", doc=doc, user=ACTOR, ignore_share_permissions=True)
            for (dt, _), doc in self.docs.items()
        ])
        self.render.assert_called_once_with(self.doc)
        self.audit.assert_called_once_with(doctype="Payment Entry", document="PAY-1",
                                           file_type="PDF", method="Print",
                                           page="Clinic Payment Receipt")
        self.assertEqual(logged_users, [ACTOR])
        self.assertEqual(self.doc.owner, COLLECTOR)
        self.assertFalse(any(dt == "User" and name == COLLECTOR
                             for (dt, name, *_), _ in self.gateway.frappe.db.get_value.call_args_list))

    def test_native_read_required_before_receipt_fields(self):
        self.gateway.frappe.has_permission.return_value = False
        with self.assertRaises(PermissionError):
            self.run_receipt()
        self.gateway._linked_fields.assert_not_called()
        self.render.assert_not_called()
        self.audit.assert_not_called()

    def test_share_only_permission_does_not_authorize_receipt(self):
        for shared in ("Payment Entry", "Sales Invoice", "Customer", "Company"):
            with self.subTest(shared=shared):
                self.gateway.frappe.has_permission.side_effect = (
                    lambda doctype, *, ptype, doc, user, ignore_share_permissions=False:
                    doctype != shared or not ignore_share_permissions
                )
                with self.assertRaises(PermissionError):
                    self.run_receipt()
                self.render.assert_not_called()
                self.audit.assert_not_called()

    def test_non_patient_or_revoked_denied(self):
        invoice = self.docs["Sales Invoice", "INV-1"]
        cases = [(self.doc, "payment_type", "Pay"), (invoice, "patient", None),
                 (invoice, "company", "Other"), (invoice, "status", "Credit Note Issued")]
        for doc, field, value in cases:
            with self.subTest(field=field), patch.object(doc, field, value):
                with self.assertRaises(PermissionError):
                    self.run_receipt()
        result = self.run_receipt()
        self.assertIn("INV-1", result)
        self.render.reset_mock()
        self.audit.reset_mock()
        self.gateway.frappe.has_permission.side_effect = lambda dt, **kw: dt != "Sales Invoice"
        with self.assertRaises(PermissionError):
            self.run_receipt()
        self.render.assert_not_called()
        self.audit.assert_not_called()

    def test_no_registered_print_format(self):
        root = Path(__file__).resolve().parents[2] / "clinic_ui" / "clinic_ui" / "print_format" / "clinic_payment_receipt"
        self.assertFalse((root / "clinic_payment_receipt.json").exists())
        self.assertFalse((root / "clinic_payment_receipt.html").exists())

    def test_native_print_denial_prevents_render_and_audit(self):
        self.render.side_effect = PermissionError
        with patch.object(payment_receipt, "Environment") as env:
            with self.assertRaises(PermissionError):
                self.run_receipt()
            env.assert_not_called()
        self.render.assert_called_once_with(self.doc)
        self.audit.assert_not_called()

    def test_private_template_escapes_values_and_omits_patient_data(self):
        self.doc.name = 'PAY-<script>'
        self.doc.references[0].reference_name = 'INV-<img>'
        self.doc.references[0].parent = self.doc.name
        self.docs["Payment Entry", self.doc.name] = self.docs.pop(("Payment Entry", "PAY-1"))
        invoice = self.docs.pop(("Sales Invoice", "INV-1"))
        invoice.name = invoice.items[0].parent = self.visit["ref_sales_invoice"] = "INV-<img>"
        self.docs["Sales Invoice", invoice.name] = invoice
        self.doc.party_name = "PRIVATE PATIENT"
        html = self.run_receipt('PAY-<script>')
        self.assertIn('PAY-&lt;script&gt;', html)
        self.assertIn('INV-&lt;img&gt;', html)
        self.assertNotIn('PRIVATE PATIENT', html)
        self.assertNotIn('<script>', html)
        self.assertIn('THB', html)

    def test_wire_receipt_stays_narrow(self):
        self.doc.mode_of_payment = "Wire Transfer"
        self.doc.bank_account = "PRIVATE BANK LINK"
        self.doc.paid_to = "Bank - Secondary"
        self.doc.reference_no = "PRIVATE TRANSFER REFERENCE"
        self.doc.reference_date = "2026-11-28"
        html = self.run_receipt()
        self.assertIn("Wire Transfer", html)
        self.assertIn("100 THB", html)
        self.assertNotIn("PRIVATE", html)
        self.assertNotIn("Bank - Secondary", html)
        self.audit.assert_called_once()

    def test_wire_receipt_refused_on_shared_sit(self):
        self.doc.mode_of_payment = "Wire Transfer"
        self.gateway.site = "marley-sit.local"
        with self.assertRaises(PermissionError):
            self.run_receipt()
        self.render.assert_not_called()
        self.audit.assert_not_called()

    def test_shared_sit_requires_nonshare_print(self):
        self.gateway.site = "marley-sit.local"
        self.gateway.frappe.has_permission.side_effect = (
            lambda dt, **kw: kw["ptype"] != "print" or not kw["ignore_share_permissions"]
        )
        with self.assertRaises(PermissionError):
            self.run_receipt()
        self.render.assert_not_called()
        self.audit.assert_not_called()
        self.gateway.frappe.has_permission.assert_any_call(
            "Payment Entry", ptype="print", doc=self.doc, user=ACTOR, ignore_share_permissions=True,
        )
        self.gateway.frappe.has_permission.side_effect = None
        self.assertIn("PAY-1", self.run_receipt())
        self.render.assert_called_once_with(self.doc)
        self.audit.assert_called_once()

    def test_template_has_no_doc_request_or_frappe_globals(self):
        for name in ("doc", "request", "frappe"):
            with self.subTest(name=name), patch.object(payment_receipt, "TEMPLATE", "{{ " + name + " }}"):
                with self.assertRaises(PermissionError):
                    self.run_receipt()
                self.audit.assert_not_called()

    def test_invalid_data_never_renders(self):
        cases = [
            ("docstatus", 0), ("payment_type", "Pay"), ("party_type", "Supplier"),
            ("party", ""), ("party", " "), ("party", None), ("paid_amount", float("nan")),
            ("received_amount", 99), ("paid_from_account_currency", "USD"),
            ("mode_of_payment", "Wire"), ("references", []),
            ("references", [SimpleNamespace(reference_doctype="Sales Invoice",
                                             reference_name="INV-1", allocated_amount=99)]),
            ("references", [SimpleNamespace(reference_doctype="Journal Entry",
                                             reference_name="INV-1", allocated_amount=100)]),
        ]
        for field, value in cases:
            with self.subTest(field=field):
                self.doc = payment()
                self.docs["Payment Entry", "PAY-1"] = self.doc
                setattr(self.doc, field, value)
                with self.assertRaises(PermissionError):
                    self.run_receipt()
                self.render.assert_not_called()
                self.audit.assert_not_called()

    def test_legacy_lane_fail_closed(self):
        payment_receipt.production_read.authorize_if_selected.return_value = None
        with self.assertRaises(PermissionError):
            self.run_receipt()
        self.render.assert_not_called()

    def test_inline_template_has_no_independent_missing_file_state(self):
        self.assertFalse(hasattr(payment_receipt, "TEMPLATE_FILE"))
        self.assertFalse(Path(payment_receipt.__file__).with_name("_payment_receipt_template.py").exists())
        self.assertIsInstance(payment_receipt.TEMPLATE, str)

    def test_template_render_failure_never_audits_or_returns_html(self):
        with patch.object(payment_receipt, "TEMPLATE", "{{"):
            with self.assertRaises(PermissionError):
                self.run_receipt()
        self.render.assert_called_once_with(self.doc)
        self.gateway.mark_no_store.assert_called_once()
        self.audit.assert_not_called()

    def test_unknown_or_disabled_currency_is_rejected(self):
        for enabled in (None, 0):
            self.gateway.frappe.db.get_value.side_effect = lambda *args, **kw: enabled
            with self.assertRaises(PermissionError):
                self.run_receipt()
        self.render.assert_not_called()

    def test_partial_headers_and_permission_bypass_rejected(self):
        for headers in ({"X-Clinic-Workspace": "CAS"}, {"X-Clinic-Session-Epoch": "x"}):
            with self.subTest(headers=headers):
                self.gateway.frappe.local.request.headers = headers
                with self.assertRaises(PermissionError):
                    self.run_receipt()
                payment_receipt.production_read.authorize_if_selected.assert_not_called()
        self.gateway.frappe.local.request.headers = {}
        self.gateway.frappe.flags.ignore_print_permissions = True
        with self.assertRaises(PermissionError):
            self.run_receipt()
        self.render.assert_not_called()
        self.assertEqual(self.gateway.mark_no_store.call_count, 3)

    def test_header_pair_uses_strict_selection(self):
        self.gateway.frappe.local.request.headers = {
            "X-Clinic-Workspace": "CAS", "X-Clinic-Session-Epoch": "epoch",
        }
        self.run_receipt()
        payment_receipt.production_read.authorize_if_selected.assert_called_once_with(
            self.gateway, ("CAS",), begun=True, strict_selection=True, include_roles=True)

    def test_bad_identifier_and_render_failure_do_not_audit(self):
        with self.assertRaises(PermissionError):
            self.run_receipt("../PAY")
        self.render.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.run_receipt()
        self.audit.assert_not_called()


class ReceiptProductionSelectionTests(unittest.TestCase):
    def setUp(self):
        self.enrollment = patch.object(
            production_enrollment, "verify_production_enrollment", return_value=True)
        self.enrollment.start()
        self.addCleanup(self.enrollment.stop)
        self.doc = payment()
        self.render = Mock()
        self.audit = Mock()

    def gateway(self, roles=("Cashier", "Reception")):
        site = "client.example"
        view = session_view(user="cashier@example.test", roles=roles)
        settings = {
            "clinic_ui_production_read_enabled": True,
            "clinic_ui_production_site": site,
            "clinic_ui_production_marker_sha256": "a" * 64,
            "clinic_ui_production_epoch_secret": SECRET,
            "clinic_ui_production_role_map": {"CAS": ["Cashier"], "REC": ["Reception"]},
            "clinic_ui_production_patient_ref_key": base64.urlsafe_b64encode(
                bytes(range(64))).rstrip(b"=").decode("ascii"),
        }
        fake = FakeGateway(site=site, settings=settings, current_session=view)
        fake.frappe = SimpleNamespace(
            local=SimpleNamespace(site=site, request=SimpleNamespace(
                headers={}, cookies={"sid": view.sid})),
            get_site_path=lambda *args: f"sites/{site}/private",
            flags=SimpleNamespace(ignore_print_permissions=False),
            session=SimpleNamespace(user=view.user, sid=view.sid, data={}),
            permissions=SimpleNamespace(get_roles=Mock(return_value=list(roles))),
            get_doc=Mock(), DoesNotExistError=KeyError,
            has_permission=Mock(return_value=True),
            db=SimpleNamespace(get_value=Mock()),
        )
        settlement_fixture(fake, self.doc)
        return fake, view

    def headers(self, fake, view, workspace="CAS", epoch=None):
        return {
            "X-Clinic-Workspace": workspace,
            "X-Clinic-Session-Epoch": (
                session_epoch(SECRET.encode(), fake.site, view.sid)
                if epoch is None else epoch
            ),
        }

    def run_receipt(self, fake):
        return payment_receipt.render_receipt(fake, "PAY-1", self.render, self.audit)

    def assert_denied(self, fake):
        with self.assertRaises(Denied):
            self.run_receipt(fake)
        fake.frappe.get_doc.assert_not_called()
        self.render.assert_not_called()
        self.audit.assert_not_called()

    def test_multi_role_header_pair_selects_cas_and_renders(self):
        fake, view = self.gateway()
        fake.frappe.local.request.headers = self.headers(fake, view)
        result = self.run_receipt(fake)
        self.assertIn("PAY-1", result)
        self.assertIn("INV-1", result)
        self.render.assert_called_once_with(self.doc)
        self.audit.assert_called_once_with(
            doctype="Payment Entry", document="PAY-1", file_type="PDF",
            method="Print", page="Clinic Payment Receipt")

    def test_missing_cookie_denies_header_pair_and_headerless(self):
        for roles, headerless in ((("Cashier", "Reception"), False),
                                  (("Cashier",), True)):
            with self.subTest(roles=roles):
                fake, view = self.gateway(roles=roles)
                fake.frappe.local.request.cookies = {}
                if not headerless:
                    fake.frappe.local.request.headers = self.headers(fake, view)
                self.assert_denied(fake)

    def test_stale_epoch_denies_header_pair(self):
        fake, view = self.gateway()
        fake.frappe.local.request.headers = self.headers(fake, view, epoch="stale")
        self.assert_denied(fake)

    def test_actual_session_and_roles_must_match(self):
        for case in ("user", "sid", "cookie", "roles", "impersonated_by", "audit_user", "reserved"):
            with self.subTest(case=case):
                fake, view = self.gateway(roles=("Cashier",))
                if case == "user":
                    fake.frappe.session.user = COLLECTOR
                elif case == "sid":
                    fake.frappe.session.sid = "other-session"
                elif case == "cookie":
                    fake.frappe.local.request.cookies["sid"] = "other-session"
                elif case == "roles":
                    fake.frappe.permissions.get_roles.return_value = ["Reception"]
                elif case == "reserved":
                    fake.current_session = session_view(user=LATCH_ACTOR, roles=("Cashier",))
                    fake.frappe.session.user = LATCH_ACTOR
                else:
                    fake.frappe.session.data[case] = COLLECTOR
                self.assert_denied(fake)

    def test_wrong_role_denies_header_pair(self):
        for roles, workspace in ((("Cashier", "Reception"), "REC"),
                                 (("Reception",), "CAS")):
            with self.subTest(roles=roles, workspace=workspace):
                fake, view = self.gateway(roles=roles)
                fake.frappe.local.request.headers = self.headers(
                    fake, view, workspace=workspace)
                self.assert_denied(fake)

    def test_partial_headers_deny_even_single_role(self):
        for headers in ({"X-Clinic-Workspace": "CAS"},
                        {"X-Clinic-Session-Epoch": "epoch"}):
            with self.subTest(headers=headers):
                fake, _ = self.gateway(roles=("Cashier",))
                fake.frappe.local.request.headers = headers
                self.assert_denied(fake)

    def test_headerless_legacy_allows_only_single_cas_role(self):
        fake, _ = self.gateway(roles=("Cashier",))
        result = self.run_receipt(fake)
        self.assertIn("PAY-1", result)
        self.render.assert_called_once_with(self.doc)
        self.audit.assert_called_once_with(
            doctype="Payment Entry", document="PAY-1", file_type="PDF",
            method="Print", page="Clinic Payment Receipt")
        self.render.reset_mock()
        self.audit.reset_mock()
        fake, _ = self.gateway()
        self.assert_denied(fake)


if __name__ == "__main__":
    unittest.main()

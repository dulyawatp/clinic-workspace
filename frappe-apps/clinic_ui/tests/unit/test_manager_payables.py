import json
import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core import production_enrollment
from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import production_read
from .fake_gateway import Denied, FakeGateway, SECRET, session_view


def report(gateway):
    from clinic_ui.endpoints import manager_payables

    return manager_payables.report(gateway)


class ManagerPayablesTests(unittest.TestCase):
    def setUp(self):
        self.gateway = Mock()
        self.gateway.deny.side_effect = Denied
        self.frappe = self.gateway.frappe
        self.frappe.PermissionError = PermissionError
        self.frappe.DoesNotExistError = LookupError
        self.frappe.session.user = "manager"
        self.frappe.local.request.args = {}
        self.scope = {"user": "manager", "allow": "Company", "for_value": "Clinic A",
                      "apply_to_all_doctypes": 0, "applicable_for": "Purchase Invoice"}
        self.frappe.get_all.return_value = [self.scope]
        self.company = SimpleNamespace(name="Clinic A", is_group=0)
        self.frappe.has_permission.return_value = True
        self.frappe.permissions.has_user_permission.return_value = True
        self.frappe.get_list.return_value = [{"name": "PINV-001"}]
        self.invoice = {
            "doctype": "Purchase Invoice", "name": "PINV-001", "company": "Clinic A",
            "docstatus": 1, "is_return": 0, "supplier": "SUP-01", "currency": "THB",
            "posting_date": date(2026, 12, 12), "due_date": None,
            "grand_total": Decimal("123.45"), "outstanding_amount": 0,
            "supplier_name": "Private supplier name", "remarks": "Private remarks",
        }
        self.doc = Mock()
        self.doc.get.side_effect = self.invoice.get
        self.doc.get_permlevel_access.return_value = [0]
        self.meta = self.frappe.get_meta.return_value
        self.meta.get_field.return_value = SimpleNamespace(permlevel=0)
        self.meta.get_masked_fields.return_value = []
        self.frappe.get_doc.side_effect = lambda doctype, name: (
            self.company if doctype == "Company" else self.doc
        )
        auth = patch.object(production_read, "authorize_if_selected",
                            return_value=(None, SimpleNamespace(user="manager"), "MGR"))
        self.authorize = auth.start()
        self.addCleanup(auth.stop)

    def named_invoice(self, name, **fields):
        doc = Mock()
        doc.get.side_effect = dict(self.invoice, name=name, **fields).get
        doc.get_permlevel_access.return_value = [0]
        return doc

    def test_paid_invoice_uses_supplier_id_and_finite_json_projection(self):
        result = report(self.gateway)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), {
            "company": "Clinic A", "offset": 0, "has_more": False,
            "rows": [{"invoice": "PINV-001", "supplier": "SUP-01",
                      "posting_date": "2026-12-12", "due_date": None, "currency": "THB",
                      "grand_total": 123.45, "outstanding_amount": 0}],
        })
        self.authorize.assert_called_once_with(self.gateway, ("MGR",), begun=True, strict_selection=True)
        self.frappe.get_list.assert_called_once_with(
            "Purchase Invoice", filters={"company": "Clinic A", "docstatus": 1, "is_return": 0},
            fields=["name"], order_by="posting_date desc, name desc", limit_start=0,
            limit_page_length=26,
        )

    def test_lookahead_determines_has_more_but_is_not_returned(self):
        names = [f"PINV-{index:03d}" for index in range(26, 0, -1)]
        self.frappe.get_list.return_value = [{"name": name} for name in names]

        def get_doc(doctype, name):
            if doctype == "Company":
                return self.company
            return self.named_invoice(name, due_date="2026-12-31")

        self.frappe.get_doc.side_effect = get_doc
        self.frappe.local.request.args = {"offset": "25"}
        result = report(self.gateway)
        self.assertEqual(result["offset"], 25)
        self.assertTrue(result["has_more"])
        self.assertEqual([row["invoice"] for row in result["rows"]], names[:25])
        self.assertEqual(result["rows"][0]["due_date"], "2026-12-31")
        self.assertEqual(self.frappe.get_list.call_args.kwargs["limit_start"], 25)

    def test_rejects_invalid_query_before_scope_lookup(self):
        class Duplicates(dict):
            def getlist(self, key):
                return [self[key], self[key]]

        for args in ({"company": "Clinic B"}, {"offset": ""}, {"offset": "1"},
                     {"offset": "-25"}, {"offset": "025"}, {"offset": "9007199254741000"},
                     {"offset": "٢٥"}, Duplicates(offset="0")):
            with self.subTest(args=args), self.assertRaises(Denied):
                self.frappe.local.request.args = args
                report(self.gateway)
        self.frappe.get_all.assert_not_called()

    def test_disabled_production_lane_denied(self):
        self.authorize.return_value = None
        with self.assertRaises(Denied):
            report(self.gateway)
        self.frappe.get_all.assert_not_called()

    def test_one_applicable_company_scope_can_coexist_with_appointment_rule(self):
        self.frappe.get_all.return_value = [
            dict(self.scope, apply_to_all_doctypes=1, applicable_for=None),
            dict(self.scope, for_value="Clinic B", applicable_for="Patient Appointment"),
        ]
        self.frappe.get_list.return_value = []
        self.assertEqual(report(self.gateway), {
            "company": "Clinic A", "offset": 0, "has_more": False, "rows": [],
        })

    def unrelated_rules(self):
        return [dict(self.scope, for_value=f"Other {i}", applicable_for="Patient Appointment")
                for i in range(1001)]

    def test_single_applicable_rule_after_many_unrelated_rules(self):
        self.frappe.get_all.return_value = self.unrelated_rules() + [self.scope]
        self.assertEqual(report(self.gateway)["company"], "Clinic A")
        self.frappe.get_all.assert_called_once_with(
            "User Permission", filters={"user": "manager", "allow": "Company"},
            fields=["user", "allow", "for_value", "apply_to_all_doctypes", "applicable_for"],
            limit_page_length=0,
        )

    def test_late_conflict_duplicate_or_malformed_rule_denied_before_company_read(self):
        rules = [self.scope] + self.unrelated_rules()
        for tail in (dict(self.scope, for_value="Clinic B"), dict(self.scope),
                     dict(self.scope, applicable_for="Patient Appointment", for_value="")):
            with self.subTest(tail=tail), self.assertRaises(Denied):
                self.frappe.get_all.return_value = rules + [tail]
                report(self.gateway)
        self.frappe.get_doc.assert_not_called()
        self.frappe.get_list.assert_not_called()

    def test_missing_ambiguous_or_malformed_company_scope_denied(self):
        for rules in ([], [dict(self.scope, applicable_for="Patient Appointment")],
                      [self.scope, dict(self.scope)], [dict(self.scope, user="Manager")],
                      [dict(self.scope, apply_to_all_doctypes=1)],
                      [dict(self.scope, applicable_for="")]):
            with self.subTest(rules=rules), self.assertRaises(Denied):
                self.frappe.get_all.return_value = rules
                report(self.gateway)
        self.frappe.get_list.assert_not_called()

    def test_company_must_be_exact_readable_leaf(self):
        for company, read in ((SimpleNamespace(name="clinic a", is_group=0), True),
                              (SimpleNamespace(name="Clinic A", is_group=1), True),
                              (self.company, False)):
            self.frappe.get_doc.side_effect = None
            self.frappe.get_doc.return_value = company
            self.frappe.has_permission.side_effect = lambda doctype, **kw: (
                read if doctype == "Company" and kw.get("ignore_share_permissions") else True
            )
            with self.subTest(company=company, read=read), self.assertRaises(Denied):
                report(self.gateway)
        self.frappe.get_list.assert_not_called()

    def test_invoice_read_does_not_fall_back_to_sharing(self):
        self.frappe.has_permission.side_effect = lambda doctype, **kw: not (
            doctype == "Purchase Invoice" and kw.get("doc") is self.doc
            and kw.get("ignore_share_permissions")
        )
        with self.assertRaises(Denied):
            report(self.gateway)

    def test_invoice_user_permission_is_required(self):
        self.frappe.permissions.has_user_permission.side_effect = (
            lambda doc, **kw: doc is not self.doc
        )
        with self.assertRaises(Denied):
            report(self.gateway)

    def test_protected_amount_fields_fail_closed(self):
        for masked in (True, False):
            self.meta.get_masked_fields.return_value = (
                [SimpleNamespace(fieldname="outstanding_amount")] if masked else []
            )
            self.meta.get_field.side_effect = lambda field: SimpleNamespace(
                permlevel=0 if masked or field != "grand_total" else 1
            )
            with self.subTest(masked=masked), self.assertRaises(Denied):
                report(self.gateway)

    def test_exact_scope_and_invoice_state_rechecked_after_native_query(self):
        for field, value in (("company", "clinic a"), ("name", "pinv-001"),
                             ("docstatus", 0), ("docstatus", 2), ("is_return", 1)):
            with self.subTest(field=field, value=value), patch.dict(self.invoice, {field: value}):
                with self.assertRaises(Denied):
                    report(self.gateway)

    def test_unreadable_lookahead_cannot_change_has_more(self):
        self.frappe.get_list.return_value = [{"name": f"PINV-{i:03d}"} for i in range(25, 0, -1)]
        self.frappe.get_list.return_value.append({"name": "PINV-SECRET"})

        def get_doc(doctype, name):
            if doctype == "Company":
                return self.company
            if name == "PINV-SECRET":
                raise PermissionError
            return self.named_invoice(name)

        self.frappe.get_doc.side_effect = get_doc
        with self.assertRaises(Denied):
            report(self.gateway)

    def test_malformed_native_dates_and_amounts_fail_closed(self):
        for field, value in (("posting_date", "2026-02-30"), ("due_date", "20261231"),
                             ("grand_total", Decimal("Infinity")),
                             ("outstanding_amount", float("nan"))):
            with self.subTest(field=field, value=value), patch.dict(self.invoice, {field: value}):
                with self.assertRaises(Denied):
                    report(self.gateway)


class ManagerPayablesSessionTests(unittest.TestCase):
    def test_requires_explicit_manager_workspace_epoch_and_cookie(self):
        fake = FakeGateway(site="client.example", current_session=session_view(roles=("Purchase User",)),
                           settings={
                               "clinic_ui_production_read_enabled": True,
                               "clinic_ui_production_site": "client.example",
                               "clinic_ui_production_marker_sha256": "a" * 64,
                               "clinic_ui_production_epoch_secret": SECRET,
                               "clinic_ui_production_role_map": {"MGR": ["Purchase User"]},
                               "clinic_ui_production_patient_ref_key": "A" * 86,
                           })
        request = SimpleNamespace(args={})
        fake.frappe = SimpleNamespace(
            local=SimpleNamespace(site=fake.site, request=request),
            get_site_path=lambda *args: "sites/client.example/private",
            get_all=Mock(return_value=[]),
        )
        epoch = session_epoch(SECRET.encode(), fake.site, fake.current_session.sid)
        selected = {"X-Clinic-Workspace": "MGR", "X-Clinic-Session-Epoch": epoch}
        with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            for headers, sid in (({}, fake.current_session.sid), (selected, "other"),
                                 (dict(selected, **{"X-Clinic-Workspace": "CAS"}), fake.current_session.sid),
                                 (dict(selected, **{"X-Clinic-Session-Epoch": "stale"}), fake.current_session.sid)):
                request.headers, request.cookies = headers, {"sid": sid}
                with self.subTest(headers=headers, sid=sid), self.assertRaises(Denied):
                    report(fake)
                fake.frappe.get_all.assert_not_called()
            request.headers, request.cookies = selected, {"sid": fake.current_session.sid}
            with self.assertRaises(Denied):
                report(fake)
            fake.frappe.get_all.assert_called_once()

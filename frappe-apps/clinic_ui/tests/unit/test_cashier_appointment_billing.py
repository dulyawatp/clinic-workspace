"""Focused tests for the read-only cashier appointment billing review.

The runtime tests use a minimal fake Frappe module and an in-memory invoice
fixture; the endpoint tests use the real enrolled authorizer. This does not
verify native pricing or run on a native site.
"""

import datetime
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import cashier_appointment_billing as endpoint
from clinic_ui.endpoints import production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import cashier_appointment_billing as runtime
from clinic_ui.runtime.frappe_gateway import Gateway

SITE = "marley-sit.local"
SECRET = "s" * 40
SID = "sid-1"
CASHIER = "cashier@example.test"

SETTINGS = {
    production_read.ENABLED: True,
    "clinic_ui_production_site": SITE,
    "clinic_ui_production_marker_sha256": "marker",
    "clinic_ui_production_role_map": {"CAS": ["Cashier"], "DOC": ["Doctor"]},
    "clinic_ui_production_epoch_secret": SECRET,
}


def epoch(sid=SID):
    return session_epoch(SECRET.encode("utf-8"), SITE, sid)


def auth_gateway(headers=None, cookie=SID, roles=("Cashier",)):
    gateway = Mock()
    gateway.setting.side_effect = lambda key: SETTINGS.get(key)
    gateway.site = SITE
    gateway.current_session = types.SimpleNamespace(
        user=CASHIER, sid=SID, full_name="Cashier"
    )
    gateway.fresh_user_roles.return_value = roles
    gateway.deny.side_effect = PermissionError("denied")
    gateway.frappe.local.site = SITE
    gateway.frappe.get_site_path.return_value = "/tmp/private"
    gateway.frappe.local.request = types.SimpleNamespace(
        headers=headers or {}, cookies={"sid": cookie}
    )
    return gateway


VALID_HEADERS = {
    "X-Clinic-Workspace": "CAS",
    "X-Clinic-Session-Epoch": epoch(),
}


class _AuthCase(unittest.TestCase):
    """Role policy, epoch derivation and browser binding run for real."""

    def setUp(self):
        patches = [
            patch("clinic_ui.endpoints.production_read.common", Mock()),
            patch(
                "clinic_ui.endpoints.production_read.production_enrollment.verify_production_enrollment",
                return_value=True,
            ),
            patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=b"key"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)


# --------------------------------------------------------------------------
# Endpoint: strictly enrolled CAS authority and the wire contract
# --------------------------------------------------------------------------


class QueueAuthorizationTests(_AuthCase):
    def test_queue_requires_exact_enrolled_cashier(self):
        cases = {
            "no workspace or epoch": {},
            "doctor workspace": {
                "X-Clinic-Workspace": "DOC",
                "X-Clinic-Session-Epoch": epoch(),
            },
            "stale epoch": {
                "X-Clinic-Workspace": "CAS",
                "X-Clinic-Session-Epoch": epoch("old-sid"),
            },
            "cookie not bound to session": VALID_HEADERS,
        }
        for label, headers in cases.items():
            with self.subTest(label=label):
                cookie = "other" if label == "cookie not bound to session" else SID
                gateway = auth_gateway(headers, cookie=cookie)
                with patch.object(runtime, "queue_page") as page, self.assertRaises(
                    PermissionError
                ):
                    endpoint.queue(gateway, 0)
                page.assert_not_called()
                gateway.frappe.get_list.assert_not_called()

    def test_queue_without_native_invoice_authority_denies_before_discovery(self):
        gateway = auth_gateway(VALID_HEADERS)
        gateway.native_finance_can_write.return_value = False
        with patch.object(runtime, "queue_page") as page, self.assertRaises(PermissionError):
            endpoint.queue(gateway, 0)
        page.assert_not_called()
        gateway.frappe.get_list.assert_not_called()

    def test_queue_rejects_a_malformed_offset_before_discovery(self):
        gateway = auth_gateway(VALID_HEADERS)
        gateway.native_finance_can_write.return_value = True
        for offset in (-1, True, "abc", "1.5", None, 1000001):
            with self.subTest(offset=offset):
                gateway.deny.side_effect = PermissionError("denied")
                with patch.object(runtime, "queue_page") as page, self.assertRaises(
                    PermissionError
                ):
                    endpoint.queue(gateway, offset)
                page.assert_not_called()

    def test_queue_delegates_the_bounded_page(self):
        gateway = auth_gateway(VALID_HEADERS)
        gateway.native_finance_can_write.return_value = True
        rows = [
            {
                "appointment_ref": "APT-1",
                "appointment_date": "2026-12-08",
                "appointment_time": "09:30",
                "patient_label": None,
            }
        ]
        with patch.object(runtime, "queue_page", return_value=(rows, 25)) as page:
            self.assertEqual(
                endpoint.queue(gateway, "0"), {"rows": rows, "next_offset": 25}
            )
        page.assert_called_once_with(gateway, 0)


class ReviewEndpointTests(_AuthCase):
    def _review(self, gateway, body=None, csrf_token="token"):
        gateway.csrf_token_valid.return_value = csrf_token == "token"
        gateway.native_finance_can_write.return_value = True
        return endpoint.review(gateway, {"appointment_ref": "APT-1"} if body is None else body, csrf_token)

    def test_authorized_queue_and_review_never_discover_billable_items_or_price(self):
        gateway = auth_gateway(VALID_HEADERS)
        frappe = FakeFrappe()
        frappe.local.request = gateway.frappe.local.request
        frappe.get_site_path = gateway.frappe.get_site_path
        gateway.frappe = frappe
        gateway.native_finance_can_write.return_value = True
        gateway._queue_fields_readable.return_value = True
        gateway._fields_readable.return_value = True
        gateway.site_today.return_value = "2026-12-08"
        gateway.preview_native_healthcare_invoice = Mock(
            wraps=Gateway(frappe).preview_native_healthcare_invoice,
        )
        frappe.docs[("Patient Appointment", "APT-1")] = appointment_doc()
        frappe.docs[("Patient Encounter", "ENC-1")] = encounter_doc()
        frappe.lists["Patient Appointment"] = [
            {"name": "APT-1", "appointment_date": "2026-12-08", "appointment_time": "09:30"},
        ]
        frappe.lists["Patient Encounter"] = [{"name": "ENC-1"}]
        frappe.db.values.update({
            ("Patient", "PAT-1", "customer"): "CUST-1",
            ("Customer", "CUST-1", "name"): "CUST-1",
            ("Company", "Clinic", "default_currency"): "THB",
            ("Currency", "THB", "enabled"): 1,
            ("Healthcare Practitioner", "HP-1", "op_consulting_charge_item"): "ITEM-CONSULT",
            ("Healthcare Practitioner", "HP-1", "op_consulting_charge"): 437.0,
            ("Item", "ITEM-CONSULT", "name"): "ITEM-CONSULT",
            ("Item", "ITEM-CONSULT", "disabled"): 0,
            ("Item", "ITEM-CONSULT", "is_sales_item"): 1,
            ("Item", "ITEM-CONSULT", "has_variants"): 0,
        })
        consult_price = Mock(return_value={"service_item": "ITEM-CONSULT", "practitioner_charge": 437.0})
        enumerate_services = Mock(return_value=[candidate()])
        native_modules = {
            "healthcare.healthcare.utils": types.SimpleNamespace(
                get_appointment_billing_item_and_rate=consult_price,
                get_healthcare_services_to_invoice=enumerate_services,
            ),
            "healthcare.healthcare.doctype.fee_validity.fee_validity": types.SimpleNamespace(
                is_free_follow_up_enabled=lambda _practitioner: False,
            ),
        }
        resolved = types.SimpleNamespace(native_appointment_id="APT-1")
        with patch.dict(sys.modules, native_modules), patch(
            "clinic_ui.endpoints.appointments.resolve_read", return_value=resolved,
        ) as resolve:
            queue = endpoint.queue(gateway)
            result = self._review(gateway)
        self.assertEqual([row["appointment_ref"] for row in queue["rows"]], ["APT-1"])
        resolve.assert_called_once()
        self.assertEqual(resolve.call_args.args[3], "APT-1")
        self.assertEqual(result, {"appointment_ref": "APT-1", "state": "unavailable"})
        consult_price.assert_not_called()
        enumerate_services.assert_not_called()
        gateway.preview_native_healthcare_invoice.assert_not_called()
        self.assertEqual([call["doctype"] for call in frappe.list_calls], ["Patient Appointment"])
        self.assertEqual(frappe.db.value_calls, [("Patient Appointment", "APT-1", "patient_name")])
        self.assertIsNone(frappe.invoice)
        self.assertEqual(frappe.db.writes, [])

    def test_malformed_body_and_csrf_are_refused_before_any_native_read(self):
        bodies = (
            {},
            {"appointment_ref": "APT-1", "patient": "PAT-1"},
            {"appointment_ref": 7},
            {"appointment_ref": " APT-1 "},
            {"appointment_ref": ""},
            {"appointment_ref": "APT-1", "csrf_token": "token"},
        )
        for body in bodies:
            with self.subTest(body=body):
                gateway = auth_gateway(VALID_HEADERS)
                with patch.object(runtime, "resolve_visit") as resolve, self.assertRaises(
                    PermissionError
                ):
                    self._review(gateway, body)
                resolve.assert_not_called()
                gateway.frappe.get_doc.assert_not_called()
        gateway = auth_gateway(VALID_HEADERS)
        with patch.object(runtime, "resolve_visit") as resolve, self.assertRaises(
            PermissionError
        ):
            self._review(gateway, csrf_token="other")
        resolve.assert_not_called()

    def test_unknown_or_unreadable_reference_does_not_reveal_existence(self):
        gateway = auth_gateway(VALID_HEADERS)
        with patch.object(
            runtime, "resolve_visit", side_effect=LinkedEncounterError("unavailable")
        ), self.assertRaises(PermissionError):
            self._review(gateway)

    def test_missing_invoice_authority_is_refused_before_review(self):
        gateway = auth_gateway(VALID_HEADERS)
        gateway.csrf_token_valid.return_value = True
        gateway.native_finance_can_write.return_value = False
        with patch.object(runtime, "resolve_visit") as resolve, self.assertRaises(
            PermissionError
        ):
            endpoint.review(gateway, {"appointment_ref": "APT-1"}, "token")
        resolve.assert_not_called()

    def test_source_review_requires_cashier_read_authority_not_invoice_write(self):
        gateway = auth_gateway(VALID_HEADERS)
        gateway.csrf_token_valid.return_value = True
        gateway.native_finance_can_write.return_value = False
        expected = {
            "appointment_number": "APT-1",
            "state": "unknown",
            "completeness": "unknown",
            "scope": ["consultation", "linked_encounter_labs"],
            "sources": [],
        }
        with patch.object(runtime, "read_source_review", return_value=expected) as read:
            self.assertEqual(
                endpoint.source_review(gateway, {"appointment_number": "APT-1"}, "token"),
                expected,
            )
        self.assertEqual(read.call_args.args[1], "APT-1")

    def test_source_review_requires_csrf_before_native_reads(self):
        gateway = auth_gateway(VALID_HEADERS)
        gateway.csrf_token_valid.return_value = False
        with patch.object(runtime, "read_source_review") as read, self.assertRaises(
            PermissionError
        ):
            endpoint.source_review(gateway, {"appointment_number": "APT-1"}, "bad")
        read.assert_not_called()

    def test_source_review_rejects_alias_input_before_native_lookup(self):
        gateway = auth_gateway(VALID_HEADERS)
        gateway.csrf_token_valid.return_value = True
        with patch.object(runtime, "read_source_review") as read, self.assertRaises(
            PermissionError
        ):
            endpoint.source_review(
                gateway,
                {"appointment_number": "wsa1_" + "a" * 32 + "_" + "b" * 16 + "_" + "c" * 16},
                "token",
            )
        read.assert_not_called()


class SourceStateTests(unittest.TestCase):
    def test_lifecycle_and_billing_status_are_independent_and_fail_closed(self):
        self.assertEqual(
            runtime._source_status("Revoked", "Pending", 2, 0),
            ("unknown", 2),
        )
        self.assertEqual(
            runtime._source_status("Active", "Pending", 2, 0),
            ("unknown", 2),
        )
        self.assertEqual(
            runtime._source_status("Active", "Partly Invoiced", 2, 1),
            ("unknown", 2),
        )
        self.assertEqual(
            runtime._source_status("Active", "Invoiced", 2, 2),
            ("fully_billed", 2),
        )
        self.assertEqual(
            runtime._source_status("Active", "Invoiced", 2, 1),
            ("unknown", 2),
        )
        self.assertEqual(
            runtime._source_status("Active", "Pending", 0, 0),
            ("unknown", None),
        )


class NativeAppointmentSelectionTests(unittest.TestCase):
    def test_exact_native_number_reads_document_and_fields_without_alias_resolution(self):
        frappe = FakeFrappe()
        gateway = fake_gateway(frappe)
        doc = appointment_doc()
        frappe.docs[("Patient Appointment", "APT-1")] = doc
        with patch(
            "clinic_ui.endpoints.appointments.resolve_read",
            side_effect=AssertionError("alias resolution is not used"),
        ):
            visit = runtime.resolve_native_source_visit(gateway, "APT-1")
        self.assertEqual(visit["appointment"], "APT-1")
        self.assertTrue(visit["fields_ok"])
        doc.check_permission.assert_called_once_with("read")
        self.assertEqual(frappe.list_calls, [])

    def test_alias_shaped_value_is_not_reinterpreted_as_native_number(self):
        frappe = FakeFrappe()
        gateway = fake_gateway(frappe)
        with self.assertRaises(LinkedEncounterError):
            runtime.resolve_native_source_visit(
                gateway, "wsa1_" + "a" * 32 + "_" + "b" * 16 + "_" + "c" * 16
            )
        self.assertEqual(frappe.list_calls, [])
        self.assertEqual(frappe.docs, {})

    def test_denied_native_document_read_fails_closed(self):
        frappe = FakeFrappe()
        gateway = fake_gateway(frappe)
        doc = appointment_doc()
        doc.check_permission.side_effect = PermissionError("denied")
        frappe.docs[("Patient Appointment", "APT-1")] = doc
        with self.assertRaises(LinkedEncounterError):
            runtime.resolve_native_source_visit(gateway, "APT-1")
        gateway._fields_readable.assert_not_called()


# --------------------------------------------------------------------------
# Runtime: queue paging
# --------------------------------------------------------------------------


class FakeDB:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.writes = []
        self.value_calls = []

    def get_value(self, doctype, name, fieldname=None, **kwargs):
        self.value_calls.append((doctype, name, fieldname))
        if isinstance(fieldname, (list, tuple)):
            return tuple(self.values.get((doctype, name, field)) for field in fieldname)
        return self.values.get((doctype, name, fieldname))

    def set_value(self, *args, **kwargs):
        self.writes.append((args, kwargs))

    def commit(self, *args, **kwargs):
        self.writes.append((args, kwargs))


class FakeMeta:
    def __init__(self, readable=True, masked=()):
        self.readable = readable
        self.masked = tuple(masked)

    def get_permlevel_access(self, permission_type="read", parenttype=None, *, user=None):
        return [0] if self.readable else []

    def get_masked_fields(self, parenttype=None):
        return [types.SimpleNamespace(fieldname=name) for name in self.masked]

    def get_field(self, fieldname):
        return types.SimpleNamespace(fieldname=fieldname, permlevel=0)


class FakeInvoice:
    """Test-only line, rate and total fixture, never native pricing."""

    def __init__(self, frappe):
        self.frappe = frappe
        self.doctype = "Sales Invoice"
        self.docstatus = 0
        self.name = None
        self.items = []
        self.net_total = 0.0
        self.total_taxes_and_charges = 0.0
        self.grand_total = 0.0
        self.currency = None
        self.patient = None
        self.customer = None
        self.company = None
        self.update_stock = 0
        self.calls = []

    def update(self, values):
        for key, value in values.items():
            setattr(self, key, value)

    def check_permission(self, ptype, *args, **kwargs):
        self.calls.append(("check_permission", ptype))

    def set_healthcare_services(self, checked):
        self.calls.append(("set_healthcare_services", len(checked)))
        for row in checked:
            qty = float(row["qty"] or 1)
            rate = float(row["rate"] or self.frappe.item_rates[row["item"]])
            self.items.append(
                types.SimpleNamespace(
                    item_code=row["item"],
                    reference_dt=row["dt"],
                    reference_dn=row["dn"],
                    qty=qty,
                    rate=rate,
                    amount=round(qty * rate, 2),
                )
            )
        self._totals()

    def set_missing_values(self):
        self.calls.append(("set_missing_values",))
        if self.currency is None:
            self.currency = self.frappe.currency

    def calculate_taxes_and_totals(self):
        self.calls.append(("calculate_taxes_and_totals",))
        self._totals()

    def apply_fieldlevel_read_permissions(self):
        self.calls.append(("apply_fieldlevel_read_permissions",))

    def _totals(self):
        self.net_total = round(sum(item.amount for item in self.items), 2)
        self.total_taxes_and_charges = round(float(self.frappe.tax), 2)
        self.grand_total = round(self.net_total + self.total_taxes_and_charges, 2)

    def insert(self, *args, **kwargs):
        raise AssertionError("the review inserted an invoice")

    def save(self, *args, **kwargs):
        raise AssertionError("the review saved an invoice")

    def submit(self, *args, **kwargs):
        raise AssertionError("the review submitted an invoice")


class FakeFrappe:
    def __init__(self):
        self.local = types.SimpleNamespace(site=SITE)
        self.session = types.SimpleNamespace(user=CASHIER)
        self.db = FakeDB()
        self.docs = {}
        self.lists = {}
        self.metas = {}
        self.currency = "THB"
        self.tax = 0.0
        self.item_rates = {}
        self.invoice = None
        self.list_calls = []

    def get_doc(self, doctype, name=None, **kwargs):
        return self.docs[(doctype, name)]

    def get_list(self, doctype, filters=None, fields=None, order_by=None,
                 limit_start=0, limit_page_length=None, **kwargs):
        self.list_calls.append(
            {
                "doctype": doctype,
                "filters": dict(filters or {}),
                "fields": tuple(fields or ()),
                "order_by": order_by,
                "limit_start": limit_start,
                "limit_page_length": limit_page_length,
            }
        )
        rows = list(self.lists.get(doctype, []))
        if limit_page_length is None:
            return rows
        return rows[limit_start:limit_start + limit_page_length]

    def get_all(self, *args, **kwargs):
        return self.get_list(*args, **kwargs)

    def new_doc(self, doctype):
        assert doctype == "Sales Invoice"
        self.invoice = FakeInvoice(self)
        return self.invoice

    def get_meta(self, doctype):
        return self.metas.setdefault(doctype, FakeMeta())

    def has_permission(self, doctype, ptype="read", doc=None, user=None):
        return True


def fake_gateway(frappe=None):
    gateway = Mock()
    gateway.frappe = frappe or FakeFrappe()
    gateway.site = SITE
    gateway.site_today.return_value = "2026-12-08"
    gateway._fields_readable.side_effect = lambda meta, fields, parenttype=None: meta.readable
    gateway._queue_fields_readable.return_value = True
    return gateway


class QueuePagingTests(unittest.TestCase):
    def _rows(self, gateway, rows):
        gateway.frappe.lists["Patient Appointment"] = rows
        gateway.frappe.db.values.update(
            {
                ("Patient Appointment", "APT-1", "patient_name"): "Same Patient",
                ("Patient Appointment", "APT-2", "patient_name"): "Other Patient",
            }
        )
        return runtime.queue_page(gateway, 0)

    def test_page_is_bounded_ordered_and_next_offset_is_exact(self):
        gateway = fake_gateway()
        rows = [
            {
                "name": "APT-2",
                "appointment_date": "2026-12-09",
                "appointment_time": "10:15:00",
            },
            {
                "name": "APT-1",
                "appointment_date": "2026-12-08",
                "appointment_time": datetime.time(9, 30),
            },
        ]
        items, next_offset = self._rows(gateway, rows)
        self.assertEqual(
            items,
            [
                {
                    "appointment_ref": "APT-1",
                    "appointment_date": "2026-12-08",
                    "appointment_time": "09:30",
                    "patient_label": "Same Patient",
                },
                {
                    "appointment_ref": "APT-2",
                    "appointment_date": "2026-12-09",
                    "appointment_time": "10:15",
                    "patient_label": "Other Patient",
                },
            ],
        )
        self.assertIsNone(next_offset)
        self.assertEqual(gateway.frappe.list_calls[-1]["doctype"], "Patient Appointment")
        self.assertLessEqual(
            gateway.frappe.list_calls[-1]["limit_page_length"], runtime.QUEUE_PAGE_SIZE + 1
        )

    def test_full_raw_page_keeps_next_offset_even_when_every_row_filters_out(self):
        gateway = fake_gateway()
        rows = [
            {"name": f"APT-{i}", "appointment_date": None, "appointment_time": "09:00"}
            for i in range(runtime.QUEUE_PAGE_SIZE + 1)
        ]
        items, next_offset = self._rows(gateway, rows)
        self.assertEqual(items, [])
        self.assertEqual(next_offset, runtime.QUEUE_PAGE_SIZE)

    def test_patient_label_requires_native_field_permission(self):
        gateway = fake_gateway()
        gateway._queue_fields_readable.return_value = False
        items, _ = self._rows(
            gateway,
            [{"name": "APT-1", "appointment_date": "2026-12-08",
              "appointment_time": "09:30"}],
        )
        self.assertIsNone(items[0]["patient_label"])
        self.assertEqual(gateway.frappe.db.value_calls, [])

    def test_rows_never_expose_patient_or_clinical_values(self):
        gateway = fake_gateway()
        items, _ = self._rows(
            gateway,
            [{"name": "APT-1", "appointment_date": "2026-12-08",
              "appointment_time": "09:30"}],
        )
        self.assertEqual(set(items[0]), {
            "appointment_ref", "appointment_date", "appointment_time", "patient_label",
        })
        wire = json.dumps(items)
        self.assertNotIn("PAT-1", wire)
        self.assertNotIn("ENC-1", wire)

    def test_ambiguous_or_unreadable_discovery_fails_closed(self):
        gateway = fake_gateway()
        gateway.frappe.lists["Patient Appointment"] = [
            {"name": "APT-1", "appointment_date": "2026-12-08",
             "appointment_time": "09:30"},
            {"name": "APT-1", "appointment_date": "2026-12-08",
             "appointment_time": "09:30"},
        ]
        with self.assertRaises(LinkedEncounterError):
            runtime.queue_page(gateway, 0)
        gateway.frappe.get_list = Mock(side_effect=RuntimeError("boom"))
        with self.assertRaises(LinkedEncounterError):
            runtime.queue_page(gateway, 0)


class GatewayPreviewTests(unittest.TestCase):
    def test_direct_gateway_preview_cannot_run_mapping_that_writes_item_price(self):
        frappe = FakeFrappe()
        gateway = Gateway(frappe)
        frappe.item_rates["ITEM-LAB-A"] = 89.25
        native_mapping = FakeInvoice.set_healthcare_services

        def mapping_with_item_price_write(invoice, checked):
            frappe.db.set_value("Item Price", "PRICE-1", "price_list_rate", 89.25)
            native_mapping(invoice, checked)

        with patch.object(FakeInvoice, "set_healthcare_services", mapping_with_item_price_write):
            result = gateway.preview_native_healthcare_invoice(
                patient="PAT-1", customer="CUST-1", company="Clinic",
                checked_values=[
                    {"dt": "Service Request", "dn": "SR-1", "item": "ITEM-LAB-A",
                     "qty": 1, "rate": False},
                ],
            )
        self.assertEqual(frappe.db.writes, [])
        self.assertIsNone(frappe.invoice)
        self.assertIsNone(result)

# --------------------------------------------------------------------------
# Runtime: exact visit resolution
# --------------------------------------------------------------------------


def appointment_doc(**overrides):
    values = dict(
        name="APT-1",
        doctype="Patient Appointment",
        patient="PAT-1",
        practitioner="HP-1",
        company="Clinic",
        status="Checked In",
        invoiced=0,
        paid_amount=0,
        appointment_date=datetime.date(2026, 12, 8),
        insurance_coverage=None,
        insurance_policy=None,
        insurance_payor=None,
        template_dt=None,
        template_dn=None,
        procedure_template=None,
        therapy_type=None,
        inpatient_record=None,
        ref_sales_invoice=None,
    )
    values.update(overrides)
    doc = types.SimpleNamespace(**values)
    doc.check_permission = Mock()
    doc.get = lambda key, default=None: getattr(doc, key, default)
    return doc


class ResolveVisitTests(unittest.TestCase):
    def _resolve(self, gateway, reference="APT-1"):
        return runtime.resolve_visit(gateway, object(), CASHIER, reference)

    def test_malformed_reference_is_refused_before_resolution(self):
        gateway = fake_gateway()
        for reference in (None, "", " APT-1 ", "APT\n1", 7, "x" * 141):
            with self.subTest(reference=reference), patch(
                "clinic_ui.endpoints.appointments.resolve_read"
            ) as resolve, self.assertRaises(LinkedEncounterError):
                self._resolve(gateway, reference)
            resolve.assert_not_called()

    def test_unknown_or_unresolvable_reference_is_refused(self):
        gateway = fake_gateway()
        with patch(
            "clinic_ui.endpoints.appointments.resolve_read", return_value=None
        ), self.assertRaises(LinkedEncounterError):
            self._resolve(gateway)

    def test_unreadable_document_is_refused(self):
        gateway = fake_gateway()
        doc = appointment_doc()
        doc.check_permission.side_effect = PermissionError("denied")
        gateway.frappe.docs[("Patient Appointment", "APT-1")] = doc
        resolved = types.SimpleNamespace(native_appointment_id="APT-1")
        with patch(
            "clinic_ui.endpoints.appointments.resolve_read", return_value=resolved
        ), self.assertRaises(LinkedEncounterError):
            self._resolve(gateway)

    def test_readable_document_resolves_to_the_exact_native_visit(self):
        gateway = fake_gateway()
        gateway.frappe.docs[("Patient Appointment", "APT-1")] = appointment_doc()
        resolved = types.SimpleNamespace(native_appointment_id="APT-1")
        with patch(
            "clinic_ui.endpoints.appointments.resolve_read", return_value=resolved
        ):
            visit = self._resolve(gateway)
        self.assertEqual(visit["appointment"], "APT-1")
        self.assertEqual(visit["ref"], "APT-1")
        self.assertIs(visit["doc"].name, "APT-1")
        self.assertTrue(visit["fields_ok"])

    def test_missing_field_permission_is_unavailable_not_a_forgery(self):
        gateway = fake_gateway()
        gateway.frappe.metas["Patient Appointment"] = FakeMeta(readable=False)
        gateway.frappe.docs[("Patient Appointment", "APT-1")] = appointment_doc()
        resolved = types.SimpleNamespace(native_appointment_id="APT-1")
        with patch(
            "clinic_ui.endpoints.appointments.resolve_read", return_value=resolved
        ):
            visit = self._resolve(gateway)
        self.assertFalse(visit["fields_ok"])


# --------------------------------------------------------------------------
# Runtime: native review
# --------------------------------------------------------------------------


def lab_row(name="LABROW-1", service_request="SR-1", template="TPL-A",
            parent="ENC-1"):
    return types.SimpleNamespace(
        name=name,
        doctype="Lab Prescription",
        parent=parent,
        parenttype="Patient Encounter",
        parentfield="lab_test_prescription",
        service_request=service_request,
        lab_test_code=template,
        lab_test_name="Lab A",
    )


def encounter_doc(lab_rows=(), **overrides):
    values = dict(
        name="ENC-1",
        doctype="Patient Encounter",
        docstatus=1,
        status="Completed",
        appointment="APT-1",
        patient="PAT-1",
        practitioner="HP-1",
        company="Clinic",
        lab_test_prescription=list(lab_rows),
    )
    values.update(overrides)
    doc = types.SimpleNamespace(**values)
    doc.check_permission = Mock()
    doc.get = lambda key, default=None: getattr(doc, key, default)
    return doc


def service_request_doc(**overrides):
    values = dict(
        name="SR-1",
        doctype="Service Request",
        docstatus=1,
        patient="PAT-1",
        company="Clinic",
        source_doc="Patient Encounter",
        order_group="ENC-1",
        template_dt="Lab Test Template",
        template_dn="TPL-A",
        practitioner="HP-1",
        item_code="ITEM-LAB-A",
        quantity=1,
        qty_invoiced=0,
        billing_status="Pending",
        status="active-Request Status",
    )
    values.update(overrides)
    doc = types.SimpleNamespace(**values)
    doc.check_permission = Mock()
    doc.get = lambda key, default=None: getattr(doc, key, default)
    return doc


def candidate(reference_type="Patient Appointment", reference_name="APT-1",
              service="ITEM-CONSULT", rate=437.0, **extra):
    row = {
        "service": service,
        "reference_type": reference_type,
        "reference_name": reference_name,
        "rate": rate,
        "income_account": "Sales - Clinic",
    }
    row.update(extra)
    return row


def service_candidate(name="SR-1", item="ITEM-LAB-A", qty=1):
    return {
        "reference_type": "Service Request",
        "reference_name": name,
        "service": item,
        "qty": qty,
    }


class ReviewRuntimeTests(unittest.TestCase):
    CONSULT_RATE = 437.0
    LAB_RATE = 89.25
    TAX = 63.17

    def setUp(self):
        self.frappe = FakeFrappe()
        self.frappe.tax = self.TAX
        self.gateway = fake_gateway(self.frappe)
        self.charge = {
            "state": "billable",
            "service": "ITEM-CONSULT",
            "amount": self.CONSULT_RATE,
            "currency": "THB",
        }
        self.candidates = [candidate(), service_candidate()]
        self.frappe.db.values[("Patient", "PAT-1", "customer")] = "CUST-1"

    def _install(self, encounter=None, labs=(lab_row(),), service_requests=("SR-1",)):
        self.frappe.docs[("Patient Appointment", "APT-1")] = appointment_doc()
        self.frappe.lists["Patient Encounter"] = [{"name": "ENC-1"}]
        self.frappe.docs[("Patient Encounter", "ENC-1")] = encounter or encounter_doc(list(labs))
        for name in service_requests:
            self.frappe.docs[("Service Request", name)] = service_request_doc(name=name)
        self.frappe.docs[("Lab Test Template", "TPL-A")] = types.SimpleNamespace(
            name="TPL-A", item="ITEM-LAB-A", is_billable=1, check_permission=Mock(),
        )
        self.frappe.item_rates["ITEM-LAB-A"] = self.LAB_RATE

    def test_source_read_projects_only_exact_appointment_and_linked_lab_sources(self):
        self._install()
        with patch(
            "clinic_ui.endpoints.appointments.resolve_read",
            side_effect=AssertionError("native appointment number uses no alias lookup"),
        ), patch.object(runtime, "_select_visit_lines") as priced_review:
            result = runtime.read_source_review(
                self.gateway, "APT-1"
            )
        self.assertEqual(result, {
            "appointment_number": "APT-1",
            "state": "unknown",
            "completeness": "complete_within_scope",
            "scope": ["consultation", "linked_encounter_labs"],
            "sources": [
                {
                    "kind": "consultation",
                    "reference_type": "Patient Appointment",
                    "reference": "APT-1",
                    "qty": 1,
                    "status": "unknown",
                },
                {
                    "kind": "lab",
                    "reference_type": "Service Request",
                    "reference": "SR-1",
                    "qty": 1,
                    "qty_invoiced": 0,
                    "lifecycle_status": "active-Request Status",
                    "billing_status": "Pending",
                    "practitioner_ref": "HP-1",
                    "item_ref": "ITEM-LAB-A",
                    "template_ref": "TPL-A",
                    "status": "unknown",
                },
            ],
        })
        priced_review.assert_not_called()
        self.assertEqual(
            [call["doctype"] for call in self.frappe.list_calls],
            ["Patient Encounter"],
        )
        self.assertIsNone(self.frappe.invoice)
        self.assertEqual(self.frappe.db.writes, [])

    def test_source_read_uses_limited_encounter_read_not_billing_candidate_helper(self):
        self._install()
        visit = {
            "appointment": "APT-1",
            "doc": self.frappe.docs[("Patient Appointment", "APT-1")],
            "fields_ok": True,
        }
        with patch.object(runtime, "resolve_native_source_visit", return_value=visit), patch.object(
            runtime, "_submitted_encounter", side_effect=AssertionError("broad helper")
        ):
            result = runtime.read_source_review(
                self.gateway, "APT-1"
            )
        self.assertEqual(result["completeness"], "complete_within_scope")

    def test_source_read_does_not_treat_pending_or_current_template_as_collectible(self):
        self._install()
        request = self.frappe.docs[("Service Request", "SR-1")]
        request.status = "Revoked"
        template = self.frappe.docs[("Lab Test Template", "TPL-A")]
        template.is_billable = 0
        template.item = "ITEM-CHANGED"
        visit = {
            "appointment": "APT-1",
            "doc": self.frappe.docs[("Patient Appointment", "APT-1")],
            "fields_ok": True,
        }
        with patch.object(runtime, "resolve_native_source_visit", return_value=visit):
            result = runtime.read_source_review(
                self.gateway, "APT-1"
            )
        lab = result["sources"][-1]
        self.assertEqual(lab["status"], "unknown")
        self.assertEqual(lab["item_ref"], "ITEM-LAB-A")
        self.assertEqual(result["completeness"], "complete_within_scope")
        self.assertEqual(result["scope"], ["consultation", "linked_encounter_labs"])

    def test_current_nonbillable_template_does_not_override_stored_invoiced_facts(self):
        self._install()
        request = self.frappe.docs[("Service Request", "SR-1")]
        request.billing_status = "Invoiced"
        request.qty_invoiced = 1
        self.frappe.docs[("Lab Test Template", "TPL-A")].is_billable = 0
        visit = {
            "appointment": "APT-1",
            "doc": self.frappe.docs[("Patient Appointment", "APT-1")],
            "fields_ok": True,
        }
        with patch.object(runtime, "resolve_native_source_visit", return_value=visit):
            result = runtime.read_source_review(
                self.gateway, "APT-1"
            )
        self.assertEqual(result["sources"][-1]["status"], "fully_billed")

    def test_source_read_rejects_wrong_practitioner_or_child_template_link(self):
        for field, value in (("practitioner", "HP-OTHER"), ("template_dn", "TPL-OTHER")):
            with self.subTest(field=field):
                self._install()
                request = self.frappe.docs[("Service Request", "SR-1")]
                setattr(request, field, value)
                visit = {
                    "appointment": "APT-1",
                    "doc": self.frappe.docs[("Patient Appointment", "APT-1")],
                    "fields_ok": True,
                }
                with patch.object(runtime, "resolve_native_source_visit", return_value=visit):
                    result = runtime.read_source_review(
                        self.gateway, "APT-1"
                    )
                self.assertEqual(result["state"], "unknown")
                self.assertEqual(result["completeness"], "unknown")

    def test_missing_lab_child_table_is_unknown_not_empty(self):
        self._install()
        encounter = self.frappe.docs[("Patient Encounter", "ENC-1")]
        del encounter.lab_test_prescription
        visit = {
            "appointment": "APT-1",
            "doc": self.frappe.docs[("Patient Appointment", "APT-1")],
            "fields_ok": True,
        }
        with patch.object(runtime, "resolve_native_source_visit", return_value=visit):
            result = runtime.read_source_review(
                self.gateway, "APT-1"
            )
        self.assertEqual(result["completeness"], "unknown")

    def test_encounter_request_and_child_read_denials_never_project_sources(self):
        for denied in (
            "appointment_fields",
            "encounter",
            "encounter_fields",
            "child",
            "child_fields",
            "service_request",
            "service_request_fields",
        ):
            with self.subTest(denied=denied):
                self._install()
                if denied == "appointment_fields":
                    self.frappe.metas["Patient Appointment"] = FakeMeta(readable=False)
                elif denied == "encounter":
                    self.frappe.docs[("Patient Encounter", "ENC-1")].check_permission.side_effect = PermissionError(
                        "denied"
                    )
                elif denied == "encounter_fields":
                    self.frappe.metas["Patient Encounter"] = FakeMeta(readable=False)
                elif denied == "child_fields":
                    self.frappe.metas["Lab Prescription"] = FakeMeta(readable=False)
                elif denied == "service_request":
                    self.frappe.docs[("Service Request", "SR-1")].check_permission.side_effect = PermissionError(
                        "denied"
                    )
                elif denied == "service_request_fields":
                    self.frappe.metas["Service Request"] = FakeMeta(readable=False)
                else:
                    self.frappe.has_permission = Mock(
                        side_effect=lambda doctype, **_kwargs: doctype != "Lab Prescription"
                    )
                result = runtime.read_source_review(self.gateway, "APT-1")
                self.assertEqual(result["state"], "unknown")
                self.assertEqual(result["completeness"], "unknown")
                self.assertEqual(result["sources"], [])

    def _preview(self):
        """Exercise source selection and readback with test-only invoice data."""
        visit = {
            "ref": "APT-1",
            "appointment": "APT-1",
            "doc": self.frappe.docs[("Patient Appointment", "APT-1")],
            "fields_ok": True,
        }
        sources = runtime._select_visit_lines(
            self.gateway, visit, charge=self.charge, candidates=self.candidates,
        )
        if sources is None:
            return None
        patient, customer, company, currency, selected = sources
        invoice = self.frappe.new_doc("Sales Invoice")
        invoice.update({"patient": patient, "customer": customer, "company": company})
        invoice.set_healthcare_services([
            runtime._checked_value(row) for row in runtime._ordered_rows(selected)
        ])
        invoice.set_missing_values()
        invoice.calculate_taxes_and_totals()
        if not runtime._verify_invoice(invoice, patient, customer, company, currency, selected):
            return None
        return runtime._project(invoice)

    def test_binds_one_appointment_orders_and_preserves_fixture_invoice_projection(self):
        self._install()
        result = self._preview()
        self.assertEqual(
            result,
            {
                "currency": "THB",
                "lines": [
                    {"kind": "consultation", "label": "Consultation",
                     "qty": 1.0, "rate": self.CONSULT_RATE, "amount": self.CONSULT_RATE},
                    {"kind": "lab", "label": "Laboratory",
                     "qty": 1.0, "rate": self.LAB_RATE, "amount": 89.25},
                ],
                "net_total": 526.25,
                "taxes_and_charges": self.TAX,
                "grand_total": 589.42,
            },
        )
        invoice = self.frappe.invoice
        self.assertIsNone(invoice.name)
        self.assertEqual(
            [(item.reference_dt, item.reference_dn) for item in invoice.items],
            [("Patient Appointment", "APT-1"), ("Service Request", "SR-1")],
        )
        self.assertNotIn("insert", [call[0] if isinstance(call, tuple) else call
                                    for call in invoice.calls])
        self.assertEqual(self.frappe.db.writes, [])
        # A second preview must start from a fresh in-memory document.
        self.assertIsNot(invoice, self._install_and_preview())

    def _install_and_preview(self):
        self.frappe.invoice = None
        self._preview()
        return self.frappe.invoice

    def test_patient_wide_sibling_orders_are_excluded_not_billed(self):
        self._install()
        self.candidates.append(
            candidate(reference_type="Patient Appointment", reference_name="APT-2",
                      service="ITEM-CONSULT", rate=999.0)
        )
        self.candidates.append(service_candidate("SR-OTHER"))
        self.frappe.docs[("Service Request", "SR-OTHER")] = service_request_doc(
            name="SR-OTHER", order_group="ENC-OTHER",
        )
        result = self._preview()
        self.assertIsNotNone(result)
        self.assertEqual(
            [(item["kind"], item["rate"]) for item in result["lines"]],
            [("consultation", self.CONSULT_RATE), ("lab", self.LAB_RATE)],
        )
        self.assertEqual(result["net_total"], 526.25)
        self.assertEqual([item.reference_dn for item in self.frappe.invoice.items], ["APT-1", "SR-1"])

    def test_same_item_and_price_from_sibling_cannot_replace_missing_linked_request(self):
        self._install()
        self.candidates[1] = service_candidate("SR-OTHER")
        self.frappe.docs[("Service Request", "SR-OTHER")] = service_request_doc(
            name="SR-OTHER", order_group="ENC-OTHER",
        )
        self.assertIsNone(self._preview())
        self.assertIsNone(self.frappe.invoice)

    def test_multiple_exact_children_with_same_item_remain_distinct(self):
        self._install(
            labs=(lab_row(), lab_row(name="LABROW-2", service_request="SR-2")),
            service_requests=("SR-1", "SR-2"),
        )
        self.candidates.append(service_candidate("SR-2"))
        self.assertIsNotNone(self._preview())
        self.assertEqual(
            [item.reference_dn for item in self.frappe.invoice.items], ["APT-1", "SR-1", "SR-2"],
        )

    def test_legacy_lab_prescription_candidate_never_matches_service_request(self):
        self._install()
        self.candidates[1].update(reference_type="Lab Prescription", reference_name="LABROW-1")
        self.assertIsNone(self._preview())

    def test_missing_consult_candidate_never_claims_a_complete_review(self):
        self._install()
        self.candidates = [self.candidates[1]]
        self.assertIsNone(self._preview())

    def test_consult_price_drift_is_not_hidden_by_equal_total(self):
        self._install()
        self.candidates[0]["rate"] = self.CONSULT_RATE + 1
        self.frappe.item_rates["ITEM-LAB-A"] = self.LAB_RATE - 1
        self.assertIsNone(self._preview())

    def test_missing_linked_lab_candidate_never_claims_a_complete_review(self):
        self._install()
        self.candidates = [self.candidates[0]]
        self.assertIsNone(self._preview())

    def test_draft_encounter_does_not_qualify(self):
        self._install(encounter=encounter_doc([lab_row()], docstatus=0))
        self.assertIsNone(self._preview())

    def test_duplicate_encounters_are_ambiguous(self):
        self._install()
        self.frappe.lists["Patient Encounter"] = [{"name": "ENC-1"}, {"name": "ENC-2"}]
        self.assertIsNone(self._preview())

    def test_crossed_patient_or_practitioner_is_refused(self):
        for overrides in ({"patient": "PAT-2"}, {"practitioner": "HP-2"}):
            with self.subTest(overrides=overrides):
                self.frappe = FakeFrappe()
                self.frappe.tax = self.TAX
                self.gateway = fake_gateway(self.frappe)
                self.frappe.db.values[("Patient", "PAT-1", "customer")] = "CUST-1"
                self._install(encounter=encounter_doc([lab_row()], **overrides))
                self.assertIsNone(self._preview())

    def test_service_request_provenance_must_be_exact(self):
        cases = {
            "draft request": {"docstatus": 0},
            "other source": {"source_doc": "Patient Appointment"},
            "other encounter group": {"order_group": "ENC-2"},
            "other patient": {"patient": "PAT-2"},
            "other company": {"company": "Other Clinic"},
            "missing template": {"template_dt": None},
            "wrong template": {"template_dn": "TPL-B"},
            "inconsistent billing counter": {"qty_invoiced": 1},
            "inconsistent billing status": {"billing_status": "Invoiced"},
            "insurance coverage": {"insurance_coverage": "INS-1"},
        }
        for label, overrides in cases.items():
            with self.subTest(label=label):
                self.frappe = FakeFrappe()
                self.frappe.tax = self.TAX
                self.gateway = fake_gateway(self.frappe)
                self.frappe.db.values[("Patient", "PAT-1", "customer")] = "CUST-1"
                self._install()
                self.frappe.docs[("Service Request", "SR-1")] = service_request_doc(**overrides)
                self.assertIsNone(self._preview())

    def test_partial_request_without_native_candidate_refuses_consult_only_total(self):
        self._install()
        self.candidates.pop()
        self.frappe.docs[("Service Request", "SR-1")] = service_request_doc(
            quantity=2, qty_invoiced=1, billing_status="Partly Invoiced",
        )
        self.assertIsNone(self._preview())
        self.assertIsNone(self.frappe.invoice)

    def test_partial_request_refuses_native_candidate_for_full_order_quantity(self):
        self._install()
        self.candidates[1]["qty"] = 2
        self.frappe.docs[("Service Request", "SR-1")] = service_request_doc(
            quantity=2, qty_invoiced=1, billing_status="Partly Invoiced",
        )
        self.assertIsNone(self._preview())
        self.assertIsNone(self.frappe.invoice)

    def test_fully_invoiced_lab_request_is_excluded(self):
        self._install()
        self.candidates.pop()
        self.frappe.docs[("Service Request", "SR-1")] = service_request_doc(
            qty_invoiced=1, billing_status="Invoiced",
        )
        result = self._preview()
        self.assertIsNotNone(result)
        self.assertEqual(result["net_total"], self.CONSULT_RATE)

    def test_nonbillable_lab_template_without_native_candidate_is_excluded(self):
        self._install()
        self.candidates.pop()
        self.frappe.docs[("Lab Test Template", "TPL-A")].is_billable = 0
        result = self._preview()
        self.assertIsNotNone(result)
        self.assertEqual(result["net_total"], self.CONSULT_RATE)

    def test_missing_or_duplicated_lab_linkage_is_refused(self):
        cases = {
            "blank service request": (lab_row(service_request=None), ()),
            "duplicate request across rows": (
                lab_row(name="LABROW-1", service_request="SR-1"),
                (),
            ),
        }
        for label, (row, _) in cases.items():
            with self.subTest(label=label):
                self.frappe = FakeFrappe()
                self.frappe.tax = self.TAX
                self.gateway = fake_gateway(self.frappe)
                self.frappe.db.values[("Patient", "PAT-1", "customer")] = "CUST-1"
                labs = [row]
                if label == "duplicate request across rows":
                    labs.append(lab_row(name="LABROW-2", service_request="SR-1",
                                        template="TPL-B"))
                self._install(labs=tuple(labs))
                self.assertIsNone(self._preview())

    def test_in_scope_candidate_without_the_exact_child_link_is_not_omitted(self):
        self._install()
        self.candidates.append(service_candidate("SR-EXTRA"))
        self.frappe.docs[("Service Request", "SR-EXTRA")] = service_request_doc(name="SR-EXTRA")
        self.assertIsNone(self._preview())

    def test_candidate_missing_service_request_is_unavailable(self):
        self._install()
        self.candidates.append(service_candidate("SR-MISSING"))
        self.assertIsNone(self._preview())

    def test_unauthorized_other_request_cannot_be_assumed_to_belong_to_sibling(self):
        self._install()
        self.candidates.append(service_candidate("SR-OTHER"))
        request = service_request_doc(name="SR-OTHER", order_group="ENC-OTHER")
        request.check_permission.side_effect = PermissionError
        self.frappe.docs[("Service Request", "SR-OTHER")] = request
        self.assertIsNone(self._preview())

    def test_non_encounter_source_cannot_be_assumed_to_belong_to_sibling(self):
        self._install()
        self.candidates.append(service_candidate("SR-OTHER"))
        self.frappe.docs[("Service Request", "SR-OTHER")] = service_request_doc(
            name="SR-OTHER", source_doc="Patient Appointment", order_group="APT-2",
        )
        self.assertIsNone(self._preview())

    def test_native_drift_between_candidate_and_proven_row_is_refused(self):
        for field, value in (("service", "ITEM-LAB-B"), ("qty", 5)):
            with self.subTest(field=field):
                self.frappe = FakeFrappe()
                self.frappe.tax = self.TAX
                self.gateway = fake_gateway(self.frappe)
                self.frappe.db.values[("Patient", "PAT-1", "customer")] = "CUST-1"
                self.candidates[1][field] = value
                self._install()
                self.assertIsNone(self._preview())

    def test_duplicate_candidate_rows_are_refused(self):
        self._install()
        self.candidates.append(dict(self.candidates[1]))
        self.assertIsNone(self._preview())

    def test_unsupported_billing_branch_stays_unavailable(self):
        self._install()
        self.candidates.append(
            candidate(reference_type="Clinical Procedure", reference_name="PROC-1",
                      service="ITEM-PROC", qty=1, rate=500.0)
        )
        self.assertIsNone(self._preview())

    def test_clinical_medication_is_not_treated_as_dispensed_charge(self):
        self._install()
        self.candidates.append(
            candidate(
                reference_type="Medication Request",
                reference_name="RX-1",
                service="ITEM-MED",
                qty=1,
                rate=50.0,
            )
        )
        self.assertIsNone(self._preview())

    def test_procedure_prescription_never_claims_complete_until_native_mapping_is_verified(self):
        self._install()
        prescription = types.SimpleNamespace(
            name="PROW-1",
            parent="ENC-1",
            parenttype="Patient Encounter",
            service_request="SR-PROC-1",
            procedure="TPL-PROC-1",
            qty=1,
        )
        encounter = self.frappe.docs[("Patient Encounter", "ENC-1")]
        encounter.procedure_prescription = [prescription]
        self.frappe.docs[("Service Request", "SR-PROC-1")] = service_request_doc(
            name="SR-PROC-1",
            template_dt="Clinical Procedure Template",
            template_dn="TPL-PROC-1",
        )
        self.assertIsNone(self._preview())

    def test_mixed_unverified_service_request_family_refuses_complete_total(self):
        self._install()
        self.candidates.append(service_candidate("SR-PROC-1", "ITEM-PROC"))
        self.frappe.docs[("Service Request", "SR-PROC-1")] = service_request_doc(
            name="SR-PROC-1", template_dt="Clinical Procedure Template", template_dn="TPL-PROC-1",
        )
        self.assertIsNone(self._preview())
        self.assertIsNone(self.frappe.invoice)

    def test_observation_child_cannot_be_priced_as_a_lab_test(self):
        observation = lab_row()
        observation.observation_template = "TPL-OBS"
        self._install(labs=(observation,))
        self.assertIsNone(self._preview())
        self.assertIsNone(self.frappe.invoice)

    def test_therapy_prescription_blocks_even_when_native_candidates_omit_it(self):
        self._install(encounter=encounter_doc(
            [lab_row()], therapies=[types.SimpleNamespace(therapy_type="THERAPY-1")],
        ))
        self.assertIsNone(self._preview())
        self.assertIsNone(self.frappe.invoice)

    def test_native_invoice_cannot_change_selected_lab_reference_or_quantity(self):
        for field, value in (("reference_dn", "SR-OTHER"), ("qty", 2)):
            with self.subTest(field=field):
                self._install()
                with patch.object(FakeInvoice, "calculate_taxes_and_totals", autospec=True,
                                  side_effect=lambda invoice: setattr(invoice.items[1], field, value)):
                    self.assertIsNone(self._preview())
                    self.assertIsNotNone(self.frappe.invoice)

    def test_not_billable_or_already_invoiced_appointment_is_unavailable(self):
        for overrides in (
            {"status": "Open"},
            {"invoiced": 1},
            {"insurance_coverage": "INS-1"},
            {"template_dt": "Clinical Procedure Template"},
            {"paid_amount": 10},
        ):
            with self.subTest(overrides=overrides):
                self.frappe = FakeFrappe()
                self.frappe.tax = self.TAX
                self.gateway = fake_gateway(self.frappe)
                self.frappe.db.values[("Patient", "PAT-1", "customer")] = "CUST-1"
                self._install()
                self.frappe.docs[("Patient Appointment", "APT-1")] = appointment_doc(**overrides)
                self.assertIsNone(self._preview())

    def test_missing_field_permission_is_unavailable(self):
        self._install()
        self.frappe.metas["Patient Encounter"] = FakeMeta(readable=False)
        self.assertIsNone(self._preview())

    def test_masked_encounter_charge_table_cannot_prove_complete_total(self):
        self._install()
        self.gateway._fields_readable.side_effect = Gateway(self.frappe)._fields_readable
        self.frappe.metas["Patient Encounter"] = FakeMeta(masked=("procedure_prescription",))
        self.assertIsNone(self._preview())
        self.assertIsNone(self.frappe.invoice)

    def test_missing_linked_source_field_permission_is_unavailable(self):
        for doctype in ("Lab Prescription", "Service Request", "Lab Test Template"):
            with self.subTest(doctype=doctype):
                self.frappe = FakeFrappe()
                self.frappe.tax = self.TAX
                self.gateway = fake_gateway(self.frappe)
                self.frappe.db.values[("Patient", "PAT-1", "customer")] = "CUST-1"
                self.frappe.metas[doctype] = FakeMeta(readable=False)
                self._install()
                self.assertIsNone(self._preview())

    def test_consultation_projection_failure_is_unavailable(self):
        self._install()
        self.charge = {"state": "not_billable"}
        self.assertIsNone(self._preview())

    def test_source_read_errors_become_unavailable(self):
        self._install()
        with patch.object(self.frappe, "get_list", side_effect=RuntimeError("boom")):
            self.assertIsNone(self._preview())


if __name__ == "__main__":
    unittest.main()

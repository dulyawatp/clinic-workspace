"""Doctor → company handoff → Cashier, without a Pharmacy session or stock."""

from unittest.mock import Mock

import pytest

from clinic_ui.endpoints import cashier_billing_handoff as api
from clinic_ui.runtime import doctor_billing_handoff_source as source

from .test_cashier_billing_handoff_endpoints import gateway
from .test_cashier_billing_handoff_store import FakeConnection
from .test_doctor_medication_billing import ACTOR, Meta, make_doc, visit


@pytest.fixture
def publication(visit, monkeypatch):
    doctor = visit.gateway
    doctor.site = "clinic.local"
    doctor.csrf_token_valid = lambda token: token == "csrf"
    doctor.deny = Mock(side_effect=PermissionError)
    cashier = gateway("cashier@example.test")
    connection = FakeConnection()
    doctor.frappe.db._conn = cashier.frappe.db._conn = connection
    visit.appointment.status = "Closed"
    visit.appointment.invoiced = 0
    visit.appointment.modified = visit.encounter.modified = "2026-12-21 08:00:00"
    visit.encounter.creation = "2026-12-21 07:00:00"
    visit.encounter.lab_test_prescription = []
    visit.encounter.procedure_prescription = []
    visit.encounter.therapies = []
    patient = make_doc(doctype="Patient", name="PAT-A", status="Active", customer="CUST-A")
    practitioner = make_doc(
        doctype="Healthcare Practitioner", name="DOC-A", user_id=ACTOR, status="Active",
        modified="2026-12-19 09:00:00", op_consulting_charge_item="CONSULT",
    )
    item = make_doc(
        doctype="Item", name="ITEM-A", item_code="ITEM-A", item_name="Tablet A",
        stock_uom="Nos", disabled=0, is_stock_item=1, is_sales_item=1,
        modified="2026-12-19 10:00:00",
    )
    docs = {}
    for doc in (visit.appointment, visit.encounter, practitioner, patient, item, visit.request):
        docs[doc.doctype, doc.name] = doc
        if doc is not visit.request:
            fields = set(vars(doc))
            if doc is visit.appointment:
                fields.update(source._APPOINTMENT_UNSUPPORTED_FIELDS)
            doctor.frappe.metas[doc.doctype] = Meta(visit, doc.doctype, fields)
    doctor.frappe.get_doc = lambda dt, name: docs[dt, name]
    original_list = doctor.frappe.get_list
    doctor.frappe.get_list = lambda dt, **kw: (
        [{"name": visit.encounter.name}] if dt == "Patient Encounter" else original_list(dt, **kw)
    )
    selection = {
        doctor: (None, doctor.frappe.session, "DOC"),
        cashier: (None, cashier.current_session, "CAS"),
    }
    monkeypatch.setattr(api.common, "begin", lambda g: None)
    monkeypatch.setattr(api.production_read, "authorize_if_selected", lambda g, *a, **k: selection[g])
    monkeypatch.setattr(source, "billing_appointment", lambda g, ref, user: ref if user == ACTOR else None)
    monkeypatch.setattr(source, "authorize_shared_handoff_scope", lambda g, user: {
        "user": user, "role_code": "CAS", "site": doctor.site, "company": "A", "authorized": True,
    })
    return doctor, cashier, connection


def test_doctor_can_publish_before_any_pick_or_stock_read(publication):
    doctor, cashier, connection = publication
    body = {"appointment_number": "APT-A"}
    assert api.publish(doctor, body, "csrf")["outcome"] == "created"
    assert len(connection.rows) == 1
    response = api.read(cashier, body, "csrf")
    assert response == {
        "state": "ready", **body, "rows": [
            {"kind": "consultation", "service_display": "Consultation", "quantity": 1,
             "state": "unknown", "billing_status_at_snapshot": None},
            {"kind": "medication", "service_display": "Tablet A", "quantity": 2,
             "stock_uom": "Nos", "state": "snapshot", "billing_status_at_snapshot": "Pending"},
        ],
    }


def test_unreleased_order_does_not_consume_unique_visit_binding(publication, visit):
    doctor, _, connection = publication
    visit.review_override = {"state": "ready"}
    with pytest.raises(PermissionError):
        api.publish(doctor, {"appointment_number": "APT-A"}, "csrf")
    assert not connection.rows


def test_changed_customer_cannot_reuse_the_original_visit_binding(publication):
    doctor, cashier, connection = publication
    body = {"appointment_number": "APT-A"}
    assert api.publish(doctor, body, "csrf")["outcome"] == "created"
    original = api.read(cashier, body, "csrf")
    doctor.frappe.get_doc("Patient", "PAT-A").customer = "CUST-B"
    with pytest.raises(PermissionError):
        api.publish(doctor, body, "csrf")
    assert len(connection.rows) == 1
    assert api.read(cashier, body, "csrf") == original

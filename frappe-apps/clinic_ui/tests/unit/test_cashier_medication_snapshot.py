"""Trace Doctor medication evidence through the store to the Cashier wire."""

from unittest.mock import patch

from clinic_ui.core.cashier_billing_handoff import produce_handoff
from clinic_ui.endpoints import cashier_billing_handoff as endpoint
from clinic_ui.runtime.cashier_billing_handoff_store import BillingHandoffStore

from .test_cashier_billing_handoff import inputs, source_row
from .test_cashier_billing_handoff_endpoints import gateway
from .test_cashier_billing_handoff_store import FakeConnection
from .test_medication_billing_rows import _reviewed


def mixed_responses(*, first_billable=True):
    from clinic_ui.runtime.medication_billing_rows import with_medication_sources

    source, producer, recipient = inputs()
    source["sources"][0]["quantity"] = 2
    source.update(event="authorized_reprojection", native_submit_succeeded=False,
                  reprojection_authorized=True, source_revision="a" * 64,
                  event_id="reprojection-" + "b" * 64)
    source["sources"].append(source_row(
        kind="consultation", source_ref="APT-1", item_ref="CONSULT",
        state="unknown", billing_status=None,
    ))
    source["catalogue"]["entries"].append({
        "item_ref": "CONSULT", "service_display": "Consultation",
        "source": "authorized_billing_catalogue",
    })
    shared = dict(recipient, user="Clinic", role_code="CAS_SHARED")
    combined = with_medication_sources(
        source, (_reviewed(billable=first_billable), _reviewed(2, medication="MED-2", billable=False)),
        ({"item_ref": "SKU-1", "service_display": "Example tablets",
          "source": "authorized_billing_catalogue"},),
        customer="Example Customer",
    )
    snapshot = produce_handoff(
        combined, producer, shared, current_source_revision=combined["source_revision"],
    )
    connection = FakeConnection()
    store = BillingHandoffStore(connection)
    assert store.create_or_replay(snapshot).outcome == "created"
    assert store.read_shared_visit(recipient, "APT-1") == snapshot
    cashier = gateway(recipient["user"])
    cashier.site = recipient["site"]
    cashier.frappe.db._conn = connection
    with patch.object(endpoint.common, "begin"), patch.object(
        endpoint.production_read, "authorize_if_selected",
        return_value=(object(), cashier.current_session, "CAS"),
    ), patch.object(endpoint.source, "authorize_shared_handoff_scope", return_value=recipient):
        responses = {
            "queue": endpoint.queue(cashier, {}, "csrf"),
            "read": endpoint.read(cashier, {"appointment_number": "APT-1"}, "csrf"),
        }
        if not first_billable:
            with patch("clinic_ui.runtime.cashier_estimate.estimate_rows") as estimate, patch(
                "clinic_ui.runtime.cashier_estimate.review_invoice_rows"
            ) as preview:
                # Even free rows must be present; a service-only result is incomplete.
                estimate.return_value = preview.return_value = (
                    (("500.00", "500.00"), ("40.00", "80.00")), "580.00",
                )
                for price in (endpoint.estimate, endpoint.preview):
                    assert price(cashier, {"appointment_number": "APT-1"}, "csrf") == {"state": "unavailable"}
                estimate.assert_called_once_with(cashier, snapshot)
                preview.assert_called_once_with(cashier, snapshot)
        return responses


def test_doctor_medications_are_ready_without_pharmacy_state():
    assert mixed_responses()["read"]["state"] == "ready"


def test_free_medications_do_not_enable_a_service_only_total():
    responses = mixed_responses(first_billable=False)
    assert [row["state"] for row in responses["read"]["rows"]] == [
        "unknown", "snapshot", "no_charge", "no_charge",
    ]


def test_shared_visit_preserves_every_line_without_exposing_private_evidence():
    responses = mixed_responses()
    common = {"quantity": 1, "state": "snapshot", "billing_status_at_snapshot": "Pending"}
    medication = dict(common, kind="medication", service_display="Example tablets",
                      quantity=2, stock_uom="Each")
    expected = {"appointment_number": "APT-1", "rows": [
        dict(common, kind="consultation", service_display="Consultation",
             state="unknown", billing_status_at_snapshot=None),
        dict(common, kind="lab", service_display="CBC", quantity=2),
        medication,
        dict(medication, state="no_charge"),
    ]}
    assert responses["read"] == dict(expected, state="ready")
    assert responses["queue"] == {
        "state": "ready", "items": [expected], "limit": 50, "truncated": False,
    }

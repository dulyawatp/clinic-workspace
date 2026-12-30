"""Offline tests for the immutable, billing-only handoff domain contract."""

from dataclasses import replace
from decimal import Decimal
import unittest

from clinic_ui.core.cashier_billing_handoff import (
    BillingHandoffError,
    _catalogue_display,
    cashier_projection,
    produce_handoff,
    validate_handoff,
)


def source_row(**overrides):
    row = {
        "source_ref": "SR-1",
        "appointment_number": "APT-1",
        "kind": "lab",
        "item_ref": "ITEM-LAB-A",
        "quantity": 1,
        "billing_status": "Pending",
        "state": "present",
    }
    row.update(overrides)
    return row


def inputs():
    source = {
        "site": "marley-sit.local",
        "company": "Clinic",
        "appointment_number": "APT-1",
        "source_revision": "2026-12-11T09:00:00.000000",
        "event_id": "submit-event-1",
        "event": "native_submit",
        "native_submit_succeeded": True,
        "reprojection_authorized": False,
        "sources": [source_row()],
        "catalogue": {
            "site": "marley-sit.local",
            "company": "Clinic",
            "authorized": True,
            "entries": [
                {
                    "item_ref": "ITEM-LAB-A",
                    "service_display": "CBC",
                    "source": "authorized_billing_catalogue",
                }
            ],
        },
    }
    producer = {
        "user": "doctor@example.test",
        "role_code": "DOC",
        "site": "marley-sit.local",
        "company": "Clinic",
        "assigned_appointment_number": "APT-1",
        "authorized": True,
    }
    recipient = {
        "user": "cashier@example.test",
        "role_code": "CAS",
        "site": "marley-sit.local",
        "company": "Clinic",
        "authorized": True,
    }
    return source, producer, recipient


def mixed_inputs():
    source, producer, recipient = inputs()
    source.update(
        event="authorized_reprojection",
        native_submit_succeeded=False,
        reprojection_authorized=True,
    )
    source["sources"].extend((
        source_row(source_ref="ENC-1", kind="consultation"),
        source_row(source_ref="MR-1", kind="medication", quantity=2, stock_uom="Tablet"),
        source_row(source_ref="MR-2", kind="medication", state="no_charge", stock_uom="Tablet"),
    ))
    recipient.update(user=source["company"], role_code="CAS_SHARED")
    return source, producer, recipient


def produce(*args, **kwargs):
    return produce_handoff(*args, current_source_revision=args[0]["source_revision"], **kwargs)


NATIVE_PROCEDURE_NAMES = (
    "Wound care + dressing",
    "Wound care (left arm)",
    "Wound care / dressing",
    "Wound care 25%",
    "ทำแผลที่แขน",
    "A B C D E F G H I",
    "A" * 81,
    "𐐀" * 140,
    "ก\u0e31\u0e34\u0e3a\u0e47\u0e4eก",
    "Dre\u0301ssing",
)


def procedure_inputs(label="ทำแผลที่แขน"):
    source, producer, recipient = mixed_inputs()
    for request, display in (("SR-2", label), ("SR-3", "Dressing change")):
        source["sources"].append(source_row(source_ref=request, kind="procedure"))
        source["catalogue"]["entries"].append({
            "source_ref": request,
            "item_ref": "ITEM-LAB-A",
            "service_display": display,
            "source": "authorized_billing_catalogue",
        })
    return source, producer, recipient


class ProcedureHandoffTests(unittest.TestCase):
    def test_same_item_keeps_distinct_procedure_and_legacy_labels(self):
        source, producer, recipient = procedure_inputs()
        handoff = produce(source, producer, recipient)
        rows = cashier_projection(handoff, recipient)["rows"]
        self.assertEqual(
            [(row["kind"], row["service_display"], row["quantity"]) for row in rows],
            [
                ("consultation", "CBC", 1), ("lab", "CBC", 1),
                ("medication", "CBC", 2), ("medication", "CBC", 1),
                ("procedure", "ทำแผลที่แขน", 1), ("procedure", "Dressing change", 1),
            ],
        )
        self.assertEqual(set(rows[-1]), {
            "kind", "service_display", "quantity", "billing_status_at_snapshot", "state",
        })
        self.assertFalse(_catalogue_display("ทำแผลที่แขน"))

    def test_procedure_catalogue_rejects_missing_mismatched_or_orphan_entries(self):
        for case in ("missing", "wrong_item", "orphan", "duplicate", "lab", "control", "markup"):
            with self.subTest(case=case), self.assertRaises(BillingHandoffError):
                source, producer, recipient = procedure_inputs()
                entries = source["catalogue"]["entries"]
                if case == "missing":
                    entries.pop()
                elif case == "duplicate":
                    entries.append(dict(entries[-1]))
                else:
                    entries[-1].update({
                        "wrong_item": {"item_ref": "ITEM-OTHER"},
                        "orphan": {"source_ref": "SR-ORPHAN"},
                        "lab": {"source_ref": "SR-1"},
                        "control": {"service_display": "ทำแผล\u200bที่แขน"},
                        "markup": {"service_display": "<b>Wound care</b>"},
                    }[case])
                produce(source, producer, recipient)

    def test_procedure_requires_shared_publication_and_complete_unit_row(self):
        for case in ("private", "native", "billed", "two", "float", "uom"):
            with self.subTest(case=case), self.assertRaises(BillingHandoffError):
                source, producer, recipient = procedure_inputs()
                source["sources"] = [row for row in source["sources"] if row["kind"] != "medication"]
                if case == "private":
                    recipient.update(role_code="CAS", user="cashier@example.test")
                elif case == "native":
                    source.update(event="native_submit", native_submit_succeeded=True,
                                  reprojection_authorized=False)
                else:
                    source["sources"][-1].update({
                        "billed": {"billing_status": "Invoiced"},
                        "two": {"quantity": 2},
                        "float": {"quantity": 1.0},
                        "uom": {"stock_uom": "Session"},
                    }[case])
                produce(source, producer, recipient)

    def test_procedure_unknown_projection_preserves_unit_or_null_quantity(self):
        for quantity in (1, None):
            with self.subTest(quantity=quantity):
                source, producer, recipient = procedure_inputs()
                source["sources"][-1].update(state="unknown", quantity=quantity, billing_status=None)
                row = cashier_projection(produce(source, producer, recipient), recipient)["rows"][-1]
                self.assertEqual(row, {
                    "kind": "procedure", "service_display": "Dressing change", "quantity": quantity,
                    "billing_status_at_snapshot": None, "state": "unknown",
                })

    def test_procedure_projects_exact_native_names(self):
        for label in NATIVE_PROCEDURE_NAMES:
            with self.subTest(label=label):
                source, producer, recipient = procedure_inputs(label)
                rows = cashier_projection(produce(source, producer, recipient), recipient)["rows"]
                self.assertEqual(rows[-2]["service_display"], label)

    def test_rejects_invalid_procedure_names_and_preserves_legacy_label_rules(self):
        for label in ("", " ", " Wound care", "Wound care ", "𐐀" * 141,
                      "A < B", "A > B", "Wound\x85care", "Wound\u200bcare",
                      "Wound\ncare", "Wound\ud800care", "Private\ue000name"):
            with self.subTest(label=label), self.assertRaises(BillingHandoffError):
                produce(*procedure_inputs(label))
        for label in ("Wound care + dressing", "Wound care 25%", "A B C D E F G H I",
                      "A" * 81, "ทำแผลที่แขน", "Dre\u0301ssing"):
            with self.subTest(legacy_label=label):
                self.assertFalse(_catalogue_display(label))
                source, producer, recipient = inputs()
                source["catalogue"]["entries"][0]["service_display"] = label
                with self.assertRaises(BillingHandoffError):
                    produce(source, producer, recipient)


class MedicationHandoffTests(unittest.TestCase):
    def test_shared_reprojection_preserves_same_item_on_distinct_medication_requests(self):
        source, producer, recipient = mixed_inputs()
        handoff = produce(source, producer, recipient)
        medication = handoff.rows[2:]
        self.assertEqual([row.source_ref for row in medication], ["MR-1", "MR-2"])
        self.assertEqual([row.state for row in medication], ["snapshot", "no_charge"])
        self.assertEqual([row.quantity for row in medication], [2, 1])
        self.assertEqual([row.stock_uom for row in medication], ["Tablet", "Tablet"])
        self.assertEqual(validate_handoff(handoff), handoff)
        source["sources"][2]["stock_uom"] = "Capsule"
        changed = produce(source, producer, recipient)
        self.assertNotEqual(changed.payload_fingerprint, handoff.payload_fingerprint)
        with self.assertRaises(BillingHandoffError):
            produce(source, producer, recipient, existing_handoffs=(handoff,))

    def test_rejects_incomplete_or_inexact_medication_source(self):
        for field, value in (
            ("stock_uom", None), ("stock_uom", "Tab\nlet"), ("stock_uom", " Tablet"),
            ("stock_uom", "x" * 81), ("stock_uom", "one two three four five six seven eight nine"),
            ("state", "unknown"), ("state", "snapshot"), ("billing_status", "Invoiced"),
            ("item_ref", None), ("item_ref", "UNKNOWN"), ("source_ref", "MR-2"),
            ("instructions", "private"), ("quantity", True), ("quantity", 1.0),
            ("quantity", Decimal("1.000000000000000000001")), ("quantity", 0),
            ("quantity", 2**53),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(BillingHandoffError):
                source, producer, recipient = mixed_inputs()
                source["sources"][2][field] = value
                produce(source, producer, recipient)

        source, producer, recipient = mixed_inputs()
        source["sources"][2]["quantity"] = 2**53 - 1
        self.assertEqual(produce(source, producer, recipient).rows[2].quantity, 2**53 - 1)

    def test_mixed_source_requires_shared_authorized_reprojection_and_one_consultation(self):
        for mode in ("private", "native", "wrong_flag", "no_consultation", "two_consultations"):
            with self.subTest(mode=mode), self.assertRaises(BillingHandoffError):
                source, producer, recipient = mixed_inputs()
                if mode == "private":
                    recipient.update(user="cashier@example.test", role_code="CAS")
                elif mode == "native":
                    source.update(event="native_submit", native_submit_succeeded=True,
                                  reprojection_authorized=False)
                elif mode == "wrong_flag":
                    source["reprojection_authorized"] = 1
                elif mode == "no_consultation":
                    del source["sources"][1]
                else:
                    source["sources"].append(source_row(source_ref="ENC-2", kind="consultation"))
                produce(source, producer, recipient)

    def test_mixed_rejects_unsafe_lab_and_non_unit_consultation_quantities_only_with_medication(self):
        for index, quantity in ((0, 2**53), (1, 2), (1, 1.5)):
            with self.subTest(index=index, quantity=quantity):
                source, producer, recipient = mixed_inputs()
                source["sources"][index]["quantity"] = quantity
                with self.assertRaises(BillingHandoffError):
                    produce(source, producer, recipient)
                del source["sources"][2:]
                validate_handoff(produce(source, producer, recipient))

    def test_mixed_allows_bounded_fractional_lab_and_existing_unknown_null_quantities(self):
        for quantity in (2, 1.5, 2**53 - 1, None):
            with self.subTest(quantity=quantity):
                source, producer, recipient = mixed_inputs()
                lab, consultation = source["sources"][:2]
                lab.update(quantity=quantity, state="unknown" if quantity is None else "present")
                consultation.update(quantity=None, state="unknown")
                handoff = validate_handoff(produce(source, producer, recipient))
                self.assertIsNone(handoff.rows[0].quantity)
                self.assertEqual(handoff.rows[1].quantity, quantity)

    def test_valid_retry_does_not_return_tampered_medication_handoff(self):
        args = mixed_inputs()
        handoff = produce(*args)
        tampered = replace(handoff, rows=(
            *handoff.rows[:-1], replace(handoff.rows[-1], stock_uom="Capsule")
        ))
        with self.assertRaises(BillingHandoffError):
            produce(*args, existing_handoffs=(tampered,))


class BillingHandoffTests(unittest.TestCase):
    def test_produces_immutable_snapshot_and_only_allowlisted_cashier_projection(self):
        source, producer, recipient = inputs()
        handoff = produce_handoff(
            source,
            producer,
            recipient,
            current_source_revision=source["source_revision"],
        )
        self.assertEqual(handoff.appointment_number, "APT-1")
        with self.assertRaises((AttributeError, TypeError)):
            handoff.site = "other-site"
        self.assertEqual(
            cashier_projection(handoff, recipient),
            {
                "appointment_number": "APT-1",
                "scope": "selected_billing_sources",
                "freshness": "snapshot_only",
                "rows": [
                    {
                        "kind": "lab",
                        "service_display": "CBC",
                        "quantity": 1,
                        "billing_status_at_snapshot": "Pending",
                        "state": "snapshot",
                    }
                ],
            },
        )
        projection = cashier_projection(handoff, recipient)
        self.assertNotIn("site", projection)
        self.assertNotIn("idempotency_key", projection)
        self.assertNotIn("source_revision", projection)

    def test_requires_assigned_doctor_authorization_and_submit_or_authorized_reprojection(self):
        for changed in (
            ("doctor role", "producer", "role_code", "CAS"),
            ("wrong assignment", "producer", "assigned_appointment_number", "APT-2"),
            ("wrong doctor site", "producer", "site", "other-site"),
            ("wrong doctor company", "producer", "company", "Other Clinic"),
            ("not authorized", "producer", "authorized", False),
            ("wrong recipient role", "recipient", "role_code", "MGR"),
            ("recipient unauthorized", "recipient", "authorized", False),
            ("submit not confirmed", "source", "native_submit_succeeded", False),
        ):
            with self.subTest(case=changed[0]):
                source, producer, recipient = inputs()
                target = {"source": source, "producer": producer, "recipient": recipient}[changed[1]]
                target[changed[2]] = changed[3]
                with self.assertRaises(BillingHandoffError):
                    produce_handoff(
                        source,
                        producer,
                        recipient,
                        current_source_revision=source["source_revision"],
                    )

    def test_authorized_reprojection_is_distinct_from_native_submit(self):
        source, producer, recipient = inputs()
        source.update(
            event="authorized_reprojection",
            native_submit_succeeded=False,
            reprojection_authorized=True,
        )
        handoff = produce_handoff(
            source,
            producer,
            recipient,
            current_source_revision=source["source_revision"],
        )
        self.assertEqual(handoff.source_event, "authorized_reprojection")

    def test_shared_company_binding_is_discriminated_from_same_string_private_user(self):
        source, producer, private_recipient = inputs()
        private_recipient["user"] = "Clinic"
        private = produce_handoff(
            source, producer, private_recipient,
            current_source_revision=source["source_revision"],
        )
        shared_recipient = {
            **private_recipient, "role_code": "CAS_SHARED"
        }
        shared = produce_handoff(
            source, producer, shared_recipient,
            current_source_revision=source["source_revision"],
        )
        self.assertEqual(shared.recipient_user, "Clinic")
        self.assertNotEqual(shared.idempotency_key, private.idempotency_key)
        self.assertEqual(
            private.idempotency_key,
            "35ac09199eadd78fed42c807e2aa3f7f863d7d5db7ca4023cd81d5814f691152",
        )

    def test_rejects_cross_visit_site_company_and_stale_revision(self):
        for changed in ("row visit", "assignment", "recipient site", "recipient company", "stale"):
            with self.subTest(case=changed):
                source, producer, recipient = inputs()
                current_revision = source["source_revision"]
                if changed == "row visit":
                    source["sources"][0]["appointment_number"] = "APT-2"
                elif changed == "assignment":
                    producer["assigned_appointment_number"] = "APT-2"
                elif changed == "recipient site":
                    recipient["site"] = "other-site"
                elif changed == "recipient company":
                    recipient["company"] = "Other Clinic"
                else:
                    current_revision = "newer-revision"
                with self.assertRaises(BillingHandoffError):
                    produce_handoff(
                        source,
                        producer,
                        recipient,
                        current_source_revision=current_revision,
                    )

    def test_explicit_unknown_is_preserved_without_inventing_billing_status(self):
        source, producer, recipient = inputs()
        source["sources"] = [source_row(billing_status=None, state="unknown")]
        handoff = produce_handoff(
            source,
            producer,
            recipient,
            current_source_revision=source["source_revision"],
        )
        self.assertEqual(
            cashier_projection(handoff, recipient)["rows"][0]["state"], "unknown"
        )
        self.assertIsNone(
            cashier_projection(handoff, recipient)["rows"][0]["billing_status_at_snapshot"]
        )

    def test_rejects_unknown_unrecognized_status_and_unsupported_source_fields(self):
        cases = (
            source_row(state="present", billing_status="Revoked"),
            source_row(clinical_note="sensitive"),
            source_row(image_ref="private-image"),
            source_row(private_reference="hidden-native-id"),
            source_row(amount=123),
        )
        for row in cases:
            with self.subTest(row=row), self.assertRaises(BillingHandoffError):
                source, producer, recipient = inputs()
                source["sources"] = [row]
                produce_handoff(
                    source,
                    producer,
                    recipient,
                    current_source_revision=source["source_revision"],
                )

    def test_rejects_unsafe_display_invalid_quantity_and_duplicate_sources(self):
        cases = (
            [source_row(service_display="CBC\nclinical note")],
            [source_row(quantity=True)],
            [source_row(quantity=0)],
            [source_row(), source_row()],
        )
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(BillingHandoffError):
                source, producer, recipient = inputs()
                source["sources"] = rows
                produce_handoff(
                    source,
                    producer,
                    recipient,
                    current_source_revision=source["source_revision"],
                )

    def test_repeat_of_same_event_returns_original_handoff_without_duplicate(self):
        source, producer, recipient = inputs()
        first = produce_handoff(
            source,
            producer,
            recipient,
            current_source_revision=source["source_revision"],
        )
        retry = produce_handoff(
            source,
            producer,
            recipient,
            current_source_revision="newer-current-revision",
            existing_handoffs=(first,),
        )
        self.assertIs(retry, first)

    def test_conflicting_repeat_fails_without_mutating_prior_handoff(self):
        source, producer, recipient = inputs()
        first = produce_handoff(
            source,
            producer,
            recipient,
            current_source_revision=source["source_revision"],
        )
        source["source_revision"] = "changed-revision"
        source["sources"][0]["quantity"] = 2
        with self.assertRaises(BillingHandoffError):
            produce_handoff(
                source,
                producer,
                recipient,
                current_source_revision=source["source_revision"],
                existing_handoffs=(first,),
            )
        self.assertEqual(first.rows[0].quantity, 1)

    def test_session_epoch_is_not_part_of_durable_recipient_policy(self):
        source, producer, recipient = inputs()
        handoff = produce_handoff(
            source,
            producer,
            recipient,
            current_source_revision=source["source_revision"],
        )
        # A new session is checked by the issuing/reading adapter, not bound into
        # this durable policy contract.
        self.assertEqual(handoff.recipient_user, "cashier@example.test")
        self.assertFalse(hasattr(handoff, "recipient_session_epoch"))
        self.assertEqual(cashier_projection(handoff, recipient)["freshness"], "snapshot_only")

    def test_projection_requires_fresh_authorization_for_bound_recipient(self):
        source, producer, recipient = inputs()
        handoff = produce_handoff(
            source,
            producer,
            recipient,
            current_source_revision=source["source_revision"],
        )
        for altered in (
            {**recipient, "authorized": False},
            {**recipient, "user": "other-cashier@example.test"},
            {**recipient, "site": "other-site"},
            {**recipient, "company": "Other Clinic"},
        ):
            with self.subTest(recipient=altered), self.assertRaises(BillingHandoffError):
                cashier_projection(handoff, altered)

    def test_rejects_extra_binding_metadata_instead_of_forwarding_it(self):
        source, producer, recipient = inputs()
        recipient["clinical_identifier"] = "patient-id"
        with self.assertRaises(BillingHandoffError):
            produce_handoff(
                source,
                producer,
                recipient,
                current_source_revision=source["source_revision"],
            )

    def test_catalogue_display_requires_authorized_same_site_company_source(self):
        for change in (
            ("unauthorized", "authorized", False),
            ("wrong site", "site", "other-site"),
            ("wrong company", "company", "Other Clinic"),
        ):
            with self.subTest(case=change[0]):
                source, producer, recipient = inputs()
                source["catalogue"][change[1]] = change[2]
                with self.assertRaises(BillingHandoffError):
                    produce_handoff(
                        source,
                        producer,
                        recipient,
                        current_source_revision=source["source_revision"],
                    )

    def test_free_text_is_not_an_authorized_catalogue_display(self):
        source, producer, recipient = inputs()
        source["catalogue"]["entries"][0]["service_display"] = "patient history: fever"
        with self.assertRaises(BillingHandoffError):
            produce_handoff(
                source,
                producer,
                recipient,
                current_source_revision=source["source_revision"],
            )


if __name__ == "__main__":
    unittest.main()

"""Offline tests for the immutable, billing-only handoff domain contract."""

import unittest

from clinic_ui.core.cashier_billing_handoff import (
    BillingHandoffError,
    cashier_projection,
    produce_handoff,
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

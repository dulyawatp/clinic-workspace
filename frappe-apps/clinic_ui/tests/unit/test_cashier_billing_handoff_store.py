"""Offline tests for the private Frappe billing-handoff storage slice."""

import copy
import json
from dataclasses import replace
from pathlib import Path
import unittest

from clinic_ui.core.cashier_billing_handoff import (
    _fingerprint,
    _key,
    BillingHandoffRow,
    cashier_projection,
    produce_handoff,
)
from clinic_ui.runtime.cashier_billing_handoff_store import (
    BillingHandoffConflict,
    BillingHandoffStore,
    BillingHandoffStoreUnavailable,
    _canonical_payload,
    _decode_handoff,
)
from .test_cashier_billing_handoff import NATIVE_PROCEDURE_NAMES, mixed_inputs, procedure_inputs, produce


APP_ROOT = Path(__file__).resolve().parents[2]
DOCTYPE_JSON = (
    APP_ROOT
    / "clinic_ui"
    / "clinic_ui"
    / "doctype"
    / "clinic_ui_cashier_billing_handoff"
    / "clinic_ui_cashier_billing_handoff.json"
)


def make_handoff(
    revision="2026-12-11T10:00:00.000000", event_id="submit-1",
    recipient_user="cashier@example.test", recipient_role_code="CAS",
):
    source = {
        "site": "clinic.local",
        "company": "Clinic",
        "appointment_number": "APT-1",
        "source_revision": revision,
        "event_id": event_id,
        "event": "native_submit",
        "native_submit_succeeded": True,
        "reprojection_authorized": False,
        "sources": [{
            "source_ref": "SR-1",
            "appointment_number": "APT-1",
            "kind": "lab",
            "item_ref": "ITEM-1",
            "quantity": 1,
            "billing_status": "Pending",
            "state": "present",
        }],
        "catalogue": {
            "site": "clinic.local",
            "company": "Clinic",
            "authorized": True,
            "entries": [{
                "item_ref": "ITEM-1",
                "service_display": "CBC",
                "source": "authorized_billing_catalogue",
            }],
        },
    }
    producer = {
        "user": "doctor@example.test",
        "role_code": "DOC",
        "site": "clinic.local",
        "company": "Clinic",
        "assigned_appointment_number": "APT-1",
        "authorized": True,
    }
    recipient = {
        "user": recipient_user,
        "role_code": recipient_role_code,
        "site": "clinic.local",
        "company": "Clinic",
        "authorized": True,
    }
    return produce_handoff(
        source,
        producer,
        recipient,
        current_source_revision=revision,
    )


class ProcedureHandoffStorageTests(unittest.TestCase):
    def test_native_names_round_trip_and_project_without_normalization(self):
        for name in NATIVE_PROCEDURE_NAMES:
            with self.subTest(name=name):
                handoff = produce(*procedure_inputs(name))
                store = BillingHandoffStore(FakeConnection())
                store.create_or_replay(handoff)
                scope = {
                    "site": handoff.site, "company": handoff.company, "authorized": True,
                    "role_code": "CAS", "user": "cashier@example.test",
                }
                persisted = store.read_shared_visit(scope, handoff.appointment_number)
                self.assertEqual(persisted, handoff)
                self.assertEqual(persisted.rows[-2].service_display, name)

    def test_procedure_only_extension_round_trips_exact_shared_rows_without_uom(self):
        source, producer, recipient = procedure_inputs()
        source["sources"] = [row for row in source["sources"] if row["kind"] != "medication"]
        handoff = produce(source, producer, recipient)
        store = BillingHandoffStore(FakeConnection())
        store.create_or_replay(handoff)
        scope = {**recipient, "role_code": "CAS", "user": "cashier@example.test"}
        self.assertEqual(store.read_shared_visit(scope, handoff.appointment_number), handoff)
        canonical = _canonical_payload(handoff)
        rows = [row for row in json.loads(canonical)["rows"] if row["kind"] == "procedure"]
        self.assertEqual(
            [(row["source_ref"], row["item_ref"], row["service_display"]) for row in rows],
            [("SR-2", "ITEM-LAB-A", "ทำแผลที่แขน"), ("SR-3", "ITEM-LAB-A", "Dressing change")],
        )
        self.assertTrue(all("stock_uom" not in row for row in rows))
        for tampered in (
            canonical.replace('"kind":"procedure"', '"kind":"procedure","stock_uom":null', 1),
            canonical.replace('"service_display":"ทำแผลที่แขน"', '"service_display":"CBC"', 1),
            canonical.replace('"kind":"procedure"', '"kind":"lab","kind":"procedure"', 1),
        ):
            with self.subTest(tampered=tampered), self.assertRaises(BillingHandoffStoreUnavailable):
                _decode_handoff(tampered)


class MedicationHandoffStorageTests(unittest.TestCase):
    def test_shared_visit_reads_exact_mixed_snapshot_and_denies_other_company(self):
        mixed = produce(*mixed_inputs())
        store = BillingHandoffStore(FakeConnection())
        store.create_or_replay(mixed)
        scope = {
            "user": "cashier@example.test", "role_code": "CAS", "site": mixed.site,
            "company": mixed.company, "authorized": True,
        }
        self.assertEqual(store.read_shared_visit(scope, mixed.appointment_number), mixed)
        self.assertIsNone(store.read_shared_visit(
            {**scope, "company": "Other Clinic"}, mixed.appointment_number
        ))

    def test_legacy_canonical_bytes_and_fingerprint_are_unchanged(self):
        handoff = make_handoff()
        legacy_payload = (
            '{"appointment_number":"APT-1","company":"Clinic","event_id":"submit-1",'
            '"idempotency_key":"a23b91860f22eb649d8c6816422bc9a9ab33d4c87a3835ce9a1baa13532b88dd",'
            '"payload_fingerprint":"a23f37ecaa96b30b11d63ea5305924302d4a5c0a077087bd3a06f53d984a7117",'
            '"producer_user":"doctor@example.test","recipient_role_code":"CAS",'
            '"recipient_user":"cashier@example.test","rows":[{"billing_status_at_snapshot":"Pending",'
            '"item_ref":"ITEM-1","kind":"lab","quantity":1,"service_display":"CBC",'
            '"source_ref":"SR-1","state":"snapshot"}],"site":"clinic.local",'
            '"source_event":"native_submit","source_revision":"2026-12-11T10:00:00.000000"}'
        )
        self.assertEqual(_canonical_payload(handoff), legacy_payload)
        self.assertEqual(_decode_handoff(legacy_payload), handoff)

    def test_mixed_round_trip_and_canonical_tampering(self):
        mixed = produce(*mixed_inputs())
        canonical = _canonical_payload(mixed)
        self.assertEqual(_decode_handoff(canonical), mixed)
        for tampered in (
            canonical.replace('"stock_uom":"Tablet"', '"stock_uom":"Capsule"', 1),
            canonical.replace(',"stock_uom":"Tablet"', '', 1),
            canonical.replace('"stock_uom":"Tablet"', '"stock_uom":"Capsule","stock_uom":"Tablet"', 1),
            canonical.replace('"kind":"lab"', '"kind":"lab","stock_uom":null', 1),
        ):
            with self.subTest(tampered=tampered), self.assertRaises(BillingHandoffStoreUnavailable):
                _decode_handoff(tampered)

    def test_persisted_mixed_contract_rejects_invalid_rows_even_with_matching_hashes(self):
        source, producer, recipient = mixed_inputs()
        canonical = _canonical_payload(produce(source, producer, recipient))
        for case in (
            "private", "native", "no_consultation", "duplicate_request", "unit",
            "float", "quantity_limit", "state", "status", "missing_item", "missing_display",
            "unsafe_lab_quantity", "non_unit_consultation_quantity",
        ):
            with self.subTest(case=case), self.assertRaises(BillingHandoffStoreUnavailable):
                payload = json.loads(canonical)
                rows = payload["rows"]
                if case == "private":
                    payload.update(recipient_role_code="CAS", recipient_user="cashier@example.test")
                elif case == "native":
                    payload["source_event"] = "native_submit"
                elif case == "no_consultation":
                    del rows[0]
                elif case == "duplicate_request":
                    rows[2]["source_ref"] = rows[3]["source_ref"]
                elif case == "unsafe_lab_quantity":
                    rows[1]["quantity"] = 2**53
                elif case == "non_unit_consultation_quantity":
                    rows[0]["quantity"] = 2
                else:
                    field, value = {
                        "unit": ("stock_uom", "Tablet\ninjection"),
                        "float": ("quantity", 1.0),
                        "quantity_limit": ("quantity", 2**53),
                        "state": ("state", "unknown"),
                        "status": ("billing_status_at_snapshot", "Invoiced"),
                        "missing_item": ("item_ref", None),
                        "missing_display": ("service_display", None),
                    }[case]
                    rows[2][field] = value
                payload["idempotency_key"] = _key(
                    payload["site"], payload["company"], payload["appointment_number"],
                    payload["event_id"], payload["recipient_user"], payload["recipient_role_code"],
                )
                payload["payload_fingerprint"] = _fingerprint(
                    {**source, "event": payload["source_event"]}, producer,
                    tuple(BillingHandoffRow(**row) for row in rows),
                )
                _decode_handoff(json.dumps(payload, sort_keys=True, separators=(",", ":")))


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.rowcount = 0
        self._rows = []

    def execute(self, sql, params):
        connection = self.connection
        normalized = " ".join(sql.split()).upper()
        if normalized.startswith("SAVEPOINT "):
            connection.savepoints[params[0] if params else sql.split()[-1]] = copy.deepcopy(connection.rows)
            return
        if normalized.startswith("ROLLBACK TO SAVEPOINT "):
            name = params[0] if params else sql.split()[-1]
            connection.rows = connection.savepoints[name]
            connection.rollback_to_savepoint += 1
            return
        if normalized.startswith("RELEASE SAVEPOINT "):
            name = params[0] if params else sql.split()[-1]
            connection.savepoints.pop(name, None)
            return
        if normalized.startswith("INSERT INTO `TABCLINIC UI CASHIER BILLING HANDOFF`"):
            if connection.fail_insert:
                connection.fail_insert = False
                raise RuntimeError("simulated insert failure")
            name = params[0]
            if name in connection.rows or any(
                existing[13] == params[13]
                for existing in connection.rows.values()
            ):
                raise connection.IntegrityError(1062, "duplicate")
            row = tuple(params)
            connection.rows[name] = row
            self.rowcount = 1
            if connection.insert_then_raise:
                connection.insert_then_raise = False
                raise RuntimeError("simulated lost insert response")
            return
        if normalized.startswith("SELECT "):
            if normalized.startswith("SELECT NAME FROM `TABCLINIC UI CASHIER BILLING HANDOFF`"):
                selected = [
                    (row[0],)
                    for row in connection.rows.values()
                    if row[2] == params[0]
                    and row[3] == params[1]
                    and row[9] == params[2]
                    and row[10] == "CAS_SHARED"
                ]
                selected.sort(key=lambda item: (
                    connection.rows[item[0]][4], item[0]
                ))
                self._rows = selected[:51]
                self.rowcount = len(self._rows)
                return
            if normalized.startswith(
                "SELECT NAME, SITE, COMPANY, APPOINTMENT_NUMBER, RECIPIENT_USER, RECIPIENT_ROLE_CODE"
            ):
                selected = []
                for row in connection.rows.values():
                    if (
                        row[2] == params[0]
                        and row[4] == params[1]
                        and row[9] == params[2]
                    ):
                        selected.append((row[0], row[2], row[3], row[4], row[9], row[10]))
                self._rows = selected[:2]
                self.rowcount = len(self._rows)
                return
            if "WHERE BINDING_KEY = BINARY %S" in normalized:
                self._rows = [
                    row[:14]
                    for row in connection.rows.values()
                    if row[13] == params[0]
                ][:2]
                self.rowcount = len(self._rows)
                return
            if normalized.endswith(
                "WHERE SITE = BINARY %S AND COMPANY = BINARY %S "
                "AND APPOINTMENT_NUMBER = BINARY %S AND RECIPIENT_USER = BINARY %S "
                "AND RECIPIENT_ROLE_CODE = BINARY 'CAS_SHARED' LIMIT 2"
            ):
                site, company, appointment, recipient = params
                self._rows = [
                    row[:14]
                    for row in connection.rows.values()
                    if row[2:5] == (site, company, appointment)
                    and row[9:11] == (recipient, "CAS_SHARED")
                ][:2]
                self.rowcount = len(self._rows)
                return
            name = params[0]
            row = connection.rows.get(name)
            if len(params) == 5 and row is not None:
                row = row if (
                    row[2] == params[1]
                    and row[3] == params[2]
                    and row[4] == params[3]
                    and row[9] == params[4]
                ) else None
            if row is not None and all(
                value is None or row[index] == value
                for index, value in connection.filter_indexes.items()
            ):
                self._rows = [row[:14]]
                self.rowcount = 1
            return
        raise AssertionError(f"unexpected SQL: {sql}")

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConnection:
    class IntegrityError(Exception):
        pass

    def __init__(self):
        self.rows = {}
        self.savepoints = {}
        self.rollback_to_savepoint = 0
        self.fail_insert = False
        self.insert_then_raise = False
        self.filter_indexes = {}

    def cursor(self):
        return FakeCursor(self)


class BillingHandoffSchemaTests(unittest.TestCase):
    def test_doctype_is_private_unsearchable_and_only_billing_fields_are_stored(self):
        schema = json.loads(DOCTYPE_JSON.read_text(encoding="utf-8"))
        # An empty permission list restored System Manager access on reload.
        self.assertEqual(len(schema["permissions"]), 1)
        permission = schema["permissions"][0]
        self.assertEqual(permission["role"], "Clinic UI Handoff Internal")
        self.assertEqual(permission["select"], 1)
        self.assertEqual({key for key, value in permission.items() if value}, {"role", "select"})
        self.assertEqual(schema["module"], "Clinic UI")
        self.assertEqual(schema["engine"], "InnoDB")
        self.assertEqual(schema["naming_rule"], "By fieldname")
        self.assertEqual(schema["autoname"], "field:idempotency_key")
        self.assertEqual(schema["index_web_pages_for_search"], 0)
        self.assertEqual(schema["allow_import"], 0)
        self.assertEqual(schema["allow_rename"], 0)
        field_names = {field["fieldname"] for field in schema["fields"]}
        self.assertTrue({
            "site", "company", "appointment_number", "source_revision",
            "event_id", "source_event", "producer_user", "recipient_user",
            "recipient_role_code", "idempotency_key", "payload_fingerprint",
            "payload_json", "binding_key",
        }.issubset(field_names))
        self.assertEqual(
            next(field for field in schema["fields"] if field["fieldname"] == "binding_key")["unique"],
            1,
        )
        self.assertFalse({
            "clinical_note", "diagnosis", "lab_result", "image", "email",
            "amount", "grand_total",
        } & field_names)


class BillingHandoffStoreTests(unittest.TestCase):
    def setUp(self):
        self.connection = FakeConnection()
        self.store = BillingHandoffStore(self.connection)
        self.handoff = make_handoff()

    def test_create_persists_exact_private_snapshot_and_does_not_commit(self):
        result = self.store.create_or_replay(self.handoff)
        self.assertEqual(result.outcome, "created")
        self.assertEqual(len(self.connection.rows), 1)
        self.assertEqual(self.connection.commit_calls if hasattr(self.connection, "commit_calls") else 0, 0)
        stored = next(iter(self.connection.rows.values()))
        payload = json.loads(stored[12])
        self.assertEqual(payload["source_revision"], self.handoff.source_revision)
        self.assertNotIn("clinical_note", stored[12])
        self.assertNotIn("patient@example", stored[12])

    def test_duplicate_insert_re_reads_same_handoff_without_overwrite(self):
        first = self.store.create_or_replay(self.handoff)
        second = self.store.create_or_replay(self.handoff)
        self.assertEqual(first.outcome, "created")
        self.assertEqual(second.outcome, "replayed")
        self.assertEqual(len(self.connection.rows), 1)
        self.assertEqual(second.handoff, first.handoff)

    def test_conflicting_source_revision_never_overwrites_existing_row(self):
        self.store.create_or_replay(self.handoff)
        conflict = make_handoff("new-source-revision")
        before = copy.deepcopy(self.connection.rows)
        with self.assertRaises(BillingHandoffConflict):
            self.store.create_or_replay(conflict)
        self.assertEqual(self.connection.rows, before)

    def test_rejects_handcrafted_contract_with_forged_binding_digest(self):
        forged = replace(self.handoff, idempotency_key="0" * 64)
        with self.assertRaises(BillingHandoffStoreUnavailable):
            self.store.create_or_replay(forged)
        self.assertEqual(self.connection.rows, {})

    def test_failure_rolls_back_only_adapter_savepoint(self):
        self.connection.fail_insert = True
        with self.assertRaises(BillingHandoffStoreUnavailable):
            self.store.create_or_replay(self.handoff)
        self.assertEqual(self.connection.rows, {})
        self.assertEqual(self.connection.rollback_to_savepoint, 1)

    def test_uncertain_insert_response_re_reads_and_returns_same_result(self):
        self.connection.insert_then_raise = True
        result = self.store.create_or_replay(self.handoff)
        self.assertEqual(result.outcome, "replayed")
        self.assertEqual(len(self.connection.rows), 1)

    def test_unique_key_race_re_reads_winner_and_never_creates_second_row(self):
        self.store.create_or_replay(self.handoff)
        contender = BillingHandoffStore(self.connection).create_or_replay(self.handoff)
        self.assertEqual(contender.outcome, "replayed")
        self.assertEqual(len(self.connection.rows), 1)

    def test_exact_recipient_read_returns_only_sanitized_snapshot(self):
        self.store.create_or_replay(self.handoff)
        recipient = {
            "user": "cashier@example.test",
            "role_code": "CAS",
            "site": "clinic.local",
            "company": "Clinic",
            "authorized": True,
        }
        projection = self.store.read_for_recipient(
            self.handoff.idempotency_key, "APT-1", recipient
        )
        self.assertEqual(projection, cashier_projection(self.handoff, recipient))
        self.assertNotIn("source_ref", repr(projection))
        self.assertNotIn("item_ref", repr(projection))
        self.assertNotIn("idempotency_key", projection)

    def test_wrong_recipient_or_binding_gets_no_payload(self):
        self.store.create_or_replay(self.handoff)
        recipient = {
            "user": "other-cashier@example.test",
            "role_code": "CAS",
            "site": "clinic.local",
            "company": "Clinic",
            "authorized": True,
        }
        self.assertIsNone(
            self.store.read_for_recipient(
                self.handoff.idempotency_key, "APT-1", recipient
            )
        )

    def test_cashier_resolves_exact_human_visit_without_internal_key(self):
        self.store.create_or_replay(self.handoff)
        handoff = self.store.read_unique_visit_handoff(
            "clinic.local", "APT-1", "cashier@example.test"
        )
        self.assertEqual(handoff, self.handoff)

    def test_new_revision_cannot_create_an_ambiguous_snapshot_for_same_recipient(self):
        self.store.create_or_replay(self.handoff)
        second = make_handoff(
            "2026-12-12T10:00:00.000000", event_id="submit-2"
        )
        with self.assertRaises(BillingHandoffConflict):
            self.store.create_or_replay(second)
        self.assertEqual(len(self.connection.rows), 1)
        self.assertEqual(
            self.store.read_unique_visit_handoff(
                "clinic.local", "APT-1", "cashier@example.test"
            ),
            self.handoff,
        )

    def test_shared_queue_discriminator_isolated_from_same_string_private_recipient(self):
        private = make_handoff(recipient_user="Clinic")
        shared = make_handoff(
            recipient_user="Clinic", recipient_role_code="CAS_SHARED"
        )
        self.store.create_or_replay(private)
        self.store.create_or_replay(shared)
        rows, truncated = self.store.read_shared_queue({
            "user": "cashier@example.test",
            "role_code": "CAS",
            "site": "clinic.local",
            "company": "Clinic",
            "authorized": True,
        })
        self.assertFalse(truncated)
        self.assertEqual(rows, (shared,))
        self.assertNotEqual(private.idempotency_key, shared.idempotency_key)


if __name__ == "__main__":
    unittest.main()

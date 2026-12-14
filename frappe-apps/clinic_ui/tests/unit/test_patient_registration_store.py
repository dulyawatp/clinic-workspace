"""Fake DB-API proof for the private registration store."""

import hashlib
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock


class DriverIntegrityError(Exception):
    """Test double for the connection's integrity exception class."""


class RegistrationStoreTests(unittest.TestCase):
    def setUp(self):
        from clinic_ui.runtime import patient_registration_store as store

        self.api = store
        self.cursor = Mock(spec=["execute", "fetchall", "close", "rowcount"])
        self.cursor.rowcount = 1
        self.connection = Mock(spec=["cursor", "IntegrityError"])
        self.connection.cursor.return_value = self.cursor
        self.connection.IntegrityError = DriverIntegrityError
        self.store = store.RegistrationStore(self.connection)
        self.scope = ("clinic.example", "rec@example.test", "create", "op-0123456789abcdef", "a" * 64)
        self.bound = store.RegistrationOperation(*self.scope)
        self.creation = datetime(2026, 12, 3, 11, 12, 13, 123456)
        self.modified = self.creation.replace(microsecond=654321)
        self.identity = ("PAT-native", self.creation, self.modified)
        self.receipt = store.RegistrationReceipt(*self.identity)

    def execution(self):
        self.connection.cursor.assert_called_once_with()
        self.cursor.close.assert_called_once_with()
        self.cursor.execute.assert_called_once()
        sql, params = self.cursor.execute.call_args.args
        self.assertEqual(sql.count("%s"), len(params))
        for secret in (self.scope[1], self.scope[3], self.scope[4], self.identity[0]):
            self.assertNotIn(secret, sql)
        return " ".join(sql.split()), params

    def test_claim_inserts_only_pending_and_exactly_one_row_is_success(self):
        self.assertIs(self.store.claim_pending(self.bound), True)
        sql, params = self.execution()
        self.assertTrue(sql.startswith("INSERT INTO clinic_ui_operation "))
        self.assertNotIn("IGNORE", sql)
        self.assertNotIn("ON DUPLICATE", sql)
        self.assertNotIn("native_patient_id", sql)
        self.assertEqual(params, self.scope)
        self.cursor.fetchall.assert_not_called()
        for count in (0, 2, True, -1):
            with self.subTest(count=count):
                self.cursor.rowcount = count
                self.assertIs(self.store.claim_pending(self.bound), False)

    def test_production_variant_targets_only_dedicated_table_and_preserves_receipt_precision(self):
        variant = getattr(self.api, "ProductionRegistrationStore", None)
        self.assertIsNotNone(variant, "dedicated store variant missing")
        store = variant(self.connection)
        pending = (*self.scope, "pending", None, None, None)
        self.cursor.fetchall.return_value = (pending,)
        self.assertEqual(store.lookup_key(self.bound), "same")
        self.assertTrue(store.claim_pending(self.bound))
        self.assertTrue(store.lock_pending(self.bound))
        self.assertTrue(store.stage_receipt(self.bound, self.receipt))
        self.assertEqual(self.cursor.execute.call_args.args[1], (*self.identity, *self.scope))
        self.cursor.fetchall.return_value = ((*self.scope, "committed", *self.identity),)
        self.assertEqual(store.read_receipt(self.bound), self.receipt)
        self.assertEqual(store.read_status_receipt(
            site=self.scope[0], actor=self.scope[1], operation_key=self.scope[3]
        ), self.receipt)
        self.cursor.execute.side_effect = RuntimeError("no such table")
        self.assertFalse(store.schema_ready())
        self.cursor.execute.side_effect = DriverIntegrityError(1062, "duplicate")
        with self.assertRaises(self.api.RegistrationStoreUnavailable):
            store.claim_pending(self.bound)
        self.assertEqual(len(self.cursor.execute.call_args_list), 9)
        for call in self.cursor.execute.call_args_list:
            sql = call.args[0]
            self.assertIn("clinic_ui_patient_registration_operation", sql)
            self.assertNotIn("clinic_ui_operation", sql)

    def test_requires_the_approved_receipt_schema_readback_before_enablement(self):
        ddl = "CREATE TABLE `clinic_ui_operation` (`site` varchar(140)) ENGINE=InnoDB"
        expected = hashlib.sha256(ddl.encode()).hexdigest()
        self.cursor.fetchall.return_value = (("clinic_ui_operation", ddl),)
        self.assertIs(self.store.schema_ready(expected), True)
        self.cursor.execute.assert_called_once_with("SHOW CREATE TABLE `clinic_ui_operation`", ())
        self.cursor.close.assert_called_once_with()
        for rows in (
            (),
            (("wrong_operation", ddl),),
            (("clinic_ui_operation", ddl + " ROW_FORMAT=COMPACT"),),
            (("clinic_ui_operation", ddl), ("clinic_ui_operation", ddl)),
        ):
            with self.subTest(rows=rows):
                self.cursor.fetchall.return_value = rows
                self.assertIs(self.store.schema_ready(expected), False)
        self.connection.reset_mock()
        self.assertIs(self.store.schema_ready("not-approved"), False)
        self.connection.cursor.assert_not_called()

    def test_lock_requires_exact_pending_scope_digest_and_empty_identity(self):
        valid = (*self.scope, "pending", None, None, None)
        self.cursor.fetchall.return_value = (valid,)
        self.assertIs(self.store.lock_pending(self.bound), True)
        sql, params = self.execution()
        self.assertTrue(sql.endswith("FOR UPDATE"))
        self.assertEqual(params, self.scope)
        for rows, count in (
            ((), 0), ((valid, valid), 2), ((valid,), True), ((valid[:-1],), 1),
            ((("clinic.example ", *valid[1:]),), 1),
            (((*valid[:4], "b" * 64, *valid[5:]),), 1),
            (((*valid[:5], "committed", *self.identity),), 1),
            (((*valid[:6], self.identity[0], None, None),), 1),
        ):
            with self.subTest(rows=rows, count=count):
                self.cursor.fetchall.return_value = rows
                self.cursor.rowcount = count
                self.assertIs(self.store.lock_pending(self.bound), False)

    def test_stage_updates_only_exact_pending_claim_with_three_receipt_fields(self):
        self.assertIs(self.store.stage_receipt(self.bound, self.receipt), True)
        sql, params = self.execution()
        self.assertTrue(sql.startswith("UPDATE clinic_ui_operation SET "))
        self.assertIn("state = 'committed'", sql)
        self.assertIn("state = BINARY 'pending'", sql)
        for field in ("native_patient_id", "patient_creation", "receipt_modified"):
            self.assertIn(f"{field} = %s", sql)
            self.assertIn(f"{field} IS NULL", sql)
        for field in ("site", "actor", "kind", "operation_key", "payload_digest"):
            self.assertIn(f"{field} = BINARY %s", sql)
        self.assertEqual(params, (*self.identity, *self.scope))
        self.cursor.fetchall.assert_not_called()
        self.cursor.rowcount = 2
        self.assertIs(self.store.stage_receipt(self.bound, self.receipt), False)

    def test_create_replay_reads_only_digest_bound_committed_receipt_with_full_precision(self):
        valid = (*self.scope, "committed", *self.identity)
        self.cursor.fetchall.return_value = [valid]
        self.assertEqual(self.store.read_receipt(self.bound), self.receipt)
        sql, params = self.execution()
        self.assertNotIn("FOR UPDATE", sql)
        self.assertEqual(params, self.scope)
        for row in (
            (*self.scope, "pending", None, None, None),
            (self.scope[0], "other@example.test", *valid[2:]),
            (*valid[:4], "b" * 64, *valid[5:]),
            (*valid[:-2], self.creation.isoformat(), self.modified),
            (*valid[:-1], self.modified.replace(tzinfo=timezone.utc)),
        ):
            with self.subTest(row=row):
                self.cursor.fetchall.return_value = [row]
                self.assertIsNone(self.store.read_receipt(self.bound))

    def test_lookup_key_classifies_only_exact_read_evidence_without_writing(self):
        pending = (*self.scope, "pending", None, None, None)
        committed = (*self.scope[:4], "b" * 64, "committed", *self.identity)
        for count, rows, expected in (
            (0, (), "new"),
            (1, (pending,), "same"),
            (1, (committed,), "conflict"),
            (1, (("other.example", *pending[1:]),), "unknown"),
            (1, ((*pending[:4], "invalid", *pending[5:]),), "unknown"),
            (1, ((*pending[:5], "committed", None, None, None),), "unknown"),
            (2, (pending, pending), "unknown"),
            (1, (), "unknown"),
            (False, (), "unknown"),
        ):
            with self.subTest(count=count, expected=expected):
                self.cursor.rowcount = count
                self.cursor.fetchall.return_value = rows
                self.cursor.reset_mock()
                self.connection.reset_mock()
                self.assertEqual(self.store.lookup_key(self.bound), expected)
                sql, params = self.execution()
                self.assertTrue(sql.startswith("SELECT "))
                self.assertNotIn("FOR UPDATE", sql)
                self.assertEqual(params, self.scope[:4])

    def read_status_receipt(self, **overrides):
        inputs = {"site": self.scope[0], "actor": self.scope[1], "operation_key": self.scope[3]}
        return self.store.read_status_receipt(**(inputs | overrides))

    def test_status_reads_committed_receipt_without_digest_or_write(self):
        self.cursor.fetchall.return_value = [(*self.scope[:4], "b" * 64, "committed", *self.identity)]

        receipt = self.read_status_receipt()

        self.assertEqual(receipt, self.receipt)
        self.assertFalse(hasattr(receipt, "digest"))
        sql, params = self.execution()
        self.assertTrue(sql.startswith("SELECT "))
        self.assertNotIn("FOR UPDATE", sql)
        self.assertNotIn("payload_digest", sql.split(" WHERE ", 1)[1])
        self.assertEqual(params, self.scope[:4])
        self.cursor.fetchall.assert_called_once_with()

    def test_status_refuses_missing_malformed_or_nonmatching_rows(self):
        valid = (*self.scope, "committed", *self.identity)
        for rows in (
            [],
            [valid, valid],
            [valid[:-1]],
            [("other.example", *valid[1:])],
            [(valid[0], "other@example.test", *valid[2:])],
            [(*valid[:2], "update", *valid[3:])],
            [(*valid[:3], "op-0123456789abcdeg", *valid[4:])],
            [(*valid[:4], "malformed", *valid[5:])],
            [(*self.scope, "pending", None, None, None)],
            [(*valid[:-1], self.modified.replace(tzinfo=timezone.utc))],
        ):
            with self.subTest(rows=rows):
                self.cursor.fetchall.return_value = rows
                self.cursor.rowcount = len(rows)
                self.cursor.reset_mock()
                self.assertIsNone(self.read_status_receipt())
                self.cursor.execute.assert_called_once()
                self.cursor.close.assert_called_once()

    def test_status_rejects_invalid_scope_before_opening_cursor(self):
        for overrides in (
            {"site": "clinic.example "},
            {"actor": ""},
            {"operation_key": "clinic-ui-reserved-key"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(self.api.RegistrationStoreUnavailable):
                self.read_status_receipt(**overrides)
        self.connection.cursor.assert_not_called()

    def test_invalid_scope_or_identity_never_opens_cursor(self):
        invalid = (
            ("clinic.example ", *self.scope[1:]),
            (self.scope[0], "", *self.scope[2:]),
            (*self.scope[:2], "update", *self.scope[3:]),
            (*self.scope[:3], "bad key", self.scope[4]),
            (*self.scope[:4], "A" * 64),
        )
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(self.api.RegistrationStoreUnavailable):
                self.store.claim_pending(self.api.RegistrationOperation(*values))
        for identity in (
            ("", *self.identity[1:]),
            (self.identity[0], self.creation.replace(tzinfo=timezone.utc), self.modified),
            (*self.identity[:2], self.modified.isoformat()),
        ):
            with self.subTest(identity=identity), self.assertRaises(self.api.RegistrationStoreUnavailable):
                self.store.stage_receipt(self.bound, self.api.RegistrationReceipt(*identity))
        self.connection.cursor.assert_not_called()

    def test_reserved_operation_key_rejected_without_opening_cursor(self):
        bound = (*self.scope[:3], "clinic-ui-reserved-key", self.scope[4])
        with self.assertRaises(self.api.RegistrationStoreUnavailable):
            self.store.claim_pending(self.api.RegistrationOperation(*bound))
        self.connection.cursor.assert_not_called()

    def test_mutable_or_unvalidated_scope_cannot_bypass_bound_validation(self):
        forged = Mock()
        forged._params.return_value = self.scope
        for invoke in (
            self.store.claim_pending,
            self.store.lock_pending,
            lambda bound: self.store.stage_receipt(bound, self.receipt),
            self.store.read_receipt,
        ):
            with self.subTest(invoke=invoke), self.assertRaises(self.api.RegistrationStoreUnavailable):
                invoke(forged)
        self.connection.cursor.assert_not_called()

    def test_driver_error_is_generic_closes_cursor_and_never_retries(self):
        self.cursor.execute.side_effect = RuntimeError(1062, "private operation key")
        with self.assertRaisesRegex(self.api.RegistrationStoreUnavailable, "^registration store unavailable$") as denied:
            self.store.claim_pending(self.bound)
        self.assertTrue(denied.exception.__suppress_context__)
        self.execution()

    def test_trusted_duplicate_requires_exact_current_scope_before_conflict(self):
        from clinic_ui.runtime.patient_registration_dispatch import CLAIM_CONFLICT

        for scope, digest, expected in (
            (self.scope[:4], "b" * 64, CLAIM_CONFLICT),
            (self.scope[:4], self.scope[4], False),
            ((self.scope[0], self.scope[1] + " ", *self.scope[2:4]), "b" * 64, False),
            (None, "b" * 64, False),
        ):
            with self.subTest(scope=scope, digest=digest):
                self.setUp()
                self.cursor.execute.side_effect = DriverIntegrityError(1062, "private driver data")
                current = Mock(spec=["execute", "fetchall", "close", "rowcount"])
                current.fetchall.return_value = (
                    () if scope is None else ((*scope, digest, "pending", None, None, None),)
                )
                current.rowcount = len(current.fetchall.return_value)
                self.connection.cursor.side_effect = (self.cursor, current)
                self.assertIs(self.store.claim_pending(self.bound), expected)
                self.assertEqual(self.connection.cursor.call_count, 2)
                self.cursor.execute.assert_called_once()
                self.cursor.close.assert_called_once()
                current.close.assert_called_once()
                current.execute.assert_called_once()
                sql, params = current.execute.call_args.args
                self.assertTrue(sql.endswith("FOR UPDATE"))
                self.assertEqual(params, self.scope[:4])

    def test_driver_integrity_error_with_wrong_code_stays_generic(self):
        for code in ("1062", 1061, 1062.0):
            with self.subTest(code=code):
                self.setUp()
                self.cursor.execute.side_effect = DriverIntegrityError(code)
                with self.assertRaises(self.api.RegistrationStoreUnavailable):
                    self.store.claim_pending(self.bound)
                self.execution()

    def test_cursor_open_fetch_and_close_failures_are_generic(self):
        for failure in ("cursor", "fetchall", "close"):
            with self.subTest(failure=failure):
                self.setUp()
                self.cursor.fetchall.return_value = [(*self.scope, "committed", *self.identity)]
                target = self.connection if failure == "cursor" else self.cursor
                getattr(target, failure).side_effect = RuntimeError("private driver data")
                with self.assertRaisesRegex(self.api.RegistrationStoreUnavailable, "^registration store unavailable$"):
                    self.store.read_receipt(self.bound)
                self.connection.cursor.assert_called_once_with()
                if failure != "cursor":
                    self.cursor.close.assert_called_once_with()

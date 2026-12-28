import unittest
import sys
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch
from clinic_ui.core import patient_registration_schema
from clinic_ui.core.patient_write import operation_digest, validate_registration_create

from clinic_ui.runtime.patient_registration_service import RegistrationContext
from clinic_ui.endpoints import patient_registration_gate as gate
from clinic_ui.runtime import patient_registration_port as port_module
from clinic_ui.runtime.patient_registration_dispatch import (
    CLAIM_CONFLICT, UnsafeRegistrationTransaction, dispatch_registration,
)
from clinic_ui.runtime.patient_registration_store import (
    ProductionRegistrationStore, RegistrationOperation, RegistrationReceipt, RegistrationStore,
)
from clinic_ui.runtime.patient_registration_port import NativePatientRegistrationPort

PORT = "clinic_ui.runtime.patient_registration_port"

class RegistrationPortTests(unittest.TestCase):
    def setUp(self):
        self.connection = SimpleNamespace(transaction_writes=0)
        self.frappe = SimpleNamespace(session=SimpleNamespace(user="reception", sid="sid"), db=SimpleNamespace(_conn=self.connection, transaction_writes=0))
        self.gateway = SimpleNamespace(frappe=self.frappe, site="clinic.test", native_patient_can_create=Mock(return_value=True), prepare_native_patient_registration=Mock(return_value=object()), insert_native_patient_registration=Mock(return_value=("PAT-1", datetime(2026, 1, 2, 3, 4, 5))))
        self.context = RegistrationContext("clinic.test", "reception", "sid", b"x" * 32, True, True, True, True)
        self.bound = RegistrationOperation("clinic.test", "reception", "create", "operation-123456", "a" * 64)
        self.store = Mock()
        self.store._connection = self.connection
        self.store.stage_receipt.return_value = True
        self.ready = Mock(return_value=True)
        self.auth = Mock(return_value=True)
        self.settings = Mock(return_value=True)
        self.store.claim_pending.return_value = True
        self.port = NativePatientRegistrationPort(self.gateway, self.context, store=self.store, preflight_ready=self.ready, authorize_tx_b=self.auth, settings_guard=self.settings, operation=self.bound)

    def test_claim_commit_requires_clean_tx_and_exact_commit(self):
        self.store.claim_pending.return_value = True
        self.assertIs(self.port.claim_pending(self.bound), True)
        self.store.claim_pending.assert_called_once_with(self.bound)
        with patch("clinic_ui.runtime.patient_registration_port.commit_transaction", return_value=True) as commit:
            self.assertIs(self.port.commit_claim(self.bound), True)
        commit.assert_called_once_with(self.frappe.db, quiescent=True)

    def test_claim_refuses_prior_frappe_writes(self):
        self.frappe.db.transaction_writes = 1
        self.assertIs(self.port.claim_pending(self.bound), False)
        self.store.claim_pending.assert_not_called()

    def test_stage_prepares_inserts_once_verifies_and_stages_private_receipt(self):
        fields = {"first_name": "Ada", "last_name": None, "nickname": None, "sex": "Female", "dob": None, "mobile": "0812345678", "email": None}
        payload = {"fields": fields}
        doc = self.gateway.prepare_native_patient_registration.return_value
        receipt = RegistrationReceipt("PAT-1", datetime(2026, 1, 2, 3, 4, 5), datetime(2026, 1, 2, 3, 4, 6))
        before = object()
        with (
            patch(f"{PORT}.capture_registration_witness", return_value=before),
            patch(f"{PORT}.matches_registration_witness", return_value=True) as matches,
            patch(f"{PORT}.registration_clock", return_value=datetime(2026, 1, 2, 3, 4, 4)) as clock,
            patch(f"{PORT}.verify_registration_effects", return_value=receipt) as verify,
            patch(f"{PORT}.commit_registration_write", return_value=True) as commit,
        ):
            self.assertIs(self.port.stage_write_and_receipt(self.bound, payload, self.context), True)
            self.assertIs(self.port.commit_write(self.bound), True)
            self.assertIs(self.port.commit_write(self.bound), False)
        self.gateway.prepare_native_patient_registration.assert_called_once_with(fields)
        self.gateway.insert_native_patient_registration.assert_called_once_with(doc)
        clock.assert_called_once_with(self.frappe)
        verify.assert_called_once_with(self.gateway, actor="reception", native_patient_id="PAT-1", inserted_creation=datetime(2026, 1, 2, 3, 4, 5), fields=fields, tx_started_at=datetime(2026, 1, 2, 3, 4, 4), allow_uat_customer=True)
        matches.assert_called_once_with(self.connection, before, "PAT-1", email_present=False)
        self.settings.assert_called_once_with(self.bound, self.context)
        self.store.stage_receipt.assert_called_once_with(self.bound, receipt)
        commit.assert_called_once_with(self.frappe)

    def test_unavailable_witness_refuses_before_native_insert(self):
        creation = datetime(2026, 1, 2, 3, 4, 5)
        with (
            patch(f"{PORT}.capture_registration_witness", return_value=None),
            patch(f"{PORT}.registration_clock", return_value=creation),
            patch(f"{PORT}.verify_registration_effects", return_value=RegistrationReceipt("PAT-1", creation, creation)),
        ):
            self.assertIs(self.port.stage_write_and_receipt(self.bound, {"fields": {}}, self.context), False)
        self.gateway.insert_native_patient_registration.assert_not_called()
        self.store.stage_receipt.assert_not_called()

    def test_witness_mismatch_refuses_receipt_after_a_verified_linked_shape(self):
        creation = datetime(2026, 1, 2, 3, 4, 5)
        receipt = RegistrationReceipt("PAT-1", creation, creation)
        fields = {"email": "synthetic@example.invalid"}
        before = object()
        with (
            patch(f"{PORT}.capture_registration_witness", return_value=before),
            patch(f"{PORT}.matches_registration_witness", return_value=False) as matches,
            patch(f"{PORT}.registration_clock", return_value=creation),
            patch(f"{PORT}.verify_registration_effects", return_value=receipt),
        ):
            self.assertIs(self.port.stage_write_and_receipt(self.bound, {"fields": fields}, self.context), False)
        self.gateway.insert_native_patient_registration.assert_called_once()
        matches.assert_called_once_with(self.connection, before, "PAT-1", email_present=True)
        self.store.stage_receipt.assert_not_called()

    def test_commit_write_requires_verified_staging(self):
        with patch(f"{PORT}.commit_transaction", return_value=True) as commit:
            self.assertIs(self.port.commit_write(self.bound), False)
        commit.assert_not_called()

    def test_setting_drift_after_native_hooks_refuses_the_receipt(self):
        creation = datetime(2026, 1, 2, 3, 4, 5)
        receipt = RegistrationReceipt("PAT-1", creation, creation)
        self.settings.return_value = False
        with (
            patch(f"{PORT}.capture_registration_witness", return_value=object()),
            patch(f"{PORT}.matches_registration_witness", return_value=True),
            patch(f"{PORT}.registration_clock", return_value=creation),
            patch(f"{PORT}.verify_registration_effects", return_value=receipt),
        ):
            self.assertIs(self.port.stage_write_and_receipt(self.bound, {"fields": {"email": None}}, self.context), False)
        self.gateway.insert_native_patient_registration.assert_called_once()
        self.store.stage_receipt.assert_not_called()

    def test_status_port_cannot_dispatch_or_commit(self):
        port = NativePatientRegistrationPort(self.gateway, self.context, store=self.store, preflight_ready=self.ready, authorize_tx_b=self.auth, settings_guard=self.settings, operation=None)
        self.assertIs(port.claim_pending(self.bound), False)
        self.assertIs(port.stage_write_and_receipt(self.bound, {"fields": {}}, self.context), False)
        self.gateway.prepare_native_patient_registration.assert_not_called()

    def test_context_owner_mode_cannot_be_replaced(self):
        changed = RegistrationContext("clinic.test", "reception", "sid", b"x" * 32, True, True, True, False)
        self.assertIs(self.port.reauthorize(self.bound, changed), False)
        self.auth.assert_not_called()


class OrdinaryRegistrationPortTests(unittest.TestCase):
    def setUp(self):
        class Driver:
            thread_id = Mock(return_value=42)

        class Database:
            transaction_writes = 0

        self.connection = Driver()
        self.db = Database()
        self.db._conn = self.connection
        self.enterContext(patch.dict(sys.modules, {
            "MySQLdb.connections": SimpleNamespace(Connection=Driver),
            "frappe.database.mariadb.mysqlclient": SimpleNamespace(MariaDBDatabase=Database),
        }))
        self.frappe = SimpleNamespace(
            session=SimpleNamespace(user="reception", sid="sid"),
            local=SimpleNamespace(db=self.db),
            db=object(),  # Neither native adapter identity nor driver comes from the proxy.
        )
        self.gateway = SimpleNamespace(frappe=self.frappe, site="clinic.test")
        self.context = RegistrationContext("clinic.test", "reception", "sid", b"x" * 32, True, True, True)
        self.bound = RegistrationOperation("clinic.test", "reception", "create", "operation-123456", "a" * 64)
        self.store = ProductionRegistrationStore(self.connection)
        self.store.claim_pending = Mock(return_value=True)
        self.store.lock_pending = Mock(return_value=True)
        self.store.schema_ready = Mock(return_value=True)
        self.store.stage_receipt = Mock()
        self.ready = Mock(return_value=True)
        self.settings = Mock(return_value=True)
        self.auth = self.enterContext(patch.object(
            gate, "reauthorize_enrolled_registration_create", create=True, return_value=True,
        ))
        self.commit = self.enterContext(patch(f"{PORT}.commit_transaction", return_value=True))
        self.cleanup = self.enterContext(patch(f"{PORT}.rollback_transaction", return_value=True))

    def new_request_database(self):
        self.db = type(self.db)()
        self.db._conn = self.connection
        self.frappe.local.db = self.db

    def make_port(self, **kwargs):
        port_type = getattr(port_module, "OrdinaryPatientRegistrationPort", None)
        self.assertIsNotNone(port_type, "ordinary registration port is missing")
        binding = gate.OrdinaryRegistrationBinding(
            self.context, self.bound,
        )
        options = dict(binding=binding, store=self.store, preflight_ready=self.ready,
                       settings_guard=self.settings, csrf_token="csrf")
        self.binding = binding
        return port_type(self.gateway, **(options | kwargs))

    def claimed_and_committed(self, port):
        self.assertIs(port.claim_pending(self.bound), True)
        self.assertIs(port.commit_claim(self.bound), True)

    def _dispatch(self, port, *, evidence_check=None):
        return dispatch_registration(self.bound, SimpleNamespace(
            claim_pending=port.claim_pending, commit_claim=port.commit_claim,
            lock_pending=port.lock_pending, rollback=port.rollback,
            reauthorize=lambda bound: port.reauthorize(bound, self.context),
            recheck_settings=lambda bound: port.recheck_settings(bound, self.context),
            recheck_duplicates=lambda bound: port.recheck_duplicates(bound, evidence_check),
            stage_write_and_receipt=lambda bound: port.stage_write_and_receipt(bound, {}, self.context),
            commit_write=port.commit_write,
        ))

    def test_exact_winner_without_evidence_callback_cleans_up_before_stage(self):
        port = self.make_port()
        order = Mock()
        for name, callback in (
            ("claim", self.store.claim_pending), ("commit", self.commit),
            ("lock", self.store.lock_pending), ("authorize", self.auth),
            ("schema", self.store.schema_ready),
            ("settings", self.settings), ("cleanup", self.cleanup),
        ):
            order.attach_mock(callback, name)
        self.assertEqual(self._dispatch(port), "status_only")
        call = unittest.mock.call
        self.assertEqual(order.mock_calls, [
            call.claim(self.bound), call.commit(self.db, quiescent=True),
            call.lock(self.bound), call.authorize(self.gateway, self.binding, self.bound, "csrf"),
            call.schema(), call.settings(self.bound, self.context), call.cleanup(self.db),
        ])
        self.store.stage_receipt.assert_not_called()
        self.assertIs(port.commit_write(self.bound), False)
        self.assertIs(port.claim_pending(self.bound), False)

    def test_ordinary_registration_route_repair_rejects_late_schema_drift(self):
        del self.store.schema_ready
        table = "clinic_ui_patient_registration_operation"
        self.store._execute = Mock(side_effect=[
            (1, [(table, patient_registration_schema.CREATE_DDL)]),
            (1, [(table, "unreviewed definition")]),
        ])
        self.ready.side_effect = lambda _context: self.store.schema_ready()
        port = self.make_port()
        order = Mock()
        for name, callback in (
            ("claim", self.store.claim_pending), ("commit", self.commit),
            ("lock", self.store.lock_pending), ("authorize", self.auth),
            ("ddl", self.store._execute), ("cleanup", self.cleanup),
        ):
            order.attach_mock(callback, name)
        evidence = Mock(return_value=True)
        with patch.object(port, "stage_write_and_receipt", wraps=port.stage_write_and_receipt) as stage:
            self.assertEqual(self._dispatch(port, evidence_check=evidence), "status_only")
        call = unittest.mock.call
        self.assertEqual(order.mock_calls, [
            call.claim(self.bound), call.commit(self.db, quiescent=True),
            call.lock(self.bound), call.authorize(self.gateway, self.binding, self.bound, "csrf"),
            call.ddl(f"SHOW CREATE TABLE `{table}`", (), read=True), call.cleanup(self.db),
        ])
        self.assertEqual(self.store._execute.call_count, 2)
        evidence.assert_not_called()
        stage.assert_not_called()
        self.store.stage_receipt.assert_not_called()

    def test_requires_exact_dedicated_store_and_native_adapter(self):
        for store in (None, RegistrationStore(self.connection), ProductionRegistrationStore(object())):
            with self.subTest(store=store), self.assertRaises(ValueError):
                self.make_port(store=store)
        self.frappe.local.db = SimpleNamespace(_conn=self.connection)
        with self.assertRaises(ValueError):
            self.make_port()

    def test_constructor_refuses_driver_replacement_during_initial_thread_read(self):
        replacement = type(self.connection)()
        replacement.thread_id = Mock(return_value=42)

        def replace_driver():
            self.db._conn = replacement
            return 42

        self.connection.thread_id.side_effect = replace_driver
        with self.assertRaises(ValueError):
            self.make_port(store=ProductionRegistrationStore(replacement))
        self.ready.assert_not_called()

    def test_equal_operation_without_proof_and_out_of_order_lock_are_terminal(self):
        equal = replace(self.bound)
        port = self.make_port()
        self.assertIs(port.reauthorize(equal, self.context), False)
        self.assertIs(port.claim_pending(self.bound), False)
        self.new_request_database()
        port = self.make_port()
        self.assertIs(port.claim_pending(self.bound), True)
        self.assertIs(port.lock_pending(equal), False)
        self.assertIs(port.commit_claim(self.bound), False)
        self.store.lock_pending.assert_not_called()
        self.auth.assert_not_called()

    def test_conflict_and_uncertain_claim_or_commit_never_lock(self):
        for claim, commit, outcome in (
            (CLAIM_CONFLICT, True, "conflict"), (None, True, "status_only"),
            (1, True, "status_only"), (True, 1, "status_only"),
            (True, False, "status_only"),
        ):
            with self.subTest(claim=claim, commit=commit):
                self.new_request_database()
                self.store.claim_pending.return_value = claim
                self.commit.return_value = commit
                port = self.make_port()
                self.assertEqual(self._dispatch(port), outcome)
                self.assertIs(port.lock_pending(self.bound), False)
        self.store.lock_pending.assert_not_called()
        self.auth.assert_not_called()
        self.assertEqual(self.cleanup.call_count, 5)

    def test_changed_thread_after_commit_and_adapter_swap_before_lock_never_authorize(self):
        port = self.make_port()
        self.assertIs(port.claim_pending(self.bound), True)

        def commit_with_reconnect(*args, **kwargs):
            self.connection.thread_id.return_value = 43
            return True

        self.commit.side_effect = commit_with_reconnect
        self.assertIs(port.commit_claim(self.bound), False)
        self.assertIs(port.lock_pending(self.bound), False)
        self.assertIs(port.rollback(self.bound), False)
        self.commit.side_effect = None
        self.new_request_database()
        port = self.make_port()
        self.claimed_and_committed(port)
        self.frappe.local.db = type(self.db)()
        self.frappe.local.db._conn = self.connection
        self.assertIs(port.lock_pending(self.bound), False)
        self.assertIs(port.rollback(self.bound), False)
        self.store.lock_pending.assert_not_called()
        self.cleanup.assert_not_called()

    def test_reentrant_claim_prevents_in_flight_claim_from_recording_success(self):
        port = self.make_port()

        def reenter(bound):
            self.assertIs(port.claim_pending(bound), False)
            return True

        self.store.claim_pending.side_effect = reenter
        self.assertIs(port.claim_pending(self.bound), False)
        self.assertIs(port.commit_claim(self.bound), False)
        self.store.claim_pending.assert_called_once_with(self.bound)
        self.assertIs(port.rollback(self.bound), True)

    def test_framework_write_between_claim_and_commit_prevents_quiescent_commit(self):
        port = self.make_port()
        self.assertIs(port.claim_pending(self.bound), True)
        self.db.transaction_writes = 1
        self.assertIs(port.commit_claim(self.bound), False)
        self.commit.assert_not_called()
        self.assertIs(port.rollback(self.bound), True)

    def test_exact_tx_b_lock_requires_true_and_same_operation(self):
        port = self.make_port()
        self.claimed_and_committed(port)
        self.assertIs(port.lock_pending(replace(self.bound, digest="b" * 64)), False)
        self.store.lock_pending.assert_not_called()
        self.new_request_database()
        port = self.make_port()
        self.claimed_and_committed(port)
        self.store.lock_pending.return_value = 1
        self.assertIs(port.lock_pending(self.bound), False)
        self.assertIs(port.reauthorize(self.bound, self.context), False)
        self.auth.assert_not_called()

    def test_port_relies_on_dedicated_store_to_prove_exact_locked_pending_row(self):
        del self.store.claim_pending, self.store.lock_pending
        key = (self.bound.site, self.bound.actor, "create", self.bound.operation_key)
        for digest, state, authorized in (
            (self.bound.digest, "pending", True), ("b" * 64, "pending", False),
            (self.bound.digest, "committed", False),
        ):
            with self.subTest(digest=digest, state=state):
                self.new_request_database()
                row = (*key, digest, state, None, None, None)
                with patch.object(self.store, "_execute", side_effect=[(1, None), (1, [row])]) as execute:
                    port = self.make_port()
                    self.claimed_and_committed(port)
                    self.assertIs(port.lock_pending(self.bound), authorized)
                    self.assertIs(port.reauthorize(self.bound, self.context), authorized)
                insert, lock = execute.call_args_list
                self.assertIn("INSERT INTO `clinic_ui_patient_registration_operation`", insert.args[0])
                self.assertIn("FROM `clinic_ui_patient_registration_operation`", lock.args[0])
                self.assertTrue(lock.args[0].endswith(" FOR UPDATE"))
                self.assertEqual(lock.args[1], (*key, self.bound.digest))
                self.assertIs(port.rollback(self.bound), True)
        self.auth.assert_called_once()

    def test_authorizer_denials_and_connection_drift_leave_no_tx_b_proof(self):
        for defect in ("context", "error", "thread"):
            with self.subTest(defect=defect):
                self.new_request_database()
                port = self.make_port()
                self.claimed_and_committed(port)
                self.assertIs(port.lock_pending(self.bound), True)
                context = self.context
                if defect == "context":
                    context = replace(context)
                elif defect == "error":
                    self.auth.side_effect = RuntimeError
                else:
                    def reconnect(*args):
                        self.connection.thread_id.return_value = 43
                        return True
                    self.auth.side_effect = reconnect
                self.assertIs(port.reauthorize(self.bound, context), False)
                self.assertIs(port.recheck_settings(self.bound, self.context), False)
                self.assertIs(port.rollback(self.bound), defect != "thread")
                self.assertIs(port.claim_pending(self.bound), False)
        self.settings.assert_not_called()

    def test_same_driver_legacy_store_cannot_lookup_claim_or_lock(self):
        for step in ("lookup_key", "claim_pending", "lock_pending"):
            with self.subTest(step=step):
                self.new_request_database()
                port = self.make_port()
                if step == "lock_pending":
                    self.claimed_and_committed(port)
                legacy = RegistrationStore(self.connection)
                legacy.lookup_key = Mock(return_value="new")
                legacy.claim_pending = Mock(return_value=True)
                legacy.lock_pending = Mock(return_value=True)
                port.store = legacy
                self.assertEqual(
                    getattr(port, step)(self.bound),
                    "unknown" if step == "lookup_key" else False,
                )
                legacy.lookup_key.assert_not_called()
                legacy.claim_pending.assert_not_called()
                legacy.lock_pending.assert_not_called()
                self.assertIs(port.rollback(self.bound), True)
                self.cleanup.assert_called_with(self.db)

    def test_claim_does_not_advance_if_store_changes_during_claim(self):
        for defect in ("same_type_replacement", "rebound_connection"):
            with self.subTest(defect=defect):
                self.new_request_database()
                self.store._connection = self.connection
                port = self.make_port()

                def mutate_store(bound):
                    if defect == "same_type_replacement":
                        port.store = ProductionRegistrationStore(self.connection)
                    else:
                        self.store._connection = object()
                    return True

                self.store.claim_pending.side_effect = mutate_store
                self.assertIs(port.claim_pending(self.bound), False)
                self.assertIs(port.commit_claim(self.bound), False)
                self.assertIs(port.rollback(self.bound), True)
        self.commit.assert_not_called()

    def test_second_constructor_cannot_join_owner_claim_or_reclaim_after_rollback(self):
        first = self.make_port()
        self.assertIs(first.claim_pending(self.bound), True)
        with self.assertRaises(ValueError):
            self.make_port(store=ProductionRegistrationStore(self.connection))
        self.assertIs(first.commit_claim(self.bound), True)
        self.assertIs(first.lock_pending(self.bound), True)
        self.assertIs(first.reauthorize(self.bound, self.context), True)
        self.assertIs(first.rollback(self.bound), True)
        with self.assertRaises(ValueError):
            self.make_port()
        self.store.claim_pending.assert_called_once_with(self.bound)
        self.cleanup.assert_called_once_with(self.db)

    def test_denied_owner_keeps_reservation_and_can_clean_up(self):
        first = self.make_port()
        self.assertIs(first.lock_pending(self.bound), False)
        with self.assertRaises(ValueError):
            self.make_port()
        self.assertIs(first.rollback(self.bound), True)
        self.cleanup.assert_called_once_with(self.db)

    def test_failed_preflight_does_not_reserve_adapter(self):
        self.ready.return_value = False
        with self.assertRaises(ValueError):
            self.make_port()
        self.ready.return_value = True
        self.assertIs(self.make_port().claim_pending(self.bound), True)

    def test_constructor_does_not_overwrite_owner_reserved_during_preflight(self):
        nested = []

        def ready(context):
            self.ready.side_effect = None
            nested.append(self.make_port())
            return True

        self.ready.side_effect = ready
        with self.assertRaises(ValueError):
            self.make_port()
        self.assertIs(nested[0].claim_pending(self.bound), True)
        self.assertIs(nested[0].rollback(self.bound), True)

    def test_reservation_unavailable_on_adapter_without_instance_storage(self):
        class Database:
            __slots__ = ("_conn",)
            transaction_writes = 0

        adapter = Database()
        adapter._conn = self.connection
        self.frappe.local.db = adapter
        with patch.dict(sys.modules, {
            "frappe.database.mariadb.mysqlclient": SimpleNamespace(MariaDBDatabase=Database),
        }), self.assertRaises(ValueError):
            self.make_port()

    def test_unconfirmed_cleanup_raises_under_dispatch_and_is_not_retried(self):
        port = self.make_port()
        self.auth.side_effect = RuntimeError
        self.cleanup.return_value = False
        with self.assertRaises(UnsafeRegistrationTransaction):
            self._dispatch(port)
        self.assertIs(port.rollback(self.bound), False)
        self.cleanup.assert_called_once_with(self.db)

    def ordinary_dispatch_port_at_settings(self):
        port = self.make_port()
        self.claimed_and_committed(port)
        self.assertIs(port.lock_pending(self.bound), True)
        self.assertIs(port.reauthorize(self.bound, self.context), True)
        self.assertIs(port.recheck_settings(self.bound, self.context), True)
        return port

    def test_ordinary_dispatch_native_port_advances_only_with_exact_callback_success(self):
        for answer in (None, 1, True):
            with self.subTest(answer=answer):
                self.new_request_database()
                port = self.ordinary_dispatch_port_at_settings()
                if answer is None:
                    self.assertIs(port.recheck_duplicates(self.bound), False)
                else:
                    check = Mock(return_value=answer)
                    self.assertIs(port.recheck_duplicates(self.bound, check), answer is True)
                    check.assert_called_once_with(self.bound)
                self.assertEqual(port._phase, "duplicates_checked" if answer is True else None)
                self.assertIs(port.stage_write_and_receipt(self.bound, {}, self.context), False)
                self.assertIs(port.commit_write(self.bound), False)
        self.store.stage_receipt.assert_not_called()

    def test_ordinary_dispatch_native_port_rejects_owner_or_connection_drift_during_callback(self):
        for drift in ("owner", "connection"):
            with self.subTest(drift=drift):
                self.new_request_database()
                self.connection.thread_id.return_value = 42
                port = self.ordinary_dispatch_port_at_settings()

                def check(bound):
                    self.assertIs(bound, self.bound)
                    if drift == "owner":
                        vars(self.db)[port_module._ORDINARY_OWNER_KEY] = object()
                    else:
                        self.connection.thread_id.return_value = 43
                    return True

                evidence = Mock(side_effect=check)
                self.assertIs(port.recheck_duplicates(self.bound, evidence), False)
                evidence.assert_called_once_with(self.bound)
                self.assertIsNone(port._phase)
                self.assertIs(port.stage_write_and_receipt(self.bound, {}, self.context), False)
        self.store.stage_receipt.assert_not_called()

    def ordinary_effect_stage_fixture(self, *, phone=None):
        self.frappe.db = self.db
        self.payload = validate_registration_create({
            "operation_key": "op-0123456789abcdef", "first_name": "Mali",
            "sex": "Female", "mobile": "081-234-5678", "email": "mali@example.test",
        })
        if phone is not None:
            self.payload["fields"]["phone"] = phone
        self.bound = replace(
            self.bound, operation_key=self.payload["operation_key"],
            digest=operation_digest(self.context.operation_secret, self.payload),
        )
        self.start = datetime(2026, 12, 4, 1, 2, 3, 111111)
        self.creation = self.start.replace(microsecond=222222)
        self.receipt = RegistrationReceipt("PAT-native", self.creation, self.creation.replace(microsecond=333333))
        self.prepared = object()
        self.gateway.prepare_native_patient_registration = Mock(return_value=self.prepared)
        self.gateway.insert_native_patient_registration = Mock(return_value=("PAT-native", self.creation))
        self.ordinary_guard = self.enterContext(patch(
            f"{PORT}.ordinary_registration_settings_safe", create=True, return_value=True,
        ))
        self.clock = self.enterContext(patch(f"{PORT}.registration_clock", return_value=self.start))
        self.verify_effects = self.enterContext(patch(f"{PORT}.verify_registration_effects", return_value=self.receipt))
        self.commit_effects = self.enterContext(patch(f"{PORT}.commit_registration_write", return_value=True))
        self.witness = self.enterContext(patch(f"{PORT}.capture_registration_witness", side_effect=AssertionError))
        self.store.stage_receipt.return_value = True
        return self.ordinary_dispatch_port_at_settings()

    def test_ordinary_effect_stage_verified_order_and_one_commit(self):
        port = self.ordinary_effect_stage_fixture(phone="+66 2 123 4567")
        order = Mock()
        for name, callback in (
            ("profile", self.ordinary_guard), ("prepare", self.gateway.prepare_native_patient_registration),
            ("clock", self.clock), ("insert", self.gateway.insert_native_patient_registration),
            ("verify", self.verify_effects), ("receipt", self.store.stage_receipt), ("commit", self.commit_effects),
        ):
            order.attach_mock(callback, name)
        self.assertIs(port.recheck_duplicates(self.bound, lambda _bound: True), True)
        self.assertIs(port.stage_write_and_receipt(self.bound, self.payload, self.context), True)
        self.assertIs(port.commit_write(self.bound), True)
        self.assertIs(port.commit_write(self.bound), False)
        fields = self.payload["fields"]
        call = unittest.mock.call
        self.assertEqual(order.mock_calls, [
            call.profile(self.gateway, fields), call.prepare(fields, ordinary=True), call.clock(self.frappe),
            call.insert(self.prepared, ordinary=True),
            call.verify(self.gateway, actor=self.context.actor, native_patient_id="PAT-native",
                        inserted_creation=self.creation, fields=fields, tx_started_at=self.start, ordinary=True),
            call.profile(self.gateway, fields), call.receipt(self.bound, self.receipt), call.commit(self.frappe),
        ])
        self.witness.assert_not_called()

    def test_ordinary_effect_stage_native_same_number_error_never_stages_receipt(self):
        port = self.ordinary_effect_stage_fixture(phone="0812345678")
        self.gateway.insert_native_patient_registration.side_effect = ValueError(
            "Only one Phone can be set as primary."
        )
        self.assertIs(port.recheck_duplicates(self.bound, lambda _bound: True), True)
        self.assertIs(port.stage_write_and_receipt(self.bound, self.payload, self.context), False)
        self.gateway.prepare_native_patient_registration.assert_called_once_with(
            self.payload["fields"], ordinary=True,
        )
        self.gateway.insert_native_patient_registration.assert_called_once_with(self.prepared, ordinary=True)
        self.verify_effects.assert_not_called()
        self.store.stage_receipt.assert_not_called()
        self.assertIs(port.commit_write(self.bound), False)
        self.commit_effects.assert_not_called()

    def test_ordinary_effect_stage_rejects_prior_phase_or_changed_payload_context(self):
        for defect in ("prior_phase", "payload", "phone", "key", "context", "proxy"):
            with self.subTest(defect=defect):
                self.new_request_database()
                port = self.ordinary_effect_stage_fixture()
                payload, context = self.payload, self.context
                if defect != "prior_phase":
                    self.assertIs(port.recheck_duplicates(self.bound, lambda _bound: True), True)
                if defect == "payload":
                    payload = {**payload, "fields": {**payload["fields"], "email": None}}
                elif defect == "phone":
                    payload = {**payload, "fields": {**payload["fields"], "phone": "+66 2 123 4568"}}
                elif defect == "key":
                    payload = {**payload, "operation_key": "op-0123456789abcdef-other"}
                elif defect == "context":
                    context = replace(context)
                elif defect == "proxy":
                    self.frappe.db = SimpleNamespace(_conn=self.connection)
                self.assertIs(port.stage_write_and_receipt(self.bound, payload, context), False)
                self.assertIs(port.commit_write(self.bound), False)
                self.gateway.prepare_native_patient_registration.assert_not_called()
                self.store.stage_receipt.assert_not_called()

    def test_ordinary_effect_stage_refuses_profile_effect_and_receipt_failures(self):
        for defect in ("profile_before", "effect", "generation", "profile_after", "receipt"):
            with self.subTest(defect=defect):
                self.new_request_database()
                self.store.stage_receipt.reset_mock()
                port = self.ordinary_effect_stage_fixture()
                self.assertIs(port.recheck_duplicates(self.bound, lambda _bound: True), True)
                if defect == "profile_before":
                    self.ordinary_guard.return_value = False
                elif defect == "effect":
                    self.verify_effects.return_value = None
                elif defect == "generation":
                    self.verify_effects.return_value = replace(
                        self.receipt, patient_creation=self.creation.replace(microsecond=222223),
                    )
                elif defect == "profile_after":
                    self.ordinary_guard.side_effect = [True, False]
                else:
                    self.store.stage_receipt.return_value = 1
                self.assertIs(port.stage_write_and_receipt(self.bound, self.payload, self.context), False)
                self.assertIs(port.commit_write(self.bound), False)
                self.commit_effects.assert_not_called()
                self.assertEqual(self.store.stage_receipt.call_count, int(defect == "receipt"))
                self.assertEqual(self.gateway.insert_native_patient_registration.call_count,
                                 int(defect != "profile_before"))

    def test_ordinary_effect_stage_connection_drift_stops_before_insert_or_commit(self):
        for step in ("prepare", "commit"):
            with self.subTest(step=step):
                self.new_request_database()
                self.connection.thread_id.return_value = 42
                port = self.ordinary_effect_stage_fixture()
                self.assertIs(port.recheck_duplicates(self.bound, lambda _bound: True), True)
                if step == "prepare":
                    def reconnect(_fields):
                        self.connection.thread_id.return_value = 43
                        return self.prepared

                    self.gateway.prepare_native_patient_registration.side_effect = reconnect
                    self.assertIs(port.stage_write_and_receipt(self.bound, self.payload, self.context), False)
                    self.gateway.insert_native_patient_registration.assert_not_called()
                else:
                    self.assertIs(port.stage_write_and_receipt(self.bound, self.payload, self.context), True)
                    self.connection.thread_id.return_value = 43
                self.assertIs(port.commit_write(self.bound), False)
                self.commit_effects.assert_not_called()


if __name__ == "__main__":
    unittest.main()

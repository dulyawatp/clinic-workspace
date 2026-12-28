"""Unwired concrete Frappe transaction port for patient registration."""

from hmac import compare_digest

from clinic_ui.core.patient_write import operation_digest, validate_registration_create
from clinic_ui.runtime.patient_registration_dispatch import CLAIM_CONFLICT
from clinic_ui.runtime.patient_registration_effects import (
    registration_clock,
    verify_registration_effects,
)
from clinic_ui.runtime.patient_registration_safety import ordinary_registration_settings_safe
from clinic_ui.runtime.patient_registration_service import RegistrationContext
from clinic_ui.runtime.patient_registration_store import (
    ProductionRegistrationStore,
    RegistrationOperation,
    RegistrationReceipt,
    RegistrationStore,
)
from clinic_ui.runtime.patient_registration_transaction import (
    commit_registration_write,
    commit_transaction,
    rollback_transaction,
)
from clinic_ui.runtime.patient_registration_witness import (
    capture_registration_witness,
    matches_registration_witness,
)


class NativePatientRegistrationPort:
    """Bind the dormant service to one request gateway and its live connection.

    Trust callbacks are deliberately mandatory: ``preflight_ready`` attests the
    strict schema, ``authorize_tx_b`` repeats same-session POST/CSRF/native ACL
    authorization, and ``settings_guard`` rechecks the approved setting. These
    callbacks do not replace the caller's fresh effective ACL/share checks.
    """

    def __init__(
        self,
        gateway,
        context,
        *,
        preflight_ready,
        authorize_tx_b,
        settings_guard,
        authorize_status=None,
        store=None,
        binding=None,
        operation=None,
    ):
        if binding is not None:
            from clinic_ui.endpoints.patient_registration_gate import RegistrationBinding

            if type(binding) is not RegistrationBinding:
                raise ValueError("registration binding unavailable")
            if context is not binding.context:
                raise ValueError("registration context unavailable")
            if operation is not None and operation is not binding.operation:
                raise ValueError("registration operation unavailable")
            operation = binding.operation
        if type(context) is not RegistrationContext:
            raise ValueError("registration context unavailable")
        if (
            context.clinic_authorized is not True
            or context.csrf_authorized is not True
            or context.settings_allowed is not True
            or type(context.owner_only) is not bool
            or not isinstance(context.operation_secret, bytes)
            or len(context.operation_secret) < 32
        ):
            raise ValueError("registration context unavailable")
        if operation is not None and type(operation) is not RegistrationOperation:
            raise ValueError("registration operation unavailable")
        if not all(
            callable(callback)
            for callback in (preflight_ready, authorize_tx_b, settings_guard)
        ):
            raise ValueError("registration guards unavailable")

        self.gateway = gateway
        self.context = context
        self.operation = operation
        self._frappe = gateway.frappe
        self._connection = self._request_database()._conn
        self.store = store if store is not None else RegistrationStore(self._connection)
        if getattr(self.store, "_connection", None) is not self._connection:
            raise ValueError("registration store unavailable")
        self._preflight_ready = preflight_ready
        self._authorize_tx_b = authorize_tx_b
        self._settings_guard = settings_guard
        self._authorize_status = authorize_status
        self._verified_stage = False
        if not self._current_context(context) or not self._guard(preflight_ready, context):
            raise ValueError("registration preflight unavailable")

    def _current_context(self, context):
        try:
            return (
                self.gateway.site == context.site
                and self._frappe.session.user == context.actor
                and self._frappe.session.sid == context.session_identity
                and self.context.owner_only is context.owner_only
                and type(context.owner_only) is bool
            )
        except Exception:
            return False

    @staticmethod
    def _guard(callback, *args):
        try:
            return callback(*args) is True
        except Exception:
            return False

    def _same_operation(self, bound):
        return (
            type(bound) is RegistrationOperation
            and self.operation is not None
            and bound == self.operation
            and bound.site == self.context.site
            and bound.actor == self.context.actor
        )

    def _connection_current(self):
        try:
            return self._frappe.db._conn is self._connection
        except Exception:
            return False

    def _request_database(self):
        return self._frappe.db

    def preflight_registration(self):
        return self.context

    def preflight_status(self):
        return self.context

    def session_identity(self):
        return self._frappe.session.sid

    def lookup_key(self, bound):
        if not self._same_operation(bound) or not self._current_context(self.context):
            return "unknown"
        try:
            return self.store.lookup_key(bound)
        except Exception:
            return "unknown"

    def claim_pending(self, bound):
        if (
            not self._same_operation(bound)
            or not self._current_context(self.context)
            or not self._connection_current()
            or getattr(self._request_database(), "transaction_writes", None) != 0
        ):
            return False
        try:
            return self.store.claim_pending(bound)
        except Exception:
            return False

    def commit_claim(self, bound):
        if not self._same_operation(bound) or not self._connection_current():
            return False
        return commit_transaction(self._request_database(), quiescent=True) is True

    def lock_pending(self, bound):
        if not self._same_operation(bound) or not self._connection_current():
            return False
        try:
            return self.store.lock_pending(bound) is True
        except Exception:
            return False

    def reauthorize(self, bound, context):
        return (
            self._same_operation(bound)
            and context is self.context
            and self._current_context(context)
            and self._guard(self._authorize_tx_b, bound, context) is True
        )

    def recheck_settings(self, bound, context):
        return (
            self._same_operation(bound)
            and context is self.context
            and self._current_context(context)
            and self._guard(self._settings_guard, bound, context) is True
        )

    def recheck_duplicates(self, bound):
        return self._same_operation(bound) and self._current_context(self.context)

    def stage_write_and_receipt(self, bound, payload, context):
        if (
            not self._same_operation(bound)
            or self._verified_stage
            or context is not self.context
            or not self._current_context(context)
            or not self._connection_current()
            or not isinstance(payload, dict)
            or not isinstance(payload.get("fields"), dict)
        ):
            return False
        fields = payload["fields"]
        try:
            before = capture_registration_witness(self._connection)
            if before is None or not self._connection_current():
                return False
            prepared = self.gateway.prepare_native_patient_registration(fields)
            started = registration_clock(self._frappe)
            native_id, creation = self.gateway.insert_native_patient_registration(prepared)
            receipt = verify_registration_effects(
                self.gateway,
                actor=context.actor,
                native_patient_id=native_id,
                inserted_creation=creation,
                fields=fields,
                tx_started_at=started,
                allow_uat_customer=True,
            )
            if (
                type(receipt) is not RegistrationReceipt
                or not self._current_context(context)
                or not self._connection_current()
                or not self._guard(self._settings_guard, bound, context)
                or not self._connection_current()
                or matches_registration_witness(
                    self._connection, before, native_id,
                    email_present=fields.get("email") is not None,
                ) is not True
                or not self._connection_current()
            ):
                return False
            self._verified_stage = self.store.stage_receipt(bound, receipt) is True
            return self._verified_stage
        except Exception:
            return False

    def commit_write(self, bound):
        verified_stage, self._verified_stage = self._verified_stage, False
        if (
            not verified_stage
            or not self._same_operation(bound)
            or not self._current_context(self.context)
            or not self._connection_current()
        ):
            return False
        return commit_registration_write(self._frappe) is True

    def rollback(self, bound):
        if not self._same_operation(bound) or not self._connection_current():
            return False
        return rollback_transaction(self._frappe.db) is True

    def authorize_status(self, context, operation_key):
        return (
            context is self.context
            and self._authorize_status is not None
            and self._guard(self._authorize_status, context, operation_key) is True
        )


_ORDINARY_OWNER_KEY = "_clinic_ui_ordinary_registration_owner"


class OrdinaryPatientRegistrationPort(NativePatientRegistrationPort):
    """Inactive, single-attempt claim and current-authority fence."""

    def __init__(self, gateway, *, binding, store, preflight_ready, settings_guard, csrf_token):
        from clinic_ui.endpoints.patient_registration_gate import (
            _valid_ordinary_binding,
            reauthorize_enrolled_registration_create,
        )

        if not _valid_ordinary_binding(binding) or type(store) is not ProductionRegistrationStore:
            raise ValueError("ordinary registration binding or store unavailable")
        try:
            from frappe.database.mariadb.mysqlclient import MariaDBDatabase
            from MySQLdb.connections import Connection

            frappe = gateway.frappe
            database = frappe.local.db
            if type(database) is not MariaDBDatabase:
                raise ValueError
            state = vars(database)
            if type(state) is not dict or _ORDINARY_OWNER_KEY in state:
                raise ValueError
            connection = database._conn
            if type(connection) is not Connection:
                raise ValueError
            thread_id = connection.thread_id()
            if (
                type(thread_id) is not int
                or thread_id <= 0
                or frappe.local.db is not database
                or database._conn is not connection
            ):
                raise ValueError
            self._database = database
            self._thread_id = thread_id
        except Exception:
            raise ValueError("ordinary registration database unavailable") from None

        self._phase = None
        self._busy = False
        self._rollback_attempted = False
        self._dedicated_store = store
        self._owner_token = object()
        self._ordinary_context = binding.context
        super().__init__(
            gateway, binding.context, store=store, operation=binding.operation,
            preflight_ready=preflight_ready, settings_guard=settings_guard,
            authorize_tx_b=lambda bound, _context: reauthorize_enrolled_registration_create(
                gateway, binding, bound, csrf_token
            ),
        )
        if (
            self._connection is not connection
            or not self._connection_current()
            or not self._current_context(self.context)
            or not self._store_current()
        ):
            raise ValueError("ordinary registration preflight unavailable")
        # Reservation is never released. Native proof that this adapter is
        # request-scoped (not pooled/reused) is still required before activation.
        if (
            state.setdefault(_ORDINARY_OWNER_KEY, self._owner_token) is not self._owner_token
            or not self._owns_database()
        ):
            raise ValueError("ordinary registration database unavailable")
        self._phase = "new"

    def _request_database(self):
        return self._database

    def _connection_current(self):
        try:
            if (
                self._frappe.local.db is not self._database
                or self._database._conn is not self._connection
            ):
                return False
            thread_id = self._connection.thread_id()
            return (
                type(thread_id) is int
                and thread_id == self._thread_id
                and self._frappe.local.db is self._database
                and self._database._conn is self._connection
            )
        except Exception:
            return False

    def _claim_transaction_clean(self):
        writes = self._database.transaction_writes
        return type(writes) is int and writes == 0

    def _owns_database(self):
        try:
            state = vars(self._database)
            return type(state) is dict and state.get(_ORDINARY_OWNER_KEY) is self._owner_token
        except Exception:
            return False

    def _store_current(self):
        return (
            self.store is self._dedicated_store
            and type(self._dedicated_store) is ProductionRegistrationStore
            and self._dedicated_store._connection is self._connection
        )

    def _boundary(self, phase, bound, action, *args):
        # A nested or out-of-order call poisons the outer result too.
        if self._busy or self._phase != phase:
            self._phase = None
            return False
        self._busy = True
        try:
            claim_transaction = phase in ("new", "claimed")
            if (
                not self._same_operation(bound)
                or not self._current_context(self.context)
                or not self._connection_current()
                or not self._owns_database()
                or not self._store_current()
                or (claim_transaction and not self._claim_transaction_clean())
            ):
                return False
            try:
                result = action(bound, *args)
            finally:
                connection_current = self._connection_current()
            if (
                connection_current
                and self._phase == phase
                and self._current_context(self.context)
                and self._owns_database()
                and self._store_current()
                and (not claim_transaction or self._claim_transaction_clean())
            ):
                return result
        except Exception:
            pass
        finally:
            self._phase = None
            self._busy = False
        return False

    def _advance(self, phase, next_phase, bound, action, *args):
        result = self._boundary(phase, bound, action, *args)
        if result is True:
            self._phase = next_phase
            return True
        return CLAIM_CONFLICT if phase == "new" and result is CLAIM_CONFLICT else False

    def lookup_key(self, bound):
        result = self._boundary("new", bound, self._dedicated_store.lookup_key)
        if result in ("new", "same", "conflict"):
            self._phase = "new"
            return result
        return "unknown"

    def claim_pending(self, bound):
        return self._advance("new", "claimed", bound, self._dedicated_store.claim_pending)

    def commit_claim(self, bound):
        return self._advance("claimed", "committed", bound, super().commit_claim)

    def lock_pending(self, bound):
        return self._advance("committed", "locked", bound, self._dedicated_store.lock_pending)

    def reauthorize(self, bound, context):
        return self._advance("locked", "authorized", bound, super().reauthorize, context)

    def recheck_settings(self, bound, context):
        return self._advance(
            "authorized", "settings_checked", bound, self._recheck_ordinary_settings, context,
        )

    def _recheck_ordinary_settings(self, bound, context):
        return (
            self._dedicated_store.schema_ready() is True
            and super().recheck_settings(bound, context)
        )

    def recheck_duplicates(self, bound, evidence_check=None):
        return self._advance(
            "settings_checked", "duplicates_checked", bound,
            lambda current: self._guard(evidence_check, current),
        )

    def stage_write_and_receipt(self, bound, payload, context):
        return self._advance(
            "duplicates_checked", "staged", bound, self._stage_ordinary_write, payload, context,
        )

    def _ordinary_write_current(self, phase, bound, context):
        return (
            self._phase == phase
            and context is self.context is self._ordinary_context
            and self._same_operation(bound)
            and self._current_context(context)
            and self.gateway.frappe is self._frappe
            and self._connection_current()
            # The public DB surface may be a proxy to this exact adapter.
            and vars(self._frappe.db) is vars(self._database)
            and self._owns_database()
            and self._store_current()
        )

    def _ordinary_stage_settings_current(self, bound, context, fields):
        return (
            self._ordinary_write_current("duplicates_checked", bound, context)
            and self._guard(self._settings_guard, bound, context)
            and self._ordinary_write_current("duplicates_checked", bound, context)
            and ordinary_registration_settings_safe(self.gateway, fields) is True
            and self._ordinary_write_current("duplicates_checked", bound, context)
        )

    def _stage_ordinary_write(self, bound, payload, context):
        if (
            not self._ordinary_write_current("duplicates_checked", bound, context)
            or type(payload) is not dict or type(payload.get("fields")) is not dict
            or payload.get("operation_key") != bound.operation_key
        ):
            return False
        normalized = validate_registration_create(
            {**payload["fields"], "operation_key": bound.operation_key}, ordinary=True,
        )
        if (
            normalized != payload
            or not compare_digest(operation_digest(context.operation_secret, normalized), bound.digest)
        ):
            return False
        fields = normalized["fields"]
        if not self._ordinary_stage_settings_current(bound, context, fields):
            return False
        prepared = self.gateway.prepare_native_patient_registration(fields, ordinary=True)
        if not self._ordinary_write_current("duplicates_checked", bound, context):
            return False
        started = registration_clock(self._frappe)
        if not self._ordinary_write_current("duplicates_checked", bound, context):
            return False
        native_id, creation = self.gateway.insert_native_patient_registration(prepared, ordinary=True)
        if not self._ordinary_write_current("duplicates_checked", bound, context):
            return False
        receipt = verify_registration_effects(
            self.gateway, actor=context.actor, native_patient_id=native_id,
            inserted_creation=creation, fields=fields, tx_started_at=started, ordinary=True,
        )
        if (
            type(receipt) is not RegistrationReceipt
            or (receipt.native_patient_id, receipt.patient_creation) != (native_id, creation)
            or not self._ordinary_stage_settings_current(bound, context, fields)
        ):
            return False
        return (
            self._dedicated_store.stage_receipt(bound, receipt) is True
            and self._ordinary_write_current("duplicates_checked", bound, context)
        )

    def commit_write(self, bound):
        return self._advance("staged", "write_committed", bound, self._commit_ordinary_write)

    def _commit_ordinary_write(self, bound):
        context = self.context
        return (
            self._ordinary_write_current("staged", bound, context)
            and commit_registration_write(self._frappe) is True
            and self._ordinary_write_current("staged", bound, context)
        )

    def rollback(self, bound):
        # A failed authority check must not suppress cleanup on the pinned DB.
        self._phase = None
        if (
            not self._owns_database()
            or self._busy
            or self._rollback_attempted
            or not self._same_operation(bound)
        ):
            return False
        self._rollback_attempted = True
        self._busy = True
        try:
            if not self._connection_current():
                return False
            return (
                rollback_transaction(self._database) is True
                and self._connection_current()
                and self._owns_database()
            )
        except Exception:
            return False
        finally:
            self._busy = False

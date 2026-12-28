"""Default-off, narrowly bound native patient registration endpoints."""

from clinic_ui.endpoints.patient_registration_gate import (
    U1_SITE,
    authorize_enrolled_registration_status,
    authorize_registration_genders,
    bind_enrolled_registration_create,
    bind_registration_operation,
    bind_registration_status,
    ordinary_registration_native_preflight,
    reauthorize_registration_binding,
)
from clinic_ui.core.patient_write import validate_registration_create
from clinic_ui.runtime.patient_registration_authority import (
    registration_native_authority_current,
)
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime.patient_registration_dispatch import UnsafeRegistrationTransaction
from clinic_ui.runtime.patient_registration_port import (
    NativePatientRegistrationPort,
    OrdinaryPatientRegistrationPort,
)
from clinic_ui.runtime.patient_registration_receipt import read_receipt_reference
from clinic_ui.runtime.patient_registration_safety import (
    ordinary_registration_settings_safe,
    registration_settings_safe,
)
from clinic_ui.runtime.patient_registration_service import (
    register_ordinary_patient,
    register_patient,
    registration_status as read_registration_status,
)
from clinic_ui.runtime.patient_registration_store import (
    ProductionRegistrationStore,
    RegistrationReceipt,
    RegistrationStore,
    RegistrationStoreUnavailable,
)


def _registration_native_authority_current(gateway, context):
    """Keep authority errors fail closed while importing the implementation."""
    try:
        return registration_native_authority_current(gateway, context) is True
    except Exception:
        return False


def ordinary_registration_store_if_ready(gateway):
    """Return the exact dedicated store only after its read-only schema proof."""
    try:
        store = ProductionRegistrationStore(gateway.frappe.db._conn)
        if store.schema_ready() is True:
            return store
    except Exception:
        pass
    return None


def _schema_ready(gateway):
    if gateway.site != U1_SITE:
        return ordinary_registration_store_if_ready(gateway) is not None
    try:
        return RegistrationStore(gateway.frappe.db._conn).schema_ready(
            gateway.setting("clinic_ui_patient_registration_schema_sha256")
        ) is True
    except Exception:
        return False


def _ready(gateway, context, fields):
    return (
        _schema_ready(gateway)
        and registration_settings_safe(gateway, fields) is True
        and _registration_native_authority_current(gateway, context) is True
    )


def _scope_ready(gateway, context):
    return (
        _schema_ready(gateway)
        and _registration_native_authority_current(gateway, context) is True
    )


def _port(
    gateway, context, binding=None, csrf_token=None, fields=None, *, status=False
):
    fields = fields or {}
    def preflight(_context):
        return (
            _scope_ready(gateway, context)
            if status
            else _ready(gateway, context, fields)
        )

    def tx_b(_bound, _context):
        return (
            binding is not None
            and reauthorize_registration_binding(gateway, binding, csrf_token)
            and _ready(gateway, context, fields)
        )

    def settings(_bound, _context):
        return registration_settings_safe(gateway, fields) is True

    def status_auth(_context, key):
        return bind_registration_status(gateway, key, csrf_token) == context

    return NativePatientRegistrationPort(
        gateway,
        context,
        preflight_ready=preflight,
        authorize_tx_b=tx_b,
        settings_guard=settings,
        authorize_status=status_auth,
        binding=binding,
    )


def _respond(gateway, result):
    gateway.strip_message_channels()
    return result


def _unsafe_transaction(gateway):
    gateway.strip_message_channels()
    try:
        from werkzeug.exceptions import InternalServerError

        raise InternalServerError(
            "Patient registration requires reconciliation"
        ) from None
    except ImportError:
        # Frappe installations provide Werkzeug. Keep local unit imports
        # independent of the framework dependency while still failing loudly.
        raise RuntimeError("Patient registration requires reconciliation") from None


def _register_enrolled(gateway, body, duplicate_ack, csrf_token):
    try:
        binding = bind_enrolled_registration_create(gateway, body, csrf_token)
        if not ordinary_registration_native_preflight(gateway, binding.context.actor):
            gateway.deny()
        fields = validate_registration_create(body, ordinary=True)["fields"]
        store = ordinary_registration_store_if_ready(gateway)
        if store is None or ordinary_registration_settings_safe(gateway, fields) is not True:
            gateway.deny()

        def settings(bound, context):
            return (
                bound == binding.operation
                and context is binding.context
                and gateway.site == context.site
                and gateway.frappe.session.user == context.actor
                and gateway.frappe.session.sid == context.session_identity
                and gateway.frappe.db._conn is store._connection
                and ordinary_registration_settings_safe(gateway, fields) is True
            )

        def preflight(context):
            return (
                settings(binding.operation, context)
                and gateway.csrf_token_valid(csrf_token) is True
                and gateway.native_patient_can_create() is True
                and store.schema_ready() is True
            )

        port = OrdinaryPatientRegistrationPort(
            gateway, binding=binding, store=store, preflight_ready=preflight,
            settings_guard=settings, csrf_token=csrf_token,
        )
    except UnsafeRegistrationTransaction:
        raise
    except Exception:
        gateway.strip_message_channels()
        gateway.deny()
    return _respond(
        gateway, register_ordinary_patient(port, binding, body, duplicate_ack=duplicate_ack)
    )


def register(gateway, body, csrf_token=None):
    try:
        if not isinstance(body, dict):
            gateway.deny()
        duplicate_ack = body.get("duplicate_ack")
        payload_body = {key: value for key, value in body.items() if key != "duplicate_ack"}
        if gateway.site != U1_SITE:
            return _register_enrolled(gateway, payload_body, duplicate_ack, csrf_token)
        try:
            canonical = validate_registration_create(payload_body)
        except Exception:
            gateway.deny()
        binding = bind_registration_operation(gateway, payload_body, csrf_token)
        fields = canonical["fields"]
        if not _ready(gateway, binding.context, fields):
            gateway.deny()
        port = _port(
            gateway, binding.context, binding, csrf_token, fields
        )
        return _respond(
            gateway,
            register_patient(port, payload_body, duplicate_ack=duplicate_ack),
        )
    except UnsafeRegistrationTransaction:
        _unsafe_transaction(gateway)


def _enrolled_registration_status(gateway, operation_key, csrf_token):
    actor = authorize_enrolled_registration_status(gateway, operation_key, csrf_token)
    try:
        store = ProductionRegistrationStore(gateway.frappe.db._conn)
        ready = store.schema_ready() is True
    except Exception:
        ready = False
    if not ready:
        gateway.deny()
    try:
        receipt = store.read_status_receipt(
            site=gateway.site, actor=actor, operation_key=operation_key
        )
    except RegistrationStoreUnavailable:
        receipt = None
    if type(receipt) is RegistrationReceipt:
        reference = read_receipt_reference(
            gateway,
            native_patient_id=receipt.native_patient_id,
            saved_creation=receipt.patient_creation,
        )
        if reference is not None:
            return _respond(gateway, {"status": "committed", "workspace_patient_id": reference})
    return _respond(gateway, {"status": "status_only"})


def registration_status(gateway, operation_key, csrf_token=None):
    if gateway.site != U1_SITE:
        return _enrolled_registration_status(gateway, operation_key, csrf_token)
    try:
        context = bind_registration_status(gateway, operation_key, csrf_token)
        if not _scope_ready(gateway, context):
            gateway.deny()
        return _respond(
            gateway,
            read_registration_status(
                _port(
                    gateway, context, csrf_token=csrf_token, status=True
                ),
                operation_key,
            ),
        )
    except UnsafeRegistrationTransaction:
        _unsafe_transaction(gateway)


def registration_genders(gateway):
    try:
        authorize_registration_genders(gateway)
        if not _schema_ready(gateway):
            gateway.deny()
        # Fetch one extra so overflow is refused rather than silently truncated.
        items = gateway.native_gender_options(51)
        if (
            type(items) is not list
            or not items
            or len(items) > 50
            or any(not isinstance(item, str) or not item.strip() for item in items)
            or len(set(items)) != len(items)
        ):
            gateway.deny()
        result = {"items": [{"value": item, "label": item} for item in items]}
        return _respond(gateway, result)
    except UnsafeRegistrationTransaction:
        _unsafe_transaction(gateway)

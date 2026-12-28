"""Default-off, server-only gate for the separately approved U1 sandbox write.

This module is intentionally not routed or wired into application bootstrap.
The allowance is one exact site, actor, operation key and keyed payload digest.
It does not inherit the legacy patient-write gate or any browser-selected cohort.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import hmac
import re

from clinic_ui.core import policy
from clinic_ui.core.patient_write import (
    OPERATION_KEY_RE,
    operation_digest,
    validate_registration_create,
)
from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import common, production_read
from clinic_ui.runtime.patient_registration_service import RegistrationContext
from clinic_ui.runtime.patient_registration_store import RegistrationOperation


SETTING_NAME = "clinic_ui_patient_registration_u1"
SECRET_SETTING_NAME = "clinic_ui_patient_registration_operation_secret"
ENROLLED_STATUS_SETTING_NAME = "clinic_ui_production_patient_registration"
_ENROLLED_WRITE_SETTING_NAME = "clinic_ui_production_patient_registration_write_enabled"
_ENROLLED_SECRET_SETTING_NAME = "clinic_ui_production_patient_registration_operation_secret"
U1_SITE = "reception-attachments-uat-1128.local"
U1_ACTOR = "rec-add-patient-uat@example.invalid"
_SETTING_FIELDS = frozenset(
    {"enabled", "site", "actor", "operation_key", "payload_digest"}
)
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True, repr=False)
class RegistrationBinding:
    """Immutable server-derived request context and exact operation identity."""

    context: RegistrationContext
    operation: RegistrationOperation


@dataclass(frozen=True, slots=True, repr=False)
class OrdinaryRegistrationBinding:
    """Server-derived preclaim candidate, not native mutation authority."""

    context: RegistrationContext
    operation: RegistrationOperation


def _deny(gateway):
    gateway.deny()


def _request_is_post(gateway):
    try:
        return gateway.frappe.local.request.method == "POST"
    except AttributeError:
        return False


def _framework_roles_match(gateway, actor, roles):
    framework_roles = gateway.frappe.permissions.get_roles(actor, with_standard=False)
    return (
        isinstance(framework_roles, (tuple, list, set, frozenset))
        and set(framework_roles) == set(roles)
    )


def _selected_registration_actor(gateway, *, current_actor=True):
    try:
        authorized = production_read.authorize_if_selected(
            gateway,
            {"REC"},
            begun=True,
            include_roles=True,
            strict_selection=True,
            current_actor=current_actor,
        )
        if authorized is None or len(authorized) != 4:
            _deny(gateway)
        _settings, view, role, locked_roles = authorized
        if (
            role != "REC"
            or view.user != gateway.frappe.session.user
            or view.sid != gateway.frappe.session.sid
            or not isinstance(locked_roles, tuple)
        ):
            _deny(gateway)
        if not _framework_roles_match(gateway, view.user, locked_roles):
            _deny(gateway)
        return view, locked_roles
    except Exception:
        _deny(gateway)


def _read_gate_settings(gateway, actor):
    try:
        entry = gateway.setting(SETTING_NAME)
        if (
            not isinstance(entry, dict)
            or set(entry) != _SETTING_FIELDS
            or entry.get("enabled") is not True
            or gateway.site != U1_SITE
            or actor != U1_ACTOR
            or entry.get("site") != U1_SITE
            or entry.get("actor") != U1_ACTOR
        ):
            return None
        secret_text = gateway.setting(SECRET_SETTING_NAME)
        if not isinstance(secret_text, str) or len(secret_text.encode("utf-8")) < 32:
            return None
        secret = secret_text.encode("utf-8")
        key = entry.get("operation_key")
        digest = entry.get("payload_digest")
        if (
            not isinstance(key, str)
            or OPERATION_KEY_RE.fullmatch(key) is None
            or key.startswith("clinic-ui-")
            or not isinstance(digest, str)
            or _DIGEST_RE.fullmatch(digest) is None
        ):
            return None
        return entry, secret
    except Exception:
        return None


def _validated_gate_settings(gateway, actor):
    values = _read_gate_settings(gateway, actor)
    if values is None:
        _deny(gateway)
    return values


def registration_configured_for(gateway, actor):
    """Nonthrowing exact approval predicate for an enclosing REC bootstrap."""
    try:
        if not isinstance(actor, str) or not actor or actor != actor.strip():
            return False
        return _read_gate_settings(gateway, actor) is not None
    except Exception:
        return False


def _preflight(gateway, csrf_token):
    common.begin(gateway)
    if not _request_is_post(gateway):
        _deny(gateway)
    view, roles = _selected_registration_actor(gateway)
    if gateway.csrf_token_valid(csrf_token) is not True:
        _deny(gateway)
    entry, secret = _validated_gate_settings(gateway, view.user)
    context = RegistrationContext(
        site=gateway.site,
        actor=view.user,
        session_identity=view.sid,
        operation_secret=secret,
        clinic_authorized=True,
        csrf_authorized=True,
        settings_allowed=True,
        owner_only=True,
    )
    return context, entry, roles


def preflight_registration(gateway, csrf_token):
    """Return a server-bound immutable context only for an approved REC POST."""
    context, _entry, _roles = _preflight(gateway, csrf_token)
    return context


def bind_registration_operation(gateway, body, csrf_token):
    """Authorize and bind only the configured key and keyed payload digest."""
    context, entry, _roles = _preflight(gateway, csrf_token)
    try:
        payload = validate_registration_create(body)
        digest = operation_digest(context.operation_secret, payload)
    except Exception:
        _deny(gateway)
    if (
        payload["operation_key"] != entry["operation_key"]
        or not hmac.compare_digest(digest, entry["payload_digest"])
    ):
        _deny(gateway)
    return RegistrationBinding(
        context=context,
        operation=RegistrationOperation(
            context.site,
            context.actor,
            "create",
            payload["operation_key"],
            digest,
        ),
    )


def bind_registration_status(gateway, operation_key, csrf_token):
    """Authorize status lookup only for the single configured operation key."""
    context, entry, _roles = _preflight(gateway, csrf_token)
    if (
        not isinstance(operation_key, str)
        or OPERATION_KEY_RE.fullmatch(operation_key) is None
        or operation_key != entry["operation_key"]
    ):
        _deny(gateway)
    return context


def _ordinary_registration_marked(gateway):
    entry = gateway.setting(ENROLLED_STATUS_SETTING_NAME)
    return (
        gateway.site != U1_SITE
        and isinstance(entry, dict)
        and set(entry) == {"version", "site"}
        and type(entry["version"]) is int
        and entry["version"] == 1
        and entry["site"] == gateway.site
    )


def _ordinary_operation_secret(gateway):
    secret_text = gateway.setting(_ENROLLED_SECRET_SETTING_NAME)
    if isinstance(secret_text, str) and _DIGEST_RE.fullmatch(secret_text) is not None:
        return bytes.fromhex(secret_text)
    return None


def ordinary_registration_native_preflight(gateway, actor, *, roles=None):
    """Check the selected REC account and native Create without locks."""
    try:
        frappe = gateway.frappe
        if (
            not is_valid_text(actor, 140)
            or actor != actor.strip()
            or actor.casefold() in {"guest", "administrator", U1_ACTOR}
            or frappe.session.user != actor
        ):
            return False
        account = frappe.db.get_value(
            "User", {"name": actor}, ["name", "enabled", "user_type"],
            as_dict=True, cache=False,
        )
        if (
            not isinstance(account, Mapping)
            or account.get("name") != actor
            or type(account.get("enabled")) is not int
            or account["enabled"] != 1
            or account.get("user_type") != "System User"
        ):
            return False
        if roles is None:
            roles = gateway.fresh_user_roles(actor)
        return (
            isinstance(roles, tuple)
            and not any(role.casefold() in ("administrator", "system manager") for role in roles)
            and _framework_roles_match(gateway, actor, roles)
            and gateway.native_patient_can_create() is True
        )
    except Exception:
        return False


def ordinary_registration_configured_for(gateway, view, role, *, roles=None):
    """Check ordinary registration eligibility after production REC selection."""
    try:
        if (
            role != "REC"
            or not _ordinary_registration_marked(gateway)
            or gateway.setting(_ENROLLED_WRITE_SETTING_NAME) is not True
            or _ordinary_operation_secret(gateway) is None
            or not policy.is_valid_session(view)
            or view.user != gateway.frappe.session.user
            or view.sid != gateway.frappe.session.sid
        ):
            return False
        return ordinary_registration_native_preflight(gateway, view.user, roles=roles)
    except Exception:
        return False


def bind_enrolled_registration_create(gateway, body, csrf_token) -> OrdinaryRegistrationBinding:
    """Bind an ordinary REC create candidate without taking authority locks."""
    common.begin(gateway)
    if (
        not _ordinary_registration_marked(gateway)
        or not _request_is_post(gateway)
        or gateway.setting(_ENROLLED_WRITE_SETTING_NAME) is not True
    ):
        _deny(gateway)
    view, _roles = _selected_registration_actor(gateway, current_actor=False)
    if gateway.csrf_token_valid(csrf_token) is not True:
        _deny(gateway)
    secret = _ordinary_operation_secret(gateway)
    if secret is None:
        _deny(gateway)
    try:
        payload = validate_registration_create(body, ordinary=True)
        digest = operation_digest(secret, payload)
    except Exception:
        _deny(gateway)
    return OrdinaryRegistrationBinding(
        context=RegistrationContext(
            site=gateway.site,
            actor=view.user,
            session_identity=view.sid,
            operation_secret=secret,
            clinic_authorized=True,
            csrf_authorized=True,
            settings_allowed=True,
            owner_only=False,
        ),
        operation=RegistrationOperation(
            gateway.site, view.user, "create", payload["operation_key"], digest,
        ),
    )


def _valid_ordinary_binding(binding):
    if type(binding) is not OrdinaryRegistrationBinding:
        return False
    context, operation = binding.context, binding.operation
    return (
        type(context) is RegistrationContext
        and type(operation) is RegistrationOperation
        and context.site == operation.site != U1_SITE
        and context.actor == operation.actor
        and type(context.session_identity) is str
        and bool(context.session_identity)
        and type(context.operation_secret) is bytes
        and len(context.operation_secret) == 32
        and context.clinic_authorized is True
        and context.csrf_authorized is True
        and context.settings_allowed is True
        and context.owner_only is False
    )


def reauthorize_enrolled_registration_create(gateway, binding, locked_operation, csrf_token) -> bool:
    """Recheck ordinary REC and native Create; caller owns the exact row lock."""
    try:
        if (
            not _valid_ordinary_binding(binding)
            or type(locked_operation) is not RegistrationOperation
            or locked_operation != binding.operation
        ):
            return False
        context = binding.context
        gateway.refresh_site_config()
        if (
            gateway.site != context.site
            or not _ordinary_registration_marked(gateway)
            or gateway.setting(_ENROLLED_WRITE_SETTING_NAME) is not True
            or not _request_is_post(gateway)
        ):
            return False
        secret_text = gateway.setting(_ENROLLED_SECRET_SETTING_NAME)
        if (
            not isinstance(secret_text, str)
            or _DIGEST_RE.fullmatch(secret_text) is None
            or not hmac.compare_digest(bytes.fromhex(secret_text), context.operation_secret)
        ):
            return False
        view, _roles = _selected_registration_actor(gateway, current_actor=True)
        if (
            view.user != context.actor
            or view.sid != context.session_identity
            or gateway.csrf_token_valid(csrf_token) is not True
        ):
            return False
        return gateway.native_patient_can_create() is True
    except Exception:
        return False


def authorize_enrolled_registration_status(gateway, operation_key, csrf_token) -> str:
    """Authorize read-only status for the current enrolled REC browser actor."""
    common.begin(gateway)
    if (
        not _ordinary_registration_marked(gateway)
        or not _request_is_post(gateway)
        or not isinstance(operation_key, str)
        or OPERATION_KEY_RE.fullmatch(operation_key) is None
        or operation_key.startswith("clinic-ui-")
    ):
        _deny(gateway)
    view, _roles = _selected_registration_actor(gateway, current_actor=True)
    if gateway.csrf_token_valid(csrf_token) is not True:
        _deny(gateway)
    return view.user


def authorize_registration_genders(gateway):
    """Authorize the selected REC GET lane; the native Gender reader is separate."""
    common.begin(gateway)
    try:
        if gateway.frappe.local.request.method != "GET":
            _deny(gateway)
    except AttributeError:
        _deny(gateway)
    view, roles = _selected_registration_actor(gateway, current_actor=False)
    if gateway.site != U1_SITE:
        if not ordinary_registration_configured_for(gateway, view, "REC", roles=roles):
            _deny(gateway)
        return view
    entry, secret = _validated_gate_settings(gateway, view.user)
    if not registration_configured_for(gateway, view.user):
        _deny(gateway)
    return RegistrationContext(
        site=gateway.site,
        actor=view.user,
        session_identity=view.sid,
        operation_secret=secret,
        clinic_authorized=True,
        csrf_authorized=False,
        settings_allowed=True,
        owner_only=True,
    )


def reauthorize_registration_binding(gateway, binding, csrf_token):
    """Revalidate selected REC, locked role parity and exact gate in Tx B.

    The injected transaction port must additionally recheck fresh native Patient
    document ACL, User Permission and share parity before staging any write.
    """
    if type(binding) is not RegistrationBinding:
        _deny(gateway)
    if not _request_is_post(gateway):
        _deny(gateway)
    context = binding.context
    view, _roles = _selected_registration_actor(gateway)
    if gateway.csrf_token_valid(csrf_token) is not True:
        _deny(gateway)
    entry, secret = _validated_gate_settings(gateway, view.user)
    if (
        gateway.site != context.site
        or view.user != context.actor
        or view.sid != context.session_identity
        or not hmac.compare_digest(secret, context.operation_secret)
        or binding.operation.site != context.site
        or binding.operation.actor != context.actor
        or binding.operation.operation_key != entry["operation_key"]
        or not hmac.compare_digest(
            binding.operation.digest, entry["payload_digest"]
        )
    ):
        _deny(gateway)
    return True

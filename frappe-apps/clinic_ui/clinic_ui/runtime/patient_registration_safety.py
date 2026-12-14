"""Unwired, read-only safety guard for the separately authorized U1 case."""

import hashlib
import hmac
import json
import re
import sys
from pathlib import Path
from types import FunctionType

from clinic_ui.core.patient_write import MOBILE_DIGITS_RE


_DOCTYPES = ("Patient", "Customer", "Contact")
_RULES = (
    ("Workflow", "document_type", {"is_active": 1}),
    ("Assignment Rule", "document_type", {"disabled": 0}),
    ("Notification", "document_type", {"enabled": 1}),
    ("Server Script", "reference_doctype", {"script_type": "DocType Event", "disabled": 0}),
)
_HEALTHCARE_CHECKS = (
    ("collect_registration_fee", 0),
    ("send_registration_msg", 0),
    ("link_customer_to_patient", 1),
)
_GOOGLE_CHECKS = ("pulled_from_google_contacts", "sync_with_google_contacts")
_HOOKS_KEY = "clinic_ui_patient_registration_hooks_sha256"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_EVENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_HOOK = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
_CALL_LOG = (
    "SET STATEMENT max_statement_time=1 FOR SELECT 1 FROM `tabCall Log` "
    "WHERE (`from` LIKE %s OR `to` LIKE %s) LIMIT 1"
)


def _healthcare_safe(frappe):
    doctype = "Healthcare Settings"
    meta = frappe.get_meta(doctype, cached=False)
    for field, expected in _HEALTHCARE_CHECKS:
        if getattr(meta.get_field(field), "fieldtype", None) != "Check":
            return False
        value = frappe.db.get_single_value(doctype, field, cache=False)
        if type(value) is not int or value != expected:
            return False
    return True


def _contact_defaults_safe(gateway):
    meta = gateway.frappe.get_meta("Contact", cached=False)
    for field in _GOOGLE_CHECKS:
        df = meta.get_field(field)
        if getattr(df, "fieldtype", None) != "Check" or getattr(df, "default", None) not in (0, "0"):
            return False
    return gateway.native_registration_contact_defaults_safe() is True


def _hook_manifest_matches(gateway):
    expected = gateway.setting(_HOOKS_KEY)
    if not isinstance(expected, str) or _SHA256.fullmatch(expected) is None:
        return False
    hooks = gateway.frappe.get_hooks("doc_events", default={})
    if not isinstance(hooks, dict):
        return False
    selected = {}
    for scope in ("*", *_DOCTYPES):
        events = hooks.get(scope, {})
        if not isinstance(events, dict):
            return False
        for event, paths in events.items():
            if (
                not isinstance(event, str) or _EVENT.fullmatch(event) is None
                or not isinstance(paths, (list, tuple)) or not paths
                or any(not isinstance(path, str) or _HOOK.fullmatch(path) is None for path in paths)
            ):
                return False
        selected[scope] = events
    canonical = json.dumps(selected, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hmac.compare_digest(hashlib.sha256(canonical.encode("ascii")).hexdigest(), expected)


def _no_call_log_match(frappe, suffix):
    # Dedicated cursor avoids Frappe's SQL wrapper logging the bound value.
    cursor = frappe.db._conn.cursor()
    try:
        pattern = "%" + suffix
        cursor.execute(_CALL_LOG, (pattern, pattern))
        return cursor.fetchone() is None and type(cursor.rowcount) is int and cursor.rowcount == 0
    finally:
        cursor.close()


def registration_settings_safe(gateway, fields) -> bool:
    """Require U1's exact settings and no pre-existing Call Log suffix match.

    Caller supplies the exact external U1 binding, same transaction, validated
    fields, and separately reviewed installed source/schema. No writes or
    claim about concurrent or future effects.
    """
    try:
        mobile = fields.get("mobile")
        if not isinstance(mobile, str) or MOBILE_DIGITS_RE.fullmatch(mobile) is None:
            return False
        suffix = mobile.lstrip("+").lstrip("0")
        frappe = gateway.frappe
        if (
            not suffix or frappe.conf.db_type != "mariadb"
            or not _healthcare_safe(frappe) or not _hook_manifest_matches(gateway)
            or not _contact_defaults_safe(gateway)
        ):
            return False
        for doctype in _DOCTYPES:
            for rule, field, conditions in _RULES:
                if frappe.db.exists(rule, {field: doctype, **conditions}) is not None:
                    return False
        return _no_call_log_match(frappe, suffix)
    except Exception:
        return False


# Phase 1 reviewed runtime.automation: canonical hooks first, then the same
# graph, resolved source files, controller MROs and actual normalizer source.
_ORDINARY_HOOKS_SHA256 = "61c4e21eb9abb1d1d9040ebc74473688a4939eff999a11563cd92151b59effe0"
_ORDINARY_EFFECT_PROFILE_SHA256 = "eda1b96d4d1d1c1ed3790dbb8a6743d3d493a4ba2b7e5e66a49c8779600c801e"
_ORDINARY_CALL_HOOK = "erpnext.telephony.doctype.call_log.call_log.link_existing_conversations"
_ORDINARY_NORMALIZER = "erpnext.crm.doctype.utils.strip_number"
_ORDINARY_HEALTHCARE_DISABLED = (
    "send_appointment_confirmation", "send_appointment_reminder",
    "enable_free_follow_ups", "apply_free_follow_ups_on_encounters",
)


def _canonical_digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _ordinary_hook_graph(frappe):
    hooks = frappe.get_doc_hooks()
    if not isinstance(hooks, dict):
        return None
    selected = {}
    for scope in ("*", *_DOCTYPES):
        events = hooks.get(scope, {})
        if not isinstance(events, dict):
            return None
        selected[scope] = {}
        for event, paths in events.items():
            if (
                not isinstance(event, str) or _EVENT.fullmatch(event) is None
                or not isinstance(paths, (list, tuple)) or not paths
                or any(not isinstance(path, str) or _HOOK.fullmatch(path) is None for path in paths)
            ):
                return None
            selected[scope][event] = tuple(paths)
    return selected


def _ordinary_callable(frappe, path):
    module_name, name = path.rsplit(".", 1)
    function = frappe.get_attr(path)
    module = sys.modules[module_name]
    if (
        type(function) is not FunctionType
        or vars(module).get(name) is not function
        or function.__globals__ is not vars(module)
        or function.__module__ != module_name
        or function.__qualname__ != name
        or function.__code__.co_qualname != name
    ):
        raise ValueError("ordinary callable unavailable")
    source = Path(function.__code__.co_filename).resolve(strict=True)
    if source != Path(module.__file__).resolve(strict=True):
        raise ValueError("ordinary callable source unavailable")
    return function, source


def _ordinary_source_pin(apps, source, sources):
    relative = source.relative_to(apps).as_posix()
    if source not in sources:
        sources[source] = source.read_bytes()
    return {"path": relative, "sha256": hashlib.sha256(sources[source]).hexdigest()}


def _ordinary_effect_profile_matches(frappe):
    hooks = _ordinary_hook_graph(frappe)
    if hooks is None or not hmac.compare_digest(_canonical_digest(hooks), _ORDINARY_HOOKS_SHA256):
        return False
    frappe_file = Path(frappe.__file__).resolve(strict=True)
    if frappe_file.parts[-3:] != ("frappe", "frappe", "__init__.py"):
        return False
    apps = frappe_file.parents[2]
    sources = {}
    hook_sources = {}
    resolved_hooks = {}
    for events in hooks.values():
        for paths in events.values():
            for path in paths:
                if path in hook_sources:
                    continue
                function, source = _ordinary_callable(frappe, path)
                hook_sources[path] = _ordinary_source_pin(apps, source, sources)
                resolved_hooks[path] = function
    call_hook = resolved_hooks[_ORDINARY_CALL_HOOK]
    normalizer, source = _ordinary_callable(frappe, _ORDINARY_NORMALIZER)
    normalizer_pin = _ordinary_source_pin(apps, source, sources)
    if (
        call_hook.__code__.co_varnames[:2] != ("doc", "state")
        or call_hook.__globals__.get("strip_number") is not normalizer
        or normalizer_pin["path"] != "erpnext/erpnext/crm/doctype/utils.py"
    ):
        return False

    from frappe.model.document import get_controller

    controllers = {}
    for doctype in _DOCTYPES:
        controller = get_controller(doctype)
        if not isinstance(controller, type):
            return False
        controllers[doctype] = []
        for cls in controller.__mro__:
            if cls is object:
                continue
            module = sys.modules[cls.__module__]
            if vars(module).get(cls.__qualname__) is not cls:
                return False
            source = Path(module.__file__).resolve(strict=True)
            pin = _ordinary_source_pin(apps, source, sources)
            controllers[doctype].append([cls.__module__, cls.__qualname__, pin["path"], pin["sha256"]])
    manifest = {
        "hooks": hooks, "hook_sources": hook_sources, "controllers": controllers,
        "strip_number": normalizer_pin["sha256"],
    }
    return hmac.compare_digest(_canonical_digest(manifest), _ORDINARY_EFFECT_PROFILE_SHA256)


def ordinary_registration_settings_safe(gateway, fields) -> bool:
    """Require the pinned ordinary profile without U1's Call Log suffix probe."""
    try:
        mobile = fields.get("mobile")
        if not isinstance(mobile, str) or MOBILE_DIGITS_RE.fullmatch(mobile) is None:
            return False
        frappe = gateway.frappe
        if frappe.conf.db_type != "mariadb":
            return False
        for flag in ("in_test", "in_install"):
            value = frappe.flags.get(flag)
            if value is not None and value is not False:
                return False
        if not _healthcare_safe(frappe):
            return False
        for field in _ORDINARY_HEALTHCARE_DISABLED:
            value = frappe.db.get_single_value("Healthcare Settings", field, cache=False)
            if type(value) is not int or value != 0:
                return False
        for doctype in _DOCTYPES:
            for rule, field, conditions in _RULES:
                if frappe.db.exists(rule, {field: doctype, **conditions}) is not None:
                    return False
        return _ordinary_effect_profile_matches(frappe) and _contact_defaults_safe(gateway)
    except Exception:
        return False

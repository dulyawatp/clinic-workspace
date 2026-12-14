"""Read-only, target-independent attestation for the first Owner assignment release.

The trusted deployer supplies an assignment marker via
CLINIC_UI_OWNER_ASSIGNMENT_MARKER_PATH, outside the sites tree on a read-only
mount, with its exact SHA-256 in clinic_ui_owner_assignment_marker_sha256.
This policy does not prove transaction ownership, serialized authorization,
target eligibility, absence of configured automation, or native callback effects.
"""
import hashlib
import hmac
import importlib
import json
import os
from pathlib import Path
import re
import stat
from types import FunctionType

from clinic_ui.core import config
from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.core import role_assignment_review_schema as schema
from clinic_ui.core.production_enrollment import _unique_object
from clinic_ui.runtime.production_site import enrolled


_MARKER_ENV = "CLINIC_UI_OWNER_ASSIGNMENT_MARKER_PATH"
_MARKER_DIGEST = "clinic_ui_owner_assignment_marker_sha256"
_MARKER_KEYS = {
    "version", "site", "production_marker_sha256", "owner", "mgr_roles",
    "catalog", "source_sha256", "hooks_sha256",
}
_MAX_MARKER_BYTES = 16 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}")
_DB_ACCOUNT = re.compile(r"([A-Za-z0-9_.-]+)@([A-Za-z0-9_.:%-]+)")
_APPS = {"frappe", "erpnext", "healthcare", "clinic_ui", "clinic_photos"}
_USER = "frappe.core.doctype.user.user"
_DOCUMENT = "frappe.model.document"
# Pinned release source from the 18093 evidence and pinned app-file snapshot.
_NATIVE_SOURCE_PINS = {
    _USER: "9b8cef481ac0508fcc14fc57fd7d30b2ebc717e2ad631ed6da668ba07b02dd9b",
    _DOCUMENT: "4c1bf95413517c7deed5ae2edd24a38cadf0e21869e0710c80ad62aaada459b3",
    "erpnext.setup.doctype.employee.employee": "d28dc53db69b294bfa55f13081a2fc65444c3974e95066d3e41bf8e1bb3719a5",
    "erpnext.portal.utils": "1ac75b44df39937d0774f1d29400d31149025f7f055e26aa80f11692c1a83a3d",
    "frappe.contacts.doctype.contact.contact": "0d2d444dbd4bee8b001bfec7b4eab92bdbbd720fdc8694daa17a6c4ba54f8674",
}
_DOC_EVENTS_SHA256 = "9b0a16e31c66773b6f353b0e34437ac96e890e219a159546ac5ea4ae2612afc2"
_CLASS_HOOKS = ("override_doctype_class", "extend_doctype_class")
_PERMISSION_HOOKS = {
    "has_permission": f"{_USER}.has_permission",
    "permission_query_conditions": f"{_USER}.get_permission_query_conditions",
}
_USER_CHILDREN = (
    ("roles", "Has Role", 0),
    ("user_emails", "User Email", 0),
    ("block_modules", "Block Module", 0),
    ("defaults", "DefaultValue", 0),
    ("social_logins", "User Social Login", 0),
    ("role_profiles", "User Role Profile", 0),
    ("active_sessions", "User Session Display", 1),
)
# Native save synchronizes all nonvirtual User children, not only roles.
# Includes direct conditional writes and known synchronous wildcard-hook
# writes; caller must separately constrain which of those hooks can do work.
_TABLES = (
    schema.TABLE, "tabUser",
    *(f"tab{child}" for _, child, virtual in _USER_CHILDREN if not virtual),
    "tabDocShare", "tabComment", "tabNotification Settings",
    "tabNotification Subscribed Document", "tabVersion", "tabFile",
    "tabWorkflow Action", "tabWorkflow Action Permitted Role", "tabToDo",
    "tabPermission Log", "tabUser Permission", "tabMilestone",
)
_TABLE_FILTER = (
    "BINARY TABLE_SCHEMA = BINARY DATABASE() AND BINARY TABLE_NAME IN ("
    + ", ".join("BINARY %s" for _ in _TABLES) + ")"
)
_TRIGGER_FILTER = _TABLE_FILTER.replace("TABLE_SCHEMA", "EVENT_OBJECT_SCHEMA").replace(
    "TABLE_NAME", "EVENT_OBJECT_TABLE"
)


def _canonical_digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _read_marker(frappe, conf):
    path = os.environ.get(_MARKER_ENV, "")
    digest = conf.get(_MARKER_DIGEST)
    sites = Path(frappe.get_site_path("private")).absolute().parent.parent.resolve(strict=True)
    if (
        not os.path.isabs(path) or path != os.path.realpath(path)
        or os.path.commonpath((path, str(sites))) in (path, str(sites))
        or not isinstance(digest, str) or _SHA256.fullmatch(digest) is None
    ):
        return None
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as handle:
        details = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(details.st_mode)
            or details.st_uid not in (0, os.geteuid())
            or stat.S_IMODE(details.st_mode) not in (0o400, 0o440, 0o444)
            or details.st_size > _MAX_MARKER_BYTES
            or not os.fstatvfs(handle.fileno()).f_flag & os.ST_RDONLY
        ):
            return None
        raw = handle.read(_MAX_MARKER_BYTES + 1)
    if len(raw) > _MAX_MARKER_BYTES or not hmac.compare_digest(
        hashlib.sha256(raw).hexdigest(), digest
    ):
        return None
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)


def _settings_match(marker, site, conf):
    if not isinstance(marker, dict) or set(marker) != _MARKER_KEYS:
        return False
    owner = marker["owner"]
    mgr_roles = marker["mgr_roles"]
    raw_map = conf.get("clinic_ui_production_role_map")
    role_map = dict(config._role_map(raw_map) or ())
    catalog = _canonical_digest(assignment.release_catalog_definition())
    return (
        type(marker["version"]) is int and marker["version"] == 1
        and marker["site"] == site
        and marker["production_marker_sha256"] == conf.get("clinic_ui_production_marker_sha256")
        and conf.get("clinic_ui_owner_role_assignment_enabled") is True
        and assignment.site_owner_identity_matches(
            owner, conf.get("clinic_ui_owner_role_assignment_owner_user"),
            site, conf.get("clinic_ui_owner_role_assignment_site"),
        )
        and owner == owner.strip() and len(owner) <= 140
        and isinstance(mgr_roles, list) and bool(mgr_roles)
        and raw_map.get("MGR") == mgr_roles and role_map.get("MGR") == tuple(mgr_roles)
        and _canonical_digest(marker["catalog"]) == catalog
        and _canonical_digest(conf.get("clinic_ui_owner_role_assignment_catalog")) == catalog
    )


def _select_doc_events(events):
    # Absent/malformed hook results must not compare equal to the reviewed graph.
    return {scope: events[scope] for scope in ("User", "*")}


def _hook_graph(frappe):
    events = _select_doc_events(frappe.get_hooks("doc_events", default={}))
    if (
        _canonical_digest(events) != _DOC_EVENTS_SHA256
        or _canonical_digest(_select_doc_events(frappe.get_doc_hooks())) != _DOC_EVENTS_SHA256
    ):
        return None
    graph = {"doc_events": events}
    for key in _CLASS_HOOKS:
        relevant = frappe.get_hooks(key, default={}).get("User", [])
        if relevant != []:
            return None
        graph[key] = {"User": relevant}
    for key, handler in _PERMISSION_HOOKS.items():
        hooks = frappe.get_hooks(key, default={})
        relevant = {scope: hooks.get(scope, []) for scope in ("User", "Has Role", "*")}
        if relevant != {"User": [handler], "Has Role": [], "*": []}:
            return None
        graph[key] = relevant
    return graph


def _source_pins(frappe, paths):
    modules = {name: importlib.import_module(name) for name in _NATIVE_SOURCE_PINS}
    for path in paths:
        name, symbol = path.rsplit(".", 1)
        if name not in modules:
            modules[name] = importlib.import_module(name)
        module = modules[name]
        handler = frappe.get_attr(path)
        if (
            type(handler) is not FunctionType or vars(module).get(symbol) is not handler
            or handler.__globals__ is not vars(module) or handler.__module__ != name
            or handler.__qualname__ != symbol or handler.__code__.co_qualname != symbol
            or Path(handler.__code__.co_filename).resolve(strict=True)
            != Path(module.__file__).resolve(strict=True)
        ):
            return None
    user, document = modules[_USER].User, modules[_DOCUMENT]
    if document.get_controller("User") is not user or document.Document not in user.__mro__:
        return None
    return {
        name: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
        for name, module in modules.items()
    }


def _native_matches(frappe, marker):
    apps = frappe.get_installed_apps()
    if not isinstance(apps, (list, tuple)) or len(apps) != len(_APPS) or set(apps) != _APPS:
        return False
    graph = _hook_graph(frappe)
    if graph is None or _canonical_digest(graph) != marker["hooks_sha256"]:
        return False
    paths = {
        path for events in graph["doc_events"].values()
        for handlers in events.values() for path in handlers
    } | set(_PERMISSION_HOOKS.values())
    pins = marker["source_sha256"]
    if (
        not isinstance(pins, dict)
        or set(pins) != set(_NATIVE_SOURCE_PINS) | {path.rsplit(".", 1)[0] for path in paths}
        or any(not isinstance(pin, str) or _SHA256.fullmatch(pin) is None for pin in pins.values())
        or any(pins.get(name) != digest for name, digest in _NATIVE_SOURCE_PINS.items())
        or _source_pins(frappe, paths) != pins
    ):
        return False
    meta = frappe.get_meta("User")
    children = [
        (field.fieldname, field.options, int(field.is_virtual or 0))
        for field in meta.get_table_fields(include_computed=True)
    ]
    return not meta.is_virtual and sorted(children) == sorted(_USER_CHILDREN)


def _database_matches(connection, db_name):
    cursor = connection.cursor()
    try:
        cursor.execute("SELECT DATABASE(), CURRENT_USER()")
        rows = tuple(cursor.fetchall())
        if (
            len(rows) != 1 or len(rows[0]) != 2 or rows[0][0] != db_name
            or not isinstance(rows[0][1], str)
        ):
            return False
        account = _DB_ACCOUNT.fullmatch(rows[0][1])
        if not account:
            return False
        user, host = account.groups()
        grantee = f"'{user}'@'{host}'"
        # Prove a direct current-account schema grant, not an empty visibility-
        # filtered trigger result. No role inference or unrelated grant records.
        cursor.execute(
            "SELECT PRIVILEGE_TYPE FROM information_schema.SCHEMA_PRIVILEGES "
            "WHERE BINARY TABLE_SCHEMA = BINARY DATABASE() "
            "AND BINARY GRANTEE = BINARY %s AND PRIVILEGE_TYPE = 'TRIGGER'",
            (grantee,),
        )
        if tuple(cursor.fetchall()) != (("TRIGGER",),):
            return False
        cursor.execute(
            "SELECT TABLE_NAME, TABLE_TYPE, ENGINE FROM information_schema.TABLES WHERE "
            + _TABLE_FILTER, _TABLES,
        )
        if set(cursor.fetchall()) != {(table, "BASE TABLE", "InnoDB") for table in _TABLES}:
            return False
        cursor.execute(
            "SELECT EVENT_OBJECT_TABLE FROM information_schema.TRIGGERS WHERE "
            + _TRIGGER_FILTER + " LIMIT 1", _TABLES,
        )
        if cursor.fetchall():
            return False
        cursor.execute(schema.SHOW_CREATE)
        return schema.reviewed_definition(cursor.fetchall())
    finally:
        cursor.close()


def attest_site_policy(frappe, site, conf, connection) -> bool:
    """Check this request's live site and connection; never use another connection."""
    try:
        db_name = conf.get("db_name")
        if (
            connection is None or frappe.db._conn is not connection
            or frappe.conf.get("db_type") != "mariadb"
            or not isinstance(db_name, str) or not db_name or frappe.conf.get("db_name") != db_name
            or not enrolled(frappe, site, conf)
        ):
            return False
        marker = _read_marker(frappe, conf)
        return (
            _settings_match(marker, site, conf)
            and _native_matches(frappe, marker)
            and frappe.db._conn is connection
            and _database_matches(connection, db_name)
            and frappe.db._conn is connection
        )
    except Exception:
        return False

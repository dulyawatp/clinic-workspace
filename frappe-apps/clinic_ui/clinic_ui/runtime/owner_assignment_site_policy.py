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
_CONTACT = "frappe.contacts.doctype.contact.contact"
_USER_PERMISSION = "frappe.core.doctype.user_permission.user_permission"
# Pinned release source from the 18093 evidence and pinned app-file snapshot.
_NATIVE_SOURCE_PINS = {
    _USER: "9b8cef481ac0508fcc14fc57fd7d30b2ebc717e2ad631ed6da668ba07b02dd9b",
    _DOCUMENT: "4c1bf95413517c7deed5ae2edd24a38cadf0e21869e0710c80ad62aaada459b3",
    "erpnext.setup.doctype.employee.employee": "d28dc53db69b294bfa55f13081a2fc65444c3974e95066d3e41bf8e1bb3719a5",
    "erpnext.portal.utils": "1ac75b44df39937d0774f1d29400d31149025f7f055e26aa80f11692c1a83a3d",
    _CONTACT: "0d2d444dbd4bee8b001bfec7b4eab92bdbbd720fdc8694daa17a6c4ba54f8674",
}
# Generic User edit has no assignment marker. Pin the same reviewed hook
# closure directly: Frappe 2fcb9397, ERPNext ade850bb, Marley dda107b2.
_USER_WRITE_SOURCE_PINS = {
    **_NATIVE_SOURCE_PINS,
    "erpnext.setup.doctype.transaction_deletion_record.transaction_deletion_record": "1945986d75525c4a151bd89ca85f09260725f95cb963faa3f3176e29c142b9eb",
    "erpnext.support.doctype.service_level_agreement.service_level_agreement": "64490465bee6168e46af3a60ba8d4c04ec3fa9e8c6a35dda62ade09ad7fc869a",
    "frappe.automation.doctype.assignment_rule.assignment_rule": "28501c963308e99248554f45f5a3e1ade77da6a9512cb3c2c1550a48c3f16a88",
    "frappe.automation.doctype.milestone_tracker.milestone_tracker": "9393b4bcd85f7dd9c9bcf06cdbb0a3c1e59b2862ba5ef548392d32b4362afa27",
    "frappe.core.doctype.file.utils": "e80de53319bb97b3ecdff1c1477d5280c6f8b86fcf98bacbad8f11ffba747488",
    "frappe.core.doctype.permission_log.permission_log": "bc039754303f6d730ec7d28f1ad9f761b3d64160eeb282b0be28c68288bd3d00",
    "frappe.core.doctype.user_type.user_type": "ab276c1ec53c04fe2689f82c7c899988452be08a0f9ddba78a4497e49dc9a3e9",
    "frappe.desk.notifications": "03364493e2a28ad04156f049f2b8266c645566c5ae89589712e90a444151c59c",
    "frappe.search.sqlite_search": "aa64860076734a5549736cd9b088c1553266005bd0ecc27b889bce9222db9f22",
    "frappe.workflow.doctype.workflow_action.workflow_action": "276ac8f68512c92c521e34efe2a4928c20330fb0c8085af0ca1bc64e3141183c",
    "healthcare.healthcare.doctype.patient_history_settings.patient_history_settings": "8e7014737bcc1ebe31565339fe8741d1e3ae77ce475d3511760a3dc9e225cac8",
}
_USER_PERMISSION_SOURCE_PINS = {
    "frappe.permissions": "403a611e0c4d65b0a91eefe633b8700e8550e5ac6cd20ce2c53df6c15d9167cb",
    "frappe.model.meta": "80c16cb2e4294589ad49c2e0ca286dcb304f9826179c54c52df557ce7d34b101",
    "frappe.core.doctype.domain_settings.domain_settings": "01d275fed5f60127cb252d8a809edff13d59cd02a9f71aac57310a577cf68008",
    _USER_PERMISSION: "79331ad9c35f82701975111eaad8dd572a31d6039876509f6b200b0c0cdf610d",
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
_USER_WRITE_TABLES = (
    "tabUser",
    *(f"tab{child}" for _, child, virtual in _USER_CHILDREN if not virtual),
    "tabDocShare", "tabComment", "tabNotification Settings",
    "tabNotification Subscribed Document", "tabVersion", "tabFile",
    "tabWorkflow Action", "tabWorkflow Action Permitted Role", "tabToDo",
    "tabPermission Log", "tabUser Permission", "tabMilestone",
)
# Pinned effective table fields (including both Notification Settings
# MultiSelects). All linked-operation additions here are physical.
_LINKED_PARENT_FIELDS = {
    "Healthcare Practitioner": (
        ("practitioner_schedules", "Table", "Practitioner Service Unit Schedule"),
        ("accounts", "Table", "Party Account"),
    ),
    "Contact": (
        ("links", "Table", "Dynamic Link"),
        ("email_ids", "Table", "Contact Email"),
        ("phone_nos", "Table", "Contact Phone"),
    ),
    "User Permission": (),
    "Notification Settings": (
        ("subscribed_documents", "Table MultiSelect", "Notification Subscribed Document"),
        ("email_notification_types", "Table MultiSelect", "Notification Type Preference"),
    ),
}
_LINKED_CHILDREN = tuple(child for fields in _LINKED_PARENT_FIELDS.values() for _, _, child in fields)
_LINKED_WRITE_TABLES = tuple(dict.fromkeys((
    *_USER_WRITE_TABLES,
    *(f"tab{name}" for name in (*_LINKED_PARENT_FIELDS, *_LINKED_CHILDREN)),
)))
_CONTACT_ACCESS = "frappe.contacts.address_and_contact"
_NOTIFICATION_SETTINGS = "frappe.desk.doctype.notification_settings.notification_settings"
_PRACTITIONER = "healthcare.healthcare.doctype.healthcare_practitioner.healthcare_practitioner"
_GOOGLE_CONTACTS = "frappe.integrations.doctype.google_contacts.google_contacts"
_CALL_LOG = "erpnext.telephony.doctype.call_log.call_log"
_CRM = "erpnext.crm.utils"
_ISSUE = "erpnext.support.doctype.issue.issue"
_LINKED_CONTROLLERS = {
    "User": (_USER, "User"),
    "Contact": (_CONTACT, "Contact"),
    "Notification Settings": (_NOTIFICATION_SETTINGS, "NotificationSettings"),
    "User Permission": (_USER_PERMISSION, "UserPermission"),
    "Healthcare Practitioner": (_PRACTITIONER, "HealthcarePractitioner"),
}
_LINKED_HOOK_SOURCE_PINS = {
    _USER_PERMISSION: _USER_PERMISSION_SOURCE_PINS[_USER_PERMISSION],
    _NOTIFICATION_SETTINGS: "4457f62982e5104117b6c0f287497003d976d3f2fb24f523b994a3749d564da6",
    _PRACTITIONER: "55f01ecd6a3dd1c2954a9e9c79cb6ecccf8e78add473fec907c126b02c18a0b2",
    _CONTACT_ACCESS: "c297d750ffac709a4f975dcf2f7f2f3fe199f37d87378319be42f019fb7caade",
    _GOOGLE_CONTACTS: "f5c6c60f303ce511f77f91b2ed8f2c90c096e472c118f32579640d40f618d123",
    _CALL_LOG: "34370e8e2ef64df42c14e37487226af8e4ad9f2c0dd45c7273b37643a8929026",
    _CRM: "ef593d736c067baeead4b8f41ea1aa43e4f71a65bf308d0cf00a1d1e195b4f46",
    _ISSUE: "90dfa78debd44dc9eb09340dd25c7ddf24905f1daa670977512884537eb83122",
}
# Naming is used by the linked inserts but is not a controller or hook target.
_LINKED_NAMING_SOURCE_PIN = "9cf7a22f359c975fec3e6fcd3b71fe056b1d2906675ea5487ce060829793572f"
# Frappe then ERPNext append to Contact.after_insert in installed-app order.
_CONTACT_DOC_EVENTS = {
    "validate": [f"{_CRM}.update_lead_phone_numbers"],
    "after_insert": [
        f"{_GOOGLE_CONTACTS}.insert_contacts_to_google_contacts",
        f"{_CALL_LOG}.link_existing_conversations",
    ],
    "on_update": [f"{_GOOGLE_CONTACTS}.update_contacts_to_google_contacts"],
    "on_trash": [f"{_ISSUE}.update_issue"],
}
_LINKED_PERMISSION_HOOKS = {
    "has_permission": {
        "User": [_PERMISSION_HOOKS["has_permission"]],
        "Contact": [f"{_CONTACT_ACCESS}.has_permission"],
        "Notification Settings": [f"{_NOTIFICATION_SETTINGS}.has_permission"],
    },
    "permission_query_conditions": {
        "User": [_PERMISSION_HOOKS["permission_query_conditions"]],
        "Contact": [f"{_CONTACT_ACCESS}.get_permission_query_conditions_for_contact"],
        "Notification Settings": [f"{_NOTIFICATION_SETTINGS}.get_permission_query_conditions"],
    },
}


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


def _reviewed_function(module, handler, name, qualname):
    return (
        type(handler) is FunctionType and handler.__globals__ is vars(module)
        and handler.__module__ == name
        and handler.__qualname__ == qualname and handler.__code__.co_qualname == qualname
        and Path(handler.__code__.co_filename).resolve(strict=True)
        == Path(module.__file__).resolve(strict=True)
    )


def _reviewed_handler(frappe, path, modules):
    name, symbol = path.rsplit(".", 1)
    module = modules[name]
    handler = frappe.get_attr(path)
    return vars(module).get(symbol) is handler and _reviewed_function(module, handler, name, symbol)


def _source_pins(frappe, paths):
    modules = {name: importlib.import_module(name) for name in _NATIVE_SOURCE_PINS}
    for path in paths:
        name = path.rsplit(".", 1)[0]
        if name not in modules:
            modules[name] = importlib.import_module(name)
        if not _reviewed_handler(frappe, path, modules):
            return None
    user, document = modules[_USER].User, modules[_DOCUMENT]
    if document.get_controller("User") is not user or document.Document not in user.__mro__:
        return None
    return {
        name: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
        for name, module in modules.items()
    }


def _native_matches(frappe, marker=None):
    apps = frappe.get_installed_apps()
    if not isinstance(apps, (list, tuple)) or len(apps) != len(_APPS) or set(apps) != _APPS:
        return False
    graph = _hook_graph(frappe)
    if graph is None or (marker is not None and _canonical_digest(graph) != marker["hooks_sha256"]):
        return False
    paths = {
        path for events in graph["doc_events"].values()
        for handlers in events.values() for path in handlers
    } | set(_PERMISSION_HOOKS.values())
    pins = _USER_WRITE_SOURCE_PINS if marker is None else marker["source_sha256"]
    if (
        not isinstance(pins, dict)
        or set(pins) != set(_NATIVE_SOURCE_PINS) | {path.rsplit(".", 1)[0] for path in paths}
        or any(not isinstance(pin, str) or _SHA256.fullmatch(pin) is None for pin in pins.values())
        or any(pins.get(name) != digest for name, digest in _NATIVE_SOURCE_PINS.items())
        or _source_pins(frappe, paths) != pins
    ):
        return False
    if marker is None and any(
        hashlib.sha256(Path(importlib.import_module(module).__file__).read_bytes()).hexdigest() != digest
        for module, digest in _USER_PERMISSION_SOURCE_PINS.items()
    ):
        return False
    meta = frappe.get_meta("User")
    children = [
        (field.fieldname, field.options, int(field.is_virtual or 0))
        for field in meta.get_table_fields(include_computed=True)
    ]
    return not meta.is_virtual and sorted(children) == sorted(_USER_CHILDREN)


def _linked_doc_events(events, *, registered):
    scopes = {*_LINKED_CONTROLLERS, "*"}
    if not isinstance(events, dict):
        return None
    for key in events:
        if type(key) is str:
            continue
        # Frappe expands tuple registrations before dispatch. No reviewed tuple
        # targets these DocTypes, even if it duplicates a direct registration.
        if (
            not registered or type(key) is not tuple or not key
            or any(type(name) is not str for name in key) or scopes.intersection(key)
        ):
            return None
    relevant = {scope: events[scope] for scope in scopes if scope in events}
    if set(relevant) != {"User", "*", "Contact"} or any(
        not isinstance(methods, dict)
        or any(
            type(method) is not str or type(paths) is not list
            or any(type(path) is not str for path in paths)
            for method, paths in methods.items()
        )
        for methods in relevant.values()
    ):
        return None
    if (
        _canonical_digest(_select_doc_events(relevant)) != _DOC_EVENTS_SHA256
        or relevant["Contact"] != _CONTACT_DOC_EVENTS
    ):
        return None
    return relevant


def _linked_hook_scopes_match(frappe):
    relevant = {*_LINKED_CONTROLLERS, "Has Role", "*"}
    expected_hooks = dict.fromkeys(_CLASS_HOOKS, {}) | _LINKED_PERMISSION_HOOKS
    for key, expected in expected_hooks.items():
        hooks = frappe.get_hooks(key, default={})
        if not isinstance(hooks, dict) or any(type(scope) is not str for scope in hooks):
            return False
        selected = {scope: hooks[scope] for scope in relevant if scope in hooks}
        if any(
            type(paths) is not list or any(type(path) is not str for path in paths)
            for paths in selected.values()
        ) or selected != expected:
            return False
    return True


def _linked_controllers_match(modules):
    document = modules[_DOCUMENT]
    for doctype, (name, symbol) in _LINKED_CONTROLLERS.items():
        native = vars(modules[name]).get(symbol)
        if (
            type(native) is not type or native.__module__ != name or native.__qualname__ != symbol
            or native.__bases__ != (document.Document,)
            or document.get_controller(doctype) is not native
        ):
            return False
    user = modules[_USER]
    return _reviewed_function(user, vars(user.User).get("on_update"), _USER, "User.on_update")


def _observe_linked_creation_hooks(frappe):
    """Observe pinned linked dispatch in this process, not execution or approval.

    Caller must first prove the active site's database/connection with
    attest_linked_creation_storage, and retain that context for this call.
    Native lookups can populate framework caches. No callbacks are invoked.
    """
    try:
        apps = frappe.get_installed_apps()
        if not isinstance(apps, (list, tuple)) or len(apps) != len(_APPS) or set(apps) != _APPS:
            return False
        registered = _linked_doc_events(frappe.get_hooks("doc_events", default={}), registered=True)
        if registered is None or not _linked_hook_scopes_match(frappe):
            return False
        events = _linked_doc_events(frappe.get_doc_hooks(), registered=False)
        if events is None or events != registered:
            return False

        # Document.hook resolves DocType handlers first, then wildcard handlers
        # for that method, regardless of where the wildcard was registered.
        paths = {}
        wildcard = events["*"]
        for doctype in _LINKED_CONTROLLERS:
            specific = events.get(doctype, {})
            for method in dict.fromkeys((*specific, *wildcard)):
                for path in specific.get(method, []) + wildcard.get(method, []):
                    paths[path] = None
        for hooks in _LINKED_PERMISSION_HOOKS.values():
            for path, in hooks.values():
                paths[path] = None
        # Both the worker and the immediate enqueue branch resolve this path
        # with frappe.get_attr. The job itself is not inspected or executed.
        paths[f"{_USER}.create_contact"] = None

        naming = "frappe.model.naming"
        pins = {**_USER_WRITE_SOURCE_PINS, **_LINKED_HOOK_SOURCE_PINS, naming: _LINKED_NAMING_SOURCE_PIN}
        required = {_DOCUMENT, naming, *(name for name, _ in _LINKED_CONTROLLERS.values())}
        if set(pins) != required | {path.rsplit(".", 1)[0] for path in paths}:
            return False
        modules = {name: importlib.import_module(name) for name in pins}
        return (
            all(
                hashlib.sha256(Path(modules[name].__file__).read_bytes()).hexdigest() == digest
                for name, digest in pins.items()
            )
            and all(_reviewed_handler(frappe, path, modules) for path in paths)
            and _linked_controllers_match(modules)
        )
    except Exception:
        return False


def _check_matches(value, expected=0):
    return type(value) in (int, bool) and value == expected


def _linked_meta_matches(frappe):
    for name in (*_LINKED_PARENT_FIELDS, *_LINKED_CHILDREN):
        meta = frappe.get_meta(name)
        if (
            meta.name != name
            or not all(_check_matches(flag) for flag in (meta.issingle, meta.is_virtual, meta.custom))
            or not _check_matches(meta.istable, name in _LINKED_CHILDREN)
        ):
            return False
        expected = sorted(_LINKED_PARENT_FIELDS.get(name, ()))
        for include_computed in (True, False):
            fields = meta.get_table_fields(include_computed=include_computed)
            if (
                not isinstance(fields, (list, tuple))
                or not all(
                    _check_matches(field.is_virtual)
                    and _check_matches(getattr(field, "is_custom_field", 0))
                    for field in fields
                )
                or sorted((field.fieldname, field.fieldtype, field.options) for field in fields)
                != expected
            ):
                return False
    return True


def _database_matches(connection, db_name, *, receipt=True, write_tables=_USER_WRITE_TABLES):
    tables = (schema.TABLE, *write_tables) if receipt else write_tables
    table_filter = (
        "BINARY TABLE_SCHEMA = BINARY DATABASE() AND BINARY TABLE_NAME IN ("
        + ", ".join("BINARY %s" for _ in tables) + ")"
    )
    trigger_filter = table_filter.replace("TABLE_SCHEMA", "EVENT_OBJECT_SCHEMA").replace(
        "TABLE_NAME", "EVENT_OBJECT_TABLE"
    )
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
            + table_filter, tables,
        )
        if set(cursor.fetchall()) != {(table, "BASE TABLE", "InnoDB") for table in tables}:
            return False
        cursor.execute(
            "SELECT EVENT_OBJECT_TABLE FROM information_schema.TRIGGERS WHERE "
            + trigger_filter + " LIMIT 1", tables,
        )
        if cursor.fetchall():
            return False
        if not receipt:
            return True
        cursor.execute(schema.SHOW_CREATE)
        return schema.reviewed_definition(cursor.fetchall())
    finally:
        cursor.close()


def attest_user_write(frappe, site, conf, connection):
    """Verify reviewed User save deployment without any assignment enrollment."""
    return _attest_user_storage(frappe, site, conf, connection, linked=False)


def attest_linked_creation_storage(frappe, site, conf, connection):
    """Corroborate linked creation storage only; not behavioral safety or approval."""
    return _attest_user_storage(frappe, site, conf, connection, linked=True)


def _linked_scope_matches(frappe, site, conf, db_name):
    return (
        frappe.local.site == site and conf.get("db_name") == db_name
        and frappe.conf.get("db_name") == db_name and frappe.conf.get("db_type") == "mariadb"
    )


def _selected_database_matches(connection, db_name):
    # Native metadata cold loads can publish under the configured DB's cache
    # prefix even when this connection has selected a different database.
    cursor = connection.cursor()
    try:
        cursor.execute("SELECT DATABASE()")
        return tuple(cursor.fetchall()) == ((db_name,),)
    finally:
        cursor.close()


def _attest_user_storage(frappe, site, conf, connection, *, linked):
    try:
        db_name = conf.get("db_name")
        tables = _LINKED_WRITE_TABLES if linked else _USER_WRITE_TABLES
        return (
            connection is not None and frappe.db._conn is connection
            and not getattr(frappe, "in_test", False)
            and not getattr(getattr(frappe, "flags", None), "in_install", False)
            and frappe.conf.get("db_type") == "mariadb"
            and isinstance(db_name, str) and bool(db_name) and frappe.conf.get("db_name") == db_name
            and enrolled(frappe, site, conf)
            and (not linked or (
                frappe.db._conn is connection
                and _selected_database_matches(connection, db_name)
                and frappe.db._conn is connection
                and _linked_scope_matches(frappe, site, conf, db_name)
            ))
            and _native_matches(frappe)
            and frappe.db._conn is connection
            and (not linked or (
                _linked_scope_matches(frappe, site, conf, db_name)
                and _linked_meta_matches(frappe)
                and frappe.db._conn is connection
                and _linked_scope_matches(frappe, site, conf, db_name)
            ))
            and _database_matches(connection, db_name, receipt=False, write_tables=tables)
            and frappe.db._conn is connection
            and (not linked or _linked_scope_matches(frappe, site, conf, db_name))
        )
    except Exception:
        return False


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

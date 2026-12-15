"""Verify automation observations for User save or linked creation.

User save checks synchronous effects and holds rule locks with the caller.
Linked creation includes Contact insert/update rules and takes no rule locks.
Neither check evaluates rule code, mutates rules/caches or establishes
cross-worker cache coherence.
"""
import hashlib
import importlib
import pickle
import pickletools
import re
from io import BytesIO
from math import isfinite
from pathlib import Path
from time import monotonic

from clinic_ui.runtime.owner_assignment_freshness import _require_repeatable_read_transaction
from clinic_ui.runtime.owner_assignment_site_policy import _hook_graph
from clinic_ui.runtime.staff_creation_freshness import (
    _DiscardCacheDisassembly,
    _link_writer_matches,
    _UserPermissionCacheDict,
    _UserPermissionCacheUnpickler,
)


_RULE_CAP = 128
# User.on_update self-shares (an insert can add a Comment); native save can
# update Notification Settings and create a Version. Child db_update is not a
# document-method dispatch. Contact is queued after commit, not fenced here.
_NESTED = ("DocShare", "Comment", "Notification Settings", "Version")
_SCOPES = ("User", *_NESTED)
_SCOPE_KEYS = {name.casefold() for name in _SCOPES} | {"*", "all"}
_LINKED_SCOPES = (*_SCOPES, "Healthcare Practitioner", "User Permission", "Contact")
_LINKED_SCOPE_KEYS = {name.casefold() for name in _LINKED_SCOPES}
# Tables of stock User, Notification Settings and Contact inserts.
_LINKED_NAMING_SCOPES = (
    "Has Role", "User Email", "Block Module", "DefaultValue", "User Social Login",
    "User Role Profile", "User Session Display", "Notification Subscribed Document",
    "Notification Type Preference", "Dynamic Link", "Contact Email", "Contact Phone",
)
_LINKED_NAMING_KEYS = {name.casefold() for name in _LINKED_NAMING_SCOPES}
_WILDCARDS = ("*", "All", "all")
_DOCTYPE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_ -]{1,60}")
_CACHE_BYTE_CAP = 1024 * 1024
_DOCSHARE_MODULE = "clinic_photos.access.share"
_DOCSHARE_HOOK = f"{_DOCSHARE_MODULE}.validate_docshare"
_DOCSHARE_HOOK_SHA256 = "f53326503cc5b055ea038bdd9cae0c11fb2306e2e4620eac54c345f5d90f4193"
_SOURCE_SHA256 = {
    "model.document": "4c1bf95413517c7deed5ae2edd24a38cadf0e21869e0710c80ad62aaada459b3",
    "model.workflow": "41d0e6473c2c661b29a2e462713a92b22d40339efa018123ed2b110dd6551d99",
    "core.doctype.server_script.server_script_utils": "a428201c350584d35651a42a2171b5586b263c1674ffeed4b04144ae468dc324",
    "integrations.doctype.webhook": "645a562a68282ae57b25dde88022da28b701c4a9c5bbc265854031896a027a7b",
    "cache_manager": "b1f7515fb4f542aef1d0ec7a450b218517b28bf4f2eca7f6c54dbb2957ee72ac",
    "utils.redis_wrapper": "26211324f7664cc4535a914205fa38e2f6fd9f9056461feb12516171e7d73ce7",
    "workflow.doctype.workflow_action.workflow_action": "276ac8f68512c92c521e34efe2a4928c20330fb0c8085af0ca1bc64e3141183c",
    "automation.doctype.assignment_rule.assignment_rule": "28501c963308e99248554f45f5a3e1ade77da6a9512cb3c2c1550a48c3f16a88",
    "automation.doctype.milestone_tracker.milestone_tracker": "9393b4bcd85f7dd9c9bcf06cdbb0a3c1e59b2862ba5ef548392d32b4362afa27",
    "automation_engine.dispatch": "76465e6de8ab06378790fa92ddac2f8dc5da237478aaa97b09beb5391feacaca",
    "automation_engine.registry": "54bd851750eab076f585818809a8cb442431031d0dce45c04841bffd793dbb02",
    "share": "8dce30fbd4eb512d000ea884a504b47485ff6f99bbf88e9f7684a68241234c44",
    "core.doctype.docshare.docshare": "b5dc929ebc44e18625ac09b2fb96658ef3967ea29a1d895a12a1d9971491c437",
    "core.doctype.comment.comment": "01f9bb9d02a71722e0f75ce2d5586dec44e84f1dc87749986db128c1fb078614",
    "desk.doctype.notification_settings.notification_settings": "4457f62982e5104117b6c0f287497003d976d3f2fb24f523b994a3749d564da6",
    "core.doctype.version.version": "e0ffc63b8cc5b67a94412542255fa0ac8f7a8f887ac413c17dd7047d993a5d68",
}

# Fixed pinned DocType projections; no user details or rule body reads.
# Key = table name, value = (active flag value, status/scope/classifier columns).
_RULES = {
    "tabServer Script": (0, ("disabled", "reference_doctype", "script_type", "doctype_event")),
    "tabWebhook": (1, ("enabled", "webhook_doctype", "webhook_docevent")),
    "tabNotification": (1, ("enabled", "document_type", "event", "method")),
    "tabWorkflow": (1, ("is_active", "document_type")),
    "tabAssignment Rule": (0, ("disabled", "document_type")),
    "tabMilestone Tracker": (0, ("disabled", "document_type")),
    "tabAutomation Flow": (1, ("enabled", "document_type", "trigger_type")),
}
_SAVE_METHODS = {"before_validate", "validate", "before_save", "on_update", "on_change"}
_NAMING_METHODS = {"autoname", "before_naming"}
_INSERT_METHODS = {"before_insert", "after_insert"} | _NAMING_METHODS
_OTHER_LIFECYCLE_METHODS = {
    "before_submit", "on_submit", "before_cancel", "on_cancel", "on_trash", "after_delete",
    "before_rename", "after_rename", "before_discard", "on_discard", "before_print",
    "before_update_after_submit", "on_update_after_submit",
}
_SCRIPT_EVENTS = {
    "Before Insert", "After Insert", "Before Validate", "Before Save", "After Save",
    "Before Rename", "After Rename", "Before Submit", "After Submit", "Before Cancel",
    "After Cancel", "Before Discard", "After Discard", "Before Delete", "After Delete",
    "Before Save (Submitted Document)", "After Save (Submitted Document)", "Before Print",
    "On Payment Paid", "On Payment Failed", "On Payment Authorization",
    "On Payment Charge Processed", "On Payment Mandate Charge Processed",
    "On Payment Mandate Acquisition Processed",
}
_WEBHOOK_EVENTS = {
    "after_insert", "on_update", "on_submit", "on_cancel", "on_trash",
    "on_update_after_submit", "on_change", "workflow_transition",
}
_NOTIFICATION_EVENTS = {
    "New", "Save", "Submit", "Cancel", "Days After", "Days Before",
    "Minutes After", "Minutes Before", "Value Change", "Method", "Custom",
}
_FLOW_DOC_TYPES = {
    "Doc Created", "Doc Updated", "Field Value Changed", "Doc Deleted",
    "Doc Submitted", "Doc Cancelled",
}
_FLOW_UNSCOPED_TYPES = {"Scheduled", "Custom Event", "Manual"}
_FLOW_TYPES = _FLOW_DOC_TYPES | _FLOW_UNSCOPED_TYPES | {"Date Based"}


def _pinned_runtime(frappe, *, doctype="User"):
    if doctype != "User" or _hook_graph(frappe) is None:
        return False
    # User.share_with_self and its previous-row lookup both bind share_doctype
    # to User. The photo validator returns before accessing photo data for
    # that branch; this is not approval for any other DocShare target.
    expected = {"DocShare": {"validate": [_DOCSHARE_HOOK]}}
    for events in (frappe.get_hooks("doc_events", default={}), frappe.get_doc_hooks()):
        if not isinstance(events, dict) or any(
            events.get(scope, {}) != expected.get(scope, {}) for scope in _NESTED
        ):
            return False
    for hooks in (
        frappe.get_hooks("override_doctype_class", default={}),
        frappe.get_hooks("extend_doctype_class", default={}),
    ):
        if not isinstance(hooks, dict) or any(hooks.get(scope) for scope in _NESTED):
            return False
    photo_share = importlib.import_module(_DOCSHARE_MODULE)
    if (
        hashlib.sha256(Path(photo_share.__file__).read_bytes()).hexdigest() != _DOCSHARE_HOOK_SHA256
        or frappe.get_attr(_DOCSHARE_HOOK) is not photo_share.validate_docshare
    ):
        return False
    return all(
        hashlib.sha256(Path(importlib.import_module(f"frappe.{module}").__file__).read_bytes())
        .hexdigest() == digest
        for module, digest in _SOURCE_SHA256.items()
    )


def _text(value):
    return isinstance(value, str) and bool(value) and len(value) <= 140 and value == value.strip()


def _event_applies(table, scope, event, method=None):
    """Unknown events are not safe on the reviewed native lane."""
    user_only = scope == "User"
    if table == "tabServer Script":
        return (
            event not in _SCRIPT_EVENTS
            or event in {"Before Validate", "Before Save", "After Save"}
            or (not user_only and event in {"Before Insert", "After Insert"})
        )
    if table == "tabNotification":
        if event == "Method":
            return (
                not _text(method) or method in _SAVE_METHODS
                or (not user_only and method in _INSERT_METHODS)
            )
        return (
            event not in _NOTIFICATION_EVENTS or event in {"Save", "Value Change"}
            or (not user_only and event == "New")
        )
    if table == "tabAutomation Flow":
        return (
            event not in _FLOW_TYPES or event in {"Doc Updated", "Field Value Changed"}
            or (not user_only and event == "Doc Created")
        )
    raise ValueError("unexpected event classifier")


def _linked_event_applies(table, scope, event, method=None):
    """Document.insert includes on_update; Flow and Value Change dispatch differ."""
    inserts = scope.casefold() != "healthcare practitioner"
    saves = scope.casefold() not in {"user", "user permission"}
    if table == "tabServer Script":
        return (
            event not in _SCRIPT_EVENTS or event in {"Before Validate", "Before Save", "After Save"}
            or (inserts and event in {"Before Insert", "After Insert"})
        )
    if table == "tabNotification":
        if scope.casefold() in _LINKED_NAMING_KEYS:
            # Child naming invokes notifications even though normal rule
            # validation disallows child Method rules.
            return event not in _NOTIFICATION_EVENTS or (
                event == "Method" and (
                    method in _NAMING_METHODS
                    or method not in _SAVE_METHODS | _INSERT_METHODS | _OTHER_LIFECYCLE_METHODS
                )
            )
        if event == "Method":
            return (
                method in _SAVE_METHODS or (inserts and method in _INSERT_METHODS)
                or method not in _OTHER_LIFECYCLE_METHODS | _INSERT_METHODS
            )
        return (
            event not in _NOTIFICATION_EVENTS or event == "Save"
            or (inserts and event == "New") or (saves and event == "Value Change")
        )
    if table == "tabAutomation Flow":
        return (
            event not in _FLOW_TYPES or (inserts and event == "Doc Created")
            or (saves and event in {"Doc Updated", "Field Value Changed"})
        )
    raise ValueError("unexpected event classifier")


def _safe_rows(table, rows, *, linked=False):
    active, fields = _RULES[table]
    if len(rows) > _RULE_CAP:
        return False
    for row in rows:
        if linked:
            *row, matches_native_scope = row
            if type(matches_native_scope) is not int or matches_native_scope not in (0, 1):
                return False
        if (
            len(row) != len(fields) + 1 or not _text(row[0])
            or type(row[1]) is not int or row[1] not in (0, 1)
        ):
            return False
        _, flag, scope, *detail = row
        if flag != active:
            continue
        if table == "tabServer Script" and detail[0] not in {"DocType Event", "Permission Query"}:
            if detail[0] not in {"Scheduler Event", "API", "Workflow Task"}:
                return False
            continue
        if linked and table == "tabAutomation Flow" and scope in (None, ""):
            if detail[0] in _FLOW_UNSCOPED_TYPES:
                continue
            return False
        if not _text(scope) or scope.casefold() in {"*", "all"}:
            return False
        if linked and not _DOCTYPE_NAME.fullmatch(scope):
            return False
        if table == "tabServer Script" and detail[0] == "DocType Event" and detail[1] not in _SCRIPT_EVENTS:
            return False
        if table == "tabWebhook" and detail[0] not in _WEBHOOK_EVENTS:
            return False
        if table == "tabNotification" and (
            detail[0] not in _NOTIFICATION_EVENTS or (detail[0] == "Method" and not _text(detail[1]))
        ):
            return False
        if table == "tabAutomation Flow" and detail[0] not in _FLOW_TYPES:
            return False
        if linked:
            scoped = scope.casefold() in _LINKED_SCOPE_KEYS or (
                table == "tabNotification" and scope.casefold() in _LINKED_NAMING_KEYS
            )
            if not matches_native_scope and not scoped:
                continue
            applies = _linked_event_applies
        elif scope.casefold() not in _SCOPE_KEYS:
            continue
        else:
            applies = _event_applies
        # Webhooks evaluate conditions before checking the event. Never read
        # or run conditions just to decide whether a scoped hook is harmless.
        if table in {"tabWorkflow", "tabAssignment Rule", "tabMilestone Tracker", "tabWebhook"}:
            return False
        if table == "tabServer Script":
            if detail[0] == "Permission Query" or applies(table, scope, detail[1]):
                return False
        elif applies(table, scope, *detail):
            return False
    return True


def _schema_matches(cursor, table, columns):
    table_scope = " WHERE BINARY TABLE_SCHEMA = BINARY DATABASE() AND BINARY TABLE_NAME = BINARY %s"
    cursor.execute(
        "SELECT TABLE_TYPE, ENGINE FROM information_schema.TABLES" + table_scope, (table,),
    )
    if tuple(cursor.fetchall()) != (("BASE TABLE", "InnoDB"),):
        return False
    cursor.execute(
        "SELECT NON_UNIQUE, SEQ_IN_INDEX, COLUMN_NAME, SUB_PART, INDEX_TYPE, COLLATION "
        "FROM information_schema.STATISTICS" + table_scope + " AND INDEX_NAME = 'PRIMARY'",
        (table,),
    )
    if tuple(cursor.fetchall()) != ((0, 1, "name", None, "BTREE", "A"),):
        return False
    cursor.execute(
        "SELECT COLUMN_NAME, DATA_TYPE FROM information_schema.COLUMNS"
        + table_scope + " AND COLUMN_NAME IN (" + ", ".join("%s" for _ in columns) + ")",
        (table, *columns),
    )
    return set(cursor.fetchall()) == {
        (field, "tinyint" if index == 1 else "varchar") for index, field in enumerate(columns)
    }


def _locked_rows_safe(connection, database):
    cursor = connection.cursor()
    try:
        _require_repeatable_read_transaction(cursor)
        cursor.execute("SELECT DATABASE()")
        if tuple(cursor.fetchall()) != ((database,),):
            return False
        for table, (_, fields) in _RULES.items():
            columns = ("name", *fields)
            projection = ", ".join(f"`{field}`" for field in columns)
            select = (
                f"SELECT {projection} FROM `{table}` FORCE INDEX (PRIMARY) "
                f"ORDER BY `name` LIMIT {_RULE_CAP + 1}"
            )
            # Lock before metadata inspection: the open transaction holds the
            # metadata lock, and a sub-cap full scan visits the final key gap.
            cursor.execute(select + " LOCK IN SHARE MODE NOWAIT")
            if not _safe_rows(table, cursor.fetchall()) or not _schema_matches(cursor, table, columns):
                return False
            # Native cache misses use ordinary reads, which may see an older
            # repeatable-read snapshot than the locking read.
            cursor.execute(select)
            if not _safe_rows(table, cursor.fetchall()):
                return False
        return True
    finally:
        cursor.close()


def _empty(value, kind):
    return value is None or (isinstance(value, kind) and len(value) == 0)


def _scoped_cache_safe(frappe):
    # Call the pinned dispatcher lookup APIs without generators. An absent
    # entry can only use the request's separately checked DB snapshot.
    read = frappe.client_cache.get_value
    scripts = read("server_script_map")
    if scripts is None:
        scripts = {}
    if not isinstance(scripts, dict):
        return False
    permissions = scripts.get("permission_query", {})
    webhooks = read("webhooks")
    if webhooks is None:
        webhooks = {}
    if not isinstance(permissions, dict) or not isinstance(webhooks, dict):
        return False
    for scope in (*_SCOPES, "*", "All"):
        if scope in permissions or not _empty(webhooks.get(scope), (tuple, list)):
            return False
        events = scripts.get(scope, {})
        if not isinstance(events, dict) or len(events) > _RULE_CAP:
            return False
        for event, names in events.items():
            if not _empty(names, (tuple, list)) and _event_applies("tabServer Script", scope, event):
                return False
        if frappe.cache.hget("workflow", scope) not in (None, ""):
            return False
        for key in (
            f"assignment_rule_map::{scope}", f"assignment_rule_map::due_date_rules_for_{scope}",
            f"milestone_tracker_map::{scope}",
        ):
            if not _empty(read(key), (tuple, list)):
                return False
        for table, key, field in (
            ("tabNotification", f"notifications::{scope}", "event"),
            ("tabAutomation Flow", f"automations::{scope}", "trigger_type"),
        ):
            entries = read(key)
            if entries is None:
                continue
            if not isinstance(entries, (tuple, list)) or len(entries) > _RULE_CAP:
                return False
            for entry in entries:
                if not isinstance(entry, dict) or _event_applies(table, scope, entry.get(field), entry.get("method")):
                    return False
    return True


def configured_user_automation_safe(frappe, connection) -> bool:
    """Check scoped rules immediately before native save on the caller's connection."""
    try:
        database = frappe.conf.get("db_name")
        return (
            connection is not None and frappe.db._conn is connection
            and frappe.conf.get("db_type") == "mariadb"
            and isinstance(database, str) and bool(database)
            and _pinned_runtime(frappe)
            and frappe.db._conn is connection
            and _locked_rows_safe(connection, database)
            and _scoped_cache_safe(frappe)
            and frappe.db._conn is connection
        )
    except Exception:
        return False


def _linked_snapshot_safe(cursor):
    for table, (_, fields) in _RULES.items():
        scopes = _LINKED_SCOPES
        if table == "tabNotification":
            scopes = (*scopes, *_LINKED_NAMING_SCOPES)
        slots = ", ".join("%s" for _ in scopes)
        columns = ("name", *fields)
        if not _schema_matches(cursor, table, columns):
            return False
        projection = ", ".join(f"`{field}`" for field in columns)
        # Native scoped queries use DB collation, not Python's case folding.
        cursor.execute(
            f"SELECT {projection}, COALESCE(`{fields[1]}` IN ({slots}), 0) AS `linked_scope` "
            f"FROM `{table}` FORCE INDEX (PRIMARY) ORDER BY `name` LIMIT {_RULE_CAP + 1}",
            scopes,
        )
        if not _safe_rows(table, cursor.fetchall(), linked=True):
            return False
    return True


def _decode_linked_cache(raw):
    # Reuse scoped permission-cache observer's stock _dict data reconstruction.
    # No REDUCE, persistent IDs or extensions.
    if type(raw) is not bytes or len(raw) > _CACHE_BYTE_CAP or raw[:2] != b"\x80\x05":
        raise ValueError("invalid automation cache encoding")
    allowed = {
        "PROTO", "FRAME", "MEMOIZE", "BINGET", "LONG_BINGET", "SHORT_BINUNICODE", "BINUNICODE",
        "NONE", "NEWTRUE", "NEWFALSE", "BININT", "BININT1", "BININT2", "EMPTY_TUPLE",
        "EMPTY_DICT", "EMPTY_LIST", "MARK", "SETITEM", "SETITEMS", "APPEND", "APPENDS",
        "STACK_GLOBAL", "NEWOBJ", "BUILD", "STOP",
    }
    marks = 0
    for opcode, _, position in pickletools.genops(raw):
        if opcode.name not in allowed or (opcode.name == "STOP" and position != len(raw) - 1):
            raise ValueError("invalid automation cache opcode")
        if opcode.name == "MARK":
            marks += 1
        elif opcode.name in {"SETITEMS", "APPENDS"}:
            marks -= 1
    if marks:
        raise ValueError("unbalanced automation cache marks")
    pickletools.dis(raw, out=_DiscardCacheDisassembly(), indentlevel=0)
    return _UserPermissionCacheUnpickler(BytesIO(raw), fix_imports=False).load()


def _linked_map(value):
    return isinstance(value, dict) and len(value) <= _RULE_CAP and all(_text(key) for key in value)


def _linked_global_cache_safe(key, value):
    if not _linked_map(value):
        return False
    for scope, entries in value.items():
        if key == "server_script_map" and scope == "_api":
            continue
        if key == "server_script_map" and scope == "permission_query":
            if not _linked_map(entries) or any(
                not _DOCTYPE_NAME.fullmatch(name)
                or name.casefold() in _LINKED_SCOPE_KEYS or name.casefold() == "all"
                for name in entries
            ):
                return False
            continue
        folded = scope.casefold()
        if folded in {"*", "all"}:
            if not _empty(entries, dict if key == "server_script_map" else (list, tuple)):
                return False
        elif not _DOCTYPE_NAME.fullmatch(scope):
            return False
        elif folded in _LINKED_SCOPE_KEYS:
            if key == "webhooks":
                if not _empty(entries, (list, tuple)):
                    return False
            elif not _linked_map(entries) or any(
                not isinstance(names, (list, tuple)) or len(names) > _RULE_CAP
                or not all(_text(name) for name in names)
                or event not in _SCRIPT_EVENTS
                or (names and _linked_event_applies("tabServer Script", scope, event))
                for event, names in entries.items()
            ):
                return False
    return True


def _linked_scoped_entries_safe(table, scope, entries, row_type):
    if not isinstance(entries, (list, tuple)) or len(entries) > _RULE_CAP:
        return False
    if table is None or scope in _WILDCARDS:
        return not entries
    field = "event" if table == "tabNotification" else "trigger_type"
    return all(
        type(entry) is row_type and _text(entry.get("name"))
        and (table != "tabAutomation Flow" or entry.get(field) in _FLOW_DOC_TYPES)
        and not _linked_event_applies(table, scope, entry.get(field), entry.get("method"))
        for entry in entries
    )


def _linked_caches_safe(frappe):
    wrapper = importlib.import_module("frappe.utils.redis_wrapper")
    cache, worker, request = frappe.cache, frappe.client_cache, frappe.local.cache
    if (
        type(cache) is not wrapper.RedisWrapper or type(worker) is not wrapper.ClientCache
        or type(worker.redis) is not wrapper.RedisWrapper or worker.invalidator is not cache
        or worker.healthy is not True or type(worker.cache) is not dict or type(request) is not dict
    ):
        return False
    client, worker_entries = worker.redis, worker.cache

    def observations(key):
        wire = client.make_key(key)
        if wire in worker_entries:
            cached = worker_entries[wire]
            if (
                type(cached) is not wrapper.CachedValue
                or type(cached.expiry) not in (int, float) or not isfinite(cached.expiry)
            ):
                raise ValueError("unrecognized automation worker cache entry")
            if cached.expiry > monotonic() and cached.value is not None:
                yield cached.value, frappe._dict
        if request.get(wire) is not None:
            yield request[wire], frappe._dict
        # Raw reads surface transport failures and don't fill local caches.
        raw = client.execute_command("GETRANGE", wire, 0, _CACHE_BYTE_CAP)
        if raw != b"" or client.execute_command("EXISTS", wire) != 0:
            yield _decode_linked_cache(raw), _UserPermissionCacheDict

    for key in ("server_script_map", "webhooks"):
        if not all(_linked_global_cache_safe(key, value) for value, _ in observations(key)):
            return False
    for scope in _LINKED_NAMING_SCOPES:
        if not all(
            _linked_scoped_entries_safe("tabNotification", scope, value, row_type)
            for value, row_type in observations(f"notifications::{scope}")
        ):
            return False
    workflow_key = cache.make_key("workflow")
    local_workflow = request.get(workflow_key, {})
    if not isinstance(local_workflow, dict):
        return False
    empty_workflow = pickle.dumps("", protocol=5)
    for scope in (*_LINKED_SCOPES, *_WILDCARDS):
        if local_workflow.get(scope) not in (None, ""):
            return False
        size = cache.execute_command("HSTRLEN", workflow_key, scope)
        if size == 0:
            if cache.execute_command("HEXISTS", workflow_key, scope) != 0:
                return False
        elif size != len(empty_workflow) or cache.execute_command("HGET", workflow_key, scope) != empty_workflow:
            return False
        for table, key in (
            (None, f"assignment_rule_map::{scope}"),
            (None, f"assignment_rule_map::due_date_rules_for_{scope}"),
            (None, f"milestone_tracker_map::{scope}"),
            ("tabNotification", f"notifications::{scope}"),
            ("tabAutomation Flow", f"automations::{scope}"),
        ):
            if not all(
                _linked_scoped_entries_safe(table, scope, value, row_type)
                for value, row_type in observations(key)
            ):
                return False
    return (
        frappe.cache is cache and frappe.client_cache is worker and worker.healthy is True
        and worker.redis is client and worker.cache is worker_entries and frappe.local.cache is request
    )


def configured_linked_creation_automation_safe(frappe, connection, *, actor, sid) -> bool:
    """Observe linked-creation rules; caller must prove stable config and worker state."""
    try:
        database = frappe.conf.get("db_name")
        if (
            not _text(actor) or not _text(sid) or not isinstance(database, str) or not database
            or frappe.conf.get("db_type") != "mariadb"
            or not _link_writer_matches(frappe, connection, actor, sid)
        ):
            return False
        cursor = connection.cursor()
        try:
            _require_repeatable_read_transaction(cursor)
            cursor.execute("SELECT DATABASE()")
            if (
                tuple(cursor.fetchall()) != ((database,),) or not _linked_snapshot_safe(cursor)
                or not _link_writer_matches(frappe, connection, actor, sid)
                or not _linked_caches_safe(frappe)
            ):
                return False
            _require_repeatable_read_transaction(cursor)
            cursor.execute("SELECT DATABASE()")
            return (
                tuple(cursor.fetchall()) == ((database,),)
                and frappe.conf.get("db_name") == database
                and frappe.conf.get("db_type") == "mariadb"
                and _link_writer_matches(frappe, connection, actor, sid)
            )
        finally:
            cursor.close()
    except Exception:
        return False

import hashlib
import pickle
import re
from collections import namedtuple
from time import monotonic
from types import SimpleNamespace

import pytest


class RuleConnection:
    def __init__(self):
        self.current = {}
        self.snapshot = {}
        self.unsafe_engine = False
        self.failed_scan = False
        self.no_index = False
        self.invalid_column = False
        self.read_committed = False
        self.database = "_test_site"
        self.collation_aliases = {}
        self.calls = []

    def cursor(self):
        return self

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        if sql.startswith("SELECT @@SESSION.tx_isolation"):
            self.rows = [("READ-COMMITTED" if self.read_committed else "REPEATABLE-READ", 0, 1)]
        elif sql == "SELECT DATABASE()":
            self.rows = [(self.database,)]
        elif "information_schema.TABLES" in sql:
            self.rows = [("BASE TABLE", "MyISAM" if self.unsafe_engine else "InnoDB")]
        elif "information_schema.COLUMNS" in sql:
            self.rows = [(field, "tinyint" if i == 1 else "varchar") for i, field in enumerate(params[1:])]
            if self.invalid_column:
                self.rows[-1] = (self.rows[-1][0], "text")
        elif "information_schema.STATISTICS" in sql:
            self.rows = [] if self.no_index else [(0, 1, "name", None, "BTREE", "A")]
        elif "FORCE INDEX (PRIMARY)" in sql:
            if self.failed_scan:
                raise PermissionError("unavailable rule scan")
            table = sql.split(" FROM `", 1)[1].split("`", 1)[0]
            source = self.current if sql.endswith("LOCK IN SHARE MODE NOWAIT") else self.snapshot
            self.rows = source.get(table, [])
            if " AS `linked_scope`" in sql:
                keys = {key.casefold() for key in params}
                self.rows = [
                    (*row, int(row[2] is not None and self.collation_aliases.get(row[2], row[2]).casefold() in keys))
                    for row in self.rows
                ]
        else:
            raise AssertionError(f"unexpected query: {sql}")

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return self.rows

    def close(self):
        pass


@pytest.fixture
def runtime(monkeypatch):
    from clinic_ui.runtime import owner_assignment_automation as policy

    connection = RuleConnection()
    client_cache = {}
    hashed_cache = {}
    frappe = SimpleNamespace(
        db=SimpleNamespace(_conn=connection), conf={"db_type": "mariadb", "db_name": "_test_site"},
        client_cache=SimpleNamespace(get_value=client_cache.get),
        cache=SimpleNamespace(hget=lambda name, key: hashed_cache.get((name, key))),
    )
    monkeypatch.setattr(policy, "_pinned_runtime", lambda frappe: True)
    return SimpleNamespace(
        policy=policy, cn=connection, frappe=frappe, client=client_cache, hashed=hashed_cache,
        safe=lambda: policy.configured_user_automation_safe(frappe, connection),
    )


def test_locks_current_ranges_and_checks_snapshot_even_if_inactive_or_unrelated(runtime):
    runtime.cn.current["tabWebhook"] = [
        ("patient", 1, "Patient", "on_update"),
        ("off", 0, "User", "on_update"),
    ]
    runtime.cn.current["tabServer Script"] = [
        ("off", 1, "User", "DocType Event", "Before Save"),
        ("insert-only", 0, "User", "DocType Event", "After Insert"),
    ]
    assert runtime.safe()
    scans = [sql for sql, _ in runtime.cn.calls if "FORCE INDEX" in sql]
    assert len(scans) == 14
    assert sum(sql.endswith("LOCK IN SHARE MODE NOWAIT") for sql in scans) == 7


@pytest.mark.parametrize("table,active_rule", [
    ("tabServer Script", ("new", 0, "User", "DocType Event", "Before Save")),
    ("tabServer Script", ("new", 0, "User", "Permission Query", None)),
    ("tabWebhook", ("new", 1, "User", "on_update")),
    ("tabNotification", ("new", 1, "DocShare", "New", None)),
    ("tabWorkflow", ("new", 1, "Version")),
    ("tabAssignment Rule", ("new", 0, "Notification Settings")),
    ("tabMilestone Tracker", ("new", 0, "Comment")),
    ("tabAutomation Flow", ("new", 1, "User", "Field Value Changed")),
    ("tabNotification", ("new", 1, "*", "Save", None)),
    ("tabNotification", ("new", 1, "User", "Unknown event", None)),
])
def test_active_rule_enabled_after_preview_denies_even_if_snapshot_empty(runtime, table, active_rule):
    assert runtime.safe()
    runtime.cn.current[table] = [active_rule]
    assert not runtime.safe()


def test_snapshot_that_can_regenerate_stale_rule_denies(runtime):
    runtime.cn.snapshot["tabWorkflow"] = [("obsolete", 1, "User")]
    assert not runtime.safe()


@pytest.mark.parametrize("key,value", [
    ("server_script_map", {"User": {"Before Save": ["obsolete"]}}),
    ("server_script_map", {"permission_query": {"DocShare": "obsolete"}}),
    ("webhooks", {"Version": [{"webhook_docevent": "on_update"}]}),
    ("notifications::User", [{"event": "Method", "method": "before_save"}]),
    ("assignment_rule_map::User", [{"name": "obsolete"}]),
    ("assignment_rule_map::due_date_rules_for_User", [{"name": "obsolete"}]),
    ("milestone_tracker_map::User", [{"name": "obsolete"}]),
    ("automations::User", [{"trigger_type": "Doc Updated"}]),
])
def test_stale_runtime_dispatch_cache_is_not_a_database_absence_proof(runtime, key, value):
    runtime.client[key] = value
    assert not runtime.safe()


def test_stale_workflow_cache_denies(runtime):
    runtime.hashed[("workflow", "User")] = "old-active-workflow"
    assert not runtime.safe()


@pytest.mark.parametrize("failure", ["unsafe_engine", "failed_scan", "no_index", "read_committed"])
def test_unproven_lock_or_metadata_denies(runtime, failure):
    setattr(runtime.cn, failure, True)
    assert not runtime.safe()


def test_scan_cap_denies_even_unrelated_rows(runtime):
    runtime.cn.current["tabWorkflow"] = [
        (str(index), 0, "Patient") for index in range(runtime.policy._RULE_CAP + 1)
    ]
    assert not runtime.safe()


def test_connection_switch_denies_without_inspecting_other_connection(runtime):
    runtime.frappe.db._conn = RuleConnection()
    assert not runtime.safe()
    assert not runtime.cn.calls


def test_wrong_database_denies_without_scanning_its_rules(runtime):
    runtime.cn.database = "_another_site"
    assert not runtime.safe()
    assert not any("FORCE INDEX" in sql for sql, _ in runtime.cn.calls)


@pytest.mark.parametrize("change,expected", [
    ("deployed_shape", True),
    ("unknown_hook", False),
    ("additional_hook", False),
    ("effective_cache_drift", False),
    ("override", False),
    ("source_drift", False),
    ("non_user_share", False),
])
def test_pins_only_the_deployed_user_self_share_hook(tmp_path, monkeypatch, change, expected):
    from clinic_ui.runtime import owner_assignment_automation as policy

    photo_module = "clinic_photos.access.share"
    hook = f"{photo_module}.validate_docshare"
    photos_file = tmp_path / "share.py"
    photos_file.write_text("reviewed photo validator")
    photo_handler = lambda doc, method: None
    modules = {photo_module: SimpleNamespace(
        __file__=str(photos_file), validate_docshare=photo_handler,
    )}
    events = {"DocShare": {"validate": [hook]}}
    effective = events
    overrides = {}
    doctype = "User"
    monkeypatch.setattr(policy, "_hook_graph", lambda frappe: {})
    monkeypatch.setattr(policy, "_SOURCE_SHA256", {})
    monkeypatch.setattr(
        policy, "_DOCSHARE_HOOK_SHA256", hashlib.sha256(photos_file.read_bytes()).hexdigest(),
        raising=False,
    )
    monkeypatch.setattr(policy.importlib, "import_module", modules.__getitem__)
    if change == "unknown_hook":
        events["DocShare"]["validate"] = ["other.docshare_validator"]
    elif change == "additional_hook":
        events["DocShare"]["validate"].append("other.docshare_validator")
    elif change == "effective_cache_drift":
        effective = {}
    elif change == "override":
        overrides = {"DocShare": ["other.DocShare"]}
    elif change == "source_drift":
        photos_file.write_text("unexpected validator")
    elif change == "non_user_share":
        doctype = "Clinic Photo"
    frappe = SimpleNamespace(
        get_hooks=lambda key, default: {"doc_events": events, "override_doctype_class": overrides}
        .get(key, default),
        get_doc_hooks=lambda: effective,
        get_attr=lambda path: photo_handler,
    )
    options = {"doctype": doctype} if change == "non_user_share" else {}
    assert policy._pinned_runtime(frappe, **options) is expected


def test_webhook_pin_is_reviewed_package_dispatcher_not_doctype_controller():
    from clinic_ui.runtime import owner_assignment_automation as policy

    assert policy._SOURCE_SHA256["integrations.doctype.webhook"] == (
        "645a562a68282ae57b25dde88022da28b701c4a9c5bbc265854031896a027a7b"
    )
    assert "integrations.doctype.webhook.webhook" not in policy._SOURCE_SHA256


def test_dispatcher_pins_are_lowercase_sha256():
    from clinic_ui.runtime import owner_assignment_automation as policy

    pins = (*policy._SOURCE_SHA256.values(), policy._DOCSHARE_HOOK_SHA256)
    assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in pins)


CachedValue = namedtuple("CachedValue", "value expiry size")


class StockCacheRow(dict):
    __getattr__ = dict.get


class RawRuleCache:
    def __init__(self):
        self.values = {}
        self.workflow = {}
        self.commands = []
        self.after_read = lambda: None

    def make_key(self, key):
        return f"_test_site|{key}".encode()

    def execute_command(self, command, key, *args):
        self.commands.append((command, key, *args))
        self.after_read()
        if command == "GETRANGE":
            start, end = args
            return self.values.get(key, b"")[start:end + 1]
        if command == "EXISTS":
            return int(key in self.values)
        if command == "HSTRLEN":
            return len(self.workflow.get(args[0], b""))
        if command == "HEXISTS":
            return int(args[0] in self.workflow)
        if command == "HGET":
            return self.workflow.get(args[0])
        raise AssertionError(f"unexpected Redis command: {command}")


@pytest.fixture
def linked_runtime(runtime, monkeypatch):
    class WorkerCache:
        def get_value(self, *args, **kwargs):
            pytest.fail("native worker getter populates cache")

    raw = RawRuleCache()
    worker = WorkerCache()
    worker.cache = {}
    worker.healthy = True
    worker.redis = worker.invalidator = raw
    runtime.frappe.client_cache = worker
    runtime.frappe.cache = raw
    runtime.frappe.local = SimpleNamespace(cache={})
    runtime.frappe.session = SimpleNamespace(user="staff@example.test", sid="test-session")
    runtime.frappe._dict = StockCacheRow
    wrapper = SimpleNamespace(RedisWrapper=RawRuleCache, ClientCache=WorkerCache, CachedValue=CachedValue)
    monkeypatch.setattr(runtime.policy.importlib, "import_module", lambda name: wrapper)
    runtime.linked_safe = lambda: runtime.policy.configured_linked_creation_automation_safe(
        runtime.frappe, runtime.cn, actor="staff@example.test", sid="test-session",
    )
    runtime.raw = raw
    runtime.worker = worker
    return runtime


def test_linked_clean_observes_all_rules_without_locking_or_populating_caches(linked_runtime):
    r = linked_runtime
    r.cn.snapshot["tabServer Script"] = [
        ("disabled", 1, "*", "DocType Event", "Before Insert"),
        ("other-document", 0, "Patient", "DocType Event", "After Insert"),
        ("practitioner-insert-only", 0, "Healthcare Practitioner", "DocType Event", "Before Insert"),
    ]
    r.cn.snapshot["tabAutomation Flow"] = [("insert-does-not-update", 1, "User", "Doc Updated")]
    r.cn.snapshot["tabNotification"] = [("submit-only", 1, "Contact", "Method", "on_submit")]
    r.raw.values[r.raw.make_key("webhooks")] = pickle.dumps({"Patient": [{"name": "unrelated"}]}, protocol=5)
    r.raw.workflow["Contact"] = pickle.dumps("", protocol=5)
    assert r.linked_safe()
    scans = [sql for sql, _ in r.cn.calls if "FORCE INDEX (PRIMARY)" in sql]
    assert len(scans) == 7 and all(sql.endswith("ORDER BY `name` LIMIT 129") for sql in scans)
    assert all(sql.startswith("SELECT ") and "LOCK" not in sql and "FOR UPDATE" not in sql
               for sql, _ in r.cn.calls)
    assert {command for command, *_ in r.raw.commands} <= {"GETRANGE", "EXISTS", "HSTRLEN", "HEXISTS", "HGET"}
    assert not r.worker.cache and not r.frappe.local.cache


def test_linked_allows_unrelated_stock_frappe_dict_entry(linked_runtime):
    r = linked_runtime
    # Protocol 5 pickle of [{"name": "submit-only", "event": "Submit"}] with
    # the stock Frappe _dict for the item (its pickle state points to itself).
    r.raw.values[r.raw.make_key("notifications::Contact")] = bytes.fromhex(
        "80059556000000000000005d948c176672617070652e74797065732e6672617070656469637494"
        "8c055f64696374949394298194288c046e616d65948c0b7375626d69742d6f6e6c79948c056576"
        "656e74948c065375626d69749475680462612e"
    )
    assert r.linked_safe()


@pytest.mark.parametrize("trigger,scope,expected", [
    ("Scheduled", None, True),
    ("Custom Event", None, True),
    ("Manual", "", True),
    ("Date Based", None, False),
    ("Doc Created", None, False),
    ("Unknown", None, False),
])
def test_linked_only_allows_unscoped_flows_proven_unrelated(linked_runtime, trigger, scope, expected):
    r = linked_runtime
    r.cn.snapshot["tabAutomation Flow"] = [("rule", 1, scope, trigger)]
    assert r.linked_safe() is expected


@pytest.mark.parametrize("scope,method", [
    ("Has Role", "before_naming"),
    ("Contact Email", "autoname"),
    ("Contact Phone", "before_naming"),
    ("Notification Type Preference", "before_naming"),
])
def test_linked_denies_child_naming_notification_rows(linked_runtime, scope, method):
    r = linked_runtime
    r.cn.snapshot["tabNotification"] = [("retained-child-rule", 1, scope, "Method", method)]
    assert not r.linked_safe()


@pytest.mark.parametrize("scope,method,expected", [
    ("Has Role", "before_naming", False),
    ("Contact Email", "autoname", False),
    ("Contact Email", "on_submit", True),
    ("Contact Phone", "on_update", True),
])
def test_linked_checks_child_naming_notifications_without_claiming_child_save(linked_runtime, scope, method, expected):
    r = linked_runtime
    r.frappe.local.cache[r.raw.make_key(f"notifications::{scope}")] = [
        StockCacheRow(name="retained-child-rule", event="Method", method=method),
    ]
    assert r.linked_safe() is expected


@pytest.mark.parametrize("key,row,expected", [
    ("notifications::User", dict(name="old", event="Submit", method=None), False),
    ("notifications::User", StockCacheRow(name="old", event="Submit", method=None), True),
    ("automations::User", dict(name="old", trigger_type="Doc Submitted"), False),
    ("automations::User", StockCacheRow(name="old", trigger_type="Scheduled"), False),
    ("automations::User", StockCacheRow(name="old", trigger_type="Custom Event"), False),
    ("automations::User", StockCacheRow(name="old", trigger_type="Date Based"), False),
    ("automations::User", StockCacheRow(name="old", trigger_type="Doc Submitted"), True),
])
def test_linked_requires_native_dispatch_shape_for_nonapplicable_cache_rows(linked_runtime, key, row, expected):
    r = linked_runtime
    r.worker.cache[r.raw.make_key(key)] = CachedValue([row], monotonic() + 600, 128)
    assert r.linked_safe() is expected


@pytest.mark.parametrize("table,row", [
    ("tabServer Script", ("rule", 0, "User", "DocType Event", "Before Insert")),
    ("tabServer Script", ("rule", 0, "User Permission", "DocType Event", "After Insert")),
    ("tabServer Script", ("rule", 0, "Healthcare Practitioner", "DocType Event", "After Save")),
    ("tabServer Script", ("rule", 0, "Contact", "Permission Query", None)),
    ("tabNotification", ("rule", 1, "User", "Save", None)),
    ("tabNotification", ("rule", 1, "User Permission", "New", None)),
    ("tabNotification", ("rule", 1, "Contact", "Method", "before_naming")),
    ("tabNotification", ("rule", 1, "Contact", "Value Change", None)),
    ("tabNotification", ("rule", 1, "Healthcare Practitioner", "Method", "unexpected")),
    ("tabNotification", ("rule", 1, "all", "Submit", None)),
    ("tabWorkflow", ("rule", 1, "Version")),
    ("tabAutomation Flow", ("rule", 1, "User", "Doc Created")),
    ("tabAutomation Flow", ("rule", 1, "Contact", "Doc Updated")),
    ("tabAssignment Rule", ("rule", 0, "DocShare")),
    ("tabMilestone Tracker", ("rule", 0, "Notification Settings")),
    ("tabWebhook", ("rule", 1, "Comment", "on_trash")),
    ("tabWebhook", ("rule", 1, "Contact%", "on_update")),
    ("tabWebhook", ("rule", 1, "Patient", "unknown")),
    ("tabWebhook", ("rule", "1", "Patient", "on_update")),
])
def test_linked_denies_relevant_or_unclassifiable_rule(linked_runtime, table, row):
    linked_runtime.cn.snapshot[table] = [row]
    assert not linked_runtime.linked_safe()


def test_linked_uses_sql_collation_for_native_doctype_queries(linked_runtime):
    r = linked_runtime
    r.cn.collation_aliases["User-Permission"] = "User Permission"
    r.cn.snapshot["tabNotification"] = [("rule", 1, "User-Permission", "Save", None)]
    assert not r.linked_safe()


@pytest.mark.parametrize("layer,key,value", [
    ("worker", "server_script_map", {"User": {"Before Insert": ["stale"]}}),
    ("local", "server_script_map", {"permission_query": {"User Permission": "stale"}}),
    ("shared", "webhooks", {"contact": [{"name": "stale"}]}),
    ("shared", "webhooks", {"ALL": [{"name": "wildcard"}]}),
    ("shared", "webhooks", {"Contact*": [{"name": "malformed"}]}),
    ("shared", "webhooks", {" Contact": [{"name": "malformed"}]}),
    ("shared", "automations::Contact", [{"name": "stale", "trigger_type": "Doc Updated"}]),
    ("shared", "notifications::Healthcare Practitioner", [{"name": "stale", "event": "Save"}]),
    ("shared", "assignment_rule_map::due_date_rules_for_Contact", [{"name": "stale"}]),
    ("shared", "milestone_tracker_map::Version", [{"name": "stale"}]),
    ("shared", "notifications::User", [{"event": "Submit"}]),
    ("shared", "notifications::User", [{"name": "unrelated", "event": "Submit"}] * 129),
    ("local", "workflow", {"Contact": "stale-workflow"}),
    ("hash", "User Permission", "stale-workflow"),
])
def test_linked_denies_observable_cache_only_contradictions(linked_runtime, layer, key, value):
    r = linked_runtime
    wire_key = r.raw.make_key(key)
    if layer == "worker":
        r.worker.cache[wire_key] = CachedValue(value, monotonic() + 600, 1024)
    elif layer == "local":
        r.frappe.local.cache[wire_key] = value
    elif layer == "shared":
        r.raw.values[wire_key] = pickle.dumps(value, protocol=5)
    else:
        r.raw.workflow[key] = pickle.dumps(value, protocol=5)
    assert not r.linked_safe()


def test_linked_denies_native_redis_rule_even_when_worker_and_request_cache_look_clean(linked_runtime):
    r = linked_runtime
    wire_key = r.raw.make_key("notifications::Contact")
    r.worker.cache[wire_key] = CachedValue([], monotonic() + 600, 64)
    r.frappe.local.cache[wire_key] = []
    r.worker.redis = RawRuleCache()
    r.worker.redis.values[wire_key] = pickle.dumps([{"name": "stale", "event": "New"}], protocol=5)
    assert not r.linked_safe()
    assert r.worker.cache[wire_key].value == [] and r.frappe.local.cache[wire_key] == []


@pytest.mark.parametrize("failure", [
    "unsafe_engine", "no_index", "invalid_column", "failed_scan", "read_committed", "overflow",
])
def test_linked_requires_schema_and_bounded_transaction_snapshot(linked_runtime, failure):
    r = linked_runtime
    if failure == "overflow":
        r.cn.snapshot["tabWorkflow"] = [(str(i), 0, "Patient") for i in range(129)]
    else:
        setattr(r.cn, failure, True)
    assert not r.linked_safe()


@pytest.mark.parametrize("change", ["actor", "session", "writer", "database", "redis-error", "unknown-worker"])
def test_linked_denies_context_drift_or_missing_cache_evidence(linked_runtime, change):
    r = linked_runtime

    def drift():
        if change == "actor":
            r.frappe.session.user = "different@example.test"
        elif change == "session":
            r.frappe.session.sid = "different-session"
        elif change == "writer":
            r.frappe.db._conn = RuleConnection()
        elif change == "database":
            r.frappe.conf["db_name"] = "different-site"
        elif change == "redis-error":
            raise ConnectionError("missing evidence")
        elif change == "unknown-worker":
            r.worker.healthy = False

    r.raw.after_read = drift
    assert not r.linked_safe()


def _unexpected_unpickle_effect():
    pytest.fail("cache payload tried to run code")


class _ExecutablePayload:
    def __reduce__(self):
        return _unexpected_unpickle_effect, ()


@pytest.mark.parametrize("payload", [
    pytest.param(b"", id="empty-value-not-miss"),
    pytest.param(b"not-pickle", id="invalid-pickle"),
    pytest.param(pickle.dumps(_ExecutablePayload(), protocol=5), id="reducer"),
    pytest.param(pickle.dumps({}, protocol=5) + b"x", id="trailing-payload"),
    pytest.param(b"x" * 1048577, id="payload-cap"),
])
def test_linked_rejects_unsafe_cache_encoding_without_running_code(linked_runtime, payload):
    r = linked_runtime
    r.raw.values[r.raw.make_key("server_script_map")] = payload
    assert not r.linked_safe()


def test_existing_user_save_still_accepts_user_insert_only_automation(runtime):
    runtime.cn.current["tabServer Script"] = [("insert-only", 0, "User", "DocType Event", "Before Insert")]
    runtime.cn.snapshot["tabNotification"] = [("insert-only", 1, "User", "New", None)]
    runtime.client["automations::User"] = [{"trigger_type": "Doc Created"}]
    assert runtime.safe()

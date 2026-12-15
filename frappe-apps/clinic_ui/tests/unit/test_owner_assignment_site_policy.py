import hashlib
import json
import os
from types import ModuleType, SimpleNamespace

import pytest

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.core import role_assignment_review_schema as schema


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")
    ).hexdigest()


class MetadataConnection:
    def __init__(self):
        self.database = "_test_site"
        self.grantee = "site_user@%"
        self.privilege = [("TRIGGER",)]
        self.triggers = []
        self.bad_engine = None
        self.ddl = [(schema.TABLE, schema.CREATE_DDL)]
        self.closed = False
        self.calls = []

    def cursor(self):
        return self

    def execute(self, query, values=()):
        self.calls.append((query, values))
        if query.startswith("SELECT DATABASE()"):
            self.rows = [(self.database, self.grantee)]
        elif "information_schema.SCHEMA_PRIVILEGES" in query:
            self.rows = self.privilege
        elif "information_schema.TABLES" in query:
            self.rows = [(name, "BASE TABLE", "MyISAM" if name == self.bad_engine else "InnoDB")
                         for name in values]
        elif "information_schema.TRIGGERS" in query:
            self.rows = [row for row in self.triggers if row[0] in values]
        elif query == schema.SHOW_CREATE:
            self.rows = self.ddl
        else:
            raise AssertionError(f"unexpected query: {query}")

    def fetchall(self):
        return self.rows

    def close(self):
        self.closed = True


@pytest.fixture
def site(tmp_path, monkeypatch):
    from clinic_ui.runtime import owner_assignment_site_policy as policy

    name = "test.example"
    private = tmp_path / "sites" / name / "private"
    private.mkdir(parents=True)
    production = tmp_path / "production.json"
    production.write_text(json.dumps({
        "version": 1, "site": name, "private_path": str(private), "installation_id": "a" * 64,
    }))
    production.chmod(0o400)
    monkeypatch.setenv("CLINIC_UI_PRODUCTION_MARKER_PATH", str(production))
    marker_path = tmp_path / "assignment.json"
    monkeypatch.setenv("CLINIC_UI_OWNER_ASSIGNMENT_MARKER_PATH", str(marker_path))
    monkeypatch.setattr(os, "fstatvfs", lambda fd: SimpleNamespace(f_flag=os.ST_RDONLY))
    events = {
        "User": {"on_update": ["erpnext.portal.utils.set_default_role"]},
        "*": {"on_update": ["frappe.desk.notifications.clear_doctype_notifications"]},
    }
    hooks = {
        "override_doctype_class": {"User": []},
        "extend_doctype_class": {"User": []},
        "has_permission": {
            "User": ["frappe.core.doctype.user.user.has_permission"], "Has Role": [], "*": [],
        },
        "permission_query_conditions": {
            "User": ["frappe.core.doctype.user.user.get_permission_query_conditions"],
            "Has Role": [], "*": [],
        },
    }
    monkeypatch.setattr(policy, "_DOC_EVENTS_SHA256", _digest(events))
    sources = dict(policy._NATIVE_SOURCE_PINS, **{"frappe.desk.notifications": "f" * 64})
    monkeypatch.setattr(policy, "_source_pins", lambda frappe, paths: sources.copy())
    catalog = assignment.release_catalog_definition()
    conf = {
        "clinic_ui_production_site": name,
        "clinic_ui_production_marker_sha256": hashlib.sha256(production.read_bytes()).hexdigest(),
        "clinic_ui_owner_role_assignment_enabled": True,
        "clinic_ui_owner_role_assignment_site": name,
        "clinic_ui_owner_role_assignment_owner_user": "owner@example.org",
        "clinic_ui_production_role_map": {"MGR": ["Clinic Manager"]},
        "clinic_ui_owner_role_assignment_catalog": catalog.copy(),
        "db_name": "_test_site", "db_type": "mariadb",
    }
    payload = {
        "version": 1, "site": name,
        "production_marker_sha256": conf["clinic_ui_production_marker_sha256"],
        "owner": conf["clinic_ui_owner_role_assignment_owner_user"],
        "mgr_roles": ["Clinic Manager"],
        "catalog": catalog.copy(),
        "source_sha256": sources.copy(),
        "hooks_sha256": _digest({"doc_events": events, **hooks}),
    }
    connection = MetadataConnection()
    frappe = SimpleNamespace(
        local=SimpleNamespace(site=name), conf=conf, db=SimpleNamespace(_conn=connection),
        get_site_path=lambda part: str(private if part == "private" else private.parent / part),
        get_installed_apps=lambda: ["frappe", "erpnext", "healthcare", "clinic_ui", "clinic_photos"],
        get_hooks=lambda key, default: events if key == "doc_events" else hooks.get(key, default),
        get_doc_hooks=lambda: events,
        get_meta=lambda key: SimpleNamespace(
            is_virtual=0, get_table_fields=lambda include_computed=False: [
                SimpleNamespace(fieldname=field, options=child, is_virtual=virtual)
                for field, child, virtual in policy._USER_CHILDREN
                if include_computed or not virtual
            ],
        ),
    )

    def write_marker(content=payload):
        if marker_path.exists():
            marker_path.chmod(0o600)
        marker_path.write_text(json.dumps(content))
        marker_path.chmod(0o400)
        conf["clinic_ui_owner_assignment_marker_sha256"] = hashlib.sha256(
            marker_path.read_bytes()
        ).hexdigest()

    write_marker()
    return SimpleNamespace(
        policy=policy, payload=payload, marker=marker_path, conf=conf, hooks=hooks,
        events=events, connection=connection, frappe=frappe, write_marker=write_marker,
        attest=lambda: policy.attest_site_policy(frappe, name, conf, connection),
    )


def test_approved_release_and_current_database_metadata_attest(site):
    assert site.attest()
    assert site.connection.closed
    trigger_query, tables = next(
        call for call in site.connection.calls if "information_schema.TRIGGERS" in call[0]
    )
    assert "DATABASE()" in trigger_query
    assert {
        schema.TABLE, "tabUser", "tabHas Role", "tabUser Social Login",
        "tabComment", "tabNotification Subscribed Document",
    } <= set(tables)
    assert "tabPatient" not in tables


@pytest.mark.parametrize("drift", [None, "user trigger", "user engine", "hooks", "sources", "automation"])
def test_generic_user_writer_attestation_without_supplemental_marker_or_table(site, drift, monkeypatch):
    from clinic_ui.runtime.frappe_gateway import Gateway

    site.marker.unlink()
    monkeypatch.delenv("CLINIC_UI_OWNER_ASSIGNMENT_MARKER_PATH")
    for key in list(site.conf):
        if key.startswith(("clinic_ui_owner_role_assignment_", "clinic_ui_owner_assignment_")):
            del site.conf[key]
    site.conf["clinic_ui_production_role_map"] = {"REC": ["Clinic Reception"]}
    site.connection.ddl = []
    site.connection.triggers = [(schema.TABLE,)]
    monkeypatch.setattr(site.policy, "_USER_WRITE_SOURCE_PINS", site.payload["source_sha256"], raising=False)
    monkeypatch.setattr(site.policy, "_USER_PERMISSION_SOURCE_PINS", {})
    gateway = Gateway(site.frappe)
    monkeypatch.setattr(gateway, "_configuration", lambda: site.conf)
    monkeypatch.setattr(gateway, "_assignment_user_automation_safe", lambda: drift != "automation")
    if drift == "user trigger":
        site.connection.triggers.append(("tabHas Role",))
    elif drift == "user engine":
        site.connection.bad_engine = "tabUser"
    elif drift == "hooks":
        site.events["User"]["on_update"].append("unknown.hook")
    elif drift == "sources":
        monkeypatch.setattr(site.policy, "_source_pins", lambda *args, **kwargs: {})

    assert gateway.staff_role_edit_runtime_ready(site.connection) is (drift is None)
    assert all(schema.TABLE not in values for _, values in site.connection.calls)
    assert all(query != schema.SHOW_CREATE for query, _ in site.connection.calls)


@pytest.mark.parametrize("reason", ["absent", "writable", "writable_mount", "wrong_site", "digest", "symlink"])
def test_release_marker_cannot_be_replaced_by_operator_boolean(site, reason, monkeypatch):
    if reason == "absent":
        site.marker.unlink()
    elif reason == "writable":
        site.marker.chmod(0o600)
    elif reason == "writable_mount":
        monkeypatch.setattr(os, "fstatvfs", lambda fd: SimpleNamespace(f_flag=0))
    elif reason == "wrong_site":
        site.payload["site"] = "other.example"
        site.write_marker()
    elif reason == "digest":
        site.conf["clinic_ui_owner_assignment_marker_sha256"] = "b" * 64
    elif reason == "symlink":
        target = site.marker.with_name("renamed.json")
        site.marker.rename(target)
        site.marker.symlink_to(target)
    assert not site.attest()
    assert not site.connection.calls


@pytest.mark.parametrize("setting,new_value", [
    ("clinic_ui_owner_role_assignment_owner_user", "different@example.org"),
    ("clinic_ui_production_role_map", {"MGR": ["Other Manager"]}),
    ("clinic_ui_owner_role_assignment_catalog", {}),
])
def test_live_assignment_config_drift_denies_before_database(site, setting, new_value):
    site.conf[setting] = new_value
    assert not site.attest()
    assert not site.connection.calls


def test_matching_marker_cannot_enroll_extra_catalog_key(site):
    extra = {
        "role": "Clinic Other", "desk_access": 0, "permlevel": 0,
        "permissions": {"Patient": {"read": True}},
    }
    site.payload["catalog"]["EXTRA"] = extra
    site.conf["clinic_ui_owner_role_assignment_catalog"]["EXTRA"] = extra
    site.write_marker()
    assert not site.attest()
    assert not site.connection.calls


@pytest.mark.parametrize("reason", ["missing", "full_inventory", "rights_drift"])
def test_matching_marker_and_config_still_require_exact_release_catalog(site, reason):
    catalog = assignment.release_catalog_definition()
    if reason == "missing":
        catalog.pop("CLINICAL_MASTER_MAINTAINER")
    elif reason == "full_inventory":
        catalog = assignment.site_catalog_definition()
    else:
        catalog["REC_PATIENT_READER"]["permissions"]["Patient"]["read"] = 1
    site.payload["catalog"] = catalog
    site.conf["clinic_ui_owner_role_assignment_catalog"] = catalog
    site.write_marker()
    assert not site.attest()
    assert not site.connection.calls


@pytest.mark.parametrize("reason", ["source", "merged", "dispatcher", "override", "extension", "permission"])
def test_native_runtime_drift_denies_before_database(site, reason, monkeypatch):
    if reason == "source":
        current = dict(site.payload["source_sha256"], **{"erpnext.portal.utils": "0" * 64})
        monkeypatch.setattr(site.policy, "_source_pins", lambda frappe, paths: current)
    elif reason == "merged":
        site.events["User"]["on_update"].append("foo.bar")
    elif reason == "dispatcher":
        site.frappe.get_doc_hooks = lambda: {}
    elif reason == "override":
        site.hooks["override_doctype_class"]["User"] = ["foo.User"]
    elif reason == "extension":
        site.hooks["extend_doctype_class"]["User"] = ["foo.User"]
    elif reason == "permission":
        site.hooks["has_permission"]["User"].append("foo.role")
    assert not site.attest()
    assert not site.connection.calls


@pytest.mark.parametrize("reason", [
    "no_visibility", "triggers", "comment_trigger", "notification_child_trigger",
    "comment_engine", "notification_child_engine", "absent", "ddl", "connection", "schema",
])
def test_database_metadata_failure_denies(site, reason):
    if reason == "no_visibility":
        site.connection.privilege = []
    elif reason == "triggers":
        site.connection.triggers = [("tabHas Role",)]
    elif reason == "comment_trigger":
        site.connection.triggers = [("tabComment",)]
    elif reason == "notification_child_trigger":
        site.connection.triggers = [("tabNotification Subscribed Document",)]
    elif reason == "comment_engine":
        site.connection.bad_engine = "tabComment"
    elif reason == "notification_child_engine":
        site.connection.bad_engine = "tabNotification Subscribed Document"
    elif reason == "absent":
        site.connection.ddl = []
    elif reason == "ddl":
        site.connection.ddl = [(schema.TABLE, schema.CREATE_DDL.replace("varchar(140)", "varchar(141)", 1))]
    elif reason == "connection":
        site.frappe.db._conn = MetadataConnection()
    elif reason == "schema":
        site.connection.database = "_wrong_site"
    assert not site.attest()
    if reason == "connection":
        assert not site.connection.calls
        assert not site.frappe.db._conn.calls
    elif reason == "no_visibility":
        assert not any("information_schema.TRIGGERS" in sql for sql, _ in site.connection.calls)
        assert site.connection.closed


def test_pins_loaded_hook_sources_and_rejects_replaced_handlers(tmp_path, monkeypatch):
    from clinic_ui.runtime import owner_assignment_site_policy as policy

    modules = {}
    hashes = {}
    for name, source in {
        policy._DOCUMENT: "class Document: pass\n",
        policy._USER: "class User(Document): pass\n",
        "erpnext.portal.utils": "def set_default_role(doc, method): pass\n",
    }.items():
        file = tmp_path / name
        file.write_text(source)
        module = modules[name] = ModuleType(name)
        module.__file__ = str(file)
        if name == policy._USER:
            module.Document = modules[policy._DOCUMENT].Document
        exec(compile(source, str(file), "exec"), vars(module))
        hashes[name] = hashlib.sha256(file.read_bytes()).hexdigest()
    modules[policy._DOCUMENT].get_controller = lambda name: modules[policy._USER].User
    monkeypatch.setattr(policy, "_NATIVE_SOURCE_PINS", hashes)
    monkeypatch.setattr(policy.importlib, "import_module", modules.__getitem__)
    portal = modules["erpnext.portal.utils"]
    frappe = SimpleNamespace(get_attr=lambda path: portal.set_default_role)
    paths = {"erpnext.portal.utils.set_default_role"}
    assert policy._source_pins(frappe, paths) == hashes
    portal.set_default_role = lambda doc, method: None
    assert policy._source_pins(frappe, paths) is None

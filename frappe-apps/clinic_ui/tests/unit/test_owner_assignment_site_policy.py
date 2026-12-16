import hashlib
import json
import os
from types import ModuleType, SimpleNamespace

import pytest

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.core import role_assignment_review_schema as schema


_LINKED_DATABASE_PROBE = ("SELECT DATABASE()", ())


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")
    ).hexdigest()


class MetadataConnection:
    def __init__(self):
        self.database = "_test_site"
        self.database_probe_rows = None
        self.grantee = "site_user@%"
        self.privilege = [("TRIGGER",)]
        self.triggers = []
        self.bad_engine = None
        self.missing_table = None
        self.view = None
        self.ddl = [(schema.TABLE, schema.CREATE_DDL)]
        self.closed = False
        self.close_count = 0
        self.calls = []

    def cursor(self):
        return self

    def execute(self, query, values=()):
        self.calls.append((query, values))
        if query == _LINKED_DATABASE_PROBE[0]:
            self.rows = (
                [(self.database,)] if self.database_probe_rows is None else self.database_probe_rows
            )
        elif query == "SELECT DATABASE(), CURRENT_USER()":
            self.rows = [(self.database, self.grantee)]
        elif "information_schema.SCHEMA_PRIVILEGES" in query:
            self.rows = self.privilege
        elif "information_schema.TABLES" in query:
            self.rows = [
                (name, "VIEW" if name == self.view else "BASE TABLE",
                 "MyISAM" if name == self.bad_engine else "InnoDB")
                for name in values if name != self.missing_table
            ]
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
        self.close_count += 1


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
    assert _LINKED_DATABASE_PROBE not in site.connection.calls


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


@pytest.fixture
def linked(site, monkeypatch):
    def field(fieldname, fieldtype, child, *, virtual=0):
        return SimpleNamespace(
            fieldname=fieldname, fieldtype=fieldtype, options=child,
            is_virtual=virtual, is_custom_field=0,
        )

    def meta(name, fields, *, child=0):
        return SimpleNamespace(
            name=name, is_virtual=0, issingle=0, custom=0, istable=child,
            fields=fields, get_table_fields=lambda include_computed=False: [
                f for f in fields if include_computed or not f.is_virtual
            ],
        )

    metas = {
        name: meta(name, [field(*f) for f in fields])
        for name, fields in _LINKED_PARENT_FIELDS.items()
    }
    metas.update({name: meta(name, [], child=1) for name in _LINKED_CHILDREN})
    metas["User"] = site.frappe.get_meta("User")
    monkeypatch.setattr(site.policy, "_USER_WRITE_SOURCE_PINS", site.payload["source_sha256"])
    monkeypatch.setattr(site.policy, "_USER_PERMISSION_SOURCE_PINS", {})
    # Unwarmed native getter fixture: the first lookup supplies normal effective
    # metadata; callers must not require populated caches or force a refresh.
    cache = {}
    site.frappe.get_meta = lambda name: cache.setdefault(name, metas[name])
    site.meta_cache = cache
    site.metas = metas
    site.attest_linked = lambda: site.policy.attest_linked_creation_storage(
        site.frappe, "test.example", site.conf, site.connection,
    )
    return site


def test_linked_storage_observes_exact_tables_once_without_receipt_or_writes(linked, monkeypatch):
    monkeypatch.delenv("CLINIC_UI_OWNER_ASSIGNMENT_MARKER_PATH")
    for key in tuple(linked.conf):
        if key.startswith(("clinic_ui_owner_role_assignment_", "clinic_ui_owner_assignment_")):
            del linked.conf[key]
    linked.conf["clinic_ui_production_role_map"] = {"REC": ["Clinic Reception"]}
    linked.connection.ddl = []
    linked.connection.triggers = [(schema.TABLE,), ("tabUnrelated",)]

    assert not linked.meta_cache
    assert linked.attest_linked()
    assert set(linked.meta_cache) == set(linked.metas)
    probe, identity, grants, tables, triggers = linked.connection.calls
    assert probe == _LINKED_DATABASE_PROBE
    assert identity == ("SELECT DATABASE(), CURRENT_USER()", ())
    assert "BINARY GRANTEE = BINARY %s" in grants[0]
    assert grants[1] == ("'site_user'@'%'",)
    assert tables[0].startswith("SELECT TABLE_NAME, TABLE_TYPE, ENGINE FROM information_schema.TABLES")
    assert triggers[0].startswith("SELECT EVENT_OBJECT_TABLE FROM information_schema.TRIGGERS")
    assert all("BINARY DATABASE()" in query for query, _ in (grants, tables, triggers))
    assert tables[1] == triggers[1]
    expected = {
        "tabUser", "tabHas Role", "tabUser Email", "tabBlock Module", "tabDefaultValue",
        "tabUser Social Login", "tabUser Role Profile", "tabDocShare", "tabComment", "tabVersion",
        "tabFile", "tabWorkflow Action", "tabWorkflow Action Permitted Role", "tabToDo",
        "tabPermission Log", "tabMilestone",
        *(f"tab{name}" for name in (*_LINKED_PARENT_FIELDS, *_LINKED_CHILDREN)),
    }
    assert len(tables[1]) == len(expected)
    assert set(tables[1]) == expected
    assert all("FOR UPDATE" not in query for query, _ in linked.connection.calls)
    assert linked.connection.close_count == 2


@pytest.mark.parametrize("rows", [
    [("_other_site",)], [], [(None,)], [("_test_site",), ("_test_site",)],
    [("_test_site", "extra")], [(b"_test_site",)],
])
def test_linked_storage_denies_unproved_selected_database_before_native_reads(linked, rows, monkeypatch):
    linked.connection.database_probe_rows = rows
    native_calls = []
    monkeypatch.setattr(linked.policy, "_native_matches", lambda *args: native_calls.append(args) or True)

    assert not linked.attest_linked()
    assert not native_calls
    assert not linked.meta_cache
    assert linked.connection.calls == [_LINKED_DATABASE_PROBE]
    assert linked.connection.close_count == 1


def test_linked_storage_closes_unreadable_database_probe_before_native_reads(linked):
    def fetchall():
        raise OSError("unreadable database result")

    linked.connection.fetchall = fetchall
    assert not linked.attest_linked()
    assert not linked.meta_cache
    assert linked.connection.calls == [_LINKED_DATABASE_PROBE]
    assert linked.connection.close_count == 1


@pytest.mark.parametrize("drift", ["writer", "site", "db name", "db type"])
def test_linked_storage_rechecks_scope_after_database_probe_before_native_reads(linked, drift):
    close = linked.connection.close

    def change_scope():
        close()
        if drift == "writer":
            linked.frappe.db._conn = object()
        elif drift == "site":
            linked.frappe.local.site = "other.example"
        elif drift == "db name":
            linked.frappe.conf = dict(linked.conf, db_name="_other_site")
        else:
            linked.frappe.conf = dict(linked.conf, db_type="postgres")

    linked.connection.close = change_scope
    assert not linked.attest_linked()
    assert not linked.meta_cache
    assert linked.connection.calls == [_LINKED_DATABASE_PROBE]
    assert linked.connection.close_count == 1


def test_linked_storage_rechecks_selected_database_after_native_metadata_reads(linked):
    get_meta = linked.frappe.get_meta

    def change_database(name):
        linked.connection.database = "_other_site"
        return get_meta(name)

    linked.frappe.get_meta = change_database
    assert not linked.attest_linked()
    assert linked.connection.calls == [
        _LINKED_DATABASE_PROBE, ("SELECT DATABASE(), CURRENT_USER()", ()),
    ]
    assert linked.connection.close_count == 2


@pytest.mark.parametrize("name", (*_LINKED_PARENT_FIELDS, *_LINKED_CHILDREN))
def test_linked_storage_rejects_unexpected_computed_table_on_each_doctype(linked, name):
    linked.metas[name].fields.append(SimpleNamespace(
        fieldname="extra", fieldtype="Table", options="Unreviewed", is_virtual=1, is_custom_field=0,
    ))
    assert not linked.attest_linked()
    assert linked.connection.calls == [_LINKED_DATABASE_PROBE]


@pytest.mark.parametrize(
    "name,fieldname",
    [(name, fieldname) for name, fields in _LINKED_PARENT_FIELDS.items()
     for fieldname, _, _ in fields],
)
@pytest.mark.parametrize("drift", ["missing", "duplicate", "name", "type", "options", "virtual", "custom"])
def test_linked_storage_rejects_drift_of_each_pinned_field(linked, name, fieldname, drift):
    fields = linked.metas[name].fields
    field = next(f for f in fields if f.fieldname == fieldname)
    if drift == "missing":
        fields.remove(field)
    elif drift == "duplicate":
        fields.append(field)
    else:
        attr, value = {
            "name": ("fieldname", "substituted"),
            "type": ("fieldtype", "Table MultiSelect" if field.fieldtype == "Table" else "Table"),
            "options": ("options", "Different Child"),
            "virtual": ("is_virtual", 1),
            "custom": ("is_custom_field", 1),
        }[drift]
        setattr(field, attr, value)
    assert not linked.attest_linked()
    assert linked.connection.calls == [_LINKED_DATABASE_PROBE]


@pytest.mark.parametrize("name", ("Contact", "Contact Phone"))
@pytest.mark.parametrize("drift", [
    "name", "is_virtual", "issingle", "custom", "istable", "unavailable", "malformed",
])
def test_linked_storage_rejects_substituted_parent_or_child_meta(linked, name, drift):
    if drift == "name":
        linked.metas[name].name = "Other"
    elif drift == "unavailable":
        del linked.metas[name]
    elif drift == "malformed":
        linked.metas[name].get_table_fields = lambda include_computed=False: None
    else:
        setattr(linked.metas[name], drift, 1 - getattr(linked.metas[name], drift))
    assert not linked.attest_linked()
    assert linked.connection.calls == [_LINKED_DATABASE_PROBE]


def test_linked_storage_rejects_inconsistent_physical_field_view(linked):
    meta = linked.metas["Contact"]
    meta.get_table_fields = lambda include_computed=False: meta.fields if include_computed else []
    assert not linked.attest_linked()
    assert linked.connection.calls == [_LINKED_DATABASE_PROBE]


@pytest.mark.parametrize("flag", ["issingle", "is_virtual", "custom", "istable", "field flag"])
def test_linked_storage_rejects_malformed_falsy_check_values(linked, flag):
    meta = linked.metas["Contact"]
    if flag == "field flag":
        meta.fields[0].is_virtual = ""
    else:
        setattr(meta, flag, 0.0)
    assert not linked.attest_linked()
    assert linked.connection.calls == [_LINKED_DATABASE_PROBE]


@pytest.mark.parametrize("drift", [
    ("missing_table", "tabParty Account"),
    ("bad_engine", "tabNotification Type Preference"),
    ("view", "tabUser Permission"),
    ("triggers", [("tabContact",)]),
    ("triggers", [("tabContact Phone",)]),
    ("privilege", []),
    ("database", "_other_site"),
])
def test_linked_storage_denies_unproved_database_storage(linked, drift):
    setattr(linked.connection, *drift)
    assert not linked.attest_linked()
    assert linked.connection.closed


@pytest.mark.parametrize("drift", [
    "site", "enrollment", "writer", "writer during metadata", "writer during SQL",
    "site during metadata", "db name during SQL", "db type", "db name",
    "install", "test", "native source", "user children",
])
def test_linked_storage_retains_native_scope_and_writer_checks(linked, drift, monkeypatch):
    if drift == "site":
        linked.frappe.local.site = "other.example"
    elif drift == "enrollment":
        monkeypatch.delenv("CLINIC_UI_PRODUCTION_MARKER_PATH")
    elif drift == "writer":
        linked.frappe.db._conn = object()
    elif drift in ("writer during metadata", "site during metadata"):
        get_meta = linked.frappe.get_meta

        def change_scope(name):
            if drift == "writer during metadata":
                linked.frappe.db._conn = object()
            else:
                linked.frappe.local.site = "other.example"
            return get_meta(name)

        linked.frappe.get_meta = change_scope
    elif drift in ("writer during SQL", "db name during SQL"):
        close = linked.connection.close

        def change_scope():
            close()
            if linked.connection.calls[-1] == _LINKED_DATABASE_PROBE:
                return
            if drift == "writer during SQL":
                linked.frappe.db._conn = object()
            else:
                linked.frappe.conf = dict(linked.conf, db_name="_other_site")

        linked.connection.close = change_scope
    elif drift == "db type":
        linked.conf["db_type"] = "postgres"
    elif drift == "db name":
        linked.frappe.conf = dict(linked.conf, db_name="_other_site")
    elif drift == "install":
        linked.frappe.flags = SimpleNamespace(in_install=True)
    elif drift == "test":
        linked.frappe.in_test = True
    elif drift == "native source":
        monkeypatch.setattr(linked.policy, "_source_pins", lambda *args: {})
    elif drift == "user children":
        linked.metas["User"].get_table_fields = lambda include_computed=False: []
    assert not linked.attest_linked()
    if drift.endswith("during SQL"):
        assert linked.connection.close_count == 2
    elif drift in ("site", "enrollment", "writer", "db type", "db name", "install", "test"):
        assert not linked.connection.calls
    else:
        assert linked.connection.calls == [_LINKED_DATABASE_PROBE]


def test_linked_storage_does_not_start_linked_metadata_reads_after_native_writer_drift(linked):
    get_meta = linked.frappe.get_meta

    def replace_writer_on_user_read(name):
        if name == "User":
            linked.frappe.db._conn = object()
        return get_meta(name)

    linked.frappe.get_meta = replace_writer_on_user_read
    assert not linked.attest_linked()
    assert set(linked.meta_cache) == {"User"}
    assert linked.connection.calls == [_LINKED_DATABASE_PROBE]


def test_original_policies_do_not_require_linked_child_tables(linked):
    linked.connection.missing_table = "tabContact Phone"
    assert linked.attest()
    assert linked.policy.attest_user_write(
        linked.frappe, "test.example", linked.conf, linked.connection,
    )
    assert _LINKED_DATABASE_PROBE not in linked.connection.calls
    assert not linked.attest_linked()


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


@pytest.mark.parametrize("marker_opted_in,site_opted_in", [
    (True, True), (True, False), (False, True),
])
def test_marker_matches_exact_opted_in_catalog(site, marker_opted_in, site_opted_in):
    site.payload["catalog"] = assignment.release_catalog_definition(include_creator=marker_opted_in)
    site.conf["clinic_ui_owner_role_assignment_catalog"] = assignment.release_catalog_definition(
        include_creator=site_opted_in,
    )
    site.write_marker()
    assert site.attest() is (marker_opted_in == site_opted_in)
    assert bool(site.connection.calls) is (marker_opted_in == site_opted_in)


@pytest.mark.parametrize("marker_pharmacy,site_pharmacy", [
    (True, True), (True, False), (False, True),
])
def test_pharmacy_release_requires_matching_marker_and_site(site, marker_pharmacy, site_pharmacy):
    site.payload["catalog"] = assignment.release_catalog_definition(
        include_creator=True, include_pharmacy=marker_pharmacy,
    )
    site.conf["clinic_ui_owner_role_assignment_catalog"] = assignment.release_catalog_definition(
        include_creator=True, include_pharmacy=site_pharmacy,
    )
    site.write_marker()
    assert site.attest() is (marker_pharmacy == site_pharmacy)
    assert bool(site.connection.calls) is (marker_pharmacy == site_pharmacy)


@pytest.mark.parametrize("reason", ["missing", "partial_pharmacy", "rights_drift"])
def test_matching_marker_and_config_still_require_exact_release_catalog(site, reason):
    catalog = assignment.release_catalog_definition()
    if reason == "missing":
        catalog.pop("CLINICAL_MASTER_MAINTAINER")
    elif reason == "partial_pharmacy":
        catalog = assignment.release_catalog_definition(include_creator=True, include_pharmacy=True)
        catalog.pop("PHA_BATCH_CREATOR")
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

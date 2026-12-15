"""Offline tests of native preflight calls; no Frappe site or database."""

from copy import copy, deepcopy
from importlib import import_module
import sys
from types import SimpleNamespace as Doc
from unittest.mock import Mock

import pytest

from clinic_ui.runtime import owner_assignment_site_policy as site_policy
from .test_linked_creation_hooks import observed
from .test_owner_assignment_automation import CachedValue, RawRuleCache, linked_runtime, runtime
from .test_owner_assignment_site_policy import linked, site


_REAL_SOURCE_PINS = site_policy._source_pins

PRACTITIONER = "Healthcare Practitioner"
DEPARTMENT = "Medical Department"
GRANT = "User Permission"
ACTOR = "delegate@example.test"
EMAIL = "new@example.test"
NAME = "HP-001"
VERSION = "2026-12-14 14:30:01.123456"
ATTACHMENT = "Practitioner Service Unit Schedule"
SCHEDULE = "Practitioner Schedule"
UNIT = "Healthcare Service Unit"
COMPANY = "Clinic Co"


@pytest.fixture
def lane():
    row = Doc(schedule="existing-schedule", service_unit="existing-unit")
    doc = Doc(doctype=PRACTITIONER, name=NAME, modified=VERSION, first_name="Ada",
              last_name="Narin", practitioner_name="Ada Narin", status="Active", user_id=None,
              department="Dept-1", practitioner_schedules=[row], docstatus=0, flags={},
              is_new=lambda: None, save=Mock(), db_set=Mock())
    department = Doc(doctype=DEPARTMENT, name="Dept-1")
    shapes = {
        PRACTITIONER: {
            "first_name": ("Data", None), "last_name": ("Data", None),
            "practitioner_name": ("Data", None), "status": ("Select", None),
            "department": ("Link", DEPARTMENT), "user_id": ("Link", "User"),
        },
        GRANT: {
            "user": ("Link", "User"), "allow": ("Link", "DocType"),
            "for_value": ("Dynamic Link", "allow"), "applicable_for": ("Link", "DocType"),
            "is_default": ("Check", None), "apply_to_all_doctypes": ("Check", None),
            "hide_descendants": ("Check", None),
        },
    }
    fields = {
        dt: {key: Doc(fieldtype=kind, options=options, permlevel=0)
             for key, (kind, options) in shape.items()}
        for dt, shape in shapes.items()
    }
    levels = {(PRACTITIONER, "read"): [0], (PRACTITIONER, "write"): [0], (GRANT, "write"): []}
    masks = {dt: [] for dt in shapes}

    def meta(dt):
        return Doc(get_field=fields[dt].get, get_masked_fields=lambda: masks[dt],
                   get_permlevel_access=lambda access, *, user: levels[dt, access] if user == ACTOR else [])

    frappe = Doc(session=Doc(user=ACTOR, sid="session"), flags={}, PermissionError=PermissionError,
                 DoesNotExistError=LookupError, get_meta=Mock(side_effect=meta), db=Mock(),
                 get_list=Mock(), utils=Doc(validate_email_address=lambda value: EMAIL if value == EMAIL else ""))
    state = Doc(frappe=frappe, doc=doc, department=department, row=row, fields=fields, levels=levels,
                masks=masks, denied=set(), calls=[], grant=None, grant_flags={}, defaults={},
                permission_side_effect=lambda *_: None, missing=False, unknown=set())

    def get_doc(dt, name=None, *, for_update=False):
        if isinstance(dt, dict):
            probe = Doc(name=None, flags=state.grant_flags, docstatus=0, is_new=lambda: True,
                        _set_defaults=lambda: vars(probe).update(state.defaults),
                        set_user_and_timestamp=lambda: None, set_docstatus=lambda: None,
                        insert=Mock(), **dt)
            state.grant = probe
            return probe
        if (dt, name) == (PRACTITIONER, NAME) and not state.missing:
            return doc
        if (dt, name) == (DEPARTMENT, "Dept-1"):
            return department
        raise LookupError

    def has_permission(dt, access, *, doc, user):
        target = (dt, access, getattr(doc, "user_id", None))
        state.calls.append((target, doc, user))
        state.permission_side_effect(target, doc)
        if target in state.unknown:
            return 1
        return target not in state.denied

    frappe.get_doc = Mock(side_effect=get_doc)
    frappe.has_permission = Mock(side_effect=has_permission)
    yield state
    doc.save.assert_not_called()
    doc.db_set.assert_not_called()
    if state.grant:
        state.grant.insert.assert_not_called()
    assert not frappe.db.mock_calls
    frappe.get_list.assert_not_called()


def invoke(lane, **overrides):
    # Intentional lazy import: RED reports the missing feature per test.
    link = import_module("clinic_ui.endpoints.staff_practitioner_link")
    args = dict(practitioner_name=NAME, expected_modified=VERSION, email=EMAIL, actor=ACTOR, sid="session")
    return link.preflight_practitioner_link(lane.frappe, **(args | overrides))


@pytest.mark.parametrize("native_email", ["", "rewritten@example.test"])
def test_native_email_rejection_or_rewrite_denies_before_target_access(lane, native_email):
    lane.frappe.utils.validate_email_address = Mock(return_value=native_email)
    with pytest.raises(PermissionError):
        invoke(lane)
    lane.frappe.utils.validate_email_address.assert_called_once_with(EMAIL)
    lane.frappe.get_doc.assert_not_called()


@pytest.fixture
def freshness(lane, monkeypatch):
    runtime = import_module("clinic_ui.runtime.staff_creation_freshness")
    frappe = lane.frappe
    connection, cursor = Mock(name="writer"), Mock()
    frappe.db._conn = connection
    connection.cursor.return_value = cursor
    cursor.fetchone.return_value = ("REPEATABLE-READ", 0, 1)
    gateway = Doc(frappe=frappe)
    lane.department.flags = {}
    lane.row = Doc(doctype=ATTACHMENT, flags={}, name="row-1", parent=NAME,
                   parenttype=PRACTITIONER, parentfield="practitioner_schedules",
                   schedule="existing-schedule", service_unit="existing-unit")
    lane.doc.practitioner_schedules[:] = [lane.row]
    doc = invoke(lane)
    baseline = copy(doc)
    baseline.user_id = None
    baseline.practitioner_schedules = [copy(lane.row)]
    raw_fields = ("name", "parent", "parenttype", "parentfield", "schedule", "service_unit")
    cursor.description = [(key,) for key in raw_fields]
    cursor.fetchall.side_effect = lambda: [
        tuple(getattr(row, key) for key in raw_fields) for row in baseline.practitioner_schedules
    ]
    monkeypatch.setattr(runtime, "_tree_index", Mock(return_value="`parent`"))
    targets = {
        (PRACTITIONER, NAME): baseline, (DEPARTMENT, "Dept-1"): lane.department,
        (SCHEDULE, "existing-schedule"): Doc(doctype=SCHEDULE, flags={}, name="existing-schedule",
                                               disabled=1, time_slots=[]),
        (UNIT, "existing-unit"): Doc(doctype=UNIT, flags={}, name="existing-unit", company=COMPANY,
                                    allow_appointments=0),
        ("Company", COMPANY): Doc(doctype="Company", flags={}, name=COMPANY, is_group=0),
    }
    company_snapshot = copy(targets["Company", COMPANY])
    shapes = {
        PRACTITIONER: {"practitioner_schedules": ("Table", ATTACHMENT)},
        ATTACHMENT: {"schedule": ("Link", SCHEDULE), "service_unit": ("Link", UNIT)},
        UNIT: {"company": ("Link", "Company")},
        "Company": {"is_group": ("Check", None)},
        SCHEDULE: {}, DEPARTMENT: {},
    }
    for dt, shape in shapes.items():
        lane.fields.setdefault(dt, {}).update({
            key: Doc(fieldname=key, fieldtype=kind, options=options, permlevel=0)
            for key, (kind, options) in shape.items()
        })
        lane.levels[dt, "read"] = [0]
        lane.masks.setdefault(dt, [])

    field_calls = []
    def field_access(dt, access, context):
        field_calls.append(("permlevel", dt, access, context))
        return lane.levels[dt, access]
    def field_masks(dt, context):
        field_calls.append(("mask", dt, context))
        return lane.masks[dt]
    def meta(dt):
        fields = lane.fields[dt]
        return Doc(fields=fields, istable=int(dt == ATTACHMENT), is_virtual=0, get_field=fields.get,
                   get_table_fields=lambda **_: [df for df in fields.values() if df.fieldtype == "Table"],
                   get_masked_fields=lambda **context: field_masks(dt, context),
                   get_permlevel_access=lambda access, **context: field_access(dt, access, context))

    get_doc = frappe.get_doc.side_effect

    def load(dt, name=None, **kwargs):
        if isinstance(dt, dict):
            return get_doc(dt, name, **kwargs)
        if (dt, name) == ("Company", COMPANY) and not kwargs.get("for_update"):
            return company_snapshot
        if (dt, name) not in targets:
            raise LookupError
        return targets[dt, name]

    frappe.get_meta.side_effect = meta
    frappe.get_doc.side_effect = load
    frappe.get_doc.reset_mock()
    lane.calls.clear()
    real_user_permissions_current = runtime._user_permissions_current
    checks = {name: Mock(return_value=True) for name in (
        "_staff_permissions_current", "_share_evidence", "_user_permissions_current",
        "_company_scope_current",
    )}
    for name, check in checks.items():
        monkeypatch.setattr(runtime, name, check)
    yield Doc(lane=lane, gateway=gateway, connection=connection, cursor=cursor,
              targets=targets, baseline=baseline, company_snapshot=company_snapshot,
              field_calls=field_calls, real_user_permissions_current=real_user_permissions_current, **checks)
    assert all(call.args[0].startswith("SELECT ") for call in cursor.execute.call_args_list)
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def corroborate(case, **overrides):
    link = import_module("clinic_ui.endpoints.staff_practitioner_link")
    args = dict(actor=ACTOR, sid="session", connection=case.connection, company=COMPANY)
    return link.require_practitioner_link_current(case.gateway, case.lane.doc, **(args | overrides))


@pytest.fixture
def transaction(freshness, monkeypatch):
    from clinic_ui.runtime import frappe_gateway, staff_access, staff_creation_freshness as evidence

    f = freshness.lane.frappe
    gateway = frappe_gateway.Gateway(f)
    gateway.staff_create_stock_ready = lambda: True
    gateway.staff_practitioner_link_stock_ready = Mock(return_value=True)
    gateway.staff_practitioner_link_deployment_ready = lambda: True
    gateway.owner_staff_create_authorized = Mock(return_value=True)
    gateway._staff_create_fields_authorized = Mock(return_value=True)
    gateway._staff_active_actor = lambda: True
    gateway._staff_role_map = lambda: {"DOC": ("Attending Clinician",)}
    gateway.staff_role_edit_effects_safe = lambda roles: True
    gateway.setting = lambda key: True if key.endswith("_enabled") else "test.site"
    gateway.refresh_site_config = lambda: None
    f.conf = {"db_name": "_test_site", "db_type": "mariadb"}
    gateway._site_config = f.conf.copy()
    gateway._fields_readable = Mock(return_value=True)
    gateway.deny = Mock(side_effect=PermissionError)
    f.in_test = False
    f.get_doc_hooks = lambda: {}
    f.client_cache = Doc(get_value=lambda key: None)
    f.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})
    f.local = Doc(site="test.site", session=f.session, response={}, flags=Doc(), message_log=[])
    monkeypatch.setitem(sys.modules, "frappe.utils", f.utils)
    monkeypatch.setattr(staff_access, "eligible_role", lambda role: role == "Attending Clinician")
    monkeypatch.setattr(staff_access, "single_company", lambda gateway: COMPANY)
    monkeypatch.setattr(evidence, "staff_creation_current", lambda *args: True)
    monkeypatch.setattr(frappe_gateway, "staff_allowed", lambda *args, **kwargs: True)

    events = []
    state = Doc(f=f, gateway=gateway, events=events, user=None, grant=None,
                failure=None, token=None, domain=None, body={
                    "email": EMAIL, "firstName": "New", "lastName": "Clinician",
                    "roles": ["Attending Clinician"],
                })
    baseline = freshness.baseline
    baseline.owner = "prior@example.test"
    baseline.modified_by = baseline.owner
    baseline.badge = "unchanged"
    baseline.image = ""
    baseline.practitioner_schedules[0].idx = 1
    baseline.practitioner_schedules[0].owner = baseline.owner
    baseline.practitioner_schedules[0].modified_by = baseline.owner
    state.persisted = baseline
    holder = Doc()
    load = f.get_doc.side_effect
    meta = f.get_meta.side_effect
    freshness.lane.levels[GRANT, "read"] = [0]

    def get_meta(dt):
        if dt in ("User", "Has Role", "Role"):
            fields = {
                "User": [Doc(fieldname="roles", fieldtype="Table", options="Has Role")],
                "Has Role": [Doc(fieldname="role", fieldtype="Link", options="Role")],
                "Role": [],
            }[dt]
            return Doc(autoname=None, issingle=0, is_virtual=0, fields=fields,
                       get_table_fields=lambda **_: [f for f in fields if f.fieldtype == "Table"],
                       is_nested_set=lambda: False)
        result = meta(dt)
        fields = list(result.fields.values())
        if dt == PRACTITIONER:
            fields.append(Doc(fieldname="image", fieldtype="Attach Image",
                              default="/files/default" if state.failure == "default attachment" else None))
        if dt == GRANT and state.failure == "grant attachment":
            fields.append(Doc(fieldname="image", fieldtype="Attach Image"))
        return Doc(**(vars(result) | {"autoname": None, "issingle": 0, "fields": fields}))

    f.get_meta.side_effect = get_meta

    def permission(doc, action):
        events.append(("native", doc.doctype, doc.name, action))
        if doc.doctype == "User" and action == "create":
            events.append(("create proposal", doc.is_new(), doc.name, bool(state.user)))
            if state.user and state.failure == "midflight native create":
                raise PermissionError("native detail")
        if state.failure == "grant read" and doc.doctype == GRANT and action == "read":
            raise PermissionError("native detail")

    def make_doc(values):
        doc = Doc(**values)
        doc.get = lambda key, default=None: getattr(doc, key, default)
        doc.as_dict = lambda **_: {
            key: [entry.as_dict() for entry in value] if isinstance(value, list) else deepcopy(value)
            for key, value in vars(doc).items() if key != "flags" and not callable(value)
        }
        doc.check_permission = lambda action: permission(doc, action)
        doc.is_new = lambda: doc.name is None
        return doc

    def insert(doc):
        events.append("insert")
        if state.failure in ("duplicate", "duplicate drift"):
            if state.failure == "duplicate drift":
                state.token = None
            raise f.DuplicateEntryError("User", EMAIL)
        setattr(doc, "__islocal", True)
        doc._set_defaults()
        state.inserted = doc
        state.auth_effect = bool(doc.new_password)
        doc.new_password = ""
        delattr(doc, "__islocal")
        doc.name = "wrong@example.test" if state.failure == "wrong user" else EMAIL
        doc.owner = doc.modified_by = ACTOR
        doc.docstatus = 0
        doc.roles = [make_doc(dict(doctype="Has Role", name="role-row", role=doc.roles[0]["role"],
                                  parent=EMAIL, parenttype="User", parentfield="roles",
                                  owner=ACTOR, modified_by=ACTOR, flags={}))]
        state.user = doc
        if state.failure == "actor":
            f.session.user = "changed@example.test"
        if state.failure == "connection":
            f.db._conn = Mock()
        if state.failure == "transaction":
            state.token = None
        if state.failure == "mapping drift":
            gateway._staff_role_map = lambda: {"DOC": ("Replacement Role",)}
        if state.failure == "authority drift":
            gateway._staff_create_fields_authorized.return_value = False
        if state.failure == "grant naming drift":
            f.client_cache.get_value = lambda key: ["rule"] if key.endswith("::User Permission") else None

    def save(doc):
        events.append("save")
        f.local.response["_server_messages"] = "native detail"
        f.local.message_log.append("native detail")
        assert doc is holder.proposed
        doc.modified_by = ACTOR
        doc.modified = "2026-12-14 14:30:02.123456"
        for row in doc.practitioner_schedules:
            row.modified_by = ACTOR
            row.modified = doc.modified
        if state.failure == "child drift":
            doc.practitioner_schedules[0].idx = 2
        if state.failure == "profile drift":
            doc.badge = "changed"
        state.persisted = doc
        if state.failure == "late role drift":
            state.user.roles[0].role = "Replacement Role"
        state.grant = make_doc(dict(
            doctype=GRANT, name="grant-returned-by-inverse", user=EMAIL,
            allow=PRACTITIONER, for_value=NAME, is_default=0, applicable_for=None,
            apply_to_all_doctypes=1, hide_descendants=int(state.failure == "grant fields"),
            owner=ACTOR, modified_by=ACTOR, docstatus=0, flags={},
        ))

    def get_doc(dt, name=None, **kw):
        if isinstance(dt, dict) and dt["doctype"] == "User":
            doc = make_doc(dict(dt, name=None, flags={}, new_password=None, docstatus=0))
            state.initial_user_draft = dt.copy()
            if state.failure == "non-new user proposal":
                setattr(doc, "__islocal", False)
            doc.is_new = lambda: bool(doc.get("__islocal"))

            def set_defaults():
                if not doc.is_new():
                    return
                if not hasattr(state, "first_defaulted"):
                    state.first_defaulted = doc
                    state.defaulted_before_insert = "insert" not in events
                if state.failure == "password default":
                    doc.new_password = object()
                if state.failure == "role profile default":
                    doc.role_profile_name = "Unexpected Profile"
                if state.failure == "role profile table default":
                    doc.role_profiles = [Doc(role_profile="Unexpected Profile")]

            doc._set_defaults = set_defaults
            doc.insert = lambda: insert(doc)
            return doc
        if (dt, name) == ("Role", "Attending Clinician"):
            return make_doc(dict(doctype=dt, name=name, disabled=0, desk_access=1, is_custom=1,
                                 restrict_to_domain=state.domain, flags={}))
        if (dt, name) == (PRACTITIONER, NAME):
            source = state.persisted
            values = {key: val for key, val in vars(source).items() if not callable(val)}
            values["practitioner_schedules"] = [
                make_doc({key: val for key, val in vars(row).items() if not callable(val)})
                for row in source.practitioner_schedules
            ]
            doc = make_doc(values)
            doc.save = lambda: save(doc)
            if not hasattr(holder, "proposed"):
                holder.proposed = doc
            return doc
        if (dt, name) == ("User", EMAIL) and state.user:
            values = {key: val for key, val in vars(state.user).items() if not callable(val)}
            return make_doc(values)
        if (dt, name) == (GRANT, "grant-returned-by-inverse") and state.grant:
            return state.grant
        return load(dt, name, **kw)

    def inverse(*_, email):
        events.append("empty")
        assert email == EMAIL
        return state.failure != "orphan" and not (state.user and state.failure == "midflight orphan")

    def saved(*_, email, practitioner):
        events.append("inverse saved")
        assert email == EMAIL and practitioner == NAME
        return state.grant.name if state.grant and state.failure != "missing grant" else None

    statement = "RELEASE SAVEPOINT clinic_staff_practitioner_link"
    def sql(query, params=None):
        if query == statement:
            if state.token != "clinic_staff_practitioner_link":
                raise RuntimeError("native detail")
            state.token = None
        if "`__Auth`" in query and state.user and (state.auth_effect or state.failure == "credential"):
            return [(1,)]
        return []

    cursor = freshness.cursor
    select_attachments = cursor.fetchall.side_effect

    def cursor_sql(query, params=None):
        if query == "SELECT DATABASE()":
            raw = [dict(database="_test_site")]
        elif query.startswith("SELECT * FROM `tabHealthcare Practitioner`"):
            doc = state.persisted
            row = {key: getattr(doc, key) for key in (
                "name", "user_id", "modified", "modified_by", "owner", "status", "docstatus",
            )}
            row["other_column"] = "drift" if doc.user_id and state.failure == "raw parent drift" else "same"
            raw = [row]
        elif query.startswith("SELECT * FROM `tabPractitioner Service Unit Schedule`"):
            raw = [
                {key: getattr(row, key, None) for key in (
                    "name", "parent", "parenttype", "parentfield", "idx", "modified", "modified_by",
                )}
                | {"other_column": "drift" if state.persisted.user_id and state.failure == "raw child drift"
                   else "same"}
                for row in state.persisted.practitioner_schedules
            ]
        elif "FROM `tabHas Role`" in query:
            raw = [dict(name="unrelated-role", parent=EMAIL, parenttype="Role Profile",
                        parentfield="roles", role="Unrelated Role", user_grant=0)]
            if state.user:
                raw.append(dict(name="role-row", parent=EMAIL, parenttype="User",
                                parentfield="roles", role="Attending Clinician", user_grant=1))
            if (
                (not state.user and state.failure == "orphan raw role")
                or (state.user and not state.grant and state.failure == "midflight raw role")
                or (state.grant and state.failure == "late raw role")
            ):
                raw.append(dict(name="hidden-role", parent=EMAIL, parenttype="User",
                                parentfield="other_field", role="Other Role", user_grant=1))
            if not state.user and state.failure == "ambiguous raw parenttype":
                raw[0].update(parenttype="user", user_grant=1)
            if not state.user and state.failure == "ambiguous raw parent":
                raw[0]["parent"] = EMAIL.upper()
            if not state.user and state.failure == "overfull raw roles":
                raw *= 257
            if state.user and state.failure == "raw role identity":
                raw[-1]["name"] = "different-role-row"
        elif "FROM `tabRole`" in query:
            raw = [dict(name="Attending Clinician", disabled=0, desk_access=1, is_custom=1,
                        restrict_to_domain=state.domain)]
        elif "FROM `tabHas Domain`" in query:
            raw = [] if state.failure == "inactive domain" or (
                state.user and state.failure == "domain drift"
            ) else [dict(parent="Domain Settings", domain="Clinic Domain")]
        else:
            if query.startswith("SELECT name, parent"):
                cursor.description = [(key,) for key in (
                    "name", "parent", "parenttype", "parentfield", "schedule", "service_unit",
                )]
            cursor.fetchall.side_effect = select_attachments
            return
        cursor.description = [(key,) for key in raw[0]] if raw else []
        cursor.fetchall.side_effect = lambda: [tuple(row.values()) for row in raw]

    def rule(value, *, scope="User"):
        return dict(allow="Role", for_value=value, applicable_for=scope, is_default=0, hide_descendants=0)

    def actor_rules(*args):
        events.append(("permission evidence", bool(state.user)))
        if state.failure == "User scoped allowed":
            current = [rule("Attending Clinician")]
            return current, current
        if state.failure == "unrelated scoped rule":
            return [], [rule("Other Role", scope="Sales Invoice")]
        if state.failure == "role permission snapshot" or (
            state.user and state.failure == "midflight role permission snapshot"
        ):
            return [], [rule("Other Role")]
        if state.failure == "role permission cache" or (
            state.user and state.failure == "midflight role permission cache"
        ):
            current = [rule("Other Role")]
            return current, current
        if state.failure == "Role scoped permission cache":
            current = [rule("Other Role", scope="Role")]
            return current, current
        return [], []

    def current_cache(actor):
        assert actor == ACTOR
        if state.failure == "User scoped allowed":
            return {"Role": [{"doc": "Attending Clinician", "applicable_for": "User"}]}
        return {}

    f.permissions = Doc(get_user_permissions=current_cache)
    f.get_active_domains = lambda: ["", "Clinic Domain"]

    def native_practitioner_permission(target, doc):
        if target[:2] == (GRANT, "create"):
            events.append(("grant create", bool(state.user)))
            if state.user and state.failure == "midflight native grant":
                raise PermissionError("native detail")

    freshness.lane.permission_side_effect = native_practitioner_permission
    monkeypatch.setattr(evidence, "_user_permissions_current", freshness.real_user_permissions_current)
    monkeypatch.setattr(evidence, "_paired_rows", actor_rules)
    monkeypatch.setattr(evidence, "_lock_index", lambda cursor, table, field: f"`{field}`")
    f.get_doc.side_effect = get_doc
    cursor.execute.side_effect = cursor_sql
    original_db = f.db
    f.db = Doc(_conn=freshness.connection, sql=sql, exists=lambda dt, key: None,
               savepoint=lambda name: setattr(state, "token", name),
               commit=lambda: events.append("commit"),
               rollback=lambda: events.append("rollback"))
    f.local.db = f.db
    monkeypatch.setattr(evidence, "practitioner_link_empty_current", inverse)
    monkeypatch.setattr(evidence, "practitioner_link_saved_permission_current", saved)
    try:
        yield state
    finally:
        f.db = original_db


def create_link(transaction, *, version=VERSION):
    link = import_module("clinic_ui.endpoints.staff_practitioner_link")
    intent = getattr(link, "PractitionerLinkIntent", lambda *values: values)(NAME, version)
    return transaction.gateway.owner_staff_create(
        transaction.body, ACTOR, sid="session", practitioner_link=intent,
    )


class LocalProxy:
    """Keep module reference stable while resolving the current local target."""

    def __init__(self, local, key):
        object.__setattr__(self, "target", lambda: getattr(local, key))

    def __getattr__(self, key):
        return getattr(self.target(), key)

    def __setattr__(self, key, value):
        setattr(self.target(), key, value)


@pytest.fixture
def composition(transaction, freshness, linked, linked_runtime, observed, monkeypatch):
    from clinic_ui.runtime import owner_assignment_automation as automation

    f, gateway = transaction.f, transaction.gateway
    f.db, f.session = LocalProxy(f.local, "db"), LocalProxy(f.local, "session")
    del gateway.staff_practitioner_link_stock_ready
    del gateway.deny
    f.local.site, f.conf = linked.frappe.local.site, linked.conf
    gateway.setting = lambda key: True if key.endswith("_enabled") else f.local.site
    gateway._site_config = linked.conf | {
        "clinic_ui_owner_doctor_finish_hooks_reviewed_site": f.local.site,
        "clinic_ui_owner_doctor_finish_reuse_hooks_reviewed_site": f.local.site,
    }
    f.get_site_path = linked.frappe.get_site_path
    for key in ("get_hooks", "get_doc_hooks", "get_installed_apps", "get_attr"):
        setattr(f, key, getattr(observed.frappe, key))
    f.cache, f.client_cache = linked_runtime.raw, linked_runtime.worker
    f.client_cache.get_value = lambda key: None  # Existing insert-naming checks.
    f._dict, f.local.cache = linked_runtime.frappe._dict, {}
    import_native = site_policy.importlib.import_module
    redis_wrapper = Doc(RedisWrapper=RawRuleCache, ClientCache=type(f.client_cache), CachedValue=CachedValue)
    monkeypatch.setattr(site_policy.importlib, "import_module",
                        lambda name: redis_wrapper if name == "frappe.utils.redis_wrapper" else import_native(name))
    monkeypatch.setattr(site_policy, "_source_pins", _REAL_SOURCE_PINS)

    phase, fault = [], Doc(stop=None, drift=None, generic=False)
    native_meta = f.get_meta.side_effect
    f.get_meta.side_effect = lambda dt: linked.frappe.get_meta(dt) if phase == ["storage"] else native_meta(dt)
    gateway.staff_create_stock_ready = lambda: phase.append("generic stock") or fault.generic
    native_cursor = freshness.cursor
    fault.selected = f.conf["db_name"]
    native_execute = native_cursor.execute.side_effect

    def execute(query, params=None):
        if query == "SELECT DATABASE()":
            native_cursor.fetchall.side_effect = lambda: [(fault.selected,)]
        else:
            native_execute(query, params)

    native_cursor.execute.side_effect = execute

    def cursor():
        if not phase or phase[-1] in ("storage", "hooks"):
            linked.connection.database = fault.selected
            return linked.connection
        if phase[-1] == "automation" and not transaction.token:
            linked_runtime.cn.database = fault.selected
            return linked_runtime.cn
        return native_cursor

    freshness.connection.cursor.side_effect = cursor

    def observe(label, check):
        def run(*args, **kwargs):
            phase.append(label)
            if fault.stop == (label, "exception"):
                f.local.response["_server_messages"] = "native detail"
                f.local.message_log.append("native detail")
                raise RuntimeError("native detail")
            result = check(*args, **kwargs)
            if fault.drift and fault.drift[0] == label:
                fault.drift[1]()
            return result
        return run

    monkeypatch.setattr(site_policy, "attest_linked_creation_storage",
                        observe("storage", site_policy.attest_linked_creation_storage))
    monkeypatch.setattr(site_policy, "_observe_linked_creation_hooks",
                        observe("hooks", site_policy._observe_linked_creation_hooks))
    monkeypatch.setattr(automation, "configured_linked_creation_automation_safe",
                        observe("automation", automation.configured_linked_creation_automation_safe))
    return Doc(tx=transaction, phase=phase, fault=fault, native=observed, storage=linked, rules=linked_runtime)


def test_composition_observes_all_three_phases_on_writer_before_link_insert(composition):
    assert create_link(composition.tx) == {"userId": EMAIL, "practitionerId": NAME}
    assert composition.phase == ["storage", "hooks", "automation"]
    assert composition.tx.events.count("insert") == composition.tx.events.count("commit") == 1


@pytest.mark.parametrize("phase,mode", [
    ("storage", "deny"), ("hooks", "deny"), ("automation", "deny"),
    ("storage", "exception"), ("hooks", "exception"), ("automation", "exception"),
])
def test_composition_stops_on_phase_denial_or_exception(composition, phase, mode):
    case = composition
    case.fault.stop = (phase, mode)
    if mode == "deny":
        if phase == "storage":
            case.storage.connection.triggers = [("tabContact",)]
        elif phase == "hooks":
            case.native.resolved.pop("frappe.core.doctype.user.user.create_contact")
        else:
            case.rules.cn.unsafe_engine = True
    with pytest.raises(PermissionError, match="^Not permitted$"):
        create_link(case.tx)
    phases = ["storage", "hooks", "automation"]
    assert case.phase == phases[:phases.index(phase) + 1]
    assert all(event not in case.tx.events for event in ("insert", "save", "commit"))
    assert "_server_messages" not in case.tx.f.local.response
    assert case.tx.f.local.message_log == []
    assert case.tx.f.local.flags.disable_traceback is True


def test_composition_rejects_wrong_selected_db_before_any_cold_read(composition):
    case = composition
    case.fault.selected = "_unexpected"
    with pytest.raises(PermissionError):
        create_link(case.tx)
    assert case.phase == ["storage"]
    assert case.storage.meta_cache == {}
    assert case.native.imports == []
    assert "insert" not in case.tx.events


@pytest.mark.parametrize("phase,kind", [
    ("storage", "actor"), ("storage", "site"), ("hooks", "sid"), ("hooks", "connection"),
    ("hooks", "selected_db"), ("automation", "db_name"), ("automation", "local_db"),
    ("automation", "local_session"), ("automation", "db_binding"), ("automation", "session_binding"),
])
def test_composition_does_not_continue_on_phase_context_drift(composition, phase, kind):
    case, f = composition, composition.tx.f
    db_proxy, session_proxy = f.db, f.session
    changes = {
        "actor": lambda: setattr(f.session, "user", "other@example.test"),
        "site": lambda: setattr(f.local, "site", "other.site"),
        "sid": lambda: setattr(f.session, "sid", "other"),
        "connection": lambda: setattr(f.db, "_conn", Mock()),
        "selected_db": lambda: setattr(case.fault, "selected", "_unexpected"),
        "db_name": lambda: f.conf.update(db_name="_unexpected"),
        "local_db": lambda: setattr(f.local, "db", copy(f.local.db)),
        "local_session": lambda: setattr(f.local, "session", copy(f.local.session)),
        "db_binding": lambda: setattr(f, "db", LocalProxy(f.local, "db")),
        "session_binding": lambda: setattr(f, "session", LocalProxy(f.local, "session")),
    }
    case.fault.drift = (phase, changes[kind])
    with pytest.raises(PermissionError):
        create_link(case.tx)
    phases = ["storage", "hooks", "automation"]
    assert case.phase == phases[:phases.index(phase) + 1]
    if kind in ("local_db", "local_session"):
        assert f.db is db_proxy and f.session is session_proxy
    assert "insert" not in case.tx.events


@pytest.mark.parametrize("unbound", ["db", "session"])
def test_composition_requires_bound_local_targets(composition, unbound):
    case, f = composition, composition.tx.f
    # Module bindings still look usable; they must not replace missing local evidence.
    setattr(f, unbound, getattr(f.local, unbound))
    delattr(f.local, unbound)
    with pytest.raises(PermissionError):
        create_link(case.tx)
    assert case.phase == []
    assert "insert" not in case.tx.events


@pytest.mark.parametrize("at", ["begin", "before_insert"])
def test_composition_rechecks_database_selection_after_savepoint(composition, at):
    case, f = composition, composition.tx.f
    savepoint = f.db.savepoint

    def renew(name):
        if ("empty" in case.tx.events) == (at == "before_insert"):
            case.fault.selected = "_unexpected"
        savepoint(name)

    f.db.savepoint = renew
    with pytest.raises(PermissionError):
        create_link(case.tx)
    assert case.phase == ["storage", "hooks", "automation"]
    assert "insert" not in case.tx.events
    assert ("empty" in case.tx.events) == (at == "before_insert")


def test_composition_checks_refreshed_file_database_before_insert(composition):
    case, gateway = composition, composition.tx.gateway

    def refresh():
        if "empty" in case.tx.events:
            gateway._site_config = gateway._site_config | {"db_name": "_unexpected"}

    gateway.refresh_site_config = refresh
    with pytest.raises(PermissionError):
        create_link(case.tx)
    assert "empty" in case.tx.events and "insert" not in case.tx.events


@pytest.mark.parametrize("boundary,empty_checks,saves,saved_checks", [
    ("after_user_insert", 1, 0, 0),
    ("before_practitioner_save", 2, 0, 0),
    ("after_practitioner_save", 2, 1, 0),
    ("before_commit", 2, 1, 1),
])
def test_composition_stops_post_insert_db_drift_on_same_writer(
    composition, boundary, empty_checks, saves, saved_checks,
):
    case, f = composition, composition.tx.f
    writer, database = f.db._conn, f.conf["db_name"]
    events = case.tx.events

    def switch_database():
        case.fault.selected = "_unexpected"
        f.local.response["_server_messages"] = "native detail"
        f.local.message_log.append("native detail")

    if boundary == "after_user_insert":
        load = f.get_doc.side_effect

        def get_doc(*args, **kwargs):
            doc = load(*args, **kwargs)
            if isinstance(args[0], dict) and args[0]["doctype"] == "User":
                insert = doc.insert

                def insert_then_switch():
                    insert()
                    switch_database()

                doc.insert = insert_then_switch
            return doc

        f.get_doc.side_effect = get_doc
    elif boundary == "before_practitioner_save":
        savepoint = f.db.savepoint

        def renew(name):
            savepoint(name)
            if case.tx.user and events.count("empty") == 2:
                switch_database()

        f.db.savepoint = renew
    elif boundary == "after_practitioner_save":
        save = case.tx.gateway.owner_doctor_finish_save_practitioner

        def save_then_switch(proposal):
            save(proposal)
            switch_database()

        case.tx.gateway.owner_doctor_finish_save_practitioner = save_then_switch
    else:
        sql = f.db.sql

        def release_then_switch(query, params=None):
            result = sql(query, params)
            if query == "RELEASE SAVEPOINT clinic_staff_practitioner_link" and "inverse saved" in events:
                switch_database()
            return result

        f.db.sql = release_then_switch

    assert create_link(case.tx) == {"code": "WRITE_UNCERTAIN"}
    assert f.db._conn is writer and f.conf["db_name"] == database
    assert case.fault.selected == "_unexpected"
    assert events.count("insert") == events.count("rollback") == 1
    assert events.count("empty") == empty_checks
    assert events.count("save") == saves
    assert events.count("inverse saved") == saved_checks
    assert "commit" not in events
    assert f.local.response == {"http_status_code": 409}
    assert f.local.message_log == []


def test_composition_does_not_substitute_for_deployment_qualification(composition):
    del composition.tx.gateway.staff_practitioner_link_deployment_ready
    with pytest.raises(PermissionError):
        create_link(composition.tx)
    assert composition.phase == []
    assert "insert" not in composition.tx.events


@pytest.mark.parametrize("cashier", [False, True])
def test_composition_is_not_used_by_ordinary_or_cashier_creation(composition, cashier):
    case = composition
    case.fault.generic = True
    roles = ("Clinic Cashier",) if cashier else None
    if cashier:
        case.tx.body["roles"] = list(roles)
    assert case.tx.gateway.owner_staff_create(case.tx.body, ACTOR, sid="session", strict_roles=roles) == {
        "userId": EMAIL, "email": EMAIL, "enabled": True, "roles": case.tx.body["roles"],
    }
    assert case.phase == ["generic stock"]
    assert "insert" in case.tx.events and "commit" in case.tx.events


def test_create_link_commits_only_after_exact_native_readbacks(transaction):
    assert create_link(transaction) == {"userId": EMAIL, "practitionerId": NAME}
    events = transaction.events
    assert [event for event in events if isinstance(event, str)] == [
        "empty", "insert", "empty", "save", "inverse saved", "commit",
    ]
    after = events[events.index("save") + 1:]
    assert ("native", "User", EMAIL, "read") in after
    assert ("native", PRACTITIONER, NAME, "read") in after
    assert ("native", GRANT, "grant-returned-by-inverse", "read") in after
    assert "_server_messages" not in transaction.f.local.response
    assert transaction.f.local.message_log == []
    assert transaction.defaulted_before_insert is True
    assert transaction.first_defaulted is transaction.inserted


def test_create_link_reads_bounded_current_full_target_role_range(transaction, freshness):
    assert create_link(transaction) == {"userId": EMAIL, "practitionerId": NAME}
    queries = [call.args for call in freshness.cursor.execute.call_args_list
               if "FROM `tabHas Role`" in call.args[0]]
    assert len(queries) == 3
    for query, params in queries:
        assert "parenttype = %s AS user_grant" in query
        assert "FORCE INDEX (`parent`) WHERE parent = %s LIMIT 257 LOCK IN SHARE MODE" in query
        assert params == ("User", EMAIL)


@pytest.mark.parametrize("rules", ["User scoped allowed", "unrelated scoped rule"])
def test_user_scopes_allow_clean_target_then_recheck_native_create(transaction, freshness, rules):
    transaction.failure = rules
    transaction.persisted.practitioner_schedules.clear()
    assert create_link(transaction) == {"userId": EMAIL, "practitionerId": NAME}
    events = transaction.events
    for midflight in (False, True):
        authority = [i for i, event in enumerate(events)
                     if event == ("create proposal", True, None, midflight)]
        assert any(events.index(("permission evidence", midflight)) < i for i in authority)
        assert ("grant create", midflight) in events[events.index(("permission evidence", midflight)) + 1:]
    assert {("User", EMAIL), ("Role", "Attending Clinician")} <= {
        call.args[-2:] for call in freshness._share_evidence.call_args_list
    }
    assert {"User", "Role"} <= set(freshness._staff_permissions_current.call_args.args[3])
    assert not any(key[0] in (SCHEDULE, UNIT) for key, _, _ in freshness.lane.calls)
    assert not any("FROM `tabHas Domain`" in call.args[0] for call in freshness.cursor.execute.call_args_list)


def test_restricted_candidate_active_domain_allows_both_mutations(transaction, freshness):
    transaction.domain = "Clinic Domain"
    assert create_link(transaction) == {"userId": EMAIL, "practitionerId": NAME}
    ranges = [call.args[1] for call in freshness.cursor.execute.call_args_list
              if "FROM `tabHas Domain`" in call.args[0]]
    assert ranges == [("Domain Settings",)] * 2


def test_create_link_body_cannot_request_link(transaction):
    transaction.body.update(practitionerId=NAME, practitionerVersion=VERSION)
    transaction.gateway.owner_staff_create(transaction.body, ACTOR, sid="session")
    assert "insert" in transaction.events and "commit" in transaction.events
    assert "save" not in transaction.events and "empty" not in transaction.events
    assert "__islocal" not in transaction.initial_user_draft
    assert transaction.defaulted_before_insert is False


def test_create_link_fails_closed_without_exact_deployment_qualification(transaction):
    del transaction.gateway.staff_practitioner_link_deployment_ready
    with pytest.raises(PermissionError):
        create_link(transaction)
    assert "insert" not in transaction.events and "save" not in transaction.events


@pytest.mark.parametrize("failure", [
    "stale", "forbidden", "roles", "orphan", "unsupported", "populated attachment", "cached naming",
    "default attachment", "grant attachment",
    "orphan raw role", "ambiguous raw parenttype", "ambiguous raw parent", "overfull raw roles",
    "password default", "role profile default", "role profile table default", "non-new user proposal",
    "role permission snapshot", "role permission cache", "Role scoped permission cache", "inactive domain",
])
def test_create_link_vetoes_before_native_insert(transaction, freshness, failure):
    transaction.failure = failure
    if failure == "roles":
        transaction.body["roles"] = ["Wrong Role"]
    if failure == "forbidden":
        freshness.lane.denied.add((PRACTITIONER, "write", EMAIL))
    if failure == "unsupported":
        transaction.gateway.staff_practitioner_link_stock_ready.return_value = False
    if failure == "populated attachment":
        transaction.persisted.image = "/files/photo"
    if failure == "cached naming":
        transaction.f.client_cache.get_value = lambda key: ["rule"] if key.endswith("::User Permission") else None
    if failure == "inactive domain":
        transaction.domain = "Clinic Domain"
    with pytest.raises(PermissionError):
        create_link(transaction, version="stale" if failure == "stale" else VERSION)
    assert not {"insert", "save", "commit"}.intersection(e for e in transaction.events if isinstance(e, str))
    assert "_server_messages" not in transaction.f.local.response
    assert transaction.f.local.message_log == []


@pytest.mark.parametrize("failure", [
    "actor", "connection", "transaction", "wrong user", "midflight orphan", "credential",
    "duplicate", "duplicate drift",
    "mapping drift", "authority drift", "late role drift", "grant read", "grant fields", "missing grant",
    "child drift", "profile drift", "raw parent drift", "raw child drift", "grant naming drift",
    "midflight raw role", "late raw role", "raw role identity",
    "midflight role permission snapshot", "midflight role permission cache", "midflight native create",
    "midflight native grant",
    "domain drift",
])
def test_create_link_rolls_back_once_instead_of_retrying(transaction, failure):
    transaction.failure = failure
    if failure == "domain drift":
        transaction.domain = "Clinic Domain"
    assert create_link(transaction) == {"code": "EMAIL_IN_USE" if failure == "duplicate" else "WRITE_UNCERTAIN"}
    assert transaction.events.count("insert") == 1
    assert transaction.events.count("rollback") == 1
    assert "commit" not in transaction.events
    late = failure in (
        "grant read", "grant fields", "missing grant", "child drift", "profile drift",
        "late role drift", "raw parent drift", "raw child drift",
        "late raw role",
    )
    assert transaction.events.count("save") == int(late)
    assert "_server_messages" not in transaction.f.local.response
    assert transaction.f.local.message_log == []


@pytest.mark.parametrize("count", [0, 1, 3])
def test_corroborates_real_preflight_proposal_without_mutation(freshness, count):
    case = freshness
    lane = case.lane
    rows = [Doc(**(vars(lane.row) | {"name": f"row-{i}"})) for i in range(count)]
    if count == 3:
        rows[2].schedule = "second-schedule"
        case.targets[SCHEDULE, "second-schedule"] = Doc(
            doctype=SCHEDULE, flags={}, name="second-schedule", disabled=1,
        )
    lane.doc.practitioner_schedules[:] = rows
    case.baseline.practitioner_schedules = [copy(row) for row in rows]
    before = vars(lane.doc).copy(), [vars(row).copy() for row in rows]

    corroborate(case)

    assert (vars(lane.doc), [vars(row) for row in rows]) == before
    check = case._staff_permissions_current.call_args
    expected = {PRACTITIONER, DEPARTMENT, GRANT, "Company"}
    assert set(check.args[3]) == (expected | {SCHEDULE, UNIT} if count else expected)
    shares = [call.args[2:] for call in case._share_evidence.call_args_list]
    relevant = case._user_permissions_current.call_args.args[3]
    assert (PRACTITIONER, NAME) in shares and (DEPARTMENT, "Dept-1") in shares
    assert GRANT in relevant and "Company" in relevant
    assert any(call.args[1:] == ((NAME,),) and "WHERE parent = %s LIMIT" in call.args[0]
               for call in case.cursor.execute.call_args_list)
    case._company_scope_current.assert_called_once_with(case.cursor, COMPANY)
    assert not any(key[1] in ("create", "write") for key, _, _ in lane.calls if key[0] in {
        ATTACHMENT, SCHEDULE, UNIT, "Company",
    })
    for dt, name in ((SCHEDULE, "existing-schedule"), (UNIT, "existing-unit"),
                     (SCHEDULE, "second-schedule")):
        expected_count = int(bool(count) and (name != "second-schedule" or count == 3))
        assert lane.frappe.get_doc.call_args_list.count(((dt, name), {"for_update": True})) == expected_count
        assert shares.count((dt, name)) == expected_count
    assert sum(key[0] == ATTACHMENT for key, _, _ in lane.calls) == count
    child_calls = [call for call in case.field_calls if call[1] == ATTACHMENT]
    assert child_calls == ([
        ("permlevel", ATTACHMENT, "read", {"user": ACTOR, "parenttype": PRACTITIONER}),
        ("mask", ATTACHMENT, {"parenttype": PRACTITIONER}),
    ] if count else [])
    if count == 0:
        assert not {ATTACHMENT, SCHEDULE, UNIT} & relevant


@pytest.mark.parametrize("field, value", [
    ("parent", "other"), ("parenttype", "User"), ("parentfield", "other"),
    ("schedule", None), ("service_unit", " existing-unit"), ("name", ""),
    ("doctype", UNIT), ("flags", {"ignore_permissions": True}),
])
def test_malformed_persisted_attachment_denied(freshness, field, value):
    setattr(freshness.lane.row, field, value)
    setattr(freshness.baseline.practitioner_schedules[0], field, value)
    with pytest.raises(PermissionError):
        corroborate(freshness)


@pytest.mark.parametrize("change", ["truncated", "unresolved", "wrong-name", "other-company",
                                    "hidden-table", "hidden-link", "hidden-company"])
def test_denies_inaccessible_or_changed_attachment_evidence(freshness, change):
    case = freshness
    lane = case.lane
    if change == "truncated":
        lane.doc.practitioner_schedules.clear()
    elif change == "unresolved":
        del case.targets[SCHEDULE, "existing-schedule"]
    elif change == "wrong-name":
        case.targets[SCHEDULE, "existing-schedule"].name = "other"
    elif change == "other-company":
        case.targets[UNIT, "existing-unit"].company = "Other Clinic"
    else:
        dt, field = {"hidden-table": (PRACTITIONER, "practitioner_schedules"),
                     "hidden-link": (ATTACHMENT, "service_unit"),
                     "hidden-company": (UNIT, "company")}[change]
        lane.masks[dt].append(Doc(fieldname=field))
    with pytest.raises(PermissionError):
        corroborate(case)


@pytest.mark.parametrize("dt, access, email", [
    (PRACTITIONER, "write", None), (PRACTITIONER, "write", EMAIL),
    (DEPARTMENT, "read", None), (ATTACHMENT, "read", None),
    (SCHEDULE, "read", None), (UNIT, "read", None),
    ("Company", "read", None), (GRANT, "create", None),
])
def test_native_denial_cannot_be_overridden_by_locked_evidence(freshness, dt, access, email):
    target = (dt, access, email)
    freshness.lane.denied.add(target)
    with pytest.raises(PermissionError):
        corroborate(freshness)
    assert target in [key for key, _, _ in freshness.lane.calls]


@pytest.mark.parametrize("evidence", ["_staff_permissions_current", "_share_evidence",
                                     "_user_permissions_current", "_company_scope_current"])
def test_locked_evidence_can_veto_native_authority(freshness, evidence):
    check = getattr(freshness, evidence)
    check.return_value = False
    with pytest.raises(PermissionError):
        corroborate(freshness)
    check.assert_called()


@pytest.mark.parametrize("stale", ["actor", "sid", "connection", "transaction"])
def test_stale_writer_context_denies_before_target_access(freshness, stale):
    frappe = freshness.lane.frappe
    if stale in ("actor", "sid"):
        setattr(frappe.session, "user" if stale == "actor" else "sid", "other")
    elif stale == "connection":
        frappe.db._conn = Mock()
    else:
        freshness.cursor.fetchone.return_value = ("REPEATABLE-READ", 0, 0)
    with pytest.raises(PermissionError):
        corroborate(freshness)
    frappe.get_doc.assert_not_called()


def test_connection_change_during_final_native_check_vetoes(freshness):
    def switch(target, _):
        if target == (GRANT, "create", None):
            freshness.lane.frappe.db._conn = Mock()

    freshness.lane.permission_side_effect = switch
    with pytest.raises(PermissionError):
        corroborate(freshness)
    assert (GRANT, "create", None) in [key for key, _, _ in freshness.lane.calls]


def test_raw_parent_tuple_cannot_be_normalized_into_valid_evidence(freshness):
    cursor = freshness.cursor
    cursor.fetchall.side_effect = None
    cursor.fetchall.return_value = [
        ("row-1", NAME, PRACTITIONER, "Practitioner_Schedules", "existing-schedule", "existing-unit"),
    ]
    with pytest.raises(PermissionError):
        corroborate(freshness)


@pytest.mark.parametrize("current_readable", [False, True])
def test_company_native_read_uses_locked_current_doc_after_topology(freshness, current_readable):
    case = freshness
    frappe = case.lane.frappe
    current = case.targets["Company", COMPANY]
    current.owner = ACTOR if current_readable else "other@example.test"
    case.company_snapshot.owner = "other@example.test" if current_readable else ACTOR
    steps = []

    load = frappe.get_doc.side_effect
    native_permission = frappe.has_permission.side_effect

    def load_with_trace(dt, name=None, **kwargs):
        if (dt, name) == ("Company", COMPANY):
            steps.append(("load", kwargs.get("for_update")))
        return load(dt, name, **kwargs)

    def topology(*_):
        steps.append(("topology", COMPANY))
        return True

    def owner_read(dt, access, *, doc, user):
        if dt == "Company" and access == "read":
            steps.append(("native", doc.owner))
            return doc.owner == user
        return native_permission(dt, access, doc=doc, user=user)

    frappe.get_doc.side_effect = load_with_trace
    frappe.has_permission.side_effect = owner_read
    case._company_scope_current.side_effect = topology

    if current_readable:
        corroborate(case)
    else:
        with pytest.raises(PermissionError):
            corroborate(case)
    assert steps == [("load", True), ("topology", COMPANY), ("native", current.owner)]


def test_proposes_only_user_id_on_the_exact_locked_instance(lane):
    before = vars(lane.doc).copy()
    assert invoke(lane) is lane.doc
    assert vars(lane.doc) == (before | {"user_id": EMAIL})
    assert lane.doc.practitioner_schedules is before["practitioner_schedules"]
    assert lane.doc.practitioner_schedules[0] is lane.row
    assert vars(lane.row) == {"schedule": "existing-schedule", "service_unit": "existing-unit"}
    assert lane.frappe.get_doc.call_args_list[:2] == [
        ((PRACTITIONER, NAME), {"for_update": True}),
        ((DEPARTMENT, "Dept-1"), {"for_update": True}),
    ]
    for access in ("read", "write"):
        for email in (None, EMAIL):
            assert any(key == (PRACTITIONER, access, email) and doc is lane.doc and user == ACTOR
                       for key, doc, user in lane.calls)
    assert ((DEPARTMENT, "read", None), lane.department, ACTOR) in lane.calls
    assert ((GRANT, "create", None), lane.grant, ACTOR) in lane.calls
    assert {key: getattr(lane.grant, key) for key in (
        "user", "allow", "for_value", "is_default", "applicable_for", "apply_to_all_doctypes",
        "hide_descendants", "owner", "name",
    )} == {
        "user": EMAIL, "allow": PRACTITIONER, "for_value": NAME, "is_default": 0,
        "applicable_for": None, "apply_to_all_doctypes": 1, "hide_descendants": 0,
        "owner": ACTOR, "name": None,
    }


@pytest.mark.parametrize("target", [
    (PRACTITIONER, "read", None), (PRACTITIONER, "write", None),
    (PRACTITIONER, "read", EMAIL), (PRACTITIONER, "write", EMAIL),
    (DEPARTMENT, "read", None), (GRANT, "create", None),
])
def test_native_denial_never_leaves_the_link_proposed(lane, target):
    lane.denied.add(target)
    with pytest.raises(PermissionError):
        invoke(lane)
    assert any(key == target for key, _, _ in lane.calls)
    assert lane.doc.user_id is None


@pytest.mark.parametrize("field,value", [
    ("status", "Disabled"), ("user_id", "existing@example.test"), ("user_id", False),
    ("modified", "stale"), ("modified", None), ("name", "HP-renamed"), ("doctype", "User"),
    ("practitioner_name", "Old Display Name"), ("first_name", ""), ("last_name", 0),
    ("department", " Dept-1"), ("docstatus", 2), ("is_new", lambda: True),
    ("flags", {"ignore_permissions": True}), ("flags", {"ignore_validate": True}),
])
def test_denies_ineligible_or_inconsistent_loaded_doc(lane, field, value):
    setattr(lane.doc, field, value)
    original_link = lane.doc.user_id
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id == original_link
    assert lane.grant is None


@pytest.mark.parametrize("kwargs", [
    {"practitioner_name": ""}, {"practitioner_name": NAME + "\n"},
    {"expected_modified": ""}, {"expected_modified": None}, {"actor": "unknown"},
    {"sid": ""}, {"sid": "other-session"}, {"email": " NEW@example.test "},
    {"email": "not-email"}, {"email": ["new@example.test"]},
])
def test_invalid_preflight_inputs_do_not_load_any_document(lane, kwargs):
    with pytest.raises(PermissionError):
        invoke(lane, **kwargs)
    lane.frappe.get_doc.assert_not_called()


@pytest.mark.parametrize("field,access", [
    ("user_id", "read"), ("user_id", "write"), ("status", "read"),
    ("department", "read"), ("first_name", "read"), ("last_name", "read"),
    ("practitioner_name", "read"),
])
def test_requires_effective_field_authority(lane, field, access):
    lane.fields[PRACTITIONER][field].permlevel = 1
    lane.levels[PRACTITIONER, "write" if access == "read" else "read"] = [0, 1]
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


def test_masked_link_is_not_readable(lane):
    lane.masks[PRACTITIONER] = [Doc(fieldname="user_id")]
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


def test_unknown_native_authority_is_denied(lane):
    lane.unknown.add((PRACTITIONER, "write", EMAIL))
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


def test_missing_exact_target_is_denied(lane):
    lane.missing = True
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None
    assert lane.grant is None


def test_renamed_department_is_denied(lane):
    lane.department.name = "Dept-renamed"
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


@pytest.mark.parametrize("field,value", [("name", "HP-renamed"), ("modified", "changed"),
                                       ("department", "Other"), ("user_id", "wrong@example.test")])
def test_rejects_identity_drift_during_proposed_check(lane, field, value):
    def drift(target, doc):
        if target == (PRACTITIONER, "write", EMAIL):
            setattr(doc, field, value)

    lane.permission_side_effect = drift
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


def test_rejects_session_drift_during_grant_check(lane):
    def drift(target, _):
        if target == (GRANT, "create", None):
            lane.frappe.session.sid = "other"

    lane.permission_side_effect = drift
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None


@pytest.mark.parametrize("issue", ["elevated", "target_default", "permission_bypass", "wrong_doctype"])
def test_grant_requires_exact_unprivileged_insert_proposal(lane, issue):
    if issue == "elevated":
        lane.fields[GRANT]["user"].permlevel = 1
    elif issue == "target_default":
        lane.defaults["user"] = "wrong@example.test"
    elif issue == "wrong_doctype":
        lane.defaults["doctype"] = "User"
    else:
        lane.grant_flags["ignore_permissions"] = True
    with pytest.raises(PermissionError):
        invoke(lane)
    assert lane.doc.user_id is None
    assert not any(key[0] == GRANT for key, _, _ in lane.calls)

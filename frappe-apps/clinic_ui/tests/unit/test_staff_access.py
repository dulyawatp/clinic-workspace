import base64
import hashlib
import importlib
import inspect
import re
import sys
from collections import deque
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace

import pytest

from clinic_ui.core import production_enrollment
from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import owner_staff, session, staff_profile_edit
from clinic_ui.runtime import owner_assignment_freshness, staff_access, staff_creation_freshness
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime.staff_access import staff_allowed
from clinic_ui.runtime.staff_creation_freshness import staff_role_edit_current

from .fake_gateway import SECRET


def test_activation_deployment_qualification_uses_no_metadata_sql(monkeypatch):
    from clinic_ui.runtime import owner_assignment_automation, owner_assignment_site_policy
    activation = SimpleNamespace(logout_runtime_matches=None)
    monkeypatch.setitem(sys.modules, "clinic_ui.runtime.staff_activation", activation)

    def forbidden(*args, **kwargs):
        pytest.fail("activation must not consult storage SQL")

    connection = SimpleNamespace(cursor=forbidden)
    conf = {"db_name": "clinic", "db_type": "mariadb"}
    frappe = SimpleNamespace(
        db=SimpleNamespace(_conn=connection, sql=forbidden), conf=conf,
        local=SimpleNamespace(site="clinic.test"), flags=SimpleNamespace(),
    )
    gateway = SimpleNamespace(
        frappe=frappe, site="clinic.test", refresh_site_config=lambda: None, _configuration=lambda: conf,
    )
    checks = []
    for module, name in (
        (owner_assignment_site_policy, "enrolled"),
        (owner_assignment_site_policy, "_native_matches"),
        (owner_assignment_site_policy, "_linked_meta_matches"),
        (owner_assignment_site_policy, "_observe_linked_creation_hooks"),
        (owner_assignment_automation, "_pinned_runtime"),
        (activation, "logout_runtime_matches"),
    ):
        monkeypatch.setattr(module, name, lambda *args, name=name: not checks.append(name), raising=False)

    assert Gateway.staff_activation_deployment_ready(gateway, connection) is True
    assert len(checks) == 6
    monkeypatch.setattr(owner_assignment_site_policy, "_linked_meta_matches", lambda _: False)
    assert Gateway.staff_activation_deployment_ready(gateway, connection) is False


CREATE_FIELDS = (
    "email", "first_name", "last_name", "enabled", "user_type",
    "send_welcome_email", "roles",
)
DIRECTORY_FIELDS = ("full_name", "enabled", "user_type", "role_profile_name", "roles")

PRACTITIONER_FIELDS = {
    "first_name": ("Data", None), "last_name": ("Data", None),
    "practitioner_name": ("Data", None), "department": ("Link", "Medical Department"),
    "status": ("Select", None), "user_id": ("Link", "User"),
    "show_in_portal": ("Check", None),
    "practitioner_schedules": ("Table", "Practitioner Service Unit Schedule"),
}
UNIT_FIELDS = {
    "company": ("Link", "Company"), "is_group": ("Check", None),
    "allow_appointments": ("Check", None),
}
SCHEDULE_FIELDS = {
    "schedule_name": ("Data", None), "disabled": ("Check", None),
    "allow_video_conferencing": ("Check", None), "time_slots": ("Table", "Healthcare Schedule Time Slot"),
}
ATTACHMENT_FIELDS = {
    "schedule": ("Link", "Practitioner Schedule"),
    "service_unit": ("Link", "Healthcare Service Unit"),
}
SLOT_FIELDS = {
    "day": ("Select", None), "from_time": ("Time", None), "to_time": ("Time", None),
    "duration": ("Float", None), "maximum_appointments": ("Int", None),
}


class Meta:
    def __init__(self, fields, access, *, istable=0):
        self.fields = fields
        self.access = access
        self.masked = set()
        self.istable = istable
        self.parent_metas = {}
        self.permissions = []

    def get_field(self, name):
        definition = self.fields.get(name)
        if definition is None:
            return None
        if isinstance(definition, tuple):
            fieldtype, options = definition
            return SimpleNamespace(
                fieldname=name, fieldtype=fieldtype, options=options,
                permlevel=0, read_only=False,
            )
        return definition

    def has_field(self, name):
        return name in self.fields

    def get_permlevel_access(self, permission_type="read", parenttype=None, user=None):
        if self.istable and parenttype in self.parent_metas:
            return self.parent_metas[parenttype].get_permlevel_access(permission_type, user=user)
        return list(self.access.get((permission_type, parenttype), ()))

    def get_masked_fields(self, parenttype=None):
        return [SimpleNamespace(fieldname=name) for name in self.masked]

    def get_table_fields(self, include_computed=False):
        return [
            self.get_field(name) for name in self.fields
            if self.get_field(name).fieldtype in ("Table", "Table MultiSelect")
            or (include_computed and self.get_field(name).fieldtype == "Computed Table")
        ]


class FakeFrappe:
    """Provides framework-shaped APIs; tests run FrappeGateway's real adapters."""

    def __init__(self, actor="manager@example.test", roles=("Manager",)):
        self.session = SimpleNamespace(user=actor, sid="sid-1")
        self.local = SimpleNamespace(site="clinic.local")
        self.accounts = {}
        self.documents = {}
        self.permission_rows = set()
        self.cached_roles = {actor: tuple(roles) + ("All", "Desk User")}
        self.role_rows = {actor: list(roles)}
        self.meta = {}
        self.calls = []
        self.permission_types = []
        self.PermissionError = PermissionError
        self.db = SimpleNamespace(
            get_value=self._get_value,
            get_all=self._get_all,
            exists=lambda *args, **kwargs: False,
        )
        self.permissions = SimpleNamespace(
            get_doctype_ptype_map=lambda: {"User": ["impersonate"]} if self.permission_types else {},
            get_user_permissions=lambda user: {},
            get_all_perms=lambda role: (
                [{"role": role, "parent": "Company", "read": 1},
                 {"role": role, "parent": "Sales Invoice", "read": 1}]
                if role == "Clinic Cashier" else [{"role": role, "parent": "Patient", "read": 1}]
            ),
            get_rights=lambda doctype: ("read", "write", "create", "delete", "import", "set_user_permissions"),
        )

    def _get_value(self, doctype, name, fields, *, as_dict=False, cache=True, **kwargs):
        if doctype == "Has Role":
            actor = name["parent"]
            row = (
                {**name, "parentfield": getattr(self, "actor_role_parentfield", "roles")}
                if name["role"] in self.role_rows[actor] else None
            )
        else:
            row = self.accounts.get(name) if doctype == "User" else self.documents.get((doctype, name))
        if doctype == "DocType" and name in self.meta:
            row = {"name": name, "istable": self.meta[name].istable}
        if as_dict:
            return dict(row) if row else None
        if isinstance(fields, (list, tuple)):
            return tuple(row.get(field) for field in fields) if row else None
        return row.get(fields) if row else None

    def _get_all(self, doctype, *, filters=None, pluck=None, **kwargs):
        if doctype == "Permission Type":
            return self.permission_types
        if doctype == "Has Role":
            actor = (filters or {}).get("parent")
            rows = list(self.role_rows.get(actor, ()))
            excluded = set((filters or {}).get("role", ("not in", []))[1])
            return [role for role in rows if role not in excluded]
        if doctype == "User":
            return [{"name": name} for name in sorted(self.accounts)]
        return []

    def get_roles(self, actor):
        return list(self.cached_roles[actor])

    def has_permission(self, doctype, ptype="read", doc=None, user=None, *,
                       parent_doctype=None, **kwargs):
        self.calls.append((doctype, ptype, doc, parent_doctype))
        return (doctype, ptype, doc, parent_doctype) in self.permission_rows

    def get_meta(self, doctype):
        return self.meta[doctype]

    def get_doc(self, doctype, name=None, **kwargs):
        if isinstance(doctype, dict):
            raise AssertionError("No document construction occurs in permission checks")
        doc = self.documents[(doctype, name)]
        result = SimpleNamespace(**doc)
        result.doctype = doctype
        result.check_permission = lambda ptype: self._check_doc(doctype, name, ptype)
        return result

    def _check_doc(self, doctype, name, ptype):
        if not self.has_permission(doctype, ptype, doc=name):
            raise PermissionError(f"{ptype} denied for {doctype}/{name}")

    def get_list(self, doctype, **kwargs):
        return [{"name": name} for d, name in self.documents if d == doctype]


class CurrentStaffEvidence:
    """Independent writer evidence; no fallback to Frappe's snapshot or caches."""

    def __init__(self, frappe):
        actor = frappe.session.user
        actor_role = frappe.role_rows[actor][0]
        self.accounts = {actor: dict(frappe.accounts[actor])}
        self.grants = {actor: [{"parent": actor, "parenttype": "User",
                               "parentfield": "roles", "role": actor_role}]}
        self.role_docs = {}
        for name in (actor_role, "Clinic Reception", "Clinic Cashier"):
            doc = frappe.documents.setdefault(("Role", name), {
                "name": name, "disabled": 0, "desk_access": 1, "is_custom": 1,
            })
            doc.setdefault("restrict_to_domain", None)
            doc.setdefault("owner", "Administrator")
            self.role_docs[name] = dict(doc)
        self.standard = {
            dt: [{"parent": dt, "role": actor_role, "permlevel": 0,
                  "read": 1, "create": int(dt == "User"), "write": 0,
                  "select": 0, "if_owner": 0, "mask": 0}]
            for dt in ("Company", "Role", "User")
        }
        self.standard["User"].append({
            **self.standard["User"][0], "permlevel": 1, "create": 0, "write": 1,
        })
        for dt, rows in self.standard.items():
            frappe.meta[dt].permissions = [dict(row) for row in rows]
        self.custom = {}
        self.index_missing = None
        self.prefix_index = False
        self.engine = "InnoDB"
        self.transaction = ("REPEATABLE-READ", 0, 1)
        self.lock_failure = False
        self.statements = []
        self.user_permission_snapshot = []
        self.user_permission_current = []
        self.permission_types = list(frappe.permission_types)
        self.doctype_tables = {name: meta.istable for name, meta in frappe.meta.items()}
        self.companies = [{"name": "Clinic", "is_group": 0}]
        self.share_snapshot = {}
        self.share_current = {}

    def cursor(self):
        return self

    def close(self):
        pass

    def execute(self, sql, params=()):
        self.statements.append(sql)
        self.description = None
        if "@@SESSION.tx_isolation" in sql:
            self.rows = [self.transaction]
        elif "information_schema.tables" in sql:
            self.rows = [(self.engine,)]
        elif sql.startswith("SHOW INDEX"):
            table = sql.split("`")[1]
            self.rows = [{
                "Key_name": name, "Column_name": column, "Seq_in_index": 1,
                "Non_unique": int(name != "PRIMARY"),
                "Sub_part": 20 if self.prefix_index and column == "parent" else None,
                "Index_type": "BTREE",
            } for name, column in (("PRIMARY", "name"), ("parent", "parent"), ("user", "user"))
                if (table, column) != self.index_missing]
            self.description = ()
            if table == "tabDocShare":
                self.rows.extend(
                    {"Key_name": "share_lookup", "Column_name": column, "Seq_in_index": seq,
                     "Non_unique": 1, "Sub_part": None, "Index_type": "BTREE"}
                    for seq, column in enumerate(("share_doctype", "share_name"), 1)
                )
        else:
            assert "FORCE INDEX" in sql
            if self.lock_failure:
                raise RuntimeError("lock unavailable")
            table = re.search(r"FROM `([^`]+)`", sql)[1]
            if table not in ("tabUser Permission", "tabDocShare"):
                assert "FOR UPDATE" in sql or "LOCK IN SHARE MODE" in sql
            if table == "tabUser Permission":
                if "LOCK IN SHARE MODE" in sql:
                    self.rows = self.user_permission_current
                else:
                    self.rows = self.user_permission_snapshot
            elif table == "tabPermission Type":
                self.rows = self.permission_types
            elif table == "tabDocType":
                name = params[0]
                self.rows = [{"name": name, "istable": self.doctype_tables[name]}]
            elif table == "tabDocShare":
                shares = self.share_current if "LOCK IN SHARE MODE" in sql else self.share_snapshot
                self.rows = shares.get(tuple(params[1:]), [])
            elif table == "tabUser":
                self.rows = [self.accounts[params[0]]] if params[0] in self.accounts else []
            elif table == "tabCompany":
                self.rows = self.companies
            elif table == "tabHas Role":
                if "AND parenttype = %s" in sql:
                    parent, parenttype = params
                    rows = [row for row in self.grants.get(parent, [])
                            if row["parenttype"].casefold() == parenttype.casefold()]
                else:
                    rows = self.grants.get(params[-1], [])
                if "AS user_grant" in sql:
                    rows = [{**row, "user_grant": int(row["parenttype"].casefold() == params[0].casefold())}
                            for row in rows]
                self.rows = rows[:int(re.search(r"LIMIT (\d+)", sql)[1])]
            elif table == "tabRole":
                self.rows = [self.role_docs[name] for name in params if name in self.role_docs]
                if "owner" not in sql.split(" FROM ")[0]:
                    self.rows = [{key: value for key, value in row.items() if key != "owner"} for row in self.rows]
            elif table == "tabHas Domain":
                self.rows = self.domains
            else:
                assert table in ("tabDocPerm", "tabCustom DocPerm")
                grants = self.standard if table == "tabDocPerm" else self.custom
                if "ORDER BY name LIMIT" in sql:
                    assert params == () and "FORCE INDEX (PRIMARY)" in sql and "WHERE" not in sql
                    cap = int(re.search(r"LIMIT (\d+)", sql)[1])
                    self.rows = [row for rows in grants.values() for row in rows][:cap]
                else:
                    self.rows = grants.get(params[-1], [])
                    columns = set(re.findall(r"`([^`]+)`", sql.split(" FROM ")[0]))
                    if sql.startswith("SELECT *, "):
                        columns.update(("write", "create", "delete", "share", "submit", "cancel", "amend", "import"))
                    assigned = {name.casefold() for name in params[:-1]}
                    self.rows = [{
                        **{key: 0 for key in columns}, "parenttype": "DocType",
                        "parentfield": "permissions", "requested": int(row["role"].casefold() in assigned),
                        **row,
                    } for row in self.rows]
            self.description = ()

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


def gateway(*, actor="manager@example.test", roles=("Manager",)):
    frappe = FakeFrappe(actor, roles)
    frappe.accounts[actor] = {
        "name": actor, "enabled": 1, "user_type": "System User",
    }
    frappe.documents[("User", actor)] = {
        "name": actor, "enabled": 1, "user_type": "System User", "roles": [],
        "role_profile_name": None, "role_profiles": [], "social_logins": [],
        "user_emails": [], "user_image": None, "banner_image": None,
        "full_name": "Manager", "modified": "v1",
    }
    frappe.meta["User"] = Meta({
        name: SimpleNamespace(fieldname=name, fieldtype="Data", options=None, permlevel=0, read_only=False)
        for name in (
            "email", "first_name", "last_name", "user_type", "roles", "full_name",
            "enabled", "send_welcome_email", "role_profile_name", "role_profiles", "social_logins",
            "user_emails", "user_image", "banner_image",
        )
    }, {("read", None): (0,), ("write", None): (0,), ("create", None): (0,)})
    frappe.meta["Has Role"] = Meta({
        "role": SimpleNamespace(fieldname="role", fieldtype="Link", options="Role",
                                permlevel=0, read_only=False)
    }, {
        ("read", "User"): (0,), ("write", "User"): (0,), ("create", "User"): (0,),
    }, istable=1)
    frappe.meta["Role"] = Meta({
        name: SimpleNamespace(fieldname=name, fieldtype="Check", options=None, permlevel=0, read_only=False)
        for name in ("disabled", "desk_access", "is_custom")
    }, {("read", None): (0,)})
    for parent in staff_creation_freshness.STAFF_ADMIN_PARENTS:
        frappe.meta.setdefault(parent, Meta({}, {}, istable=int(
            parent in {"Installed Application", "DocPerm", "Custom DocPerm"},
        )))
    frappe.meta["User Social Login"] = Meta({
        "provider": SimpleNamespace(fieldname="provider", fieldtype="Data", options=None,
                                    permlevel=0, read_only=False)
    }, {("read", "User"): (0,)})
    for doctype, fields in (
        ("Healthcare Practitioner", PRACTITIONER_FIELDS),
        ("Healthcare Service Unit", UNIT_FIELDS),
        ("Practitioner Schedule", SCHEDULE_FIELDS),
        ("Practitioner Service Unit Schedule", ATTACHMENT_FIELDS),
        ("Healthcare Schedule Time Slot", SLOT_FIELDS),
        ("Medical Department", {"department": ("Data", None)}),
    ):
        frappe.meta[doctype] = Meta({
            name: SimpleNamespace(fieldname=name, fieldtype=fieldtype, options=options,
                                  permlevel=0, read_only=False)
            for name, (fieldtype, options) in fields.items()
        }, {("read", None): (0,), ("write", None): (0,), ("create", None): (0,)})
    frappe.meta["Practitioner Service Unit Schedule"].access.update({
        ("read", "Healthcare Practitioner"): (0,),
        ("write", "Healthcare Practitioner"): (0,),
    })
    frappe.meta["Healthcare Schedule Time Slot"].access.update({
        ("read", "Practitioner Schedule"): (0,),
        ("write", "Practitioner Schedule"): (0,),
    })
    value = Gateway(frappe)
    value._site_config = {
        "clinic_ui_production_role_map": {"REC": ["Clinic Reception"], "CAS": ["Clinic Cashier"]},
        "clinic_ui_owner_staff_create_enabled": True,
        "clinic_ui_owner_staff_create_site": "clinic.local",
        "clinic_ui_owner_staff_create_hooks_reviewed_site": "clinic.local",
        "clinic_ui_owner_assignable_roles": {
            "REC": ["Clinic Reception"], "CAS": ["Clinic Cashier"]
        },
    }
    frappe.documents[("Role", "Clinic Reception")] = {
        "name": "Clinic Reception", "disabled": 0, "desk_access": 1, "is_custom": 1,
    }
    frappe.permission_rows.add(("Role", "read", "Clinic Reception", None))
    frappe.documents[("Role", "Clinic Cashier")] = {
        "name": "Clinic Cashier", "disabled": 0, "desk_access": 1, "is_custom": 1,
    }
    frappe.permission_rows.add(("Role", "read", "Clinic Cashier", None))
    return value


def grant(frappe, doctype, ptype, doc=None, parent_doctype=None):
    frappe.permission_rows.add((doctype, ptype, doc, parent_doctype))


def grant_user_create(frappe):
    f = frappe.frappe
    grant(f, "User", "create")
    grant(f, "User", "read")
    grant(f, "Has Role", "read", parent_doctype="User")
    grant(f, "Has Role", "create", parent_doctype="User")
    grant(f, "Has Role", "write", parent_doctype="User")
    f.meta["User"].access[("write", None)] = (0,)


def add_role_user_target(value, name="peer@example.test", *, roles=("Clinic Reception",), **overrides):
    f = value.frappe
    account = {
        "name": name, "enabled": 1, "user_type": "System User", "roles": [
            SimpleNamespace(role=role) for role in roles
        ],
        "role_profile_name": None, "role_profiles": [], "social_logins": [
            SimpleNamespace(provider="frappe")
        ], "user_emails": [], "user_image": None, "banner_image": None,
        "full_name": "Peer", "modified": "target-v1",
    }
    account.update(overrides)
    f.accounts[name] = {"name": name, "enabled": account["enabled"], "user_type": account["user_type"]}
    f.documents[("User", name)] = account
    for ptype in ("read", "write"):
        grant(f, "User", ptype, doc=name)
    f.documents[("Role", "Clinic Reception")] = {
        "name": "Clinic Reception", "disabled": 0, "desk_access": 1, "is_custom": 1,
    }
    f.permission_rows.add(("Role", "read", "Clinic Reception", None))


def test_create_discovery_does_not_need_directory_read_but_execution_needs_safe_role_evidence():
    value = gateway()
    grant(value.frappe, "User", "create")
    value.frappe.get_list = lambda *args, **kwargs: pytest.fail("create probed the directory")
    assert staff_allowed(value, "create")
    assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
    assert value.frappe.calls == [
        ("User", "create", None, None), ("User", "read", None, None),
    ]
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Reception",))
    assert not staff_allowed(
        value, "create", target="peer@example.test",
        fields=CREATE_FIELDS, roles=("Clinic Reception",),
    )

    grant_user_create(value)
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Reception",))
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Cashier",))
    assert not staff_allowed(
        value, "create", fields=CREATE_FIELDS,
        roles=("Clinic Reception", "Unreviewed Custom Role"),
    )
    value._site_config["clinic_ui_owner_assignable_roles"]["CAS"] = ["Accounts User"]
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Cashier",))
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("System Manager",))
    assert not any(call[:2] == ("User", "write") and call[2] is None for call in value.frappe.calls)


@pytest.fixture
def delegated_create(monkeypatch):
    value = gateway(actor="delegate@example.test", roles=("Custom Staff Clerk",))
    grant_user_create(value)
    f = value.frappe
    table = f.meta["User"].fields["roles"]
    table.fieldtype, table.options, table.permlevel = "Table", "Has Role", 1
    table.read_only = True  # Stock User.roles uses a dedicated Desk editor.
    user_type = f.meta["User"].fields["user_type"]
    user_type.fieldtype, user_type.options, user_type.permlevel = "Link", "User Type", 1
    f.meta["User"].access.update({("write", None): (1,), ("read", None): (0, 1)})
    f.meta["Has Role"].parent_metas["User"] = f.meta["User"]
    f.permission_rows.remove(("Has Role", "write", None, "User"))
    f.db.count = lambda doctype, filters: 1
    f.meta["Company"] = Meta({"is_group": ("Check", None)}, {("read", None): (0,)})
    f.documents[("Company", "Clinic")] = {"name": "Clinic", "is_group": 0}
    grant(f, "Company", "read", doc="Clinic")
    def company_list(doctype, **kwargs):
        assert doctype == "Company", "create-only path queried directory data"
        return [SimpleNamespace(name="Clinic")]
    f.get_list = company_list
    native_permission = f.has_permission
    f.permissions.has_permission = lambda doctype, ptype, doc, **kwargs: native_permission(
        doctype, ptype, doc=doc.name, **kwargs,
    )
    eligible = ["Clinic Reception", "Clinic Cashier", "Unreviewed Custom Role", "System Manager"]
    monkeypatch.setitem(sys.modules, "frappe.core.doctype.user.user", SimpleNamespace(
        get_all_roles=lambda: list(eligible),
    ))
    return value, eligible


@pytest.mark.parametrize("role", ["Clinic Reception", "Clinic Cashier"])
def test_create_requires_exact_native_write_level_independent_of_eligible_roles(delegated_create, role):
    value, _ = delegated_create
    f = value.frappe
    access = f.meta["User"].access
    assert staff_allowed(value, "create", fields=CREATE_FIELDS, roles=(role,))
    assert ("User", "write", None, None) not in f.calls
    access[("create", None)] = (0, 1)
    grant(f, "User", "write")
    for levels in ((0,), (0, 2)):
        access[("write", None)] = levels
        assert staff_allowed(value, "create")
        assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=(role,))
    access[("write", None)] = (0, 1)
    f.permission_rows.remove(("User", "create", None, None))
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=(role,))


@pytest.mark.parametrize("change", [
    {"fieldtype": "Data"}, {"options": "Other Child"}, {"permlevel": 0}, {"permlevel": 2},
    None,
])
def test_create_rejects_missing_or_unproven_role_table(delegated_create, change):
    value, _ = delegated_create
    fields = value.frappe.meta["User"].fields
    if change is None:
        del fields["roles"]
    else:
        vars(fields["roles"]).update(change)
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Reception",))


@pytest.mark.parametrize("fields, roles", [
    (CREATE_FIELDS[:-1], ("Clinic Reception",)),
    (CREATE_FIELDS + ("role_profile_name",), ("Clinic Reception",)),
    (CREATE_FIELDS + ("roles",), ("Clinic Reception",)),
    ((), ("Clinic Reception",)),
    (CREATE_FIELDS, ()),
    (CREATE_FIELDS, ("Clinic Reception", "Clinic Reception")),
    (CREATE_FIELDS, ("",)),
    (CREATE_FIELDS, "Clinic Reception"),
    (CREATE_FIELDS, ("Unreviewed Custom Role",)),
    (CREATE_FIELDS, ("System Manager",)),
    (CREATE_FIELDS, ("Clinic Cashier", "Unreviewed Custom Role")),
])
def test_create_rejects_invalid_fields_or_roles_despite_native_write_level(delegated_create, fields, roles):
    value, _ = delegated_create
    assert not staff_allowed(value, "create", fields=fields, roles=roles)


def test_create_rejects_role_outside_native_catalog_or_with_disabled_role_doc(delegated_create):
    value, eligible = delegated_create
    eligible.remove("Clinic Reception")
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Reception",))
    eligible.append("Clinic Reception")
    value.frappe.documents[("Role", "Clinic Reception")]["disabled"] = 1
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Reception",))


def test_create_rejects_escalating_role_and_drifted_cashier_mapping(delegated_create):
    value, _ = delegated_create
    value.frappe.db.exists = lambda doctype, filters: (
        doctype == "Custom DocPerm" and filters == {
            "role": "Clinic Reception", "parent": "User", "create": 1,
        }
    )
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Reception",))
    value.frappe.db.exists = lambda *args, **kwargs: False
    value._site_config["clinic_ui_owner_assignable_roles"]["CAS"] = ["Accounts User"]
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Cashier",))


def test_create_cannot_treat_dedicated_cashier_as_generic_role(delegated_create):
    value, _ = delegated_create
    value._site_config["clinic_ui_production_role_map"] = {"REC": ["Clinic Cashier"]}
    value._site_config["clinic_ui_owner_assignable_roles"] = {"REC": ["Clinic Cashier"]}
    assert value.owner_role_choices(value._staff_role_map(), create=True) == ()
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Cashier",))


def test_create_accepts_multiple_reviewed_generic_roles(delegated_create):
    value, eligible = delegated_create
    f = value.frappe
    role = "Clinic Front Desk"
    eligible.append(role)
    for key in ("clinic_ui_production_role_map", "clinic_ui_owner_assignable_roles"):
        value._site_config[key]["REC"].append(role)
    f.documents[("Role", role)] = {"name": role, "disabled": 0, "desk_access": 1}
    grant(f, "Role", "read", doc=role)
    assert staff_allowed(value, "create", fields=CREATE_FIELDS, roles=(role, "Clinic Reception"))


@pytest.mark.parametrize("boundary", ["revocation", "parent insert", "readback"])
def test_create_rejects_stale_actor_or_missing_insert_and_readback_evidence(delegated_create, boundary):
    value, _ = delegated_create
    f = value.frappe
    if boundary == "revocation":
        f.role_rows[f.session.user] = []
    elif boundary == "parent insert":
        f.meta["User"].fields["send_welcome_email"].permlevel = 2
    else:
        f.meta["Has Role"].masked.add("role")
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=("Clinic Reception",))


def test_create_higher_level_fields_use_write_level_without_user_write_doctype_grant(delegated_create):
    value, _ = delegated_create
    f = value.frappe
    assert value._staff_fields_authorized("User", "create", CREATE_FIELDS, user=f.session.user)
    assert value._staff_create_fields_authorized(CREATE_FIELDS, user=f.session.user)
    f.meta["User"].access[("create", None)] = ()
    assert not value._staff_fields_authorized("User", "create", CREATE_FIELDS, user=f.session.user)
    f.meta["User"].access[("create", None)] = (0,)
    f.meta["User"].access[("write", None)] = ()
    assert not value._staff_create_fields_authorized(CREATE_FIELDS, user=f.session.user)


def enroll_create(value, monkeypatch):
    f = value.frappe
    value._site_config.update({
        "clinic_ui_production_read_enabled": True,
        "clinic_ui_production_site": value.site,
        "clinic_ui_production_marker_sha256": "a" * 64,
        "clinic_ui_production_epoch_secret": SECRET,
        "clinic_ui_production_patient_ref_key": base64.urlsafe_b64encode(bytes(64)).decode().rstrip("="),
    })
    value._site_config["clinic_ui_production_role_map"]["REC"].append("Custom Staff Clerk")
    f.local.session = f.session
    f.local.response = {}
    f.session.csrf_token = "csrf"
    f.get_site_path = lambda part: f"/sites/{value.site}/{part}"
    f.local.request = SimpleNamespace(
        cookies={"sid": f.session.sid}, headers={
            "X-Clinic-Workspace": "REC",
            "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), value.site, f.session.sid),
        },
    )
    # Has Role read inherits User read; mask a directory-only field instead.
    f.meta["User"].masked.add("full_name")
    native_get_all = f.db.get_all
    def get_all(doctype, **kwargs):
        assert doctype != "User", "create-only path scanned the User table"
        return native_get_all(doctype, **kwargs)
    f.db.get_all = get_all
    monkeypatch.setattr(production_enrollment, "verify_production_enrollment", lambda *args: True)
    monkeypatch.setitem(sys.modules, "frappe.sessions", SimpleNamespace(get_csrf_token=lambda: "csrf"))


@pytest.fixture
def enrolled_role_edit(delegated_create, monkeypatch):
    value, eligible = delegated_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    value._site_config.update({
        "clinic_ui_owner_role_edit_enabled": True,
        "clinic_ui_owner_role_edit_site": value.site,
        "clinic_ui_owner_assignable_roles": {"REC": ["Clinic Reception"]},
    })
    f.permission_rows.remove(("User", "create", None, None))
    f.meta["User"].access[("write", None)] = (0, 1)
    f.cached_roles[f.session.user] += ("Guest",)
    evidence = CurrentStaffEvidence(f)
    evidence.standard["User"][0].update(create=0, write=1)
    f.meta["User"].permissions[0].update(create=0, write=1)
    target = "peer@example.test"
    add_role_user_target(value, roles=("Clinic Cashier",), email=target, owner="peer@example.test")
    events = []
    install_staff_edit_save(f, target, events)
    f.db._conn = object()
    f.db.savepoint = lambda name: events.append("savepoint")
    f.db.release_savepoint = lambda name: events.append(f"RELEASE SAVEPOINT {name}")
    value.commit = lambda: events.append("commit")
    value.rollback = lambda: events.append("rollback")
    value.strip_message_channels = lambda: None
    monkeypatch.setattr(value, "refresh_site_config", lambda: None)
    monkeypatch.setattr(value, "staff_role_edit_runtime_ready", lambda connection: True, raising=False)
    monkeypatch.setattr(staff_creation_freshness, "staff_role_edit_current",
                        lambda *args, **kwargs: True)
    return value, eligible, events, {"userId": target, "version": "target-v1",
                                      "expectedRoles": [], "roles": ["Clinic Reception"]}


def install_staff_edit_save(f, target, events):
    original_get = f.get_doc
    f.target_doc_reads = []

    def get_doc(doctype, name, **kwargs):
        if (doctype, name) == ("User", target):
            f.target_doc_reads.append(kwargs)
        doc = original_get(doctype, name, **kwargs)
        if (doctype, name) != ("User", target):
            return doc
        doc.roles = list(doc.roles)
        doc.remove = doc.roles.remove
        doc.append = lambda field, row: getattr(doc, field).append(SimpleNamespace(**row))
        doc.as_dict = lambda **kwargs: {
            key: [vars(row) for row in rows] if isinstance(rows, list) else rows
            for key, rows in vars(doc).items()
            if key in f.documents[("User", target)]
        }
        def save():
            events.append("save")
            f.documents[("User", target)]["roles"] = list(doc.roles)
            f.documents[("User", target)]["modified"] = f"target-v{1 + events.count('save')}"
            f.documents[("User", target)]["modified_by"] = f.session.user
        doc.save = save
        return doc

    f.get_doc = get_doc
    native_permission = f.has_permission
    f.has_permission = lambda doctype, ptype="read", doc=None, **kwargs: native_permission(
        doctype, ptype, doc=getattr(doc, "name", doc), **kwargs,
    )


def test_generic_roles_reaches_exact_native_save_without_manager_or_create(enrolled_role_edit):
    value, _, events, body = enrolled_role_edit
    options = owner_staff.role_options(value, body["userId"])
    assert options["roles"] == []
    assert options["version"] == body["version"]
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["afterRoles"] == ["Clinic Cashier", "Clinic Reception"]
    assert result["automaticAdded"] == result["automaticRemoved"] == []
    release = "RELEASE SAVEPOINT clinic_staff_role_edit"
    assert events == ["savepoint", release, "savepoint", "save", release, "commit"]
    assert not any(call[1] == "create" for call in value.frappe.calls)


def add_generic_rec_role(value, eligible, role):
    for key in ("clinic_ui_production_role_map", "clinic_ui_owner_assignable_roles"):
        value._site_config[key]["REC"].append(role)
    return add_staff_role_doc(value, eligible, role)


def add_staff_role_doc(value, eligible, role):
    eligible.append(role)
    doc = {"name": role, "disabled": 0, "desk_access": 1, "is_custom": 0,
           "restrict_to_domain": None, "owner": "Administrator"}
    value.frappe.documents[("Role", role)] = doc
    grant(value.frappe, "Role", "read", doc=role)
    return doc


MGR_ADM_ROLES = {"MGR": "Purchase User", "ADM": "Item Manager"}
MGR_SUPPLEMENT = "Clinic Owner Practitioner Editor"


def mgr_adm_catalog(value, eligible, codes):
    production = value._site_config["clinic_ui_production_role_map"]
    assignable = value._site_config["clinic_ui_owner_assignable_roles"]
    docs = {}
    for code, role in MGR_ADM_ROLES.items():
        production[code] = [role, MGR_SUPPLEMENT] if code == "MGR" else [role]
        if code in codes:
            assignable[code] = [role]
        docs[role] = add_staff_role_doc(value, eligible, role)
    docs[MGR_SUPPLEMENT] = add_staff_role_doc(value, eligible, MGR_SUPPLEMENT)
    return docs


def enable_staff_system_manager(value, eligible, workspace="ADM"):
    f = value.frappe
    actor = f.session.user
    mgr_adm_catalog(value, eligible, ("MGR", "ADM"))
    role = add_staff_role_doc(value, eligible, "System Manager")
    role["two_factor_auth"] = 0
    direct = ("System Manager", "Item Manager" if workspace == "ADM" else "Purchase User")
    f.role_rows[actor].extend(direct)
    f.cached_roles[actor] += direct
    f.local.request.headers["X-Clinic-Workspace"] = workspace
    value._site_config["clinic_ui_owner_role_assignment_owner_user"] = (
        actor if workspace == "MGR" else "owner@example.test"
    )
    for permission in ("read", "write"):
        grant(f, "Has Role", permission, parent_doctype="User")
    return direct


MAINTAINER = "Clinic Clinical Master Maintainer"
HEALTHCARE_ADMIN = "Healthcare Administrator"
ACCOUNTING_SETUP = "Clinic Accounting Setup"
ACCOUNTING_GRANTS = {
    "Company": ("read",),
    "Account": ("read", "create"),
    "Mode of Payment": ("read", "write"),
    "Bank": ("read", "create"),
    "Bank Account": ("read", "create", "write"),
}
MAINTAINER_GRANTS = {
    "Healthcare Practitioner": ("read", "write"),
    "Lab Test Template": ("read", "create"),
    "Item Price": ("read", "create"),
    "Medical Department": ("read",),
    "Price List": ("read",),
}


def install_maintainer_catalog(value, eligible):
    from clinic_ui.core.owner_clinic_role_assignment import release_catalog_definition

    f = value.frappe
    value._site_config.update({
        "clinic_ui_owner_role_assignment_enabled": True,
        "clinic_ui_owner_role_assignment_site": value.site,
        "clinic_ui_owner_role_assignment_catalog": release_catalog_definition(),
    })
    grants = {
        MAINTAINER: MAINTAINER_GRANTS, "Clinic Reception Patient Reader": {"Patient": ("read",)},
    }
    rows = {}
    for role, permissions in grants.items():
        add_staff_role_doc(value, eligible, role).update(desk_access=0, two_factor_auth=0)
        rows[role] = [
            {"role": role, "parent": parent, "permlevel": 0, "if_owner": 0,
             **dict.fromkeys(rights, 1)}
            for parent, rights in permissions.items()
        ]
        for row in rows[role]:
            f.meta.setdefault(row["parent"], Meta({}, {})).permissions.append(dict(row))
    get_perms = f.permissions.get_all_perms
    f.permissions.get_all_perms = lambda role: rows[role] if role in rows else get_perms(role)
    return rows[MAINTAINER]


def install_accounting_catalog(value, eligible):
    from clinic_ui.core.owner_clinic_role_assignment import site_catalog_definition

    f = value.frappe
    value._site_config.update({
        "clinic_ui_owner_role_assignment_enabled": True,
        "clinic_ui_owner_role_assignment_site": value.site,
        "clinic_ui_owner_role_assignment_catalog": site_catalog_definition(),
    })
    add_staff_role_doc(value, eligible, ACCOUNTING_SETUP).update(desk_access=0, two_factor_auth=0, is_custom=1)
    rows = [
        {"role": ACCOUNTING_SETUP, "parent": parent, "permlevel": 0, "if_owner": 0, **dict.fromkeys(rights, 1)}
        for parent, rights in ACCOUNTING_GRANTS.items()
    ]
    for row in rows:
        f.meta.setdefault(row["parent"], Meta({}, {})).permissions.append(dict(row))
    get_perms = f.permissions.get_all_perms
    f.permissions.get_all_perms = lambda role: rows if role == ACCOUNTING_SETUP else get_perms(role)
    return rows


@pytest.fixture
def accounting_edit(enrolled_role_edit):
    value, eligible, events, body = enrolled_role_edit
    enable_staff_system_manager(value, eligible)
    install_accounting_catalog(value, eligible)
    target = value.frappe.documents[("User", body["userId"])]
    target["roles"].append(SimpleNamespace(role="Item Manager"))
    body.update(expectedRoles=["Item Manager"], roles=["Item Manager"],
                accountingSetup={"expected": False, "desired": True})
    return value, target, events, body


def test_accounting_setup_checked_membership_keeps_ordinary_roles_and_native_audit(accounting_edit):
    value, target, events, body = accounting_edit
    options = owner_staff.role_options(value, body["userId"])
    assert options["accountingSetup"] == {"assigned": False}
    assert ACCOUNTING_SETUP not in {row["role"] for row in options["choices"]}
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["accountingSetup"] == {"assigned": True}
    assert result["beforeRoles"] == ["Clinic Cashier", "Item Manager"]
    assert result["afterRoles"] == ["Clinic Accounting Setup", "Clinic Cashier", "Item Manager"]
    assert target["modified_by"] == value.frappe.session.user
    assert events.count("save") == events.count("commit") == 1

    options = owner_staff.role_options(value, body["userId"])
    assert options["accountingSetup"] == {"assigned": True}
    body["version"] = options["version"]
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "STALE_VERSION"}

    value._site_config.pop("clinic_ui_owner_role_assignment_catalog")
    assert owner_staff.role_options(value, body["userId"])["accountingSetup"] == {"assigned": True}
    body.pop("accountingSetup")
    body["roles"] = ["Item Manager", "Clinic Reception"]
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["afterRoles"] == ["Clinic Accounting Setup", "Clinic Cashier", "Clinic Reception", "Item Manager"]
    assert "accountingSetup" not in result

    options = owner_staff.role_options(value, body["userId"])
    body.update(version=options["version"], expectedRoles=options["roles"], roles=options["roles"],
                accountingSetup={"expected": True, "desired": False})
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["accountingSetup"] == {"assigned": False}
    assert result["afterRoles"] == ["Clinic Cashier", "Clinic Reception", "Item Manager"]
    assert "accountingSetup" not in owner_staff.role_options(value, body["userId"])


@pytest.mark.parametrize("drift", [
    "non ADM", "protected owner", "old catalog", "missing native role", "native extra right",
    "native meta drift", "revoked actor", "late revoked actor", "late catalog drift",
])
def test_accounting_setup_rejects_stale_authority_or_unavailable_grants(accounting_edit, monkeypatch, drift):
    from clinic_ui.core.owner_clinic_role_assignment import release_catalog_definition

    value, target, events, body = accounting_edit
    f = value.frappe
    settings = value._site_config
    if drift == "non ADM":
        target["roles"].pop()
        body.update(expectedRoles=[], roles=[])
    elif drift == "protected owner":
        settings["clinic_ui_owner_role_assignment_owner_user"] = body["userId"]
    elif drift == "old catalog":
        settings["clinic_ui_owner_role_assignment_catalog"] = release_catalog_definition()
    elif drift == "missing native role":
        f.documents.pop(("Role", ACCOUNTING_SETUP))
    elif drift == "native extra right":
        f.permissions.get_all_perms(ACCOUNTING_SETUP)[-1]["delete"] = 1
    elif drift == "native meta drift":
        f.meta["Bank Account"].permissions[-1]["submit"] = 1
    elif drift == "revoked actor":
        f.role_rows[f.session.user].remove("System Manager")
    if drift.startswith("late"):
        assert owner_staff.role_options(value, body["userId"])["accountingSetup"] == {"assigned": False}
        if drift == "late revoked actor":
            monkeypatch.setattr(value, "refresh_site_config", lambda: f.role_rows[f.session.user].remove("System Manager"))
        else:
            monkeypatch.setattr(value, "refresh_site_config", lambda: settings.update(
                clinic_ui_owner_role_assignment_catalog=release_catalog_definition(),
            ))
    elif drift != "revoked actor":
        assert "accountingSetup" not in owner_staff.role_options(value, body["userId"])
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert not {"save", "commit"}.intersection(events)


@pytest.mark.parametrize("other_intent", [
    {"roles": ["Item Manager", "Clinic Reception"]},
    {"roles": ["Item Manager", ACCOUNTING_SETUP]},
    {"systemManager": {"expected": False, "desired": True}},
    {"clinicalMasterMaintainer": {"expected": False, "desired": True}},
])
def test_accounting_setup_cannot_bundle_other_role_changes(accounting_edit, other_intent):
    value, _, events, body = accounting_edit
    body.update(other_intent)
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "VALIDATION"}
    assert not {"save", "commit"}.intersection(events)


def test_accounting_setup_prevents_orphaning_when_role_intent_omitted(accounting_edit):
    value, target, events, body = accounting_edit
    target["roles"].append(SimpleNamespace(role=ACCOUNTING_SETUP))
    body.pop("accountingSetup")
    body["roles"] = []
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "VALIDATION"}
    assert not {"save", "commit"}.intersection(events)


def test_accounting_setup_cannot_be_configured_as_generic_create_choice(delegated_create):
    value, eligible = delegated_create
    add_generic_rec_role(value, eligible, ACCOUNTING_SETUP)
    assert value.owner_role_choices(value._site_config["clinic_ui_production_role_map"], create=True) is None


@pytest.fixture
def maintainer_edit(enrolled_role_edit, request):
    value, eligible, events, body = enrolled_role_edit
    enable_staff_system_manager(value, eligible, getattr(request, "param", "ADM"))
    add_generic_rec_role(value, eligible, HEALTHCARE_ADMIN)
    install_maintainer_catalog(value, eligible)
    target = value.frappe.documents[("User", body["userId"])]
    target["roles"].extend(SimpleNamespace(role=role) for role in ("Item Manager", "System Manager"))
    body.update(
        expectedRoles=["Item Manager"], roles=["Item Manager", HEALTHCARE_ADMIN],
        clinicalMasterMaintainer={"expected": False, "desired": True},
    )
    return value, target, events, body


@pytest.mark.parametrize("maintainer_edit", ["ADM", "MGR"], indirect=True)
def test_maintainer_checked_membership_combines_with_rec_and_preserves_unrelated(maintainer_edit):
    value, target, events, body = maintainer_edit
    options = owner_staff.role_options(value, body["userId"])
    assert options["clinicalMasterMaintainer"] == {"assigned": False}
    assert options["systemManager"] == {"assigned": True}
    assert {row["role"]: row["clinicRole"] for row in options["choices"]}[HEALTHCARE_ADMIN] == "REC"
    assert MAINTAINER not in {row["role"] for row in options["choices"]}
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["clinicalMasterMaintainer"] == {"assigned": True}
    assert result["afterRoles"] == sorted([
        "Clinic Cashier", "Item Manager", "System Manager", HEALTHCARE_ADMIN, MAINTAINER,
    ])
    assert "systemManager" not in result
    assert events.count("save") == events.count("commit") == 1

    options = owner_staff.role_options(value, body["userId"])
    assert options["clinicalMasterMaintainer"] == {"assigned": True}
    body.update(version=options["version"], expectedRoles=options["roles"], roles=options["roles"])
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "STALE_VERSION"}
    body.pop("clinicalMasterMaintainer")
    body["roles"] = ["Item Manager"]
    result = owner_staff.update_roles(value, body, "csrf")
    assert MAINTAINER in result["afterRoles"] and "System Manager" in result["afterRoles"]
    assert "clinicalMasterMaintainer" not in result

    value._site_config.pop("clinic_ui_owner_role_assignment_catalog")
    options = owner_staff.role_options(value, body["userId"])
    assert options["clinicalMasterMaintainer"] == {"assigned": True}
    body.update(version=options["version"], expectedRoles=options["roles"], roles=options["roles"],
                clinicalMasterMaintainer={"expected": True, "desired": False})
    assert owner_staff.update_roles(value, body, "csrf")["clinicalMasterMaintainer"] == {"assigned": False}
    assert sorted(row.role for row in target["roles"]) == ["Clinic Cashier", "Item Manager", "System Manager"]
    assert events.count("save") == events.count("commit") == 3


@pytest.mark.parametrize("drift", [
    "no Item Manager", "no System Manager", "actor revoked", "Owner", "self",
    "workspace alias", "mapped supplement", "catalog missing", "native extra right",
    "native Meta drift", "stale catalog", "proposal denied",
])
def test_maintainer_grant_refuses_stale_or_out_of_scope_requests(maintainer_edit, monkeypatch, drift):
    value, target, events, body = maintainer_edit
    f = value.frappe
    if drift.startswith("no "):
        target["roles"] = [row for row in target["roles"] if row.role != drift[3:]]
    elif drift == "actor revoked":
        f.role_rows[f.session.user].remove("System Manager")
    elif drift == "Owner":
        value._site_config["clinic_ui_owner_role_assignment_owner_user"] = body["userId"].upper()
    elif drift == "self":
        body["userId"] = f.session.user
    elif drift == "workspace alias":
        value._site_config["clinic_ui_production_role_map"]["REC"].append("item manager")
    elif drift == "mapped supplement":
        value._site_config["clinic_ui_production_role_map"]["REC"].append(MAINTAINER.lower())
    elif drift == "catalog missing":
        value._site_config.pop("clinic_ui_owner_role_assignment_catalog")
    elif drift == "native extra right":
        f.permissions.get_all_perms(MAINTAINER)[0]["create"] = 1
    elif drift == "native Meta drift":
        f.meta["Medical Department"].permissions[0]["write"] = 1
    elif drift == "stale catalog":
        assert owner_staff.role_options(value, body["userId"])["clinicalMasterMaintainer"] == {"assigned": False}
        monkeypatch.setattr(value, "refresh_site_config", lambda: value._site_config.pop(
            "clinic_ui_owner_role_assignment_catalog", None,
        ))
    elif drift == "proposal denied":
        native = f.has_permission
        f.has_permission = lambda doctype, ptype="read", doc=None, **kwargs: (
            not (doctype == "User" and {HEALTHCARE_ADMIN, MAINTAINER}.issubset(
                row.role for row in getattr(doc, "roles", ())
            )) and native(doctype, ptype, doc, **kwargs)
        )
    if drift in ("no Item Manager", "no System Manager", "mapped supplement",
                 "catalog missing", "native extra right", "native Meta drift"):
        assert "clinicalMasterMaintainer" not in owner_staff.role_options(value, body["userId"])
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert not {"save", "commit"}.intersection(events)


@pytest.mark.parametrize("intent", [None, {}, {"expected": 0, "desired": True},
                                   {"expected": False, "desired": False}])
def test_maintainer_update_rejects_invalid_intent(maintainer_edit, intent):
    value, _, events, body = maintainer_edit
    body["clinicalMasterMaintainer"] = intent
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "VALIDATION"}
    assert events == []


def test_maintainer_grant_cannot_change_unrelated_ordinary_roles(maintainer_edit):
    value, _, events, body = maintainer_edit
    body["roles"].append("Purchase User")
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "VALIDATION"}
    assert not {"save", "commit"}.intersection(events)


def test_maintainer_can_be_removed_after_system_manager_is_revoked(maintainer_edit):
    value, _, events, body = maintainer_edit
    result = owner_staff.update_roles(value, body, "csrf")
    options = owner_staff.role_options(value, body["userId"])
    body.pop("clinicalMasterMaintainer")
    body.update(version=result["version"], expectedRoles=options["roles"], roles=options["roles"],
                systemManager={"expected": True, "desired": False})
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["systemManager"] == {"assigned": False}
    assert MAINTAINER in result["afterRoles"]
    assert "System Manager" not in result["afterRoles"]

    options = owner_staff.role_options(value, body["userId"])
    assert options["clinicalMasterMaintainer"] == {"assigned": True}
    body.pop("systemManager")
    body.update(version=result["version"], clinicalMasterMaintainer={"expected": True, "desired": False})
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["clinicalMasterMaintainer"] == {"assigned": False}
    assert result["afterRoles"] == sorted(["Clinic Cashier", HEALTHCARE_ADMIN, "Item Manager"])
    assert "clinicalMasterMaintainer" not in owner_staff.role_options(value, body["userId"])
    assert events.count("save") == events.count("commit") == 3


def test_maintainer_prevents_item_manager_removal_when_intent_is_omitted(maintainer_edit):
    value, target, events, body = maintainer_edit
    result = owner_staff.update_roles(value, body, "csrf")
    options = owner_staff.role_options(value, body["userId"])
    body.pop("clinicalMasterMaintainer")
    body.update(version=result["version"], expectedRoles=options["roles"], roles=[HEALTHCARE_ADMIN])
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "VALIDATION"}
    assert sorted(row.role for row in target["roles"]) == result["afterRoles"]
    assert events.count("save") == events.count("commit") == 1


def test_maintainer_and_item_manager_can_be_withdrawn_atomically(maintainer_edit):
    value, _, events, body = maintainer_edit
    result = owner_staff.update_roles(value, body, "csrf")
    options = owner_staff.role_options(value, body["userId"])
    body.update(version=result["version"], expectedRoles=options["roles"], roles=[HEALTHCARE_ADMIN],
                clinicalMasterMaintainer={"expected": True, "desired": False})
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["clinicalMasterMaintainer"] == {"assigned": False}
    assert result["afterRoles"] == ["Clinic Cashier", HEALTHCARE_ADMIN, "System Manager"]
    assert events.count("save") == events.count("commit") == 2


def test_existing_non_adm_maintainer_keeps_generic_role_editor_behavior(maintainer_edit):
    value, target, events, body = maintainer_edit
    target["roles"] = [SimpleNamespace(role=role) for role in ("Clinic Cashier", MAINTAINER, HEALTHCARE_ADMIN)]
    options = owner_staff.role_options(value, body["userId"])
    assert "clinicalMasterMaintainer" not in options
    body.pop("clinicalMasterMaintainer")
    body.update(expectedRoles=options["roles"], roles=[])
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["afterRoles"] == ["Clinic Cashier", MAINTAINER]
    assert events.count("save") == events.count("commit") == 1


def test_maintainer_grant_rolls_back_on_native_readback_mismatch(maintainer_edit, monkeypatch):
    value, _, events, body = maintainer_edit
    readback = value.owner_role_readback

    def drift(user):
        doc, roles = readback(user)
        return doc, [role for role in roles if role != MAINTAINER]

    monkeypatch.setattr(value, "owner_role_readback", drift)
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "WRITE_UNCERTAIN"}
    assert events.count("save") == events.count("rollback") == 1
    assert "commit" not in events


def test_maintainer_is_never_a_generic_create_choice(delegated_create):
    value, eligible = delegated_create
    add_generic_rec_role(value, eligible, MAINTAINER)
    # Desk-enabled malformed metadata must not bypass the supplement boundary.
    assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=(MAINTAINER,))


@pytest.mark.parametrize("workspace", ["MGR", "ADM"])
def test_staff_system_manager_native_edit_reopens_and_revokes(enrolled_role_edit, workspace):
    value, eligible, events, body = enrolled_role_edit
    enable_staff_system_manager(value, eligible, workspace)
    user = body["userId"]
    body.update(roles=[], systemManager={"expected": False, "desired": True})
    options = owner_staff.role_options(value, user)
    assert options["systemManager"] == {"assigned": False}
    assert "System Manager" not in {entry["role"] for entry in options["choices"]}
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["systemManager"] == {"assigned": True}
    assert result["afterRoles"] == ["Clinic Cashier", "System Manager"]
    options = owner_staff.role_options(value, user)
    assert options["systemManager"] == {"assigned": True}
    assert options["roles"] == []
    body.update(version=options["version"])
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "STALE_VERSION"}
    body.pop("systemManager")
    body["roles"] = ["Clinic Reception"]
    assert owner_staff.update_roles(value, body, "csrf")["afterRoles"] == [
        "Clinic Cashier", "Clinic Reception", "System Manager",
    ]
    options = owner_staff.role_options(value, user)
    body.update(version=options["version"], expectedRoles=options["roles"],
                systemManager={"expected": True, "desired": False})
    assert owner_staff.update_roles(value, body, "csrf")["systemManager"] == {"assigned": False}
    assert events.count("save") == events.count("commit") == 3


@pytest.mark.parametrize("count, ordinary_addition", [(127, False), (128, False), (127, True)])
def test_staff_system_manager_final_direct_role_limit(enrolled_role_edit, count, ordinary_addition):
    value, eligible, events, body = enrolled_role_edit
    enable_staff_system_manager(value, eligible)
    target = value.frappe.documents[("User", body["userId"])]
    for index in range(count - 1):
        role = f"Unmanaged Staff Role {index}"
        add_staff_role_doc(value, eligible, role)
        target["roles"].append(SimpleNamespace(role=role))
    before = sorted(row.role for row in target["roles"])
    body.update(
        roles=["Clinic Reception"] if ordinary_addition else [],
        systemManager={"expected": False, "desired": True},
    )
    result = owner_staff.update_roles(value, body, "csrf")
    if count == 128 or ordinary_addition:
        assert result == {"code": "VALIDATION"}
        assert sorted(row.role for row in target["roles"]) == before
        assert "save" not in events and "commit" not in events
    else:
        assert len(result["afterRoles"]) == 128
        options = owner_staff.role_options(value, body["userId"])
        body.update(version=options["version"], expectedRoles=options["roles"],
                    systemManager={"expected": True, "desired": False})
        assert owner_staff.update_roles(value, body, "csrf")["afterRoles"] == before
        assert events.count("save") == events.count("commit") == 2


@pytest.mark.parametrize("drift", [
    "old membership omitted", "stale actor", "revoked actor", "actor alias", "target alias",
    "forged map", "wrong workspace", "missing Has Role write", "wrong child field",
    "disabled role", "custom role", "domain role", "standard target", "non-clinic target",
    "owner", "self", "profile", "other privileged role",
])
def test_staff_system_manager_edit_rejects_ineligible_changes(enrolled_role_edit, drift):
    value, eligible, events, body = enrolled_role_edit
    enable_staff_system_manager(value, eligible)
    f = value.frappe
    actor, user = f.session.user, body["userId"]
    target = f.documents[("User", user)]
    body.update(roles=[], systemManager={"expected": False, "desired": True})
    if drift == "old membership omitted":
        body.pop("expectedRoles")
        assert owner_staff.update_roles(value, body, "csrf") == {"code": "VALIDATION"}
        return
    if drift in ("stale actor", "revoked actor", "actor alias"):
        f.role_rows[actor].remove("System Manager")
        if drift != "stale actor":
            f.cached_roles[actor] = tuple(role for role in f.cached_roles[actor] if role != "System Manager")
        if drift == "actor alias":
            f.role_rows[actor].append("system manager")
            f.cached_roles[actor] += ("system manager",)
    elif drift == "forged map":
        value._site_config["clinic_ui_production_role_map"]["ADM"].append("System Manager")
    elif drift == "wrong workspace":
        f.local.request.headers["X-Clinic-Workspace"] = "REC"
    elif drift == "missing Has Role write":
        f.permission_rows.remove(("Has Role", "write", None, "User"))
    elif drift == "wrong child field":
        f.actor_role_parentfield = "role_profiles"
    elif drift in ("disabled role", "custom role", "domain role"):
        key, new = {"disabled role": ("disabled", 1), "custom role": ("is_custom", 1),
                    "domain role": ("restrict_to_domain", "Healthcare")}[drift]
        f.documents[("Role", "System Manager")][key] = new
    elif drift == "standard target":
        target["user_type"] = "Website User"
    elif drift == "non-clinic target":
        add_staff_role_doc(value, eligible, "Unrelated")
        target["roles"] = [SimpleNamespace(role="Unrelated")]
    elif drift == "owner":
        value._site_config["clinic_ui_owner_role_assignment_owner_user"] = user
    elif drift == "self":
        body["userId"] = actor
    elif drift == "profile":
        target["role_profiles"] = [SimpleNamespace(role_profile="Other")]
    else:
        role = "system manager" if drift == "target alias" else "Workspace Manager"
        add_staff_role_doc(value, eligible, role)
        target["roles"].append(SimpleNamespace(role=role))
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert "save" not in events and "commit" not in events


@pytest.mark.parametrize("codes", [("MGR",), ("ADM",), ("MGR", "ADM")])
def test_mgr_adm_generic_edit_offers_exact_roles_and_preserves_unmanaged_roles(enrolled_role_edit, codes):
    value, eligible, events, body = enrolled_role_edit
    mgr_adm_catalog(value, eligible, codes)
    roles = [MGR_ADM_ROLES[code] for code in codes]
    options = owner_staff.role_options(value, body["userId"])
    assert {row["role"]: row["clinicRole"] for row in options["choices"]} == {
        "Clinic Reception": "REC", **{MGR_ADM_ROLES[code]: code for code in codes},
    }
    body["roles"] = roles
    assert owner_staff.update_roles(value, body, "csrf")["afterRoles"] == sorted(["Clinic Cashier", *roles])
    assert events.index("save") < events.index("commit")
    options = owner_staff.role_options(value, body["userId"])
    assert options["roles"] == sorted(roles)
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "STALE_VERSION"}
    body.update(version=options["version"], roles=["Clinic Reception"])
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "STALE_VERSION"}
    body["expectedRoles"] = options["roles"]
    assert owner_staff.update_roles(value, body, "csrf")["afterRoles"] == ["Clinic Cashier", "Clinic Reception"]
    assert events.count("save") == events.count("commit") == 2


@pytest.mark.parametrize("drift", [
    "native User write", "unsafe role", "revoked opt-in", "protected target", "non-opted target",
])
def test_mgr_adm_generic_edit_keeps_target_and_writer_guards(enrolled_role_edit, monkeypatch, drift):
    value, eligible, events, body = enrolled_role_edit
    mgr_adm_catalog(value, eligible, ("MGR", "ADM"))
    body["roles"] = ["Purchase User", "Item Manager"]
    assert len(owner_staff.role_options(value, body["userId"])["choices"]) == 3
    f = value.frappe
    if drift == "native User write":
        f.permission_rows.remove(("User", "write", body["userId"], None))
    elif drift == "unsafe role":
        f.meta["User"].permissions.append({"role": "Item Manager", "write": 1})
    elif drift == "protected target":
        f.documents[("User", body["userId"])]["roles"].append(SimpleNamespace(role=MGR_SUPPLEMENT))
    elif drift == "non-opted target":
        f.documents[("User", body["userId"])]["roles"].append(SimpleNamespace(role="Purchase User"))
        value._site_config["clinic_ui_owner_assignable_roles"].pop("MGR")
    else:
        def refresh():
            value._site_config["clinic_ui_owner_assignable_roles"].pop("ADM", None)

        monkeypatch.setattr(value, "refresh_site_config", refresh)
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert "save" not in events and "commit" not in events


@pytest.mark.parametrize("drift", [
    "extra opt-in", "case variant", "wrong lane", "duplicate production", "duplicate assignable",
    "missing production", "production whitespace", "missing opt-in", "protected supplement", "system manager",
])
def test_mgr_adm_generic_catalog_rejects_non_exact_grants(enrolled_role_edit, drift):
    value, eligible, _, _ = enrolled_role_edit
    mgr_adm_catalog(value, eligible, ("MGR", "ADM"))
    assignable = value._site_config["clinic_ui_owner_assignable_roles"]
    production = value._site_config["clinic_ui_production_role_map"]
    if drift == "extra opt-in":
        assignable["MGR"].append(MGR_SUPPLEMENT)
    elif drift == "case variant":
        assignable["MGR"] = ["purchase user"]
    elif drift == "wrong lane":
        assignable["REC"].extend(assignable.pop("ADM"))
        production["REC"].extend(production.pop("ADM"))
    elif drift == "duplicate production":
        production["REC"].append("item manager")
    elif drift == "duplicate assignable":
        assignable["CAS"] = ["purchase user"]
    elif drift == "missing production":
        production.pop("ADM")
    elif drift == "production whitespace":
        production["ADM"] = [" Item Manager"]
    elif drift == "missing opt-in":
        assignable.pop("ADM")
    elif drift == "protected supplement":
        assignable["MGR"] = [MGR_SUPPLEMENT]
    else:
        assignable["MGR"] = production["MGR"] = ["System Manager"]
    role_map = value._staff_role_map()
    for generic in (value.owner_role_choices(role_map, create=True),
                    staff_access.role_edit_choices(value, role_map)):
        assert not set(generic or ()).intersection({"Item Manager", MGR_SUPPLEMENT, "System Manager"})
        if drift != "missing opt-in":
            assert generic is None


@pytest.mark.parametrize("role", ["Healthcare Administrator", "Clinic System Manager Assistant"])
@pytest.mark.parametrize("existing", [False, True])
def test_generic_rec_edits_exact_roles_with_existing_picture_and_banner(enrolled_role_edit, role, existing):
    value, eligible, events, body = enrolled_role_edit
    add_generic_rec_role(value, eligible, role)
    target = value.frappe.documents[("User", body["userId"])]
    target.update(user_image="/private/files/photo.png", banner_image="/private/files/banner.png")
    if existing:
        target["roles"].append(SimpleNamespace(role=role))
    options = owner_staff.role_options(value, body["userId"])
    assert {row["role"]: row["clinicRole"] for row in options["choices"]} == {
        "Clinic Reception": "REC", role: "REC",
    }
    assert options["roles"] == ([role] if existing else [])
    body.update(expectedRoles=options["roles"], roles=[] if existing else [role])
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["afterRoles"] == sorted(["Clinic Cashier"] + ([] if existing else [role]))
    assert target["user_image"] == "/private/files/photo.png"
    assert target["banner_image"] == "/private/files/banner.png"
    assert events.index("save") < events.index("commit")


@pytest.mark.parametrize("issue", [
    "not assignable", "production alias", "assignable alias", "not REC", "field", "profile", "MGR",
])
def test_generic_rec_target_needs_exact_current_role_eligibility(enrolled_role_edit, issue):
    value, eligible, events, body = enrolled_role_edit
    role = "Healthcare Administrator"
    add_generic_rec_role(value, eligible, role)
    target = value.frappe.documents[("User", body["userId"])]
    target["roles"].append(SimpleNamespace(role=role))
    production = value._site_config["clinic_ui_production_role_map"]
    assignable = value._site_config["clinic_ui_owner_assignable_roles"]
    if issue == "not assignable":
        assignable["REC"].remove(role)
    elif issue == "production alias":
        production["CAS"].append(role.lower())
    elif issue == "assignable alias":
        assignable["CAS"] = [role.lower()]
    elif issue == "not REC":
        for mapping in (production, assignable):
            mapping["REC"].remove(role)
            mapping.setdefault("CAS", []).append(role)
    elif issue == "field":
        value.frappe.meta["User"].access[("write", None)] = (0,)
    elif issue == "profile":
        target["role_profiles"] = [SimpleNamespace(role_profile="Managed Roles")]
    else:
        production["MGR"] = ["Clinic Supervisor"]
        target["roles"].append(SimpleNamespace(role="Clinic Supervisor"))
        value.frappe.documents[("Role", "Clinic Supervisor")] = {
            "name": "Clinic Supervisor", "disabled": 0, "desk_access": 1,
        }
        grant(value.frappe, "Role", "read", doc="Clinic Supervisor")
    body.update(expectedRoles=[role], roles=[])
    with pytest.raises(PermissionError):
        owner_staff.role_options(value, body["userId"])
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert "save" not in events and "commit" not in events


def test_generic_checked_membership_options_advertises_contract(enrolled_role_edit):
    value, _, _, body = enrolled_role_edit
    options = owner_staff.role_options(value, body["userId"])
    assert options["editContract"] == "checked-membership-v1"


def test_mapped_choices_annotates_only_authorized_native_names_in_choice_order():
    rows = owner_staff._mapped_choices(
        ("Front A", "Front B"), {"REC": ["Front A", "Front B", "Read only"]},
    )
    assert [row["role"] for row in rows] == ["Front A", "Front B"]
    assert {row["clinicRole"] for row in rows} == {"REC"}
    assert rows == [
        {"role": "Front A", "label": "Front A", "clinicRole": "REC"},
        {"role": "Front B", "label": "Front B", "clinicRole": "REC"},
    ]
    assert owner_staff._mapped_choices(
        ("Front B", "Front A"), {"REC": ["Front A", "Front B", "Read only"]},
    ) == rows[::-1]


@pytest.mark.parametrize("role_map", [
    {"REC": ["Front A", "front b"]},
    {"REC": ["Front A", "Front B", "Front B"]},
    {"REC": ["Front A", "Front B"], "NUR": ["Front B"]},
    {"REC": ["Front A"], "XYZ": ["Front B"]},
])
def test_mapped_choices_rejects_proposal_with_missing_or_duplicate_mapping(role_map):
    with pytest.raises(ValueError):
        owner_staff._mapped_choices(("Front A", "Front B"), role_map)


@pytest.fixture
def mixed_pharmacy_edit(enrolled_role_edit):
    value, eligible, events, body = enrolled_role_edit
    stock = "Stock Manager"
    eligible.append(stock)
    value.frappe.documents[("Role", stock)] = {"name": stock, "disabled": 0, "desk_access": 1}
    grant(value.frappe, "Role", "read", doc=stock)
    value._site_config["clinic_ui_production_role_map"]["PHA"] = ["Stock Manager"]
    value._site_config["clinic_ui_owner_assignable_roles"].update({
        "CAS": ["Clinic Cashier"], "PHA": ["Stock Manager"],
    })
    return value, eligible, events, body


@pytest.mark.parametrize("cashier", [False, True])
def test_effective_edit_toggles_cashier_without_touching_pharmacy_supplement(
    mixed_pharmacy_edit, cashier,
):
    value, _, events, body = mixed_pharmacy_edit
    value._site_config["clinic_ui_owner_staff_create_enabled"] = False
    f = value.frappe
    stock = "Stock Manager"
    supplement = "Clinic Pharmacy Batch Creator"
    f.documents[("Role", supplement)] = {"name": supplement, "disabled": 0, "desk_access": 1}
    grant(f, "Role", "read", doc=supplement)
    target = f.documents[("User", body["userId"])]
    target["roles"] = [SimpleNamespace(role=role) for role in (
        [stock, supplement, "Clinic Cashier"] if cashier else [stock, supplement]
    )]
    options = owner_staff.role_options(value, body["userId"])
    assert {row["role"] for row in options["choices"]} == {
        "Clinic Cashier", "Clinic Reception", stock,
    }
    body["expectedRoles"] = (["Clinic Cashier"] if cashier else []) + [stock]
    assert options["roles"] == body["expectedRoles"]
    body["roles"] = [stock] + ([] if cashier else ["Clinic Cashier"])
    result = owner_staff.update_roles(value, body, "csrf")
    assert set(result["afterRoles"]) == set(body["roles"]) | {supplement}
    assert events.count("save") == events.count("commit") == 1


@pytest.mark.parametrize("drift", ["submit", "write", "not-custom"])
def test_effective_edit_hides_drifted_cashier_without_blocking_other_choices(mixed_pharmacy_edit, drift):
    value, _, events, body = mixed_pharmacy_edit
    f = value.frappe
    cashier = "Clinic Cashier"
    if drift == "not-custom":
        f.documents[("Role", cashier)]["is_custom"] = 0
    else:
        rows = f.permissions.get_all_perms
        rights = f.permissions.get_rights
        f.permissions.get_all_perms = lambda role: (
            [rows(role)[0], {**rows(role)[1], drift: 1}] if role == cashier else rows(role)
        )
        f.permissions.get_rights = lambda doctype: (*rights(doctype), "submit")
    options = owner_staff.role_options(value, body["userId"])
    assert {row["role"] for row in options["choices"]} == {"Clinic Reception", "Stock Manager"}
    assert options["roles"] == []
    body["roles"] = ["Clinic Reception", cashier]
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "VALIDATION"}
    assert "save" not in events and "commit" not in events
    body["roles"] = ["Clinic Reception"]
    assert owner_staff.update_roles(value, body, "csrf")["afterRoles"] == [cashier, "Clinic Reception"]


def test_effective_edit_rechecks_cashier_submit_drift_before_save(mixed_pharmacy_edit, monkeypatch):
    value, _, events, body = mixed_pharmacy_edit
    value._site_config["clinic_ui_owner_staff_create_enabled"] = False
    f = value.frappe
    cashier = "Clinic Cashier"
    target = f.documents[("User", body["userId"])]
    target["roles"] = [SimpleNamespace(role="Stock Manager")]
    options = owner_staff.role_options(value, body["userId"])
    assert cashier in {row["role"] for row in options["choices"]}
    body.update(expectedRoles=options["roles"], roles=["Stock Manager", cashier])
    rows = f.permissions.get_all_perms
    rights = f.permissions.get_rights

    def drift(*args, **kwargs):
        f.permissions.get_all_perms = lambda role: (
            [rows(role)[0], {**rows(role)[1], "submit": 1}] if role == cashier else rows(role)
        )
        f.permissions.get_rights = lambda doctype: (*rights(doctype), "submit")
        return True

    monkeypatch.setattr(staff_creation_freshness, "staff_role_edit_current", drift)
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert events == ["savepoint", "rollback"]


def test_mixed_pharmacy_edit_discovers_all_choices_and_preserves_selected_cashier(mixed_pharmacy_edit, monkeypatch):
    from clinic_ui.runtime import owner_assignment_automation, owner_assignment_site_policy

    value, _, events, body = mixed_pharmacy_edit
    monkeypatch.setattr(owner_assignment_site_policy, "attest_user_write", lambda *args: True)
    monkeypatch.setattr(owner_assignment_automation, "configured_user_automation_safe", lambda *args: True)
    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffActions"] == ["roles"]
    assert payload["staffRoleModes"] == ["generic"]
    options = owner_staff.role_options(value, body["userId"])
    assert options == {
        "userId": body["userId"], "version": "target-v1", "editContract": "checked-membership-v1",
        "roles": ["Clinic Cashier"],
        "choices": [
            {"role": role, "label": role, "clinicRole": code, "permissionSummary": None}
            for role, code in (("Clinic Cashier", "CAS"), ("Clinic Reception", "REC"), ("Stock Manager", "PHA"))
        ],
    }
    value._site_config["clinic_ui_production_role_map"]["PHA"].append("Clinic Pharmacy Assistant")
    body.update(version=options["version"], expectedRoles=options["roles"])
    body["roles"].append("Clinic Cashier")
    result = owner_staff.update_roles(value, body, "csrf")
    assert result["beforeRoles"] == ["Clinic Cashier"]
    assert result["afterRoles"] == ["Clinic Cashier", "Clinic Reception"]
    assert result["automaticAdded"] == result["automaticRemoved"] == []
    assert events.count("save") == events.count("commit") == 1
    assert events.index("save") < events.index("commit")


@pytest.mark.parametrize("drift", [
    "tuple", "empty", "extra", "alias", "case-variant", "missing-production", "production-case-variant",
    "assignable-rec-duplicate", "assignable-cas-alias", "production-cas-alias",
    "production-pha-alias",
])
def test_mixed_pharmacy_edit_rejects_invalid_catalog(mixed_pharmacy_edit, drift):
    value, _, events, body = mixed_pharmacy_edit
    production = value._site_config["clinic_ui_production_role_map"]
    assignable = value._site_config["clinic_ui_owner_assignable_roles"]
    if drift == "tuple":
        assignable["PHA"] = ("Stock Manager",)
    elif drift == "empty":
        assignable["PHA"] = []
    elif drift == "extra":
        assignable["PHA"].append("Clinic Pharmacy Assistant")
    elif drift == "alias":
        production["PHA"] = assignable["PHA"] = ["Clinic Pharmacy Assistant"]
    elif drift == "case-variant":
        production["PHA"] = assignable["PHA"] = ["stock manager"]
    elif drift == "missing-production":
        del production["PHA"]
    elif drift == "production-case-variant":
        production["PHA"] = ["stock manager"]
    elif drift == "assignable-rec-duplicate":
        assignable["REC"].append("Stock Manager")
    elif drift == "assignable-cas-alias":
        assignable["CAS"].append("sToCk MaNaGeR")
    elif drift == "production-cas-alias":
        production["CAS"].append("sToCk MaNaGeR")
    elif drift == "production-pha-alias":
        production["PHA"].append("sToCk MaNaGeR")

    assert value.owner_role_choices(value._staff_role_map(), effective_edit=True) is None
    with pytest.raises(PermissionError):
        owner_staff.role_options(value, body["userId"])
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert events == []


def test_mixed_pharmacy_edit_direct_post_cannot_change_unmapped_role(mixed_pharmacy_edit, monkeypatch):
    value, _, events, body = mixed_pharmacy_edit
    f = value.frappe
    target = f.documents[("User", body["userId"])]
    body["expectedRoles"] = ["Clinic Cashier"]
    body["roles"].append("Clinic Pharmacy Batch Creator")
    before = [row.role for row in target["roles"]]

    f.local.request.method = "POST"
    f.local.request.path = "/api/method/clinic_ui.api.owner_staff.update_roles"
    f.local.form_dict = SimpleNamespace(cmd="clinic_ui.api.owner_staff.update_roles")
    f.whitelist = lambda **options: lambda fn: fn
    monkeypatch.setitem(sys.modules, "frappe", f)
    for module in ("clinic_ui.api.patients", "clinic_ui.api.owner_staff"):
        monkeypatch.setitem(sys.modules, module, None)
        sys.modules.pop(module)
    api = importlib.import_module("clinic_ui.api.owner_staff")
    monkeypatch.setattr(api, "Gateway", lambda: value)
    assert api.update_roles(**body, csrf_token="csrf") == {"code": "VALIDATION"}
    assert f.local.response["http_status_code"] == 422
    assert events == ["savepoint", "rollback"]
    assert target["modified"] == "target-v1"
    assert [row.role for row in target["roles"]] == before


@pytest.fixture(params=["generic", "mixed-pharmacy"])
def checked_role_membership(enrolled_role_edit, request):
    if request.param == "mixed-pharmacy":
        enrolled_role_edit = request.getfixturevalue("mixed_pharmacy_edit")
    value, eligible, events, body = enrolled_role_edit
    f = value.frappe
    role = "Clinic Existing"
    eligible.append(role)
    value._site_config["clinic_ui_production_role_map"]["REC"].append(role)
    f.documents[("Role", role)] = {"name": role, "disabled": 0, "desk_access": 1}
    grant(f, "Role", "read", doc=role)
    target = f.documents[("User", body["userId"])]
    target["roles"].append(SimpleNamespace(role=role))
    catalog = value._site_config["clinic_ui_owner_assignable_roles"]["REC"]
    if request.param == "mixed-pharmacy":
        body["expectedRoles"].append("Clinic Cashier")
        body["roles"].append("Clinic Cashier")
    return value, events, body, target, catalog, role


@pytest.mark.parametrize("drift", ["newly-editable", "formerly-editable", "stale-no-op"])
def test_generic_checked_membership_rejects_catalog_drift(checked_role_membership, drift):
    value, events, body, target, catalog, role = checked_role_membership
    value.frappe.local.flags = SimpleNamespace()
    if drift != "newly-editable":
        catalog.append(role)
    options = owner_staff.role_options(value, body["userId"])
    option_reads = len(value.frappe.target_doc_reads)
    assert option_reads > 0
    expected = body["expectedRoles"]
    assert options["roles"] == sorted(expected + ([] if drift == "newly-editable" else [role]))
    assert "REC" in {row["clinicRole"] for row in options["choices"]}
    body["expectedRoles"] = options["roles"]
    assert target["modified"] == options["version"] == body["version"]
    if drift == "newly-editable":
        catalog.append(role)
    else:
        catalog.remove(role)
        # Exercise both retention of the former role and a desired set that
        # would look like a no-op against the current editable membership.
        body["roles"] = [role] if drift == "formerly-editable" else []

    assert owner_staff.update_roles(value, body, "csrf") == {"code": "STALE_VERSION"}
    post_reads = value.frappe.target_doc_reads[option_reads:]
    assert post_reads and post_reads[0].get("for_update") is True
    assert value.frappe.local.response["http_status_code"] == 409
    assert value.frappe.local.flags.clinic_ui_write_error_code == "STALE_VERSION"
    assert events == ["savepoint", "rollback"]
    assert target["modified"] == body["version"]
    assert [row.role for row in target["roles"]] == ["Clinic Cashier", role]


@pytest.mark.parametrize("noop", [False, True])
def test_generic_checked_membership_preserves_hidden_roles(checked_role_membership, noop):
    value, events, body, _, catalog, role = checked_role_membership
    catalog.append(role)
    options = owner_staff.role_options(value, body["userId"])
    assert options["roles"] == sorted(body["expectedRoles"] + [role])
    assert {"Clinic Reception", role}.issubset(row["role"] for row in options["choices"])
    body["expectedRoles"] = options["roles"]
    if noop:
        body["roles"] = options["roles"]

    result = owner_staff.update_roles(value, body, "csrf")
    assert result["beforeRoles"] == ["Clinic Cashier", role]
    assert result["afterRoles"] == ["Clinic Cashier", role if noop else "Clinic Reception"]
    assert result["version"] == ("target-v1" if noop else "target-v2")
    if noop:
        assert events == ["savepoint", "rollback"]
    else:
        assert events.count("save") == events.count("commit") == 1


def test_generic_checked_membership_rechecks_catalog_before_save(checked_role_membership, monkeypatch):
    value, events, body, target, catalog, role = checked_role_membership
    options = owner_staff.role_options(value, body["userId"])
    assert options["roles"] == body["expectedRoles"]
    assert {row["role"] for row in options["choices"]} == (
        {"Clinic Reception", "Clinic Cashier", "Stock Manager"}
        if "Clinic Cashier" in body["expectedRoles"] else {"Clinic Reception"}
    )

    def evidence(*args, **kwargs):
        assignable = value._site_config["clinic_ui_owner_assignable_roles"]
        if "PHA" in assignable:
            assignable["PHA"].append("Clinic Pharmacy Assistant")
        else:
            catalog.append(role)
        return True

    monkeypatch.setattr(staff_creation_freshness, "staff_role_edit_current", evidence)
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert events == ["savepoint", "rollback"]
    assert [row.role for row in target["roles"]] == ["Clinic Cashier", role]


@pytest.mark.parametrize("patch", [
    None, {"extra": True}, {"expectedRoles": None}, {"expectedRoles": "Clinic Reception"},
    {"expectedRoles": [False]}, {"expectedRoles": [[]]}, {"expectedRoles": [""]},
    {"expectedRoles": ["  "]}, {"expectedRoles": [" Clinic Reception"]},
    {"expectedRoles": ["Clinic\nReception"]}, {"expectedRoles": ["x" * 141]},
    {"expectedRoles": ["Clinic Reception"] * 2},
    {"expectedRoles": [f"Clinic {index}" for index in range(129)]},
    {"roles": ["Clinic Reception"] * 2},
])
def test_generic_checked_membership_rejects_malformed_payload(enrolled_role_edit, patch):
    value, _, events, body = enrolled_role_edit
    if patch is None:
        del body["expectedRoles"]
    else:
        body.update(patch)
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "VALIDATION"}
    assert value.frappe.local.response["http_status_code"] == 422
    assert not events


@pytest.mark.parametrize("scenario", ["allowed", "picker-denied", "combined-denied"])
def test_generic_role_options_trial_additions_independently(enrolled_role_edit, scenario):
    value, eligible, events, body = enrolled_role_edit
    f, target = value.frappe, body["userId"]
    accepted, alternate, rejected = "Clinic Reception", "Clinic Second", "Clinic Restricted"
    for name in (alternate, rejected):
        eligible.append(name)
        value._site_config["clinic_ui_owner_assignable_roles"]["REC"].append(name)
        value._site_config["clinic_ui_production_role_map"]["REC"].append(name)
        f.documents[("Role", name)] = {"name": name, "disabled": 0, "desk_access": 1}
        grant(f, "Role", "read", doc=name)
    before = f.has_permission
    proposals = set()

    def check(doctype, ptype="read", doc=None, **kwargs):
        if doctype == "User" and getattr(doc, "name", None) == target:
            roles = frozenset(row.role for row in doc.roles)
            proposals.add(roles)
            if rejected in roles or {accepted, alternate}.issubset(roles):
                return False
        return before(doctype, ptype, doc, **kwargs)

    f.has_permission = check
    assert owner_staff.role_options(value, target)["choices"] == [
        {"role": accepted, "label": accepted, "clinicRole": "REC", "permissionSummary": None},
        {"role": alternate, "label": alternate, "clinicRole": "REC", "permissionSummary": None},
    ]
    assert {
        frozenset(("Clinic Cashier", choice)) for choice in (accepted, alternate, rejected)
    } <= proposals
    assert [row.role for row in f.documents[("User", target)]["roles"]] == ["Clinic Cashier"]
    assert events == []

    if scenario == "allowed":
        assert owner_staff.update_roles(value, body, "csrf")["afterRoles"] == ["Clinic Cashier", accepted]
    else:
        body["roles"] = [rejected] if scenario == "picker-denied" else [accepted, alternate]
        with pytest.raises(PermissionError):
            owner_staff.update_roles(value, body, "csrf")
        assert "save" not in events and "commit" not in events


def test_named_manager_without_role_table_write_cannot_use_generic_rpc(enrolled_role_edit):
    value, _, events, body = enrolled_role_edit
    f = value.frappe
    actor = f.session.user
    f.role_rows[actor] = ["System Manager"]
    f.cached_roles[actor] = ("System Manager", "All", "Guest", "Desk User")
    value._site_config["clinic_ui_production_role_map"]["MGR"] = ["System Manager"]
    f.local.request.headers["X-Clinic-Workspace"] = "MGR"
    for row in f.meta["User"].permissions:
        row["role"] = "System Manager"
    assert owner_staff.role_options(value, body["userId"])["choices"]
    f.meta["User"].access[("write", None)] = (0,)
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert "save" not in events
    assert "commit" not in events


@pytest.mark.parametrize("restriction", ["field", "read", "protected", "revoked", "epoch"])
def test_direct_generic_roles_denied_before_save(enrolled_role_edit, restriction):
    value, _, events, body = enrolled_role_edit
    f = value.frappe
    if restriction == "field":
        f.meta["User"].access[("write", None)] = (0, 2)
    elif restriction == "read":
        f.permission_rows.remove(("User", "read", body["userId"], None))
    elif restriction == "protected":
        f.documents[("User", body["userId"])]["role_profile_name"] = "Protected"
    elif restriction == "revoked":
        f.role_rows[f.session.user] = []
    else:
        f.local.request.headers["X-Clinic-Session-Epoch"] = "stale"
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert "save" not in events
    assert "commit" not in events


@pytest.mark.parametrize("reviewed", [
    "Clinic Reception Patient Reader", "Clinic Reception Patient Creator", "Owner",
])
def test_generic_roles_cannot_offer_or_grant_a_reserved_role(enrolled_role_edit, reviewed):
    value, eligible, events, body = enrolled_role_edit
    eligible.append(reviewed)
    value._site_config["clinic_ui_owner_assignable_roles"]["REC"].append(reviewed)
    value._site_config["clinic_ui_production_role_map"]["REC"].append(reviewed)
    value.frappe.documents[("Role", reviewed)] = {"name": reviewed, "disabled": 0, "desk_access": 1}
    grant(value.frappe, "Role", "read", doc=reviewed)
    body["roles"] = [reviewed]
    if reviewed == "Owner":
        assert reviewed not in [choice["role"] for choice in owner_staff.role_options(value, body["userId"])["choices"]]
        assert owner_staff.update_roles(value, body, "csrf") == {"code": "VALIDATION"}
    else:
        # Supplement-only roles invalidate the workspace map before discovery.
        with pytest.raises(PermissionError):
            owner_staff.role_options(value, body["userId"])
        with pytest.raises(PermissionError):
            owner_staff.update_roles(value, body, "csrf")
    assert "save" not in events and "commit" not in events


@pytest.mark.parametrize("candidate, code, also", [
    ("Accounts User", "CAS", None),
    ("Front Desk Clinician", "REC", "DOC"),
])
def test_generic_roles_rejects_unsafe_catalog_entries(enrolled_role_edit, candidate, code, also):
    value, eligible, events, body = enrolled_role_edit
    f = value.frappe
    role_map = value._site_config["clinic_ui_production_role_map"]
    if candidate not in role_map.setdefault(code, []):
        role_map[code].append(candidate)
    value._site_config["clinic_ui_owner_assignable_roles"].setdefault(code, []).append(candidate)
    if also:
        # Exact duplicates already fail production parsing; a database
        # case alias must not turn a single mapped role into two.
        role_map[also] = [candidate.lower()]
    eligible.append(candidate)
    f.documents[("Role", candidate)] = {"name": candidate, "disabled": 0, "desk_access": 1}
    grant(f, "Role", "read", doc=candidate)

    options = owner_staff.role_options(value, body["userId"])
    assert [choice["role"] for choice in options["choices"]] == ["Clinic Reception"]
    body["roles"] = [candidate]
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "VALIDATION"}
    assert "save" not in events and "commit" not in events


@pytest.mark.parametrize("role,parent,flag", [
    ("Clinic Reception", "Workspace", "write"),
    ("Clinic Reception", "Module Def", "import"),
    ("Clinic Cashier", "DocType", "create"),
    ("Clinic Cashier", "Installed Application", "set_user_permissions"),
])
@pytest.mark.parametrize("source", ["snapshot", "native"])
def test_generic_role_rpcs_deny_protected_native_effects(enrolled_role_edit, role, parent, flag, source):
    value, _, events, body = enrolled_role_edit
    f = value.frappe
    row = {"role": role, "parent": parent, flag: 1}
    if source == "native":
        class NativePermission:
            def as_dict(self):
                return row

        f.meta[parent].permissions.append(NativePermission())
    else:
        existing = f.permissions.get_all_perms
        f.permissions.get_all_perms = lambda name: [row] if name == role else existing(name)
    with pytest.raises(PermissionError):
        owner_staff.role_options(value, body["userId"])
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, body, "csrf")
    assert "save" not in events and "commit" not in events


@pytest.mark.parametrize("parent", ["DocType", "Module Def", "Installed Application", "Workspace"])
def test_generic_role_rpcs_check_custom_permission_overlay_support(enrolled_role_edit, parent):
    value, _, events, body = enrolled_role_edit
    f = value.frappe
    f.db.exists = lambda doctype, filters: doctype == "Custom DocPerm" and filters == {"parent": parent}
    # Discovery's effective role rows and current cache can both miss the
    # standard grant if the overlay model is wrong.
    if parent == "Workspace":
        assert owner_staff.role_options(value, body["userId"])["choices"]
        assert owner_staff.update_roles(value, body, "csrf")["afterRoles"] == [
            "Clinic Cashier", "Clinic Reception",
        ]
    else:
        with pytest.raises(PermissionError):
            owner_staff.role_options(value, body["userId"])
        with pytest.raises(PermissionError):
            owner_staff.update_roles(value, body, "csrf")
        assert "save" not in events and "commit" not in events


def enable_user_impersonation(frappe):
    frappe.permission_types[:] = [{
        "name": "user_impersonate", "doc_type": "User", "perm_type": "impersonate", "docstatus": 0,
    }]


@pytest.mark.parametrize("flag", [0, 1, "0", None, "missing", "absent definition"])
def test_generic_roles_checks_candidate_impersonation_in_picker_and_post(enrolled_role_edit, flag):
    value, _, events, body = enrolled_role_edit
    f = value.frappe
    if flag != "absent definition":
        enable_user_impersonation(f)
    row = {"role": "Clinic Reception", "parent": "User", "permlevel": 0,
           "read": 0, "create": 0, "write": 0, "select": 0, "mask": 0, "if_owner": 0}
    if flag not in ("missing", "absent definition"):
        row["impersonate"] = flag
    f.meta["User"].permissions.append(row)
    existing = f.permissions.get_all_perms
    f.permissions.get_all_perms = lambda role: [row] if role == row["role"] else existing(role)
    if flag in (0, "absent definition"):
        assert owner_staff.role_options(value, body["userId"])["choices"]
        assert owner_staff.update_roles(value, body, "csrf")["afterRoles"] == [
            "Clinic Cashier", "Clinic Reception",
        ]
    else:
        with pytest.raises(PermissionError):
            owner_staff.role_options(value, body["userId"])
        with pytest.raises(PermissionError):
            owner_staff.update_roles(value, body, "csrf")
        assert "save" not in events and "commit" not in events


def test_generic_roles_picker_requires_effective_write_to_the_target_field(enrolled_role_edit):
    value, _, _, body = enrolled_role_edit
    meta = value.frappe.meta["User"]
    writer = next(row for row in meta.permissions if row["permlevel"] == 1)
    writer["if_owner"] = 1
    with pytest.raises(PermissionError):
        owner_staff.role_options(value, body["userId"])
    value.frappe.documents[("User", body["userId"])]["owner"] = value.frappe.session.user
    assert owner_staff.role_options(value, body["userId"])["choices"]


def test_bootstrap_role_potential_does_not_require_listing_or_target(bootstrap_role_modes, monkeypatch):
    from unittest.mock import Mock

    value, _, _ = bootstrap_role_modes
    monkeypatch.setattr(value, "staff_role_edit_target", Mock(side_effect=AssertionError))
    actions = session.bootstrap(value, workspace="REC")["staffActions"]
    assert "roles" in actions and "list" not in actions
    value.staff_role_edit_target.assert_not_called()
    value.frappe.meta["User"].access[("write", None)] = (0,)
    assert "roles" not in session.bootstrap(value, workspace="REC")["staffActions"]


@pytest.fixture
def bootstrap_role_modes(enrolled_role_edit, monkeypatch):
    from clinic_ui.runtime import owner_assignment_automation, owner_assignment_site_policy

    value, eligible, events, body = enrolled_role_edit
    for permission in ("read", "write"):
        grant(value.frappe, "Has Role", permission, parent_doctype="User")
    monkeypatch.delattr(value, "staff_role_edit_runtime_ready")
    monkeypatch.setattr(owner_assignment_site_policy, "attest_user_write", lambda *args: True)
    monkeypatch.setattr(owner_assignment_site_policy, "attest_site_policy", lambda *args: True)
    monkeypatch.setattr(owner_assignment_automation, "configured_user_automation_safe", lambda *args: True)
    catalog = {
        "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
        "CLINICAL_MASTER_MAINTAINER": ("Clinic Clinical Master Maintainer",),
    }
    eligible.extend(role for (role,) in catalog.values())
    monkeypatch.setattr(value, "owner_assignment_role_choices", lambda: dict(catalog))
    return value, events, body["userId"]


def test_bootstrap_generic_only_without_reviewed_has_role_write(bootstrap_role_modes):
    value, events, _ = bootstrap_role_modes
    value.frappe.permission_rows.remove(("Has Role", "write", None, "User"))
    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffActions"] == ["roles"]
    assert payload["staffRoleModes"] == ["generic"]
    assert not events


@pytest.mark.parametrize("generic, reviewed, modes", [
    (False, False, []),
    (True, False, ["generic"]),
    (False, True, ["reviewed"]),
    (True, True, ["generic", "reviewed"]),
    ("error", True, ["reviewed"]),
    (True, "error", ["generic"]),
])
def test_selected_bootstrap_role_modes_are_independent(
    bootstrap_role_modes, monkeypatch, generic, reviewed, modes,
):
    from unittest.mock import Mock

    from clinic_ui.runtime import owner_assignment_automation, owner_assignment_site_policy

    value, events, target = bootstrap_role_modes
    f = value.frappe
    calls = []

    def probe(name, state):
        assert "_server_messages" not in f.local.response
        calls.append(name)
        f.local.response["_server_messages"] = ["private diagnostic"]
        if state == "error":
            raise RuntimeError("unavailable readiness probe")
        return state

    automation = Mock(return_value=True)
    monkeypatch.setattr(owner_assignment_automation, "configured_user_automation_safe", automation)
    monkeypatch.setattr(owner_assignment_site_policy, "attest_user_write", lambda *args: probe("generic", generic))
    monkeypatch.setattr(owner_assignment_site_policy, "attest_site_policy", lambda *args: probe("reviewed", reviewed))
    get_doc = Mock(wraps=f.get_doc)
    monkeypatch.setattr(f, "get_doc", get_doc)

    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffActions"] == (["roles"] if modes else [])
    if modes:
        assert payload["staffRoleModes"] == modes
    else:
        assert "staffRoleModes" not in payload
    assert calls == ["generic", "reviewed"]
    if modes:
        automation.assert_called_once_with(f, f.db._conn)
    else:
        automation.assert_not_called()
    assert "_server_messages" not in f.local.response
    assert not any(call.args[:2] == ("User", target) for call in get_doc.call_args_list)
    assert events == []


@pytest.mark.parametrize("failure, calls", [
    ("unsafe", 1), ("error", 1), ("deployment drift", 0), ("automation drift", 1),
])
def test_bootstrap_shared_automation_result_is_connection_and_request_bound(
    bootstrap_role_modes, monkeypatch, failure, calls,
):
    from clinic_ui.runtime import owner_assignment_automation, owner_assignment_site_policy

    value, _, _ = bootstrap_role_modes
    f = value.frappe
    first_connection = f.db._conn
    checked_connections = []

    def automation(frappe, connection):
        checked_connections.append(connection)
        f.local.response["_server_messages"] = ["private automation diagnostic"]
        if failure == "error":
            raise RuntimeError("unavailable automation proof")
        if failure == "automation drift":
            f.db._conn = object()
        return failure != "unsafe"

    def reviewed_site(*args):
        if failure == "deployment drift":
            f.db._conn = object()
        return True

    monkeypatch.setattr(owner_assignment_automation, "configured_user_automation_safe", automation)
    monkeypatch.setattr(owner_assignment_site_policy, "attest_site_policy", reviewed_site)

    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffActions"] == []
    assert "staffRoleModes" not in payload
    assert "_server_messages" not in f.local.response
    assert checked_connections == [first_connection] * calls

    failure = None
    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffRoleModes"] == ["generic", "reviewed"]
    assert checked_connections == [first_connection] * calls + [f.db._conn]


def test_generic_role_update_rechecks_automation_after_bootstrap(bootstrap_role_modes, monkeypatch):
    from clinic_ui.runtime import owner_assignment_automation

    value, events, target = bootstrap_role_modes
    assert session.bootstrap(value, workspace="REC")["staffRoleModes"] == ["generic", "reviewed"]

    checks = []

    def unsafe(frappe, connection):
        checks.append(connection)
        return False

    monkeypatch.setattr(owner_assignment_automation, "configured_user_automation_safe", unsafe)
    with pytest.raises(PermissionError):
        owner_staff.update_roles(value, {
            "userId": target, "version": "target-v1", "expectedRoles": [], "roles": ["Clinic Reception"],
        }, "csrf")
    assert checks == [value.frappe.db._conn]
    assert events == ["rollback"]


def test_bootstrap_role_map_failure_does_not_hide_reviewed_mode(bootstrap_role_modes, monkeypatch):
    from clinic_ui.endpoints import production_read

    value, _, _ = bootstrap_role_modes
    authorize = production_read.authorize_if_selected
    response = value.frappe.local.response

    def bad_role_map(_settings):
        response["_server_messages"] = ["private role map diagnostic"]
        raise RuntimeError("unavailable role map")

    def authorize_then_fail_role_map(*args, **kwargs):
        production = authorize(*args, **kwargs)
        monkeypatch.setattr(type(production[0]), "as_role_map", bad_role_map)
        return production

    def reviewed_site_ready():
        assert "_server_messages" not in response
        return True

    monkeypatch.setattr(production_read, "authorize_if_selected", authorize_then_fail_role_map)
    monkeypatch.setattr(value, "_assignment_site_policy_ready", reviewed_site_ready)

    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffActions"] == ["roles"]
    assert payload["staffRoleModes"] == ["reviewed"]
    assert "_server_messages" not in response


def test_bootstrap_role_modes_require_selection_when_multiple_workspaces(bootstrap_role_modes):
    value, _, _ = bootstrap_role_modes
    f = value.frappe
    f.role_rows[f.session.user].append("Clinic Cashier")
    f.cached_roles[f.session.user] += ("Clinic Cashier",)
    f.local.request.headers.clear()

    payload = session.bootstrap(value)
    assert payload["eligibleWorkspaces"] == ["CAS", "REC"]
    assert payload["staffActions"] == []
    assert "staffRoleModes" not in payload
    assert session.bootstrap(value, workspace="REC")["staffRoleModes"] == ["generic", "reviewed"]


@pytest.mark.parametrize("session_state", ["unknown", "guest"])
def test_bootstrap_role_modes_do_not_leak_to_anonymous_sessions(bootstrap_role_modes, session_state):
    value, _, _ = bootstrap_role_modes
    if session_state == "unknown":
        value.frappe.local.session = None
    else:
        value.frappe.session.user = "Guest"

    assert session.bootstrap(value, workspace="REC") == {"code": "AUTH_EXPIRED"}
    assert value.frappe.local.response["http_status_code"] == 401


def test_bootstrap_role_modes_not_emitted_in_legacy_lane(bootstrap_role_modes, monkeypatch):
    value, _, _ = bootstrap_role_modes
    monkeypatch.delenv("CLINIC_UI_PRODUCTION_MARKER_PATH", raising=False)
    value._site_config.update({
        "clinic_ui_production_read_enabled": False,
        "clinic_ui_enabled": True,
        "clinic_ui_synthetic_site": value.site,
        "clinic_ui_epoch_secret": SECRET,
        "clinic_ui_role_map": {"REC": ["Custom Staff Clerk"]},
        "clinic_ui_synthetic_patients": [],
    })

    payload = session.bootstrap(value, workspace="REC")
    assert "staffRoleModes" not in payload


def test_bootstrap_reviewed_potential_without_generic_role_options(enrolled_role_edit, monkeypatch):
    value, eligible, _, _ = enrolled_role_edit
    f = value.frappe
    value._site_config["clinic_ui_owner_role_edit_enabled"] = False
    for permission in ("read", "write"):
        grant(f, "Has Role", permission, parent_doctype="User")
    monkeypatch.setattr(value, "_assignment_site_policy_ready", lambda: True)
    monkeypatch.setattr(value, "_assignment_user_automation_safe", lambda: True)
    catalog = {
        "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
    }
    monkeypatch.setattr(value, "owner_assignment_role_choices", lambda: dict(catalog))
    eligible.append("Clinic Reception Patient Reader")
    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffActions"] == []
    assert "staffRoleModes" not in payload
    catalog["CLINICAL_MASTER_MAINTAINER"] = ("Clinic Clinical Master Maintainer",)
    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffActions"] == []
    assert "staffRoleModes" not in payload
    eligible.append("Clinic Clinical Master Maintainer")
    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffActions"] == ["roles"]
    assert payload["staffRoleModes"] == ["reviewed"]


@pytest.mark.parametrize("failure", [
    None, "cookie", "epoch", "workspace", "csrf", "named actor without field",
    "target read", "target write", "revoked",
])
def test_reviewed_preview_checks_strict_scope_and_native_target(enrolled_role_edit, monkeypatch, failure):
    from unittest.mock import Mock

    value, _, _, body = enrolled_role_edit
    f = value.frappe
    for permission in ("read", "write"):
        grant(f, "Has Role", permission, parent_doctype="User")
    issue = Mock(return_value="a" * 64)
    monkeypatch.setattr(value, "owner_role_assignment_receipt_issue", issue)
    monkeypatch.setattr(value, "owner_assignment_role_choices", lambda: {
        "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
    })
    csrf = "csrf"
    if failure == "cookie":
        f.local.request.cookies["sid"] = "split-session"
    elif failure == "epoch":
        f.local.request.headers["X-Clinic-Session-Epoch"] = "stale"
    elif failure == "workspace":
        f.local.request.headers.pop("X-Clinic-Workspace")
    elif failure == "csrf":
        csrf = "wrong"
    elif failure == "named actor without field":
        actor = f.session.user
        f.role_rows[actor] = ["System Manager"]
        f.cached_roles[actor] = ("System Manager", "All", "Guest", "Desk User")
        value._site_config["clinic_ui_production_role_map"]["MGR"] = ["System Manager"]
        f.local.request.headers["X-Clinic-Workspace"] = "MGR"
        for row in f.meta["User"].permissions:
            row["role"] = "System Manager"
        f.meta["User"].access[("write", None)] = (0,)
    elif failure in ("target read", "target write"):
        f.permission_rows.remove(("User", failure.split()[1], body["userId"], None))
    elif failure == "revoked":
        f.role_rows[f.session.user] = []

    if failure is None:
        result = owner_staff.role_assignment_options(value, {"user_id": body["userId"]}, csrf)
        assert result["reviewId"] == "a" * 64
        issue.assert_called_once()
    else:
        with pytest.raises(PermissionError):
            owner_staff.role_assignment_options(value, {"user_id": body["userId"]}, csrf)
        issue.assert_not_called()


@pytest.fixture
def reviewed_roles_rpc(enrolled_role_edit, monkeypatch):
    from datetime import datetime

    from .test_owner_assignment_gateway import MemoryStore

    value, eligible, events, body = enrolled_role_edit
    f = value.frappe
    for permission in ("read", "write"):
        grant(f, "Has Role", permission, parent_doctype="User")
    f.documents[("User", body["userId"])]["roles"] = [SimpleNamespace(role="Neutral Clerk")]
    f.documents[("Role", "Neutral Clerk")] = {"name": "Neutral Clerk", "disabled": 0, "desk_access": 1}
    grant(f, "Role", "read", doc="Neutral Clerk")
    catalog = {
        "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
        "CLINICAL_MASTER_MAINTAINER": ("Clinic Clinical Master Maintainer",),
    }
    catalog_roles = tuple(role for bundle in catalog.values() for role in bundle)
    eligible.extend(catalog_roles)
    store = MemoryStore()
    store.now = datetime(2026, 12, 9, 9, 1, 0)
    monkeypatch.setattr(value, "_assignment_now", lambda: store.now)
    monkeypatch.setattr(value, "_assignment_ready", lambda: store)
    monkeypatch.setattr(value, "_assignment_user_automation_safe", lambda: True)
    monkeypatch.setattr(value, "owner_assignment_role_choices", lambda: dict(catalog))
    actor = f.session.user
    native_user_grants = f.meta["User"].permissions
    writer = f.db._conn = CurrentStaffEvidence(f)
    f.meta["User"].permissions = native_user_grants
    writer.standard["User"] = [dict(row) for row in native_user_grants]
    for name, desk in (("Neutral Clerk", 1), *((role, 0) for role in catalog_roles)):
        doc = f.documents.setdefault(("Role", name), {"name": name, "disabled": 0, "desk_access": desk})
        doc.update(owner="Administrator", is_custom=1, restrict_to_domain=None)
        writer.role_docs[name] = dict(doc)
        grant(f, "Role", "read", doc=name)
    f.cached_roles[body["userId"]] = ("Neutral Clerk", "All", "Guest", "Desk User")
    f.local.role_permissions = {}
    f.permissions.get_role_permissions = lambda *args, **kwargs: {"read": 1, "write": 1}
    f.permissions.get_user_permissions = lambda user: {}
    monkeypatch.setattr(staff_creation_freshness, "_company_scope_current", lambda *args: True)
    monkeypatch.setattr(value, "_owner_assignment_native_link_snapshot_safe", lambda target: True)
    monkeypatch.setattr(owner_assignment_freshness, "_locked_native_role_fields_match", lambda cursor: True)
    locked_roles = {
        name: dict(f.documents[("Role", name)])
        for name in (f.role_rows[actor][0], "Neutral Clerk", *catalog_roles)
    }

    def lock_facts(*args, **kwargs):
        return {
            "database_facts_match": True, "target_roles": ("Neutral Clerk",),
            "actor": actor, "target": body["userId"], "actor_roles": tuple(f.role_rows[actor]),
            "role_rows": locked_roles,
            "catalog": catalog,
            "permission_rows": (
                tuple({**row, "parenttype": "DocType", "parentfield": "permissions"}
                      for rows in writer.standard.values() for row in rows),
                tuple(row for rows in writer.custom.values() for row in rows),
            ),
            "user_permissions": tuple(writer.standard["User"]),
        }

    monkeypatch.setattr(owner_assignment_freshness, "lock_assignment_database_facts", lock_facts)
    monkeypatch.setattr(owner_assignment_freshness, "lock_assignment_native_policy_facts", lambda *args, **kwargs: {
        "employee_linked": False, "portal_linked": False, "role_fields_match": True,
        "custom_permission_types": (), "user_permission_rules": writer.user_permission_current,
    })

    def use_rpc(name, method="POST"):
        command = f"clinic_ui.api.owner_staff.{name}"
        f.local.request.method = method
        f.local.request.path = f"/api/method/{command}"
        f.local.form_dict = SimpleNamespace(cmd=command)

    return value, store, events, body["userId"], use_rpc


@pytest.mark.parametrize("parent, source", [
    ("Workspace", "native"), ("Dock", "native"), ("Custom HTML Block", "native"),
    ("Workspace", "aggregate"), ("User", "native read"),
    ("Module Def", "unsupported overlay"), ("Installed Application", "unsupported overlay"),
])
def test_reviewed_preview_refuses_target_effects_missing_from_aggregate(reviewed_roles_rpc, parent, source):
    value, store, events, target, use_rpc = reviewed_roles_rpc
    f = value.frappe
    if source == "native":
        f.meta[parent].permissions = [{"role": "Neutral Clerk", "write": 1}]
    elif source == "native read":
        f.meta[parent].permissions.append({"role": "Neutral Clerk", "read": 1})
    elif source == "aggregate":
        f.permissions.get_all_perms = lambda role: [{"parent": parent, "role": role, "write": 1}]
    else:
        f.db.exists = lambda doctype, filters: doctype == "Custom DocPerm" and filters["parent"] == parent
    use_rpc("role_assignment_options")
    with pytest.raises(PermissionError):
        owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")
    assert store.writes == 0 and events == []


@pytest.mark.parametrize("route", ["confirm_role_assignment", "close_unused_role_assignment", "reconcile_role_assignment"])
def test_reviewed_rpc_does_not_use_protected_target_receipt(reviewed_roles_rpc, route):
    from datetime import timedelta

    value, store, events, target, use_rpc = reviewed_roles_rpc
    use_rpc("role_assignment_options")
    preview = owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")
    review = preview["reviewId"]
    store.now += timedelta(hours=1) if route != "confirm_role_assignment" else timedelta()
    if route == "reconcile_role_assignment":
        assert store.close_unused_review(site=value.site, actor=value.frappe.session.user, review_id=review)
    writes = store.writes
    value.frappe.meta["Workspace"].permissions = [{"role": "Neutral Clerk", "write": 1}]
    if route == "confirm_role_assignment":
        use_rpc(route)
        result = owner_staff.confirm_role_assignment(value, {
            "reviewId": review, "userId": target, "version": preview["version"],
            "additions": ["REC_PATIENT_READER"],
        }, "csrf")
        assert result == {"code": "STALE_REVIEW"}
    elif route == "close_unused_role_assignment":
        use_rpc(route)
        assert owner_staff.close_unused_role_assignment(value, {"reviewId": review}, "csrf")["status"] == "unknown"
    else:
        use_rpc(route, "GET")
        assert owner_staff.reconcile_role_assignment(value, review) == {"status": "unknown"}
    assert store.writes == writes and store.claims == 0 and events == []


@pytest.mark.parametrize("drift", [
    "locked standard", "locked exempt overlay", "locked overlay shape", "ordinary override",
    "locked User read", "valid User overlay",
])
def test_reviewed_confirm_corroborates_locked_target_effects(reviewed_roles_rpc, monkeypatch, drift):
    value, store, events, target, use_rpc = reviewed_roles_rpc
    f = value.frappe
    use_rpc("role_assignment_options")
    preview = owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")
    parent = ("User" if drift in ("locked User read", "valid User overlay") else
              "Module Def" if drift == "locked exempt overlay" else "Workspace")
    admin_row = {
        "parent": parent, "parenttype": "DocType", "parentfield": "permissions",
        **dict.fromkeys(staff_creation_freshness.STAFF_ADMIN_RIGHTS, 0),
        "role": "Neutral Clerk", "write": 1,
    }
    if parent == "User":
        admin_row.update(write=0, read=1)
    custom = () if drift in ("locked standard", "locked User read") else (
        {"parent": parent, "role": "Separate Clerk", "read": 1},
    )
    if drift == "locked overlay shape":
        f.db._conn.doctype_tables[parent] = 1
    writer = f.db._conn
    if drift == "valid User overlay":
        custom = tuple(dict(row) for row in writer.standard["User"])
    writer.standard.setdefault(parent, []).append(admin_row)
    # Actor privilege over protected targets is not a target role effect.
    writer.standard["Dock"] = [{**admin_row, "parent": "Dock", "role": "Custom Staff Clerk"}]
    writer.custom[parent] = custom
    use_rpc("confirm_role_assignment")
    result = owner_staff.confirm_role_assignment(value, {
        "reviewId": preview["reviewId"], "userId": target, "version": preview["version"],
        "additions": ["REC_PATIENT_READER"],
    }, "csrf")
    if drift in ("ordinary override", "valid User overlay"):
        assert result["afterRoles"] == ["Clinic Reception Patient Reader", "Neutral Clerk"]
        assert store.claims == 1 and events.count("save") == 1
    else:
        assert result == {"code": "STALE_REVIEW"}
        assert store.writes == 1 and store.claims == 0
        assert not {"save", "commit"}.intersection(events)


def test_reviewed_confirmation_rechecks_automation_after_bootstrap(reviewed_roles_rpc, monkeypatch):
    value, store, events, target, use_rpc = reviewed_roles_rpc
    monkeypatch.setattr(value, "_assignment_site_policy_ready", lambda: True)
    assert "reviewed" in session.bootstrap(value, workspace="REC")["staffRoleModes"]
    use_rpc("role_assignment_options")
    preview = owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")

    monkeypatch.setattr(value, "_assignment_user_automation_safe", lambda: False)
    use_rpc("confirm_role_assignment")
    result = owner_staff.confirm_role_assignment(value, {
        "reviewId": preview["reviewId"], "userId": target, "version": preview["version"],
        "additions": ["REC_PATIENT_READER"],
    }, "csrf")
    assert result == {"code": "UNAVAILABLE"}
    assert store.writes == 1 and store.claims == 0
    assert not {"save", "commit"}.intersection(events)


@pytest.mark.parametrize("drift", [
    "Company ACL", "Role ACL", "candidate share", "target share", "Company share",
    "Role owner", "Role domain", "active domain", "matching scoped rule",
    "revoked scoped rule", "stale scoped cache",
])
def test_reviewed_confirm_fences_company_role_and_scoped_rules(reviewed_roles_rpc, monkeypatch, drift):
    value, store, events, target, use_rpc = reviewed_roles_rpc
    f = value.frappe
    writer = f.db._conn
    use_rpc("role_assignment_options")
    preview = owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")
    role = "Clinic Reception Patient Reader"
    locked = owner_assignment_freshness.lock_assignment_database_facts

    def at_lock(*args, **kwargs):
        if drift in ("Company ACL", "Role ACL"):
            writer.standard[drift.split()[0]][0]["read"] = 0
        facts = locked(*args, **kwargs)
        if drift == "Role owner":
            facts["role_rows"][role]["owner"] = "other@example.test"
        if drift in ("Role domain", "active domain"):
            facts["role_rows"][role]["restrict_to_domain"] = "Practice"
            f.get_active_domains = lambda: ["", "Practice"]
            writer.domains = [{"parent": "Domain Settings", "domain": "Practice"}]
            if drift == "active domain":
                f.documents[("Role", role)]["restrict_to_domain"] = "Practice"
                writer.domains.clear()
        return facts

    monkeypatch.setattr(owner_assignment_freshness, "lock_assignment_database_facts", at_lock)
    if drift.endswith("share"):
        scope = {"candidate share": ("Role", role), "target share": ("Role", "Neutral Clerk"),
                 "Company share": ("Company", "Clinic")}[drift]
        writer.share_snapshot[scope] = [{
            "name": "effective-share", "user": f.session.user, "is_actor": 1, "everyone": 0,
            "read": 1, "write": 0, "share": 0, "submit": 0,
        }]
    if "scoped" in drift:
        rule = {"name": "scoped-company", "allow": "Company", "for_value": "Clinic",
                "applicable_for": "Company", "is_default": 0, "hide_descendants": 1}
        writer.user_permission_snapshot = [rule]
        writer.user_permission_current = [] if drift == "revoked scoped rule" else [rule]
        if drift != "stale scoped cache":
            f.permissions.get_user_permissions = lambda actor: {
                "Company": [{"doc": "Clinic", "applicable_for": "Company", "hide_descendants": 1}],
            }
    use_rpc("confirm_role_assignment")
    result = owner_staff.confirm_role_assignment(value, {
        "reviewId": preview["reviewId"], "userId": target, "version": preview["version"],
        "additions": ["REC_PATIENT_READER"],
    }, "csrf")
    if drift == "matching scoped rule":
        assert result["status"] == "applied"
        assert store.claims == 1 and events.count("save") == 1
    else:
        assert result in ({"code": "STALE_REVIEW"}, {"code": "UNAVAILABLE"})
        assert store.writes == 1 and store.claims == 0
        assert not {"save", "commit"}.intersection(events)


@pytest.mark.parametrize("route", [
    "issue", "close", "close with later target version", "issue with new global rule",
    "close with new User rule",
])
def test_reviewed_receipt_mutation_checks_current_actor_after_wait(reviewed_roles_rpc, monkeypatch, route):
    from datetime import timedelta

    value, store, events, target, use_rpc = reviewed_roles_rpc
    f = value.frappe
    actor, writer = f.session.user, f.db._conn
    if route == "close with later target version":
        rule = {"allow": "Company", "for_value": "Clinic", "applicable_for": "Company",
                "is_default": 0, "hide_descendants": 1}
        writer.user_permission_snapshot = writer.user_permission_current = [rule]
        f.permissions.get_user_permissions = lambda actor: {
            "Company": [{"doc": "Clinic", "applicable_for": "Company", "hide_descendants": 1}],
        }
    use_rpc("role_assignment_options")
    if route.startswith("issue"):
        ready = value._assignment_ready

        def revoke_before_issue():
            if route == "issue":
                writer.grants[actor] = []
            else:
                writer.user_permission_current = [{
                    "allow": "Independent DocType", "for_value": "Unrelated", "applicable_for": None,
                    "is_default": 0, "hide_descendants": 1,
                }]
            return ready()

        monkeypatch.setattr(value, "_assignment_ready", revoke_before_issue)
        with pytest.raises(PermissionError):
            owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")
        assert store.writes == 0 and events == []
        return
    preview = owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")
    store.now += timedelta(hours=1)
    lock = store.lock_review

    def revoke_after_wait(**kwargs):
        review = lock(**kwargs)
        if route == "close":
            writer.grants[actor] = []
        else:
            writer.user_permission_current = [{
                "allow": "Independent DocType", "for_value": "Unrelated", "applicable_for": "User",
                "is_default": 0, "hide_descendants": 1,
            }]
        return review

    if route != "close with later target version":
        monkeypatch.setattr(store, "lock_review", revoke_after_wait)
    else:
        f.documents[("User", target)]["modified"] = "later-v2"
    use_rpc("close_unused_role_assignment")
    result = owner_staff.close_unused_role_assignment(value, {"reviewId": preview["reviewId"]}, "csrf")
    if route != "close with later target version":
        assert result["status"] == "unknown"
        assert store.writes == 1 and store.claims == 0 and events == []
    else:
        assert result["status"] == "not_applied" and store.writes == 2 and events == []


@pytest.mark.parametrize("restriction", [None, "current only", "same object"])
def test_reviewed_native_proposal_checks_exact_roles_on_independent_doc(reviewed_roles_rpc, restriction):
    value, _, events, target, _ = reviewed_roles_rpc
    f = value.frappe
    role = "Clinic Reception Patient Reader"
    current, roles = value.owner_assignment_target(target, f.session.user, {})
    native = f.has_permission
    checked = []

    def can_read_write(doctype, ptype="read", doc=None, **kwargs):
        if doctype == "User" and getattr(doc, "name", None) == target:
            checked.append((ptype, tuple(row.role for row in doc.roles)))
            if restriction == "current only" and role in checked[-1][1]:
                return False
        return native(doctype, ptype, doc, **kwargs)

    f.has_permission = can_read_write
    assert value._staff_role_proposal_allowed(current, f.session.user)
    checked.clear()
    if restriction == "same object":
        f.get_doc = lambda *args, **kwargs: current
    assert value.owner_assignment_proposal_allowed(current, f.session.user, {role}) is (restriction is None)
    assert [row.role for row in current.roles] == roles == ["Neutral Clerk"]
    if restriction != "same object":
        assert checked[0] == ("read", ("Neutral Clerk", role))
    else:
        assert checked == []
    assert events == []


@pytest.mark.parametrize("route, drift", [
    ("issue", "catalog revoked"), ("issue", "target revoked"),
    ("issue", "stable"), ("close", "catalog revoked"), ("close", "target revoked"),
    ("close", "target owner drift"), ("close", "stable"),
    ("close", "changed target stable"), ("close", "changed target revoked"),
])
def test_reviewed_receipt_checks_current_role_owners_and_shares(reviewed_roles_rpc, monkeypatch, route, drift):
    from datetime import timedelta

    value, store, events, target, use_rpc = reviewed_roles_rpc
    f = value.frappe
    writer = f.db._conn
    role = {
        "catalog revoked": "Clinic Clinical Master Maintainer",
        "changed target stable": "Changed Clerk", "changed target revoked": "Changed Clerk",
    }.get(drift, "Neutral Clerk")
    scope = ("Role", role)
    share = {"name": "role-share", "user": f.session.user, "is_actor": 1, "everyone": 0,
             "read": 1, "write": 0, "share": 0, "submit": 0}
    writer.share_snapshot[scope] = writer.share_current[scope] = [share]
    grant(f, "Role", "read", doc=role)
    if role == "Changed Clerk":
        f.documents[scope] = dict(f.documents[("Role", "Neutral Clerk")], name=role)
        writer.role_docs[role] = dict(f.documents[scope])

    def drift_now():
        if role == "Changed Clerk":
            f.documents[("User", target)].update(
                roles=[SimpleNamespace(role=role)], modified="changed-version",
            )
        if drift.endswith("revoked"):
            writer.share_current[scope] = []
        elif drift.endswith("owner drift"):
            writer.role_docs[role] = dict(f.documents[scope], owner="new-owner@example.test")

    use_rpc("role_assignment_options")
    if route == "issue":
        ready = value._assignment_ready

        def after_wait():
            drift_now()
            return ready()

        monkeypatch.setattr(value, "_assignment_ready", after_wait)
        if drift == "stable":
            assert owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")["reviewId"]
            assert store.writes == 1
        else:
            with pytest.raises(PermissionError):
                owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")
            assert store.writes == 0
    else:
        review_id = owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")["reviewId"]
        store.now += timedelta(hours=1)
        lock = store.lock_review

        def after_lock(**kwargs):
            review = lock(**kwargs)
            drift_now()
            return review

        monkeypatch.setattr(store, "lock_review", after_lock)
        use_rpc("close_unused_role_assignment")
        result = owner_staff.close_unused_role_assignment(value, {"reviewId": review_id}, "csrf")
        assert result["status"] == ("not_applied" if drift.endswith("stable") else "unknown")
        assert store.writes == (2 if drift.endswith("stable") else 1)
    assert store.claims == 0 and events == []


@pytest.mark.parametrize("restriction", ["global cache", "User cache", "global row", "User row",
                                         "scoped", "malformed cache", "malformed cache key"])
def test_reviewed_discovery_and_rpc_share_actor_rule_veto(reviewed_roles_rpc, monkeypatch, restriction):
    value, store, _, target, use_rpc = reviewed_roles_rpc
    f = value.frappe
    value._site_config["clinic_ui_owner_role_edit_enabled"] = False
    actor = f.session.user
    catalog = {
        "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
        "CLINICAL_MASTER_MAINTAINER": ("Clinic Clinical Master Maintainer",),
    }
    monkeypatch.setattr(value, "owner_assignment_role_choices", lambda: catalog)
    monkeypatch.setattr(value, "_assignment_site_policy_ready", lambda: True)
    monkeypatch.setattr("clinic_ui.runtime.owner_assignment_gateway.eligible_role", lambda role: True)
    applicable = None if restriction.startswith("global") else "User"
    cache = {"Role": [{"doc": "Neutral Clerk", "applicable_for": applicable}]}
    if restriction == "scoped":
        cache["Role"][0]["applicable_for"] = "Role"
    if restriction == "malformed cache":
        cache["Role"] = "unknown"
    if restriction == "malformed cache key":
        cache = {None: [{"doc": "Neutral Clerk", "applicable_for": "Role"}]}
    if restriction.endswith("row"):
        original = f.db.get_all
        f.db.get_all = lambda doctype, **kwargs: (
            [{"applicable_for": applicable}] if doctype == "User Permission" else original(doctype, **kwargs)
        )
        cache = {}
    f.permissions.get_user_permissions = lambda user: cache
    use_rpc("list_staff", "GET")
    role_map = value._site_config["clinic_ui_production_role_map"]
    expected = restriction == "scoped"
    assert value.owner_role_assignment_directory_capable(actor, "REC", role_map) is expected
    assert ("roles" in session.bootstrap(value, workspace="REC")["staffActions"]) is expected
    if not expected:
        use_rpc("role_assignment_options")
        with pytest.raises(PermissionError):
            owner_staff.role_assignment_options(value, {"user_id": target}, "csrf")
        assert store.writes == 0


@pytest.mark.parametrize("drift", [
    "duplicate", "unrelated role", "user type", "actor", "connection", "unrelated field",
    "user_image", "banner_image", "role_profile_name",
])
def test_generic_roles_rolls_back_readback_drift_before_commit(enrolled_role_edit, drift, monkeypatch):
    value, _, events, body = enrolled_role_edit
    readback = value.owner_role_readback

    def drifted(user):
        doc, roles = readback(user)
        if drift == "duplicate":
            roles = roles + [roles[0]]
        elif drift == "unrelated role":
            roles = roles + ["Unexpected"]
        elif drift == "user type":
            doc.user_type = "Website User"
        elif drift == "actor":
            value.frappe.session.sid = "switched"
        elif drift == "unrelated field":
            doc.full_name = "Unexpected"
        elif drift in ("user_image", "banner_image", "role_profile_name"):
            setattr(doc, drift, "Unexpected")
        else:
            value.frappe.db._conn = object()
        return doc, roles

    monkeypatch.setattr(value, "owner_role_readback", drifted)
    assert owner_staff.update_roles(value, body, "csrf") == {"code": "WRITE_UNCERTAIN"}
    assert events.count("save") == events.count("rollback") == 1
    assert "commit" not in events


@pytest.mark.parametrize("drift", ["version", "authority", "catalog", "config", "writer", "target"])
def test_generic_roles_rechecks_current_evidence_before_save(enrolled_role_edit, drift, monkeypatch):
    value, eligible, events, body = enrolled_role_edit
    def evidence(*args, **kwargs):
        if drift == "authority":
            value.frappe.meta["User"].access[("write", None)] = (0,)
        if drift == "catalog":
            eligible.remove("Clinic Reception")
        if drift == "config":
            monkeypatch.setattr(value, "refresh_site_config", lambda: value._site_config.update({
                "clinic_ui_owner_role_edit_enabled": False,
            }))
        if drift == "writer":
            value.frappe.db._conn = object()
        if drift == "target":
            value.frappe.documents[("User", body["userId"])]["modified"] = "target-v3"
        return True

    monkeypatch.setattr(staff_creation_freshness, "staff_role_edit_current", evidence)
    if drift == "version":
        body["version"] = "old"
        assert owner_staff.update_roles(value, body, "csrf") == {"code": "STALE_VERSION"}
    else:
        with pytest.raises(PermissionError):
            owner_staff.update_roles(value, body, "csrf")
    assert events[-1:] == ["rollback"]
    assert "save" not in events and "commit" not in events


@pytest.mark.parametrize("drift", [
    None, "actor", "acl", "target role", "target version", "role", "active domain", "current domain",
    "company restriction", "unrelated restriction", "unrelated doctype", "denied target",
    "stale restriction cache", "stale rebuilt cache",
    "revoked restriction", "proposed role denied", "stale computed child link",
    "locked impersonation override", "locked impersonation zero", "locked impersonation missing",
    "locked impersonation malformed", "locked impersonation definition drift",
    "candidate workspace drift", "observed admin drift", "standard masked by override",
    "valid role share", "revoked candidate share", "revoked observed share", "role owner drift",
    "native candidate workspace", "native observed user",
    "exempt doctype overlay", "exempt module overlay", "exempt table overlay",
    "stale table shape", "system manager", "system manager locked removal", "system manager impersonate",
    "maintainer complete overlay", "maintainer locked extra right", "maintainer locked extra parent",
    "accounting complete overlay", "accounting locked extra parent",
    "maintainer locked overlay shape", "maintainer locked actor revoked",
])
def test_generic_roles_writer_corroborates_current_acl_actor_and_target(enrolled_role_edit, drift, monkeypatch):
    value, eligible, events, body = enrolled_role_edit
    f, target = value.frappe, body["userId"]
    actor = f.session.user
    writer = CurrentStaffEvidence(f)
    writer.standard["User"][0].update(create=0, write=1)
    f.meta["User"].permissions[0].update(create=0, write=1)
    row = f.documents[("User", target)]
    writer.accounts[target] = {field: row[field] for field in (
        "name", "email", "enabled", "user_type", "owner", "modified",
    )}
    writer.grants[target] = [{"parent": target, "parenttype": "User",
                              "parentfield": "roles", "role": "Clinic Cashier"}]
    f.local.role_permissions = {}
    f.meta["Role"].fields["computed"] = ("Computed Table", "Role Scope")
    f.meta["Role Scope"] = Meta({"location": ("Link", "Clinic Location")}, {})
    f.meta["User"].fields["company"] = ("Link", "Company")
    row["company"] = "Clinic"
    actor_cache = {}
    f.cache = SimpleNamespace(hget=lambda key, user: None if drift == "stale rebuilt cache" else actor_cache)
    f.permissions.get_user_permissions = lambda actor: actor_cache
    f.db._conn = writer
    checked_role_sets = []
    original_permission = f.has_permission

    def native_permission(doctype, ptype="read", doc=None, **kwargs):
        if doctype == "User" and getattr(doc, "name", None) == target:
            role_names = {row.role for row in doc.roles}
            checked_role_sets.append(role_names)
            links = {"User": {doc.name}, "Role": role_names, "Company": {doc.company}}
            for allow, values in links.items():
                allowed = {entry["doc"] for entry in actor_cache.get(allow, [])
                           if entry["applicable_for"] in (None, "", "User")}
                if allowed and not values.issubset(allowed):
                    return False
        return original_permission(doctype, ptype, doc, **kwargs)

    f.has_permission = native_permission
    restrictions = {
        "company restriction": ("Company", "Clinic", None),
        "unrelated restriction": ("Role", "Other", "Some Other DocType"),
        "unrelated doctype": ("Unknown Independent DocType", "Other", None),
        "denied target": ("User", "other@example.test", None),
        "stale restriction cache": ("Company", "Clinic", None),
        "stale rebuilt cache": ("Company", "Clinic", None),
        "revoked restriction": ("Company", "Clinic", None),
        "proposed role denied": ("Role", "Clinic Cashier", "User"),
        "stale computed child link": ("Clinic Location", "Clinic", "Role"),
    }
    if drift in restrictions:
        allow, document, applicable = restrictions[drift]
        fields = {"applicable_for": applicable, "is_default": 0, "hide_descendants": 1}
        rule = {"name": "permission", "allow": allow, "for_value": document, **fields}
        writer.user_permission_snapshot = [rule]
        writer.user_permission_current = [] if drift == "revoked restriction" else [rule]
        actor_cache[allow] = [{"doc": "Different" if drift == "stale computed child link" else document, **fields}]
        if drift in ("stale restriction cache", "stale rebuilt cache"):
            # Native framework-shaped checks still authorize this cached list;
            # evidence must deny a mismatched effective cached rule.
            actor_cache[allow].append({"doc": "Different", **fields})
    monkeypatch.setattr(staff_creation_freshness, "staff_role_edit_current", staff_role_edit_current)
    monkeypatch.setattr(staff_creation_freshness, "_company_scope_current", lambda *args: True)
    monkeypatch.setattr(value, "_owner_assignment_native_link_snapshot_safe", lambda target: True)
    monkeypatch.setattr(owner_assignment_freshness, "lock_assignment_native_policy_facts",
                        lambda *args, **kwargs: {
                            "role_fields_match": True, "employee_linked": False, "portal_linked": False,
                            "user_permission_rules": writer.user_permission_current,
                            "custom_permission_types": tuple(
                                (row["name"], row["doc_type"], row["perm_type"], row["docstatus"])
                                for row in writer.permission_types
                            ),
                        })
    if drift and drift.startswith(("system manager", "maintainer", "accounting")):
        direct = enable_staff_system_manager(value, eligible)
        writer.role_docs["Purchase User"] = dict(f.documents[("Role", "Purchase User")])
        for role in direct:
            writer.role_docs[role] = dict(f.documents[("Role", role)])
            if not (role == "System Manager" and drift in (
                "system manager locked removal", "maintainer locked actor revoked",
            )):
                writer.grants[actor].append({
                    "parent": actor, "parenttype": "User", "parentfield": "roles", "role": role,
                })
        manager_acl = {**writer.standard["User"][0], "role": "System Manager"}
        if drift == "system manager impersonate":
            enable_user_impersonation(f)
            writer.permission_types = list(f.permission_types)
            manager_acl["impersonate"] = 1
        writer.standard["User"].append(manager_acl)
        f.meta["User"].permissions.append(dict(manager_acl))
        if drift.startswith("accounting"):
            native_rows = install_accounting_catalog(value, eligible)
            row["roles"].append(SimpleNamespace(role="Item Manager"))
            writer.grants[target].append({
                "parent": target, "parenttype": "User", "parentfield": "roles", "role": "Item Manager",
            })
            writer.role_docs[ACCOUNTING_SETUP] = dict(f.documents[("Role", ACCOUNTING_SETUP)])
            for permission in native_rows:
                parent = permission["parent"]
                writer.doctype_tables[parent] = 0
                if parent == "Bank Account":
                    writer.custom[parent] = [dict(permission)]
                else:
                    writer.standard.setdefault(parent, []).append({
                        **permission, "parenttype": "DocType", "parentfield": "permissions",
                    })
            if drift == "accounting locked extra parent":
                writer.custom["Patient"] = [{"parent": "Patient", "role": ACCOUNTING_SETUP, "read": 1}]
            body.update(expectedRoles=["Item Manager"], roles=["Item Manager"],
                        accountingSetup={"expected": False, "desired": True})
        elif drift.startswith("maintainer"):
            native_rows = install_maintainer_catalog(value, eligible)
            add_generic_rec_role(value, eligible, HEALTHCARE_ADMIN)
            row["roles"].extend(SimpleNamespace(role=role) for role in ("Item Manager", "System Manager"))
            writer.grants[target].extend({
                "parent": target, "parenttype": "User", "parentfield": "roles", "role": role,
            } for role in ("Item Manager", "System Manager"))
            for role in (HEALTHCARE_ADMIN, MAINTAINER):
                writer.role_docs[role] = dict(f.documents[("Role", role)])
            for permission in native_rows:
                parent = permission["parent"]
                writer.doctype_tables[parent] = 0
                writer.standard[parent] = [
                    {**permission, "delete": 1, "parenttype": "DocType", "parentfield": "permissions"},
                ]
                writer.custom[parent] = [dict(permission), {
                    "parent": parent, "role": "Separate Clerk", "permlevel": 0, "if_owner": 0, "read": 1,
                }]
            if drift == "maintainer locked extra right":
                writer.custom["Medical Department"][0]["create"] = 1
            elif drift == "maintainer locked extra parent":
                writer.custom["Patient"] = [{"parent": "Patient", "role": MAINTAINER, "read": 1}]
            elif drift == "maintainer locked overlay shape":
                writer.doctype_tables["Medical Department"] = 1
            assert owner_staff.role_options(value, target)["clinicalMasterMaintainer"] == {"assigned": False}
            body.update(expectedRoles=["Item Manager"], roles=["Item Manager", HEALTHCARE_ADMIN],
                        clinicalMasterMaintainer={"expected": False, "desired": True})
        else:
            body.update(roles=[], systemManager={"expected": False, "desired": True})
    elif drift in ("native candidate workspace", "native observed user"):
        parent, role = (
            ("Workspace", "Clinic Reception") if drift == "native candidate workspace" else ("User", "Clinic Cashier")
        )
        # The snapshot/native permission check before the writer can still
        # pass; the locked guard must independently check the later native view.
        original_guard = staff_creation_freshness.staff_role_edit_current
        def drift_before_writer(*args, **kwargs):
            f.meta[parent].permissions.append({
                "parent": parent, "role": role, "permlevel": 0, "write": 1,
            })
            allowed = original_guard(*args, **kwargs)
            assert allowed is False
            return allowed
        monkeypatch.setattr(staff_creation_freshness, "staff_role_edit_current", drift_before_writer)
    elif drift in ("exempt doctype overlay", "exempt module overlay", "exempt table overlay", "stale table shape"):
        parent, role = {
            "exempt doctype overlay": ("DocType", "Clinic Reception"),
            "exempt module overlay": ("Module Def", "Clinic Cashier"),
            "exempt table overlay": ("Installed Application", "Clinic Reception"),
            "stale table shape": ("Workspace", "Clinic Cashier"),
        }[drift]
        writer.standard[parent] = [{"parent": parent, "role": role, "write": 1}]
        writer.custom[parent] = [{"parent": parent, "role": "Other Clerk"}]
        if drift == "stale table shape":
            writer.doctype_tables[parent] = 1
    elif drift == "actor":
        writer.grants[actor] = []
    elif drift == "acl":
        writer.standard["User"][1]["write"] = 0
    elif drift == "target role":
        writer.grants[target][0]["role"] = "Clinic Reception"
    elif drift == "target version":
        writer.accounts[target]["modified"] = "stale native snapshot"
    elif drift == "role":
        writer.role_docs["Clinic Reception"]["disabled"] = 1
    elif drift in ("active domain", "current domain"):
        writer.role_docs["Clinic Reception"]["restrict_to_domain"] = "Practice"
        f.documents[("Role", "Clinic Reception")]["restrict_to_domain"] = "Practice"
        writer.domains = [{"parent": "Domain Settings", "domain": "Practice"}] if drift == "current domain" else []
        f.get_active_domains = lambda: ["Practice", ""]
    elif drift in ("candidate workspace drift", "observed admin drift", "standard masked by override"):
        assert owner_staff.role_options(value, target)["choices"]
        if drift == "observed admin drift":
            writer.custom["Module Def"] = [{"parent": "Module Def", "role": "Clinic Cashier", "import": 1}]
        else:
            writer.standard["Workspace"] = [{"parent": "Workspace", "role": "Clinic Reception", "write": 1}]
            if drift == "standard masked by override":
                writer.custom["Workspace"] = [{"parent": "Workspace", "role": "Workspace Editor"}]
    elif drift in ("valid role share", "revoked candidate share", "revoked observed share", "role owner drift"):
        name = "Clinic Cashier" if drift == "revoked observed share" else "Clinic Reception"
        f.permission_rows.remove(("Role", "read", name, None))
        share = {"name": "shared-role", "user": actor, "everyone": 0, "is_actor": 1,
                 "read": 1, "write": 0, "share": 0, "submit": 0}
        writer.share_snapshot["Role", name] = [share]
        if drift in ("valid role share", "role owner drift"):
            writer.share_current["Role", name] = [share]
        original_role_permission = f.has_permission
        def with_share(doctype, ptype="read", doc=None, **kwargs):
            if doctype == "Role" and ptype == "read" and getattr(doc, "name", doc) == name:
                return not kwargs.get("ignore_share_permissions") and bool(writer.share_snapshot["Role", name])
            return original_role_permission(doctype, ptype, doc, **kwargs)
        f.has_permission = with_share
        if drift == "role owner drift":
            writer.role_docs[name]["owner"] = "changed@example.test"
    elif drift and drift.startswith("locked impersonation"):
        enable_user_impersonation(f)
        writer.permission_types = list(f.permission_types)
        actor_rows = writer.standard["User"]
        for acl in actor_rows:
            acl["impersonate"] = 1
        for acl in f.meta["User"].permissions:
            acl["impersonate"] = 1
        candidate = {
            "role": "Clinic Reception", "parent": "User", "permlevel": 0, "impersonate": 0,
            "read": 0, "create": 0, "write": 0, "select": 0, "mask": 0, "if_owner": 0,
        }
        f.meta["User"].permissions.append(dict(candidate))
        original_role_rows = f.permissions.get_all_perms
        f.permissions.get_all_perms = lambda role: [candidate] if role == candidate["role"] else original_role_rows(role)
        assert owner_staff.role_options(value, target)["choices"]
        if drift == "locked impersonation definition drift":
            writer.permission_types = []
        else:
            if drift == "locked impersonation override":
                candidate["impersonate"] = 1
            if drift == "locked impersonation malformed":
                candidate["impersonate"] = "0"
            if drift == "locked impersonation missing":
                del candidate["impersonate"]
            writer.custom["User"] = [*actor_rows, dict(candidate)]
            # The request's snapshot still sees the safe role.
            f.permissions.get_all_perms = lambda role: (
                [f.meta["User"].permissions[-1]] if role == candidate["role"] else original_role_rows(role)
            )

    if drift == "accounting complete overlay":
        result = owner_staff.update_roles(value, body, "csrf")
        assert result["afterRoles"] == ["Clinic Accounting Setup", "Clinic Cashier", "Item Manager"]
        assert result["accountingSetup"] == {"assigned": True}
        assert events.count("commit") == 1
    elif drift == "maintainer complete overlay":
        result = owner_staff.update_roles(value, body, "csrf")
        assert result["afterRoles"] == sorted([
            "Clinic Cashier", "Item Manager", "System Manager", HEALTHCARE_ADMIN, MAINTAINER,
        ])
        assert result["clinicalMasterMaintainer"] == {"assigned": True}
        assert events.count("commit") == 1
    elif drift == "system manager":
        result = owner_staff.update_roles(value, body, "csrf")
        assert result["afterRoles"] == ["Clinic Cashier", "System Manager"]
        assert result["systemManager"] == {"assigned": True}
        assert events.count("commit") == 1
        assert {"Clinic Cashier", "System Manager"} in checked_role_sets
    elif drift in (None, "current domain", "company restriction", "unrelated restriction", "unrelated doctype",
                 "locked impersonation zero", "standard masked by override", "valid role share"):
        assert owner_staff.update_roles(value, body, "csrf")["afterRoles"] == [
            "Clinic Cashier", "Clinic Reception",
        ]
        assert events.count("commit") == 1
        assert {"Clinic Cashier", "Clinic Reception"} in checked_role_sets
    else:
        with pytest.raises(PermissionError):
            owner_staff.update_roles(value, body, "csrf")
        assert events[-1:] == ["rollback"]
        assert "save" not in events and "commit" not in events
    if drift and drift.startswith("maintainer") and drift != "maintainer locked actor revoked":
        locked_catalog_tables = [
            table for sql in writer.statements for table in ("tabDocPerm", "tabCustom DocPerm")
            if f"FROM `{table}`" in sql and "ORDER BY name LIMIT 2049 LOCK IN SHARE MODE" in sql
        ]
        assert locked_catalog_tables == ["tabDocPerm", "tabCustom DocPerm"]
    if drift == "proposed role denied":
        assert {"Clinic Cashier", "Clinic Reception"} in checked_role_sets
    if drift in restrictions and drift != "denied target":
        queries = [sql for sql in writer.statements
                   if sql.startswith("SELECT ") and "FROM `tabUser Permission`" in sql]
        assert len(queries) == 2
        assert "LOCK IN SHARE MODE" not in queries[0] and "LOCK IN SHARE MODE" in queries[1]


@pytest.mark.parametrize("when", ["before save", "after save"])
def test_generic_roles_lost_savepoint_is_not_retried(enrolled_role_edit, when):
    value, _, events, body = enrolled_role_edit

    def release(name):
        assert name == "clinic_staff_role_edit"
        if when == "before save" or "save" in events:
            raise RuntimeError("SAVEPOINT does not exist")

    value.frappe.db.release_savepoint = release
    if when == "before save":
        with pytest.raises(PermissionError):
            owner_staff.update_roles(value, body, "csrf")
        assert "save" not in events
    else:
        assert owner_staff.update_roles(value, body, "csrf") == {"code": "WRITE_UNCERTAIN"}
        assert events.count("save") == 1
    assert events[-1:] == ["rollback"]
    assert "commit" not in events


@pytest.fixture
def stock_create_sources(delegated_create, monkeypatch, tmp_path):
    class User:
        pass

    class Document:
        pass

    paths = {cls.__name__: tmp_path / f"{cls.__name__}.py" for cls in (User, Document)}
    for name, path in paths.items():
        path.write_bytes(name.encode())
    digests = {
        b"User": "9b8cef481ac0508fcc14fc57fd7d30b2ebc717e2ad631ed6da668ba07b02dd9b",
        b"Document": "4c1bf95413517c7deed5ae2edd24a38cadf0e21869e0710c80ad62aaada459b3",
    }
    checks = []
    sha256 = hashlib.sha256
    getfile = inspect.getfile

    def hash_source(data=b""):
        if data in digests:
            checks.append(data)
            return SimpleNamespace(hexdigest=lambda: digests[data])
        return sha256(data)

    monkeypatch.setattr(inspect, "getfile", lambda cls: paths[cls.__name__]
                        if cls in (User, Document) else getfile(cls))
    monkeypatch.setattr(hashlib, "sha256", hash_source)
    monkeypatch.setattr(sys.modules["frappe.core.doctype.user.user"], "User", User, raising=False)
    monkeypatch.setitem(sys.modules, "frappe.model.document", SimpleNamespace(
        Document=Document, get_controller=lambda doctype: User,
    ))
    return paths, checks


@pytest.fixture
def enrolled_create(delegated_create, stock_create_sources, monkeypatch):
    value, eligible = delegated_create
    enroll_create(value, monkeypatch)
    return value, eligible


@pytest.mark.parametrize("eligible_roles, actions", [
    (["Clinic Reception", "Clinic Cashier"], ["create"]),
    (["Clinic Cashier"], ["create"]),
    (["Clinic Reception"], ["create"]),
    (["Unreviewed Custom Role"], []),
])
def test_enrolled_bootstrap_create_without_directory(enrolled_create, eligible_roles, actions):
    value, eligible = enrolled_create
    eligible[:] = eligible_roles
    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffActions"] == actions
    assert "Clinic Reception" not in repr(payload) and "Clinic Cashier" not in repr(payload)


def test_directory_only_mask_denies_list_with_inherited_child_read(enrolled_create):
    value, _ = enrolled_create
    f = value.frappe
    assert f.has_permission("User", "read", user=f.session.user)
    assert f.has_permission("Has Role", "read", user=f.session.user, parent_doctype="User")
    assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
    assert owner_staff.create_options(value)["choices"]
    f.meta["User"].masked.remove("full_name")
    assert staff_allowed(value, "list", fields=DIRECTORY_FIELDS)


def test_enrolled_create_options_filter_native_catalog_and_include_cashier(enrolled_create):
    value, eligible = enrolled_create
    assert owner_staff.create_options(value) == {
        "choices": [
            {"role": role, "label": role, "clinicRole": code, "permissionSummary": None}
            for role, code in (("Clinic Cashier", "CAS"), ("Clinic Reception", "REC"))
        ],
    }
    assert owner_staff.cashier_create_options(value) == {
        "choices": [{"role": "Clinic Cashier", "label": "Clinic Cashier"}],
    }
    eligible.remove("Clinic Reception")
    assert [row["role"] for row in owner_staff.create_options(value)["choices"]] == ["Clinic Cashier"]
    eligible.remove("Clinic Cashier")
    with pytest.raises(PermissionError):
        owner_staff.create_options(value)


def break_stock_create_proof(paths, issue):
    if issue == "missing source":
        paths["User"].unlink()
    elif issue == "changed User":
        paths["User"].write_bytes(b"modified User")
    elif issue == "changed Document":
        paths["Document"].write_bytes(b"modified Document")
    else:
        sys.modules["frappe.model.document"].get_controller = lambda doctype: object


@pytest.mark.parametrize("issue", ["missing source", "changed User", "changed Document", "controller override"])
@pytest.mark.parametrize("role", ["Clinic Reception", "Clinic Cashier"])
@pytest.mark.parametrize("surface", ["bootstrap", "options"])
def test_enrolled_create_discovery_and_options_require_stock_proof(
    enrolled_create, stock_create_sources, issue, role, surface,
):
    value, eligible = enrolled_create
    eligible[:] = [role]
    options = owner_staff.cashier_create_options if role == "Clinic Cashier" else owner_staff.create_options
    paths, _ = stock_create_sources
    break_stock_create_proof(paths, issue)
    if surface == "bootstrap":
        assert session.bootstrap(value, workspace="REC")["staffActions"] == []
    else:
        with pytest.raises(PermissionError):
            options(value)


def test_stock_create_discovery_checks_once_and_silences_controller_diagnostics(
    enrolled_create, stock_create_sources,
):
    value, eligible = enrolled_create
    _, checks = stock_create_sources
    role = "Clinic Front Desk"
    eligible.append(role)
    for key in ("clinic_ui_production_role_map", "clinic_ui_owner_assignable_roles"):
        value._site_config[key]["REC"].append(role)
    value.frappe.documents[("Role", role)] = {"name": role, "disabled": 0, "desk_access": 1}
    grant(value.frappe, "Role", "read", doc=role)
    framework = sys.modules["frappe.model.document"]
    get_controller = framework.get_controller
    overridden = False
    def controller(doctype):
        value.frappe.local.response["_server_messages"] = ["private source diagnostics"]
        return object if overridden else get_controller(doctype)
    framework.get_controller = controller
    for probe in (
        lambda: session.bootstrap(value, workspace="REC")["staffActions"] == ["create"],
        lambda: len(owner_staff.create_options(value)["choices"]) == 3,
        lambda: len(owner_staff.cashier_create_options(value)["choices"]) == 1,
    ):
        checks.clear()
        assert probe()
        assert checks == [b"User", b"Document"]
        assert "_server_messages" not in value.frappe.local.response
    overridden = True
    assert session.bootstrap(value, workspace="REC")["staffActions"] == []
    assert "_server_messages" not in value.frappe.local.response


@pytest.mark.parametrize("denial", ["read only", "no delegation", "unknown scope", "stale roles"])
def test_enrolled_role_bearing_discovery_denies_without_full_authority(enrolled_create, denial):
    value, _ = enrolled_create
    f = value.frappe
    if denial == "read only":
        f.permission_rows.remove(("User", "create", None, None))
    elif denial == "no delegation":
        f.meta["User"].access[("write", None)] = (0,)
    elif denial == "unknown scope":
        f.db.count = lambda *args: None
    else:
        f.cached_roles[f.session.user] += ("Stale Clerk Role",)
    assert session.bootstrap(value, workspace="REC")["staffActions"] == []
    with pytest.raises(PermissionError):
        owner_staff.create_options(value)
    with pytest.raises(PermissionError):
        owner_staff.cashier_create_options(value)


@pytest.fixture
def native_create(delegated_create, stock_create_sources, monkeypatch):
    value, _ = delegated_create
    f = value.frappe
    calls = []
    user = "new@example.test"

    monkeypatch.setitem(sys.modules, "frappe.utils", SimpleNamespace(
        validate_email_address=lambda email: email,
    ))
    f.DuplicateEntryError = type("DuplicateEntryError", (Exception,), {})
    f.cached_roles[f.session.user] += ("Guest",)
    f.db._conn = CurrentStaffEvidence(f)
    f.db.sql = lambda *args: []
    f.db.release_savepoint = lambda name: None
    f.db.commit = lambda: calls.append("commit")
    f.db.rollback = lambda: calls.append("rollback")
    monkeypatch.setattr(value, "refresh_site_config", lambda: None)
    grant(f, "User", "read", doc=user)
    get_doc = f.get_doc

    def create_doc(doctype, name=None, **kwargs):
        if not isinstance(doctype, dict):
            return get_doc(doctype, name, **kwargs)

        def check_permission(ptype):
            calls.append(("native permission", ptype))
            if not f.has_permission("User", ptype, doc=user):
                raise PermissionError("target create denied")
            if hasattr(f, "before_create"):
                f.before_create()

        def insert():
            calls.append("insert")
            if getattr(f, "insert_error", None) is not None:
                raise f.insert_error
            f.documents[("User", user)] = dict(
                doctype, name=user, owner=f.session.user,
                roles=[SimpleNamespace(**row) for row in doctype["roles"]]
                + [SimpleNamespace(role=role) for role in getattr(f, "extra_insert_roles", ())],
            )

        return SimpleNamespace(check_permission=check_permission, insert=insert)

    f.get_doc = create_doc
    body = {"email": user, "firstName": "New", "lastName": "Staff", "roles": ["Clinic Reception"]}

    def mutate(operation=None):
        return operation() if operation else value.owner_staff_create(
            body, f.session.user, sid=f.session.sid,
        )

    return value, body, calls, mutate


@pytest.mark.parametrize("cashier", [False, True])
@pytest.mark.parametrize("source", ["picker", "writer"])
def test_generic_and_cashier_creation_refuse_candidate_impersonation(native_create, cashier, source):
    value, body, calls, mutate = native_create
    f = value.frappe
    candidate = "Clinic Cashier" if cashier else "Clinic Reception"
    body["roles"] = [candidate]
    grant(f, "User", "create", doc=body["email"])
    enable_user_impersonation(f)
    f.db._conn.permission_types = list(f.permission_types)
    assert staff_allowed(value, "create", fields=CREATE_FIELDS, roles=body["roles"])
    row = {"parent": "User", "role": candidate, "permlevel": 0, "impersonate": 1,
           "read": 0, "create": 0, "write": 0, "select": 0, "mask": 0, "if_owner": 0}
    if source == "picker":
        f.meta["User"].permissions.append(row)
        assert not staff_allowed(value, "create", fields=CREATE_FIELDS, roles=body["roles"])
    else:
        writer = f.db._conn
        writer.custom["User"] = [*writer.standard["User"], row]
        with pytest.raises(PermissionError):
            mutate(lambda: value.owner_staff_create(
                body, f.session.user, sid=f.session.sid, strict_roles=(candidate,) if cashier else None,
            ))
    assert "insert" not in calls and "commit" not in calls


@pytest.mark.parametrize("issue", [
    "revoked actor grant", "extra actor grant", "wrong parent field", "noncanonical User row", "disabled actor",
    "missing role", "disabled role", "changed role domain", "stale create ACL",
    "changed delegation", "malformed standard ACL", "missing index", "lock failure",
    "escalating candidate", "prefix index", "non-InnoDB", "wrong transaction",
])
@pytest.mark.parametrize("cashier", [False, True])
def test_native_writer_denies_drift_in_current_transaction(native_create, cashier, issue):
    value, body, calls, mutate = native_create
    f = value.frappe
    current = f.db._conn
    actor = f.session.user
    candidate = "Clinic Cashier" if cashier else "Clinic Reception"
    body["roles"] = [candidate]
    grant(f, "User", "create", doc=body["email"])
    if issue == "revoked actor grant":
        current.grants[actor].clear()
    elif issue == "extra actor grant":
        current.grants[actor].append({**current.grants[actor][0], "role": "Additional Role"})
    elif issue == "wrong parent field":
        current.grants[actor][0]["parentfield"] = "role_profiles"
    elif issue == "noncanonical User row":
        current.grants[actor].append({**current.grants[actor][0], "parenttype": "user"})
    elif issue == "disabled actor":
        current.accounts[actor]["enabled"] = 0
    elif issue == "missing role":
        del current.role_docs[candidate]
    elif issue == "disabled role":
        current.role_docs[candidate]["disabled"] = 1
    elif issue == "changed role domain":
        current.role_docs[candidate]["restrict_to_domain"] = "Other Domain"
    elif issue == "stale create ACL":
        current.custom["User"] = [{**current.standard["User"][0], "create": 0}]
    elif issue == "changed delegation":
        current.standard["User"][1]["write"] = 0
    elif issue == "malformed standard ACL":
        current.standard["User"][0]["parentfield"] = "not_permissions"
    elif issue == "missing index":
        current.index_missing = ("tabHas Role", "parent")
    elif issue == "prefix index":
        current.prefix_index = True
    elif issue == "non-InnoDB":
        current.engine = "MyISAM"
    elif issue == "wrong transaction":
        current.transaction = ("READ-COMMITTED", 0, 1)
    elif issue == "lock failure":
        current.lock_failure = True
    else:
        current.custom["System Settings"] = [{
            "parent": "System Settings", "role": candidate.lower(), "write": 1,
        }]

    assert staff_allowed(value, "create", fields=CREATE_FIELDS, roles=body["roles"])
    with pytest.raises(PermissionError):
        mutate(lambda: value.owner_staff_create(
            body, actor, sid=f.session.sid, strict_roles=("Clinic Cashier",) if cashier else None,
        ))
    assert calls == [("native permission", "create")]


@pytest.mark.parametrize("cashier", [False, True])
@pytest.mark.parametrize("denial", [None, "create", "read", "role fields", "Role", "Company"])
def test_native_writer_corroborates_owner_only_user_acl_without_bypassing_native_checks(
    native_create, cashier, denial,
):
    value, body, calls, mutate = native_create
    f = value.frappe
    actor = f.session.user
    body["roles"] = ["Clinic Cashier" if cashier else "Clinic Reception"]
    current = f.db._conn
    current.standard["User"][0]["if_owner"] = 1
    f.meta["User"].permissions[0]["if_owner"] = 1
    if denial != "create":
        grant(f, "User", "create", doc=body["email"])
    if denial == "read":
        f.permission_rows.remove(("User", "read", body["email"], None))
    elif denial == "role fields":
        f.meta["User"].access[("write", None)] = (0,)
    elif denial in ("Role", "Company"):
        current.standard[denial][0]["if_owner"] = 1
        f.meta[denial].permissions[0]["if_owner"] = 1

    def operation():
        return value.owner_staff_create(
            body, actor, sid=f.session.sid, strict_roles=("Clinic Cashier",) if cashier else None,
        )

    if denial is None:
        assert mutate(operation)["roles"] == body["roles"]
        assert f.documents[("User", body["email"])]["owner"] == actor
        assert calls == [("native permission", "create"), "insert", "commit"]
    elif denial == "read":
        assert mutate(operation) == {"code": "WRITE_UNCERTAIN"}
        assert calls == [("native permission", "create"), "insert", "rollback"]
    else:
        with pytest.raises(PermissionError):
            mutate(operation)
        assert calls == [("native permission", "create")]


@pytest.mark.parametrize("cashier", [False, True])
@pytest.mark.parametrize("profile_rows", [1, 255, 256])
def test_native_writer_caps_complete_shared_has_role_parent_range(native_create, cashier, profile_rows):
    value, body, calls, mutate = native_create
    f = value.frappe
    current = f.db._conn
    actor = f.session.user
    current.grants[actor].extend({
        "parent": actor, "parenttype": "Role Profile",
        "parentfield": "roles", "role": f"Profile Role {number}",
    } for number in range(profile_rows))
    body["roles"] = ["Clinic Cashier" if cashier else "Clinic Reception"]
    grant(f, "User", "create", doc=body["email"])

    def operation():
        return value.owner_staff_create(
            body, actor, sid=f.session.sid, strict_roles=("Clinic Cashier",) if cashier else None,
        )

    if profile_rows < 256:
        assert mutate(operation)["roles"] == body["roles"]
        assert calls == [("native permission", "create"), "insert", "commit"]
    else:
        with pytest.raises(PermissionError):
            mutate(operation)
        assert calls == [("native permission", "create")]


def test_native_writer_matches_complete_custom_acl_override(native_create):
    value, body, calls, mutate = native_create
    current = value.frappe.db._conn
    current.custom["User"] = current.standard["User"]
    current.standard["User"] = [{**current.custom["User"][0], "create": 0}]
    grant(value.frappe, "User", "create", doc=body["email"])
    assert mutate()["roles"] == ["Clinic Reception"]
    assert calls == [("native permission", "create"), "insert", "commit"]


@pytest.mark.parametrize("issue", ["missing source", "changed User", "changed Document", "controller override"])
@pytest.mark.parametrize("cashier", [False, True])
def test_native_create_rechecks_stock_proof_after_options(
    native_create, stock_create_sources, monkeypatch, cashier, issue,
):
    value, body, calls, mutate = native_create
    enroll_create(value, monkeypatch)
    grant(value.frappe, "User", "create", doc=body["email"])
    if cashier:
        assert owner_staff.cashier_create_options(value)["choices"]
        body.pop("roles")
        create = owner_staff.create_cashier
    else:
        assert owner_staff.create_options(value)["choices"]
        create = owner_staff.create_staff
    paths, _ = stock_create_sources
    break_stock_create_proof(paths, issue)
    with pytest.raises(PermissionError):
        mutate(lambda: create(value, body, "csrf"))
    assert calls == []


@pytest.mark.parametrize("drift", ["roles", "catalog", "actor", "sid", "company", "fields"])
def test_native_create_rechecks_policy_after_native_target_gate(native_create, drift):
    value, body, calls, mutate = native_create
    f = value.frappe
    grant(f, "User", "create", doc=body["email"])
    assert staff_allowed(value, "create", fields=CREATE_FIELDS, roles=body["roles"])
    def revoke():
        if drift == "roles":
            f.role_rows[f.session.user] = []
        elif drift == "catalog":
            sys.modules["frappe.core.doctype.user.user"].get_all_roles = lambda: []
        elif drift == "actor":
            f.session.user = "other@example.test"
        elif drift == "sid":
            f.session.sid = "other-sid"
        elif drift == "company":
            f.db.count = lambda *args: 2
        else:
            f.meta["User"].access[("write", None)] = (0,)
    f.before_create = revoke
    with pytest.raises(PermissionError):
        mutate()
    assert calls == [("native permission", "create")]


def test_native_create_rechecks_delegation_after_identity_checks(native_create):
    value, body, calls, mutate = native_create
    f = value.frappe
    grant(f, "User", "create", doc=body["email"])
    def exists(doctype, filters):
        if doctype == "Contact Email":
            f.meta["User"].access[("write", None)] = (0,)
        return False
    f.db.exists = exists
    with pytest.raises(PermissionError):
        mutate()
    assert calls == [("native permission", "create")]


@pytest.mark.parametrize("cashier", [False, True])
def test_enrolled_direct_create_as_custom_actor(native_create, monkeypatch, cashier):
    value, body, calls, mutate = native_create
    enroll_create(value, monkeypatch)
    assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
    grant(value.frappe, "User", "create", doc=body["email"])
    if cashier:
        body.pop("roles")
        result = mutate(lambda: owner_staff.create_cashier(value, body, "csrf"))
    else:
        result = mutate(lambda: owner_staff.create_staff(value, body, "csrf"))
    assert result == {
        "userId": body["email"], "email": body["email"], "enabled": True,
        "roles": ["Clinic Cashier" if cashier else "Clinic Reception"],
    }
    assert calls == [("native permission", "create"), "insert", "commit"]


@pytest.mark.parametrize("codes", [("MGR",), ("ADM",), ("MGR", "ADM")])
def test_mgr_adm_generic_create_uses_exact_opt_in_roles(native_create, monkeypatch, codes):
    value, body, calls, _ = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    catalog = sys.modules["frappe.core.doctype.user.user"]
    eligible = catalog.get_all_roles()
    f.db._conn.role_docs.update(mgr_adm_catalog(value, eligible, codes))
    monkeypatch.setattr(catalog, "get_all_roles", lambda: list(eligible))
    grant(f, "User", "create", doc=body["email"])
    body["roles"] = [MGR_ADM_ROLES[code] for code in codes] + ["Clinic Reception"]
    assert value.owner_role_choices(value._staff_role_map()) is None
    assert value.owner_cashier_create_role(value._staff_role_map()) == "Clinic Cashier"
    assert {row["role"]: row["clinicRole"] for row in owner_staff.create_options(value)["choices"]} == {
        "Clinic Cashier": "CAS", "Clinic Reception": "REC",
        **{MGR_ADM_ROLES[code]: code for code in codes},
    }
    assert owner_staff.create_staff(value, body, "csrf")["roles"] == sorted(body["roles"])
    assert calls == [("native permission", "create"), "insert", "commit"]


def enable_staff_system_manager_create(value, body, monkeypatch, *, locked_removal=False):
    enroll_create(value, monkeypatch)
    f = value.frappe
    catalog = sys.modules["frappe.core.doctype.user.user"]
    eligible = catalog.get_all_roles()
    direct = enable_staff_system_manager(value, eligible, "MGR")
    evidence = f.db._conn
    actor = f.session.user
    for role in direct:
        evidence.role_docs[role] = dict(f.documents[("Role", role)])
        if not (role == "System Manager" and locked_removal):
            evidence.grants[actor].append({
                "parent": actor, "parenttype": "User", "parentfield": "roles", "role": role,
            })
    grant(f, "User", "create", doc=body["email"])
    grant(f, "User", "write")
    f.meta["User"].access[("write", None)] = (0, 1)
    evidence.standard["User"][0]["write"] = f.meta["User"].permissions[0]["write"] = 1
    monkeypatch.setattr(catalog, "get_all_roles", lambda: list(eligible))
    value._site_config.update({
        "clinic_ui_owner_role_edit_enabled": True,
        "clinic_ui_owner_role_edit_site": value.site,
    })
    monkeypatch.setattr(value, "staff_role_edit_runtime_ready", lambda connection: True)
    return eligible


@pytest.mark.parametrize("drift", [None, "locked removal", "no ordinary role", "unexpected readback"])
def test_staff_system_manager_explicit_create_uses_native_roles(native_create, monkeypatch, drift):
    value, body, calls, _ = native_create
    enable_staff_system_manager_create(value, body, monkeypatch, locked_removal=drift == "locked removal")
    f = value.frappe
    assert owner_staff.create_options(value)["systemManager"] == {"assigned": False}
    body["systemManager"] = {"expected": False, "desired": True}
    if drift == "locked removal":
        with pytest.raises(PermissionError):
            owner_staff.create_staff(value, body, "csrf")
        assert "insert" not in calls
    elif drift == "no ordinary role":
        body["roles"] = []
        assert owner_staff.create_staff(value, body, "csrf") == {"code": "VALIDATION"}
        assert "insert" not in calls
    elif drift == "unexpected readback":
        f.extra_insert_roles = ("System Manager",)
        assert owner_staff.create_staff(value, body, "csrf") == {"code": "WRITE_UNCERTAIN"}
        assert "commit" not in calls
    else:
        result = owner_staff.create_staff(value, body, "csrf")
        assert result["roles"] == ["Clinic Reception"]
        assert result["systemManager"] == {"assigned": True}
        assert {row.role for row in f.documents[("User", body["email"])]["roles"]} == {
            "Clinic Reception", "System Manager",
        }
        assert calls == [("native permission", "create"), "insert", "commit"]


def test_staff_system_manager_create_checks_final_direct_role_limit(native_create, monkeypatch):
    value, body, calls, _ = native_create
    eligible = enable_staff_system_manager_create(value, body, monkeypatch)
    value._site_config["clinic_ui_owner_assignable_roles"] = {"REC": ["Clinic Reception"]}
    for index in range(127):
        role = f"Ordinary Staff Role {index}"
        add_generic_rec_role(value, eligible, role)
        body["roles"].append(role)
    assert len(staff_access.role_edit_choices(value, value._staff_role_map())) == 128
    body["systemManager"] = {"expected": False, "desired": True}
    assert owner_staff.create_staff(value, body, "csrf") == {"code": "VALIDATION"}
    assert not calls


def test_staff_system_manager_create_then_revoke_with_full_ordinary_catalog(native_create, monkeypatch):
    value, body, events, _ = native_create
    eligible = enable_staff_system_manager_create(value, body, monkeypatch)
    f = value.frappe
    writer = f.db._conn
    choices = staff_access.role_edit_choices(value, value._staff_role_map())
    for index in range(128 - len(choices)):
        add_generic_rec_role(value, eligible, f"Ordinary Staff Role {index}")
    choices = staff_access.role_edit_choices(value, value._staff_role_map())
    assert len(choices) == 128
    for role in choices:
        writer.role_docs[role] = dict(f.documents[("Role", role)])

    created = owner_staff.create_staff(value, {
        **body, "systemManager": {"expected": False, "desired": True},
    }, "csrf")
    assert created["systemManager"] == {"assigned": True}
    user = created["userId"]
    target = f.documents[("User", user)]
    target.update(modified="target-v1", role_profile_name=None, role_profiles=[], social_logins=[],
                  user_emails=[], user_image=None, banner_image=None)
    writer.accounts[user] = {field: target[field] for field in (
        "name", "email", "enabled", "user_type", "owner", "modified",
    )}
    writer.grants[user] = [
        {"parent": user, "parenttype": "User", "parentfield": "roles", "role": row.role}
        for row in target["roles"]
    ]
    f.local.role_permissions = {}
    f.cache = SimpleNamespace(hget=lambda key, user: {})
    f.db.savepoint = lambda name: events.append("savepoint")
    grant(f, "User", "write", doc=user)
    install_staff_edit_save(f, user, events)
    monkeypatch.setattr(value, "_owner_assignment_native_link_snapshot_safe", lambda user: True)
    monkeypatch.setattr(owner_assignment_freshness, "lock_assignment_native_policy_facts",
                        lambda *args, **kwargs: {
                            "role_fields_match": True, "employee_linked": False, "portal_linked": False,
                            "custom_permission_types": (),
                        })

    options = owner_staff.role_options(value, user)
    assert len(options["choices"]) == 128
    assert options["systemManager"] == {"assigned": True}
    result = owner_staff.update_roles(value, {
        "userId": user, "version": options["version"], "expectedRoles": options["roles"],
        "roles": options["roles"], "systemManager": {"expected": True, "desired": False},
    }, "csrf")
    assert result["systemManager"] == {"assigned": False}
    assert result["afterRoles"] == body["roles"]
    assert events.count("commit") == 2 and events.count("save") == 1


@pytest.mark.parametrize("drift", [
    "disabled", "disabled on refresh", "role field write denied", "edit runtime unavailable",
    "map changed on edit runtime refresh", "oversized edit catalog",
])
def test_staff_system_manager_create_requires_available_generic_revocation(native_create, monkeypatch, drift):
    value, body, calls, _ = native_create
    eligible = enable_staff_system_manager_create(value, body, monkeypatch)
    config_key = "clinic_ui_owner_role_edit_enabled"
    if drift == "disabled on refresh":
        assert owner_staff.create_options(value)["systemManager"] == {"assigned": False}
        def refresh_edit_runtime(connection):
            value._site_config[config_key] = False
            return True

        monkeypatch.setattr(value, "staff_role_edit_runtime_ready", refresh_edit_runtime)
    elif drift == "map changed on edit runtime refresh":
        def refresh_edit_runtime(connection):
            value._site_config["clinic_ui_production_role_map"]["MGR"].append("Additional Workspace Role")
            return True

        monkeypatch.setattr(value, "staff_role_edit_runtime_ready", refresh_edit_runtime)
    else:
        if drift == "disabled":
            value._site_config[config_key] = False
        elif drift == "edit runtime unavailable":
            monkeypatch.setattr(value, "staff_role_edit_runtime_ready", lambda connection: False)
        elif drift == "oversized edit catalog":
            choices = staff_access.role_edit_choices(value, value._staff_role_map())
            for index in range(129 - len(choices)):
                add_generic_rec_role(value, eligible, f"Ordinary Staff Role {index}")
            assert len(staff_access.role_edit_choices(value, value._staff_role_map())) == 129
        else:
            # Native insert can use a level-1 field grant even without a
            # usable level-0 write grant for existing documents.
            f = value.frappe
            f.db._conn.standard["User"][0]["write"] = f.meta["User"].permissions[0]["write"] = 0
        assert "systemManager" not in owner_staff.create_options(value)
    with pytest.raises(PermissionError):
        owner_staff.create_staff(value, {
            **body, "systemManager": {"expected": False, "desired": True},
        }, "csrf")
    assert "insert" not in calls and "commit" not in calls
    assert owner_staff.create_staff(value, body, "csrf")["roles"] == body["roles"]
    assert calls.count("insert") == calls.count("commit") == 1


@pytest.mark.parametrize("drift", ["native User create", "locked role effects", "revoked opt-in"])
def test_mgr_adm_generic_create_keeps_native_and_writer_guards(native_create, monkeypatch, drift):
    value, body, calls, _ = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    catalog = sys.modules["frappe.core.doctype.user.user"]
    eligible = catalog.get_all_roles()
    f.db._conn.role_docs.update(mgr_adm_catalog(value, eligible, ("MGR", "ADM")))
    monkeypatch.setattr(catalog, "get_all_roles", lambda: list(eligible))
    body["roles"] = ["Purchase User", "Item Manager"]
    assert len(owner_staff.create_options(value)["choices"]) == 4
    if drift != "native User create":
        grant(f, "User", "create", doc=body["email"])
    if drift == "locked role effects":
        f.db._conn.custom["System Settings"] = [{
            "parent": "System Settings", "role": "Item Manager", "write": 1,
        }]
    elif drift == "revoked opt-in":
        def refresh():
            value._site_config["clinic_ui_owner_assignable_roles"].pop("ADM", None)

        monkeypatch.setattr(value, "refresh_site_config", refresh)
    with pytest.raises(PermissionError):
        owner_staff.create_staff(value, body, "csrf")
    assert calls == [("native permission", "create")]


@pytest.fixture
def mgr_adm_directory_account(native_create, monkeypatch):
    value, body, events, _ = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    value._site_config.update({
        "clinic_ui_owner_role_edit_enabled": True,
        "clinic_ui_owner_role_edit_site": value.site,
    })
    catalog = sys.modules["frappe.core.doctype.user.user"]
    eligible = catalog.get_all_roles()
    f.db._conn.role_docs.update(mgr_adm_catalog(value, eligible, ("MGR", "ADM")))
    # Use the UAT lane names; keep the synthetic delegated actor in a separate lane.
    production = value._site_config["clinic_ui_production_role_map"]
    production["REC"] = ["Healthcare Administrator"]
    production["DOC"] = ["Custom Staff Clerk"]
    f.local.request.headers["X-Clinic-Workspace"] = "DOC"
    value._site_config["clinic_ui_owner_assignable_roles"]["REC"] = ["Healthcare Administrator"]
    f.db._conn.role_docs["Healthcare Administrator"] = dict(
        add_staff_role_doc(value, eligible, "Healthcare Administrator"),
    )
    monkeypatch.setattr(catalog, "get_all_roles", lambda: list(eligible))
    name = body["email"]
    grant(f, "User", "create", doc=name)
    body["roles"] = ["Purchase User", "Item Manager", "Healthcare Administrator"]
    assert owner_staff.create_staff(value, body, "csrf")["roles"] == sorted(body["roles"])

    # Fill stock defaults that the native insert test double does not populate.
    target = f.documents[("User", name)]
    target.update(role_profile_name=None, role_profiles=[], social_logins=[], user_emails=[],
                  user_image=None, banner_image=None, full_name="New Staff", modified="target-v1")
    f.meta["User"].permissions[0]["write"] = 1
    f.meta["User"].access[("write", None)] = (0, 1)
    grant(f, "User", "write", doc=name)
    f.meta["User"].masked.remove("full_name")
    company_list = f.get_list
    f.get_list = lambda doctype, **kwargs: (
        [{"name": name}] if doctype == "User" else company_list(doctype, **kwargs)
    )
    f.db.count = lambda doctype, filters=None: {
        "Company": 1, "Has Role": len(target["roles"]), "DocPerm": 0, "Custom DocPerm": 0,
    }[doctype]
    for role in ("All", "Guest", "Desk User"):
        f.documents[("Role", role)] = {"name": role, "disabled": 0}
    install_staff_edit_save(f, name, events)
    f.db.savepoint = lambda savepoint: events.append(savepoint)
    monkeypatch.setattr(value, "staff_role_edit_runtime_ready", lambda connection: True)
    monkeypatch.setattr(staff_creation_freshness, "staff_role_edit_current", lambda *args: True)
    return value, target, events


def test_mgr_adm_directory_reopens_created_account_for_generic_removal(mgr_adm_directory_account):
    value, target, events = mgr_adm_directory_account
    name = target["name"]
    assert value.staff_role_fields_potential(value.frappe.session.user)
    assert {"Purchase User", "Item Manager", "Healthcare Administrator"} <= set(staff_access.role_edit_choices(
        value, value._staff_role_map(),
    ) or ())
    assert owner_staff.list_staff(value)["staff"] == [{
        "userId": name, "displayName": "New Staff", "enabled": True,
        "roles": ["ADM", "MGR", "REC"], "editable": False,
        "protectedReason": "staff_controls_unavailable",
        "onboardingStatus": None, "version": "target-v1",
    }]
    legacy = value.owner_staff_list(0, 25, value._staff_role_map(), value.frappe.session.user)
    assert legacy["staff"][0]["protectedReason"] == "privileged_account"
    assert legacy["staff"][0]["editable"] is False
    options = owner_staff.role_options(value, name)
    assert options["roles"] == ["Healthcare Administrator", "Item Manager", "Purchase User"]
    assert MGR_SUPPLEMENT not in {row["role"] for row in options["choices"]}
    result = owner_staff.update_roles(value, {
        "userId": name, "version": options["version"], "expectedRoles": options["roles"],
        "roles": ["Healthcare Administrator"],
    }, "csrf")
    assert result["afterRoles"] == ["Healthcare Administrator"]
    row, = owner_staff.list_staff(value)["staff"]
    assert row["roles"] == ["REC"]
    assert row["version"] == result["version"] != options["version"]
    assert events.count("commit") == 2 and events.count("save") == 1


@pytest.mark.parametrize("maintainer", [False, True])
def test_staff_system_manager_directory_only_reopens_for_authorized_actor(
    mgr_adm_directory_account, monkeypatch, maintainer,
):
    value, target, _ = mgr_adm_directory_account
    catalog = sys.modules["frappe.core.doctype.user.user"]
    eligible = catalog.get_all_roles()
    enable_staff_system_manager(value, eligible)
    if maintainer:
        install_maintainer_catalog(value, eligible)
        target["roles"].append(SimpleNamespace(role=MAINTAINER))
    monkeypatch.setattr(catalog, "get_all_roles", lambda: list(eligible))
    target["roles"].append(SimpleNamespace(role="System Manager"))
    row, = owner_staff.list_staff(value)["staff"]
    assert row["userId"] == target["name"] and row["editable"] is False
    options = owner_staff.role_options(value, target["name"])
    assert options["systemManager"] == {"assigned": True}
    assert options.get("clinicalMasterMaintainer") == ({"assigned": True} if maintainer else None)
    f = value.frappe
    f.role_rows[f.session.user].remove("System Manager")
    f.cached_roles[f.session.user] = tuple(
        role for role in f.cached_roles[f.session.user] if role != "System Manager"
    )
    assert owner_staff.list_staff(value)["staff"] == []


@pytest.mark.parametrize("deny", [
    "missing opt-in", "unknown MGR role", "Owner", MGR_SUPPLEMENT, "System Manager",
    "profile", "profiles", "unsafe effects", "role metadata read", "role field write", "native target write",
    "native User read", "native User document read", "native Has Role read",
    "missing REC opt-in", "duplicate REC production", "REC no longer eligible", "REC membership case variant",
])
def test_mgr_adm_directory_keeps_unverified_or_protected_accounts_hidden(mgr_adm_directory_account, deny):
    value, target, events = mgr_adm_directory_account
    f = value.frappe
    if deny == "missing opt-in":
        value._site_config["clinic_ui_owner_assignable_roles"].pop("MGR")
    elif deny == "missing REC opt-in":
        value._site_config["clinic_ui_owner_assignable_roles"].pop("REC")
    elif deny == "duplicate REC production":
        value._site_config["clinic_ui_production_role_map"]["DOC"].append("healthcare administrator")
    elif deny == "REC no longer eligible":
        catalog = sys.modules["frappe.core.doctype.user.user"]
        eligible = catalog.get_all_roles()
        catalog.get_all_roles = lambda: [role for role in eligible if role != "Healthcare Administrator"]
    elif deny == "REC membership case variant":
        target["roles"] = [
            SimpleNamespace(role="healthcare administrator") if row.role == "Healthcare Administrator" else row
            for row in target["roles"]
        ]
    elif deny == "unknown MGR role":
        value._site_config["clinic_ui_production_role_map"]["MGR"].append("Other Manager")
        target["roles"].append(SimpleNamespace(role="Other Manager"))
    elif deny in ("Owner", MGR_SUPPLEMENT, "System Manager"):
        target["roles"].append(SimpleNamespace(role=deny))
    elif deny == "profile":
        target["role_profile_name"] = "Private Profile"
    elif deny == "profiles":
        target["role_profiles"] = [SimpleNamespace(role_profile="Private Profile")]
    elif deny == "unsafe effects":
        f.documents[("Role", "Unreviewed Custom Role")] = {"name": "Unreviewed Custom Role", "disabled": 0}
        target["roles"].append(SimpleNamespace(role="Unreviewed Custom Role"))
        existing = f.permissions.get_all_perms
        f.permissions.get_all_perms = lambda role: (
            [{"role": role, "parent": "User", "write": 1}]
            if role == "Unreviewed Custom Role" else existing(role)
        )
    elif deny == "role metadata read":
        f.permission_rows.remove(("Role", "read", "Item Manager", None))
    elif deny == "role field write":
        f.meta["User"].permissions[0]["write"] = 0
    elif deny == "native target write":
        f.permission_rows.remove(("User", "write", target["name"], None))
    else:
        row = {
            "native User read": ("User", "read", None, None),
            "native User document read": ("User", "read", target["name"], None),
            "native Has Role read": ("Has Role", "read", None, "User"),
        }[deny]
        f.permission_rows.remove(row)
        with pytest.raises(PermissionError):
            owner_staff.list_staff(value)
        return
    assert owner_staff.list_staff(value)["staff"] == []
    assert "save" not in events and events.count("commit") == 1


@pytest.mark.parametrize("role", ["Healthcare Administrator", "Clinic System Manager Assistant"])
def test_generic_rec_create_uses_exact_role_catalog(native_create, monkeypatch, role):
    value, body, calls, _ = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    catalog = sys.modules["frappe.core.doctype.user.user"]
    eligible = catalog.get_all_roles()
    f.db._conn.role_docs[role] = dict(add_generic_rec_role(value, eligible, role))
    monkeypatch.setattr(catalog, "get_all_roles", lambda: list(eligible))
    grant(f, "User", "create", doc=body["email"])
    body["roles"] = [role]
    options = owner_staff.create_options(value)["choices"]
    assert {row["role"]: row["clinicRole"] for row in options} == {
        "Clinic Cashier": "CAS", "Clinic Reception": "REC", role: "REC",
    }
    assert owner_staff.create_staff(value, body, "csrf")["roles"] == [role]
    assert calls == [("native permission", "create"), "insert", "commit"]


@pytest.mark.parametrize("key, code", [
    ("clinic_ui_production_role_map", "ADM"),
    ("clinic_ui_owner_assignable_roles", "CAS"),
])
def test_generic_rec_create_blocks_role_alias_in_another_lane(native_create, monkeypatch, key, code):
    value, body, calls, _ = native_create
    enroll_create(value, monkeypatch)
    grant(value.frappe, "User", "create", doc=body["email"])
    value._site_config[key].setdefault(code, []).append("clinic reception")
    with pytest.raises(PermissionError):
        owner_staff.create_options(value)
    with pytest.raises(PermissionError):
        owner_staff.create_staff(value, body, "csrf")
    assert calls == []


@pytest.mark.parametrize("role", ["Clinic Reception", "Healthcare Administrator"])
def test_generic_rec_create_rechecks_catalog_after_locked_evidence(native_create, monkeypatch, role):
    value, body, calls, _ = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    if role == "Healthcare Administrator":
        catalog = sys.modules["frappe.core.doctype.user.user"]
        eligible = catalog.get_all_roles()
        f.db._conn.role_docs[role] = dict(add_generic_rec_role(value, eligible, role))
        monkeypatch.setattr(catalog, "get_all_roles", lambda: list(eligible))
    grant(f, "User", "create", doc=body["email"])
    body["roles"] = [role]
    fresh = deepcopy(value._site_config)
    fresh["clinic_ui_owner_assignable_roles"]["REC"].remove(role)
    current = staff_creation_freshness.staff_creation_current
    checked = []

    def locked(*args):
        allowed = current(*args)
        if allowed:
            checked.append("locked")
        return allowed

    def refresh():
        checked.append("refresh")
        value._site_config = fresh

    monkeypatch.setattr(staff_creation_freshness, "staff_creation_current", locked)
    monkeypatch.setattr(value, "refresh_site_config", refresh)
    with pytest.raises(PermissionError):
        owner_staff.create_staff(value, body, "csrf")
    assert checked == ["locked", "refresh"]
    assert calls == [("native permission", "create")]


@pytest.mark.parametrize("parent, right", [
    ("DocType", "write"), ("Module Def", "import"), ("Workspace", "set_user_permissions"),
    ("User", "import"),
])
@pytest.mark.parametrize("source", ["native picker", "locked standard", "locked custom"])
def test_generic_rec_create_rejects_staff_admin_effects(native_create, monkeypatch, source, parent, right):
    value, body, calls, _ = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    role = "Clinic System Manager Assistant"
    catalog = sys.modules["frappe.core.doctype.user.user"]
    eligible = catalog.get_all_roles()
    f.db._conn.role_docs[role] = dict(add_generic_rec_role(value, eligible, role))
    monkeypatch.setattr(catalog, "get_all_roles", lambda: list(eligible))
    grant(f, "User", "create", doc=body["email"])
    body["roles"] = [role]
    row = {"role": role, "parent": parent, "permlevel": 0, right: 1}

    if source == "native picker":
        f.meta[parent].permissions.append(row)
        with pytest.raises(PermissionError):
            owner_staff.create_options(value)
    else:
        assert role in {choice["role"] for choice in owner_staff.create_options(value)["choices"]}
        table = f.db._conn.standard if source == "locked standard" else f.db._conn.custom
        table.setdefault(parent, []).append(row)
        with pytest.raises(PermissionError):
            owner_staff.create_staff(value, body, "csrf")
        assert ("native permission", "create") in calls
    assert "insert" not in calls and "commit" not in calls


@pytest.mark.parametrize("cashier", [False, True], ids=["generic", "cashier"])
@pytest.mark.parametrize("field", ["workspace mapping", "enrollment", "epoch"])
def test_staff_create_reauthorizes_production_after_refresh(native_create, monkeypatch, cashier, field):
    value, body, calls, _ = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    grant(f, "User", "create", doc=body["email"])
    fresh = deepcopy(value._site_config)
    if field == "workspace mapping":
        fresh["clinic_ui_production_role_map"]["REC"].remove("Custom Staff Clerk")
    elif field == "enrollment":
        fresh["clinic_ui_production_read_enabled"] = False
    else:
        fresh["clinic_ui_production_epoch_secret"] += "-rotated"
    monkeypatch.setattr(value, "refresh_site_config", lambda: setattr(value, "_site_config", fresh))

    if cashier:
        body.pop("roles")
        create = owner_staff.create_cashier
    else:
        create = owner_staff.create_staff
    with pytest.raises(PermissionError):
        create(value, body, "csrf")
    assert calls == [("native permission", "create")]


@pytest.fixture
def enrolled_pharmacy_create(native_create, monkeypatch):
    value, body, calls, _ = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    value._site_config["clinic_ui_receipt_batch_create_enabled"] = True
    catalog = sys.modules["frappe.core.doctype.user.user"]
    added_roles = ["Stock Manager", "Clinic Pharmacy Batch Creator", "Clinic Front Desk", "Purchase Manager"]
    roles = catalog.get_all_roles() + added_roles
    monkeypatch.setattr(catalog, "get_all_roles", lambda: roles)
    for role in added_roles:
        doc = {
            "name": role, "disabled": 0, "desk_access": 1, "is_custom": int(role != "Stock Manager"),
            "restrict_to_domain": None, "owner": "Administrator",
        }
        f.documents[("Role", role)] = doc
        f.db._conn.role_docs[role] = dict(doc)
        grant(f, "Role", "read", doc=role)
    grant(f, "User", "create", doc=body["email"])
    return value, body, calls


@pytest.fixture
def mixed_pharmacy_create(enrolled_pharmacy_create):
    value, body, calls = enrolled_pharmacy_create
    value._site_config["clinic_ui_production_role_map"]["PHA"] = ["Stock Manager"]
    value._site_config["clinic_ui_owner_assignable_roles"]["PHA"] = ["Stock Manager"]
    return value, body, calls


@pytest.mark.parametrize("config, workspace, role", [
    ("pha-only", "PHA", "Stock Manager"),
    ("mixed", "PHA", "Stock Manager"),
    ("mixed", "REC", "Clinic Reception"),
    ("rec-control", "REC", "Clinic Reception"),
])
@pytest.mark.parametrize("surface", ["options", "create"])
def test_generic_creation_keeps_reviewed_role_without_bundling_batch_creator(
    enrolled_pharmacy_create, config, workspace, role, surface,
):
    value, body, calls = enrolled_pharmacy_create
    production, assignable = {}, {}
    if config != "pha-only":
        production["REC"] = ["Clinic Reception"]
        assignable["REC"] = ["Clinic Reception"]
    if config != "rec-control":
        production["PHA"] = ["Stock Manager"]
        assignable["PHA"] = ["Stock Manager"]
    production[workspace].append("Custom Staff Clerk")
    value._site_config["clinic_ui_production_role_map"] = production
    value._site_config["clinic_ui_owner_assignable_roles"] = assignable
    value.frappe.local.request.headers["X-Clinic-Workspace"] = workspace

    if surface == "options":
        rows = owner_staff.create_options(value)["choices"]
        choices = {row["role"] for row in rows}
        for row in rows:
            expected = {
                "role": row["role"], "label": row["role"], "clinicRole": "REC", "permissionSummary": None,
            }
            if row["role"] == "Stock Manager":
                expected.update(clinicRole="PHA")
            assert row == expected
        assert role in choices
        assert "Clinic Pharmacy Batch Creator" not in choices
        assert "Custom Staff Clerk" not in choices
        assert calls == []
    else:
        body["roles"] = [role]
        result = owner_staff.create_staff(value, body, "csrf")
        assert result["roles"] == [role]
        assert calls == [("native permission", "create"), "insert", "commit"]


@pytest.mark.parametrize("roles", [
    ["Clinic Pharmacy Batch Creator"],
    ["Clinic Pharmacy Batch Creator", "Clinic Reception"],
    ["Clinic Pharmacy Batch Creator", "Stock Manager"],
])
@pytest.mark.parametrize("map_drift", ["none", "production", "assignable-rec"])
def test_generic_batch_creator_request_does_not_reach_writer(
    mixed_pharmacy_create, monkeypatch, roles, map_drift,
):
    value, body, calls = mixed_pharmacy_create
    batch_role = "Clinic Pharmacy Batch Creator"
    production = value._site_config["clinic_ui_production_role_map"]
    assignable = value._site_config["clinic_ui_owner_assignable_roles"]
    assert {row["role"] for row in owner_staff.create_options(value)["choices"]} == {
        "Clinic Cashier", "Clinic Reception", "Stock Manager",
    }

    def unexpected_write(*args, **kwargs):
        pytest.fail("Generic create reached writer with a reserved role")

    monkeypatch.setattr(value, "owner_staff_create", unexpected_write)
    body["roles"] = roles
    if map_drift == "none":
        assert owner_staff.create_staff(value, body, "csrf") == {"code": "VALIDATION"}
        assert value.frappe.local.response["http_status_code"] == 422
    else:
        assignable["REC"].append(batch_role)
        if map_drift == "production":
            production["REC"].append(batch_role)
        with pytest.raises(PermissionError):
            owner_staff.create_options(value)
        with pytest.raises(PermissionError):
            owner_staff.create_staff(value, body, "csrf")
    assert calls == []


def test_mixed_catalog_keeps_cashier_creation(mixed_pharmacy_create):
    value, body, calls = mixed_pharmacy_create
    assert owner_staff.cashier_create_options(value)["choices"] == [
        {"role": "Clinic Cashier", "label": "Clinic Cashier"},
    ]
    body.pop("roles")
    assert owner_staff.create_cashier(value, body, "csrf")["roles"] == ["Clinic Cashier"]
    assert calls == [("native permission", "create"), "insert", "commit"]


def test_mixed_catalog_allows_combining_cashier_stock_manager_and_reception(mixed_pharmacy_create):
    value, body, calls = mixed_pharmacy_create
    body["roles"] = ["Clinic Cashier", "Clinic Reception", "Stock Manager"]
    assert set(staff_access.create_choices(value, value._staff_role_map())) == set(body["roles"])
    assert all(staff_allowed(value, "create", fields=CREATE_FIELDS, roles=[role])
               for role in body["roles"])
    assert staff_allowed(value, "create", fields=CREATE_FIELDS, roles=body["roles"])
    assert owner_staff.create_staff(value, body, "csrf")["roles"] == body["roles"]
    assert calls == [("native permission", "create"), "insert", "commit"]


@pytest.mark.parametrize("drift", [
    "native create grant", "delegation field grant", "catalog eligibility",
    "disabled role", "sensitive DocPerm", "locked sensitive DocPerm",
])
def test_stock_manager_creation_keeps_native_guards(mixed_pharmacy_create, monkeypatch, drift):
    value, body, calls = mixed_pharmacy_create
    f = value.frappe
    stock = "Stock Manager"
    body["roles"] = [stock]
    assert stock in {row["role"] for row in owner_staff.create_options(value)["choices"]}
    if drift == "native create grant":
        f.permission_rows.remove(("User", "create", None, None))
    elif drift == "delegation field grant":
        f.meta["User"].access[("write", None)] = (0,)
    elif drift == "catalog eligibility":
        catalog = sys.modules["frappe.core.doctype.user.user"]
        roles = [role for role in catalog.get_all_roles() if role != stock]
        monkeypatch.setattr(catalog, "get_all_roles", lambda: roles)
    elif drift == "disabled role":
        f.documents[("Role", stock)]["disabled"] = 1
    elif drift == "sensitive DocPerm":
        f.db.exists = lambda doctype, filters: (
            doctype == "DocPerm" and filters == {"role": stock, "parent": "System Settings", "write": 1}
        )
    else:
        f.db._conn.custom["System Settings"] = [{
            "parent": "System Settings", "role": stock, "write": 1,
        }]
    if drift == "catalog eligibility":
        assert owner_staff.create_staff(value, body, "csrf") == {"code": "VALIDATION"}
    else:
        with pytest.raises(PermissionError):
            owner_staff.create_staff(value, body, "csrf")
    assert calls == ([("native permission", "create")] if drift == "locked sensitive DocPerm" else [])


@pytest.mark.parametrize("drift", [
    "rec stock", "pha alias", "pha other manager", "pha extra assignable",
    "pha missing stock", "stock mapped twice", "stock alias mapped twice",
])
def test_generic_stock_manager_requires_exact_unique_pharmacy_mapping(mixed_pharmacy_create, drift):
    value, body, calls = mixed_pharmacy_create
    production = value._site_config["clinic_ui_production_role_map"]
    assignable = value._site_config["clinic_ui_owner_assignable_roles"]
    role = "Stock Manager"
    if drift == "rec stock":
        for mapping in (production, assignable):
            mapping["REC"].extend(mapping.pop("PHA"))
    elif drift in ("pha alias", "pha other manager"):
        role = "Clinic Front Desk" if drift == "pha alias" else "Purchase Manager"
        production["PHA"] = assignable["PHA"] = [role]
    elif drift == "pha extra assignable":
        for mapping in (production, assignable):
            mapping["PHA"].append("Clinic Front Desk")
    elif drift == "pha missing stock":
        production["PHA"] = ["Clinic Front Desk"]
    elif drift == "stock alias mapped twice":
        production["REC"].append(role.lower())
    else:
        production["REC"].append(role)
    body["roles"] = [role]
    with pytest.raises(PermissionError):
        owner_staff.create_options(value)
    with pytest.raises(PermissionError):
        owner_staff.create_staff(value, body, "csrf")
    assert calls == []


@pytest.mark.parametrize("order", [("CAS", "PHA"), ("PHA", "CAS")], ids=["cas-first", "pha-first"])
@pytest.mark.parametrize("duplicate", [None, "Stock Manager", "sToCk mAnAgEr"], ids=[
    "valid", "exact", "casefolded",
])
@pytest.mark.parametrize("surface", ["options", "create"])
def test_generic_stock_manager_requires_unique_assignable_mapping(
    mixed_pharmacy_create, order, duplicate, surface,
):
    value, body, calls = mixed_pharmacy_create
    mapping = value._site_config["clinic_ui_owner_assignable_roles"]
    value._site_config["clinic_ui_owner_assignable_roles"] = {
        code: mapping[code] for code in ("REC", *order)
    }
    if duplicate is not None:
        mapping["CAS"].append(duplicate)
    body["roles"] = ["Stock Manager"]

    def request():
        if surface == "options":
            return owner_staff.create_options(value)
        return owner_staff.create_staff(value, body, "csrf")

    if duplicate is not None:
        with pytest.raises(PermissionError):
            request()
        assert calls == []
    elif surface == "options":
        assert {row["role"] for row in request()["choices"]} == {
            "Clinic Cashier", "Clinic Reception", "Stock Manager",
        }
        assert calls == []
    else:
        assert request()["roles"] == ["Stock Manager"]
        assert calls == [("native permission", "create"), "insert", "commit"]


def test_stock_manager_is_available_in_effective_edit_but_not_legacy_role_edit(mixed_pharmacy_create):
    value, _, _ = mixed_pharmacy_create
    value._site_config.update({
        "clinic_ui_owner_role_edit_enabled": True,
        "clinic_ui_owner_role_edit_site": value.site,
    })
    assert "Stock Manager" in value.owner_role_choices(value._staff_role_map(), create=True)
    assert value.owner_role_choices(value._staff_role_map(), effective_edit=True) == (
        "Clinic Cashier", "Clinic Reception", "Stock Manager",
    )
    assert value.owner_role_choices(value._staff_role_map()) is None


@pytest.mark.parametrize("cashier", [False, True])
def test_enrolled_create_refuses_visible_target_session(native_create, monkeypatch, cashier):
    value, body, calls, mutate = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    target = body["email"]
    grant(f, "User", "create", doc=target)
    body["email"] = f"  {target.upper()}  "
    create = owner_staff.create_staff
    if cashier:
        body.pop("roles")
        create = owner_staff.create_cashier
    before = set(f.documents)

    def sql(query, params=()):
        if "`tabSessions`" in query:
            calls.append(("session lookup", params))
            if "where user = %s" in query.lower() and params == (target,):
                return [(1,)]
        return []

    f.db.sql = sql
    with pytest.raises(PermissionError):
        mutate(lambda: create(value, body, "csrf"))
    assert calls == [("native permission", "create"), ("session lookup", (target,))]
    assert set(f.documents) == before


@pytest.mark.parametrize("cashier", [False, True])
def test_enrolled_create_duplicate_rolls_back_without_retry(native_create, monkeypatch, cashier):
    value, body, calls, mutate = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    grant(f, "User", "create", doc=body["email"])
    f.insert_error = f.DuplicateEntryError("User", body["email"])
    create = owner_staff.create_staff
    if cashier:
        body.pop("roles")
        create = owner_staff.create_cashier

    assert mutate(lambda: create(value, body, "csrf")) == {"code": "EMAIL_IN_USE"}
    assert f.local.response["http_status_code"] == 409
    assert calls == [("native permission", "create"), "insert", "rollback"]


@pytest.mark.parametrize("roles", [
    ["Clinic Reception", "Clinic Reception"], ["Unreviewed Custom Role"],
    ["Clinic Reception", "System Manager"], ["Clinic Cashier", "Accounts User"], ["Accounts User"], ["REC"],
])
def test_enrolled_direct_generic_create_never_inserts_unapproved_grants(native_create, monkeypatch, roles):
    value, body, calls, _ = native_create
    enroll_create(value, monkeypatch)
    body["roles"] = roles
    assert owner_staff.create_staff(value, body, "csrf") == {"code": "VALIDATION"}
    assert calls == []


@pytest.mark.parametrize("cashier", [False, True])
def test_direct_rpc_rechecks_native_delegation_after_options(native_create, monkeypatch, cashier):
    value, body, calls, mutate = native_create
    enroll_create(value, monkeypatch)
    f = value.frappe
    grant(f, "User", "create", doc=body["email"])
    name = "create_cashier" if cashier else "create_staff"
    if cashier:
        body.pop("roles")
        assert owner_staff.cashier_create_options(value)["choices"]
    else:
        assert owner_staff.create_options(value)["choices"]
    command = f"clinic_ui.api.owner_staff.{name}"
    f.local.request.method = "POST"
    f.local.request.path = f"/api/method/{command}"
    f.local.form_dict = SimpleNamespace(cmd=command)
    f.whitelist = lambda **options: lambda fn: fn
    monkeypatch.setitem(sys.modules, "frappe", f)
    for module in ("clinic_ui.api.patients", "clinic_ui.api.owner_staff"):
        monkeypatch.setitem(sys.modules, module, None)
        sys.modules.pop(module)
    api = importlib.import_module("clinic_ui.api.owner_staff")
    monkeypatch.setattr(api, "Gateway", lambda: value)
    f.meta["User"].access[("write", None)] = (0,)
    with pytest.raises(PermissionError):
        mutate(lambda: getattr(api, name)(**body, csrf_token="csrf"))
    assert calls == []


@pytest.mark.parametrize("cashier", [False, True])
@pytest.mark.parametrize("duplicate", [False, True])
def test_native_unexpected_readback_rolls_back_without_retry(native_create, cashier, duplicate):
    value, body, calls, mutate = native_create
    grant(value.frappe, "User", "create", doc=body["email"])
    if cashier:
        body["roles"] = ["Clinic Cashier"]
    value.frappe.extra_insert_roles = [body["roles"][0] if duplicate else "System Manager"]
    def operation():
        f = value.frappe
        return value.owner_staff_create(
            body, f.session.user, sid=f.session.sid,
            strict_roles=("Clinic Cashier",) if cashier else None,
        )
    assert mutate(operation) == {"code": "WRITE_UNCERTAIN"}
    assert calls == [("native permission", "create"), "insert", "rollback"]


@pytest.mark.parametrize("levels, field_drift, target_create, allowed", [
    ((1,), None, True, True),
    ((), None, True, False),
    ((0,), None, True, False),
    ((0, 2), None, True, False),
    ((1,), ("Has Role", "role", "fieldtype", "Data"), True, False),
    ((1,), ("Has Role", "role", "options", "User"), True, False),
    ((1,), ("Has Role", "role", "permlevel", 1), True, False),
    ((1,), ("User", "user_type", "permlevel", 2), True, False),
    ((1,), None, False, False),
])
def test_native_create_enforces_same_field_authority_as_policy_and_keeps_document_gate(
    native_create, levels, field_drift, target_create, allowed,
):
    value, body, calls, mutate = native_create
    f = value.frappe
    f.meta["User"].access[("write", None)] = levels
    if field_drift:
        doctype, field, attribute, replacement = field_drift
        setattr(f.meta[doctype].fields[field], attribute, replacement)
        # Keep readback preflight green so the insert-side check itself denies.
        f.meta["User"].access[("read", None)] = (0, 1, 2)
        assert value.owner_staff_create_authorized(f.session.user)
    if target_create:
        grant(f, "User", "create", doc=body["email"])
    assert staff_allowed(value, "create")
    policy_allowed = staff_allowed(value, "create", fields=CREATE_FIELDS, roles=body["roles"])
    if allowed:
        assert mutate() == {
            "userId": body["email"], "email": body["email"], "enabled": True, "roles": body["roles"],
        }
        assert calls == [("native permission", "create"), "insert", "commit"]
    else:
        with pytest.raises(PermissionError):
            mutate()
        assert calls == [("native permission", "create")]
    assert policy_allowed is (allowed or not target_create)


def test_directory_requires_exact_safe_projection_and_child_role_read():
    value = gateway()
    grant(value.frappe, "User", "read")
    grant(value.frappe, "Has Role", "read", parent_doctype="User")
    assert staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
    assert not staff_allowed(value, "list")
    assert not staff_allowed(value, "list", target="peer@example.test", fields=DIRECTORY_FIELDS)
    assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS + ("email",))
    value.frappe.permission_rows.remove(("Has Role", "read", None, "User"))
    assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
    value.frappe.permission_rows.add(("Has Role", "read", None, "User"))
    value.frappe.meta["User"].masked.add("roles")
    assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)


def test_staff_edit_reuses_real_target_guards_and_requires_target_document_write():
    value = gateway()
    add_role_user_target(value)
    grant(value.frappe, "User", "write")
    f = value.frappe
    f.meta["User"].fields["roles"].permlevel = 1
    f.meta["User"].access[("read", None)] = (0, 1)
    f.meta["User"].access[("write", None)] = (0,)
    f.meta["Has Role"].fields["role"].permlevel = 1
    f.meta["Has Role"].access[("read", "User")] = (0, 1)
    f.meta["Has Role"].access[("write", "User")] = (0,)
    assert staff_allowed(value, "edit", target="peer@example.test",
                         fields=("first_name", "last_name"))
    for protected in (
        {"enabled": 0},
        {"user_type": "Website User"},
        {"role_profile_name": "Managed Profile"},
        {"user_image": "/private/image.png"},
    ):
        add_role_user_target(value, **protected)
        assert not staff_allowed(value, "edit", target="peer@example.test",
                                 fields=("first_name",))
    add_role_user_target(value, roles=("Clinic Manager",))
    value.frappe.documents[("Role", "Clinic Manager")] = {
        "name": "Clinic Manager", "disabled": 0, "desk_access": 1, "is_custom": 1,
    }
    value.frappe.permission_rows.add(("Role", "read", "Clinic Manager", None))
    assert not staff_allowed(value, "edit", target="peer@example.test",
                             fields=("first_name",))
    actor = value.frappe.session.user
    grant(value.frappe, "User", "write", doc=actor)
    assert not staff_allowed(value, "edit", target=actor, fields=("first_name",))


@pytest.fixture
def profile_read(enrolled_role_edit, monkeypatch):
    value, _, events, body = enrolled_role_edit
    f = value.frappe
    target = body["userId"]
    value._site_config.pop("clinic_ui_owner_role_edit_enabled")
    meta = f.meta["User"]
    meta.access[("write", None)] = (0,)
    for row in meta.permissions:
        if row["permlevel"] == 1:
            row["write"] = 0
    for name in ("first_name", "last_name", "email"):
        meta.fields[name].mask = 0
    current_meta = f.profile_current_meta = Meta(deepcopy(meta.fields), dict(meta.access))
    meta.name = current_meta.name = "User"
    current_meta.permissions = [dict(row) for row in meta.permissions]
    get_meta = f.get_meta
    f.profile_meta_publications = []
    f.profile_meta_snapshots = []

    def public_get_meta(doctype, cached=True):
        if not cached:
            assert doctype == "User"
            f.profile_meta_publications.append(doctype)
            return f.profile_current_meta
        return get_meta(doctype)

    def load_meta(doctype):
        assert doctype == "User"
        snapshot = f.profile_current_meta
        f.profile_meta_snapshots.append(snapshot)
        return snapshot

    f.get_meta = public_get_meta
    monkeypatch.setitem(sys.modules, "frappe.model.meta", SimpleNamespace(load_meta=load_meta))
    grant(f, "User", "write")
    record = f.documents[("User", target)]
    record.update(first_name="ชื่อ", last_name="Surname")
    get_doc, has_permission = f.get_doc, f.has_permission
    f.profile_documents = []
    f.profile_company_document = None
    f.profile_user_checks = []
    f.profile_company_checks = []
    f.profile_share_only = False

    def fetch(doctype, name, **kwargs):
        doc = get_doc(doctype, name, **kwargs)
        if doctype == "User":
            assert name == target and not kwargs
            f.profile_documents.append(doc)

            def check_permission(ptype="read", permlevel=None):
                if not permissions_has_permission("User", ptype, doc):
                    raise PermissionError("native document permission denied")

            doc.check_permission = check_permission
        elif doctype == "Company":
            f.profile_company_document = doc
        return doc

    def permissions_has_permission(doctype, ptype="read", doc=None, user=None, *,
                                   parent_doctype=None, print_logs=True, debug=False,
                                   ignore_share_permissions=False):
        if doctype == "Company":
            assert ptype == "read" and doc is f.profile_company_document and doc.name == "Clinic"
            assert user == f.session.user and print_logs is False
            f.profile_company_checks.append(doc)
        elif doctype == "User" and doc is not None:
            assert doc is f.profile_documents[0]
            if not print_logs:
                assert user == f.session.user
                f.profile_user_checks.append((ptype, ignore_share_permissions))
            if f.profile_share_only and ignore_share_permissions:
                # Native checks can populate permission logs even without printing.
                f.local.flags.has_permission_check_logs.append(target)
                f.local.response["_server_messages"] = target
                return False
        return has_permission(doctype, ptype, doc=doc, user=user, parent_doctype=parent_doctype)

    def public_has_permission(doctype=None, ptype="read", doc=None, user=None, throw=False, *,
                              parent_doctype=None, debug=False, ignore_share_permissions=False):
        return permissions_has_permission(
            doctype, ptype, doc=doc, user=user, parent_doctype=parent_doctype,
            print_logs=throw, debug=debug, ignore_share_permissions=ignore_share_permissions,
        )

    f.get_doc = fetch
    f.has_permission = public_has_permission
    f.permissions.has_permission = permissions_has_permission
    return value, target, record, events


@pytest.mark.parametrize("stored, desired, allowed", [
    (1, False, True), (0, True, True),
    (1, True, False), (0, False, False),
    (2, False, False), (-1, True, False), (None, True, False),
    ("0", True, False), ("1", False, False),
    (0.0, True, False), (1.0, False, False),
    (False, True, False), (True, False, False),
    (0, 1, False), (1, 0, False), (0, "true", False), (1, None, False),
])
def test_activation_target_requires_exact_opposite_native_state(profile_read, stored, desired, allowed):
    value, target, record, events = profile_read
    f = value.frappe
    record["enabled"] = stored
    doc = f.get_doc("User", target)
    assert ("Has Role", "write", None, "User") not in f.permission_rows
    assert [row["permlevel"] for row in f.meta["User"].permissions if row["write"]] == [0]
    assert f.meta["User"].fields["roles"].permlevel == 1

    assert value._staff_activation_target(
        target, f.session.user, value._staff_role_map(), doc=doc, enabled=desired,
    ) is allowed
    assert f.profile_documents == [doc]
    if allowed:
        assert f.profile_user_checks == [("read", True), ("write", True)]
    assert doc.enabled is stored and record["enabled"] is stored
    assert events == []


@pytest.mark.parametrize("issue", [
    "missing_doc", "missing_desired", "malformed_doc",
    "empty_id", "malformed_id", "name", "email", "doctype", "actor", "self",
    "self_case", "Administrator", "administrator", "Guest", "guest", "configured_owner_case",
])
def test_activation_target_rejects_invalid_identity_before_permissions(profile_read, issue):
    value, target, _, events = profile_read
    f = value.frappe
    doc = f.get_doc("User", target)
    actor = f.session.user
    role_map = value._staff_role_map()
    kwargs = {"doc": doc, "enabled": False}
    if issue == "missing_doc":
        del kwargs["doc"]
    elif issue == "missing_desired":
        del kwargs["enabled"]
    elif issue == "malformed_doc":
        kwargs["doc"] = {}
    elif issue in {"empty_id", "malformed_id", "self", "self_case",
                   "Administrator", "administrator", "Guest", "guest"}:
        target = {
            "empty_id": "", "malformed_id": " peer", "self": actor, "self_case": actor.upper(),
        }.get(issue, issue)
        doc.name = doc.email = target
    elif issue == "configured_owner_case":
        value._site_config["clinic_ui_owner_role_assignment_owner_user"] = target.upper()
    elif issue in {"name", "email", "doctype"}:
        setattr(doc, issue, "not-exact")
    elif issue == "actor":
        actor = "other@example.test"

    f.calls.clear()
    assert value._staff_activation_target(target, actor, role_map, **kwargs) is False
    assert f.calls == []
    assert f.profile_user_checks == []
    assert f.profile_documents == [doc]
    assert events == []


@pytest.mark.parametrize("issue", [
    "missing_state", "website", "profile", "profiles", "social", "protected",
    "Healthcare Administrator", "healthcare administrator", "System Manager", "system manager",
    "Workspace Manager", "workspace manager", "role_bundle", "role_bundle_case",
    "role_effect", "disabled_role", "no_desk",
    "mask", "field_read", "role_child_read", "social_child_read",
    "read", "write", "share_only",
])
def test_activation_target_reuses_exact_protections(profile_read, issue):
    value, target, _, events = profile_read
    f = value.frappe
    doc = f.get_doc("User", target)
    role_map = value._staff_role_map()
    if issue == "missing_state":
        del doc.enabled
    elif issue == "website":
        doc.user_type = "Website User"
    elif issue == "profile":
        doc.role_profile_name = "Managed"
    elif issue == "profiles":
        doc.role_profiles = [SimpleNamespace(role_profile="Managed")]
    elif issue == "social":
        doc.social_logins = [SimpleNamespace(provider="external")]
    elif issue in {
        "protected", "Healthcare Administrator", "healthcare administrator",
        "System Manager", "system manager", "Workspace Manager", "workspace manager",
    }:
        role = "Owner" if issue == "protected" else issue
        doc.roles = [*doc.roles, SimpleNamespace(role=role)]
        f.documents[("Role", role)] = {"name": role, "disabled": 0, "desk_access": 1}
        grant(f, "Role", "read", doc=role)
    elif issue == "role_bundle":
        role_map["MGR"] = ["Clinic Cashier"]
    elif issue == "role_bundle_case":
        role_map["ADM"] = ["clinic cashier"]
    elif issue == "role_effect":
        f.meta["User"].permissions.append({"role": "Clinic Cashier", "write": 1})
    elif issue == "disabled_role":
        f.documents[("Role", "Clinic Cashier")]["disabled"] = 1
    elif issue == "no_desk":
        f.documents[("Role", "Clinic Cashier")]["desk_access"] = 0
    elif issue == "mask":
        f.meta["User"].masked.add("enabled")
    elif issue == "field_read":
        f.meta["User"].fields["enabled"].permlevel = 2
    elif issue == "role_child_read":
        f.meta["Has Role"].fields["role"].permlevel = 2
    elif issue == "social_child_read":
        f.meta["User Social Login"].fields["provider"].permlevel = 2
    elif issue in {"read", "write"}:
        f.permission_rows.remove(("User", issue, target, None))
    elif issue == "share_only":
        f.profile_share_only = True

    assert value._staff_activation_target(
        target, f.session.user, role_map, doc=doc, enabled=False,
    ) is False
    assert f.profile_documents == [doc]
    assert events == []


@pytest.mark.parametrize("desired", [False, True], ids=["disable", "enable"])
@pytest.mark.parametrize("role", ["Stock Manager", "Custom Manager", "Custom Admin"])
def test_activation_target_uses_role_effects_not_labels(profile_read, desired, role):
    value, target, record, events = profile_read
    f = value.frappe
    record["enabled"] = int(not desired)
    record["roles"].append(SimpleNamespace(role=role))
    f.documents[("Role", role)] = {"name": role, "disabled": 0, "desk_access": 1}
    grant(f, "Role", "read", doc=role)
    doc = f.get_doc("User", target)
    role_map = value._staff_role_map()

    assert value._staff_activation_target(
        target, f.session.user, role_map, doc=doc, enabled=desired,
    )
    assert f.profile_user_checks == [("read", True), ("write", True)]
    f.meta["User"].permissions.append({"role": role, "write": 1})
    assert not value._staff_activation_target(
        target, f.session.user, role_map, doc=doc, enabled=desired,
    )
    assert events == []


@pytest.mark.parametrize("role", ["Stock Manager", "Custom Manager", "Custom Admin"])
@pytest.mark.parametrize("review", [owner_staff.profile_options, owner_staff._reset_options])
def test_admin_manager_labels_still_block_profile_and_reset_review(activation_read, role, review):
    value, target, record, events = activation_read
    f = value.frappe
    assert review(value, target)["userId"] == target
    f.profile_documents.clear()
    record["roles"].append(SimpleNamespace(role=role))
    f.documents[("Role", role)] = {"name": role, "disabled": 0, "desk_access": 1}
    grant(f, "Role", "read", doc=role)

    with pytest.raises(PermissionError):
        review(value, target)
    assert events == []


def test_disabled_activation_target_remains_ineligible_for_profile_edit(profile_read):
    value, target, record, events = profile_read
    record["enabled"] = 0
    with pytest.raises(PermissionError):
        owner_staff.profile_options(value, target)
    f = value.frappe
    doc, = f.profile_documents
    assert not value.staff_user_target(target, f.session.user, value._staff_role_map(), doc=doc)
    assert value._staff_activation_target(
        target, f.session.user, value._staff_role_map(), doc=doc, enabled=True,
    )
    assert not staff_allowed(value, "edit", target=target, fields=("first_name",), target_doc=doc)
    assert events == []


def test_generic_activation_denies_before_reads_even_for_eligible_target(profile_read):
    value, target, _, events = profile_read
    f = value.frappe
    doc = f.get_doc("User", target)
    assert value._staff_activation_target(
        target, f.session.user, value._staff_role_map(), doc=doc, enabled=False,
    )
    f.calls.clear()
    assert not staff_allowed(value, "activation", target=target, fields=("enabled",))
    assert not staff_allowed(value, "activation", target=target, fields=("enabled",), target_doc=doc)
    assert f.calls == []
    assert f.profile_documents == [doc]
    assert events == []


@pytest.fixture
def activation_read(profile_read):
    value, _, _, _ = profile_read
    f = value.frappe
    meta, current = f.meta["User"], f.profile_current_meta
    meta.fields["enabled"] = SimpleNamespace(
        fieldname="enabled", fieldtype="Check", options=None, permlevel=0, mask=0, read_only=1,
    )
    current.fields["enabled"] = deepcopy(meta.fields["enabled"])
    return profile_read


@pytest.mark.parametrize(("issue", "allowed"), [
    ("stock levels", True), ("different levels", True),
    ("no field write", False), ("native missing key level", False),
    ("native missing timestamp level", False), ("wrong level", False),
    ("owner", True), ("nonowner", False), ("owner case mismatch", False),
    ("unrelated role", False), ("stale ACL", False), ("malformed ACL", False),
    ("cached mask", False), ("ordinary mask", False), ("fresh mask", False),
    ("virtual", False), ("visible", False), ("editable", False),
    ("wrong fieldname", False), ("wrong type", False), ("options", False),
    ("malformed flag", False), ("malformed level", False),
    ("level disagreement", False), ("missing ordinary", False), ("missing fresh", False),
    ("same snapshot", False), ("R2 disclosure denied", False),
])
def test_reset_field_write_veto_is_private_metadata_only(activation_read, issue, allowed):
    value, target, record, events = activation_read
    f = value.frappe
    meta, current = f.meta["User"], f.profile_current_meta
    key, timestamp = "reset_password_key", "last_reset_password_key_generated_on"
    split = issue in {"different levels", "native missing key level", "native missing timestamp level"}
    for name, fieldtype, level in ((key, "Data", 1), (timestamp, "Datetime", 2 if split else 1)):
        meta.fields[name] = SimpleNamespace(
            fieldname=name, fieldtype=fieldtype, permlevel=level,
            hidden=1, read_only=1, options=None, mask=0, is_virtual=0,
        )
        current.fields[name] = deepcopy(meta.fields[name])

    # Give R2 its target safety reads on a separate level, without reset field read.
    for name in ("roles", "user_type"):
        meta.fields[name].permlevel = current.fields[name].permlevel = 4
    for snapshot in (meta, current):
        base = next(row for row in snapshot.permissions if row["permlevel"] == 0 and row["write"])
        elevated = dict(base, permlevel=1, read=0)
        snapshot.permissions = [row for row in snapshot.permissions if row["permlevel"] == 0]
        snapshot.permissions.append(dict(base, permlevel=4, write=0))
        if issue != "no field write" and not (snapshot is meta and issue == "native missing key level"):
            snapshot.permissions.append(elevated)
        if (split or issue == "wrong level") and not (
            snapshot is meta and issue == "native missing timestamp level"
        ):
            snapshot.permissions.append(dict(elevated, permlevel=2))
        if issue == "wrong level":
            snapshot.permissions.remove(elevated)
        elif issue in {"owner", "nonowner", "owner case mismatch"}:
            elevated["if_owner"] = 1
    meta.access[("read", None)] = (0, 4)
    meta.access[("write", None)] = {
        "no field write": (0,), "wrong level": (0, 2),
        "different levels": (0, 1, 2), "native missing key level": (0, 2),
        "native missing timestamp level": (0, 1),
    }.get(issue, (0, 1))

    if issue == "owner":
        record["owner"] = f.session.user
    elif issue == "owner case mismatch":
        record["owner"] = f.session.user.upper()
    elif issue == "unrelated role":
        elevated = current.permissions[-1]
        other_base = dict(elevated, role="Unrelated Staff", permlevel=0, read=1)
        current.permissions.extend((other_base, dict(elevated, role="Unrelated Staff")))
        current.permissions.remove(elevated)
    elif issue == "stale ACL":
        current.permissions[-1].update(read=1, write=0)
    elif issue == "cached mask":
        meta.masked.add(key)
    elif issue == "ordinary mask":
        meta.fields[key].mask = 1
    elif issue == "fresh mask":
        current.fields[timestamp].mask = 1
    elif issue == "missing ordinary":
        del meta.fields[key]
    elif issue == "missing fresh":
        del current.fields[timestamp]
    elif issue in {
        "virtual", "visible", "editable", "wrong fieldname", "wrong type", "options",
        "malformed flag", "malformed level", "level disagreement",
    }:
        attribute, bad = {
            "virtual": ("is_virtual", 1), "visible": ("hidden", 0),
            "editable": ("read_only", 0), "wrong fieldname": ("fieldname", "another_field"),
            "wrong type": ("fieldtype", "Data"), "options": ("options", "Email"),
            "malformed flag": ("is_virtual", 0.0), "malformed level": ("permlevel", True),
            "level disagreement": ("permlevel", 2),
        }[issue]
        setattr(current.fields[timestamp], attribute, bad)

    assert owner_staff._reset_options(value, target) == {"userId": target, "version": "target-v1"}
    if issue == "malformed ACL":
        current.permissions[-1]["write"] = "1"
    elif issue == "same snapshot":
        f.profile_current_meta = meta
    elif issue == "R2 disclosure denied":
        meta.masked.add("email")

    class MetadataOnlyTarget:
        def __getattribute__(self, name):
            if name == "doctype":
                return "User"
            if name == "owner":
                return record["owner"]
            events.append("unexpected document access")
            raise AssertionError("field evidence must not inspect User values")

    f.profile_meta_snapshots.clear()
    f.calls.clear()
    doc = MetadataOnlyTarget()
    result = staff_access._reset_fields_write_allowed(value, doc, f.session.user)
    assert result is allowed
    assert f.profile_meta_snapshots == [f.profile_current_meta]
    assert not f.profile_meta_publications
    assert not staff_allowed(value, "reset", target=target, target_doc=doc)
    assert f.target_doc_reads == [{}]
    assert events == []


@pytest.mark.parametrize("owner_only", [False, True])
@pytest.mark.parametrize("explicit_modified", [False, True], ids=["standard-modified", "explicit-modified"])
def test_reset_review_returns_only_exact_identity_and_version_without_other_authority(
    activation_read, owner_only, explicit_modified, monkeypatch,
):
    value, target, record, events = activation_read
    f = value.frappe
    meta, current = f.meta["User"], f.profile_current_meta
    current.permissions[0]["if_owner"] = int(owner_only)
    if owner_only:
        record["owner"] = f.session.user
    record["modified"] = datetime(2026, 12, 14, 1, 2, 3)
    # Disclosure can be elevated even when the only writable level is zero.
    fields = [("email", 2), ("enabled", 3)]
    if explicit_modified:
        meta.fields["modified"] = SimpleNamespace(fieldname="modified", mask=0)
        fields.append(("modified", 4))
    else:
        assert meta.get_field("modified") is current.get_field("modified") is None
    for field, level in fields:
        meta.fields[field].permlevel = level
        current.fields[field] = deepcopy(meta.fields[field])
        current.permissions.append(dict(current.permissions[0], permlevel=level, write=0))
    meta.access[("read", None)] = (0, 1, *(level for _, level in fields))
    meta.fields.pop("first_name")
    meta.masked.add("last_name")
    f.permission_rows.remove(("User", "write", None, None))
    assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
    assert not staff_allowed(value, "edit", target=target, fields=("first_name", "last_name"))
    assert not staff_allowed(value, "roles", target=target)
    assert not staff_allowed(value, "activation", target=target, fields=("enabled",))
    assert ("Has Role", "write", None, "User") not in f.permission_rows

    def forbidden(*args, **kwargs):
        events.append("forbidden side effect")
        raise AssertionError("reset review must not act")

    for name in ("sendmail", "enqueue"):
        monkeypatch.setattr(f, name, forbidden, raising=False)
    for name in ("set_value", "commit", "rollback"):
        monkeypatch.setattr(f.db, name, forbidden, raising=False)

    before = deepcopy(record)
    assert owner_staff._reset_options(value, target) == {
        "userId": target, "version": "2026-12-14 01:02:03",
    }
    assert f.profile_user_checks == [("read", True), ("write", True)]
    assert f.target_doc_reads == [{}]
    assert f.profile_meta_snapshots == [current]
    assert not f.profile_meta_publications
    assert record == before
    assert events == []
    calls = list(f.calls)
    assert not staff_allowed(value, "reset")
    assert not staff_allowed(value, "reset", target=target, target_doc=f.profile_documents[0])
    assert f.calls == calls


@pytest.mark.parametrize("issue", [
    "document read", "document write", "share only", "owner read", "owner write",
    "native parent read", "native parent write", "wrong role", "stale roles", "stale meta",
    "malformed ACL", "email mask", "enabled mask", "modified mask",
    "fresh email mask", "field drift", "malformed field", "enabled type", "email read", "enabled read",
    "modified read", "missing enabled field", "bad ID", "missing", "self",
    "standard user", "protected role", "website user", "alias", "email mismatch",
    "disabled", "bool enabled", "text enabled", "bad version", "workspace", "epoch", "both headers",
    "company drift", "sid drift", "actor drift", "actor disabled",
])
def test_reset_review_denies_without_disclosure(activation_read, issue):
    value, target, record, events = activation_read
    f = value.frappe
    meta, current = f.meta["User"], f.profile_current_meta
    if issue in {"document read", "document write"}:
        f.permission_rows.remove(("User", issue.split()[1], target, None))
    elif issue == "share only":
        f.profile_share_only = True
        f.local.flags = SimpleNamespace(has_permission_check_logs=[])
    elif issue in {"owner read", "owner write"}:
        permission = issue.split()[1]
        current.permissions.append(dict(current.permissions[0], if_owner=1))
        current.permissions[0][permission] = 0
    elif issue in {"native parent read", "native parent write"}:
        meta.access[(issue.split()[-1], None)] = (1,)
    elif issue == "wrong role":
        current.permissions[0]["role"] = "Another Role"
    elif issue == "stale roles":
        f.role_rows[f.session.user].append("Uncached Role")
    elif issue == "stale meta":
        f.profile_current_meta = meta
    elif issue == "malformed ACL":
        current.permissions[0]["write"] = "1"
    elif issue in {"email mask", "enabled mask", "modified mask"}:
        meta.masked.add(issue.split()[0])
    elif issue == "fresh email mask":
        current.fields["email"].mask = 1
    elif issue == "field drift":
        current.fields["enabled"].permlevel = 1
    elif issue == "malformed field":
        meta.fields["email"].permlevel = current.fields["email"].permlevel = True
    elif issue == "enabled type":
        meta.fields["enabled"].fieldtype = current.fields["enabled"].fieldtype = "Data"
    elif issue in {"email read", "enabled read", "modified read"}:
        field = issue.split()[0]
        if field == "modified":
            meta.fields[field] = SimpleNamespace(fieldname=field, mask=0)
        meta.fields[field].permlevel = 2
        current.fields[field] = deepcopy(meta.fields[field])
        meta.access[("read", None)] = (0, 1, 2)
    elif issue == "missing enabled field":
        current.fields.pop("enabled")
    elif issue == "bad ID":
        target = " " + target
    elif issue == "missing":
        f.documents.pop(("User", target))
    elif issue == "self":
        target = f.session.user
    elif issue == "standard user":
        target = "Administrator"
    elif issue == "protected role":
        record["roles"].append(SimpleNamespace(role="Owner"))
    elif issue == "website user":
        record["user_type"] = "Website User"
    elif issue == "alias":
        record["name"] = target.upper()
    elif issue == "email mismatch":
        record["email"] = "other@example.test"
    elif issue in {"disabled", "bool enabled", "text enabled"}:
        record["enabled"] = {"disabled": 0, "bool enabled": True, "text enabled": "1"}[issue]
    elif issue == "bad version":
        record["modified"] = "target-v1\x00"
    elif issue in {"workspace", "epoch", "both headers"}:
        headers = f.local.request.headers
        if issue != "epoch":
            headers.pop("X-Clinic-Workspace")
        if issue != "workspace":
            headers.pop("X-Clinic-Session-Epoch")
        if issue == "both headers":
            from clinic_ui.endpoints import production_read

            # Non-strict selection accepts absent headers only with one eligible workspace.
            _, _, workspace = production_read.authorize_if_selected(value, ("REC",))
            assert workspace == "REC"
    elif issue in {"company drift", "sid drift", "actor drift", "actor disabled"}:
        check = meta.get_permlevel_access

        def permlevel_access(permission_type="read", parenttype=None, user=None):
            levels = check(permission_type, parenttype=parenttype, user=user)
            if permission_type == "write":
                if issue == "company drift":
                    f.db.count = lambda doctype, filters: 2
                elif issue == "sid drift":
                    f.session.sid = "replacement-session"
                elif issue == "actor drift":
                    f.session.user = "replacement@example.test"
                else:
                    f.accounts[f.session.user]["enabled"] = 0
            return levels

        meta.get_permlevel_access = permlevel_access

    with pytest.raises(PermissionError) as denied:
        owner_staff._reset_options(value, target)
    assert denied.value.args == ("Not permitted",)
    if issue in {"bad ID", "self", "standard user", "workspace", "epoch", "both headers"}:
        assert not f.target_doc_reads
    if issue == "share only":
        assert f.profile_user_checks == [("read", True)]
        assert f.local.flags.has_permission_check_logs == []
        assert "_server_messages" not in f.local.response
    assert not f.profile_meta_publications
    assert events == []


@pytest.mark.parametrize("stored, level, owner_only, owns_target, elevated", [
    (0, 1, False, False, True),
    (1, 2, False, False, True),
    (0, 2, True, True, True),
    (1, 2, True, False, False),
    (1, 0, False, False, False),
])
def test_activation_options_requires_applicable_elevated_write(
    activation_read, stored, level, owner_only, owns_target, elevated,
):
    value, target, record, events = activation_read
    f = value.frappe
    meta, current = f.meta["User"], f.profile_current_meta
    record["enabled"] = stored
    if owns_target:
        record["owner"] = f.session.user
    if level:
        current.permissions.append(dict(
            current.permissions[0], permlevel=level, if_owner=int(owner_only), write=1,
        ))
        meta.access[("write", None)] = (0, level)
    # Names are outside this read: missing/masked fields and malformed values
    # must not introduce a name-edit prerequisite.
    meta.fields.pop("first_name")
    meta.masked.add("last_name")
    record["first_name"] = None
    assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
    assert not staff_allowed(value, "activation", target=target, fields=("enabled",))
    assert not staff_allowed(value, "edit", target=target, fields=("first_name", "last_name"))
    assert ("Has Role", "write", None, "User") not in f.permission_rows
    if elevated:
        result = owner_staff._activation_options(value, target, not bool(stored))
        assert type(result["enabled"]) is bool
        assert result == {
            "userId": target, "enabled": bool(stored), "version": "target-v1",
        }
    else:
        with pytest.raises(PermissionError):
            owner_staff._activation_options(value, target, not bool(stored))
    assert record["enabled"] == stored
    assert len(f.profile_documents) == 1
    assert f.profile_user_checks == [("read", True), ("write", True)]
    assert f.profile_meta_publications == []
    assert f.profile_meta_snapshots == [current]
    assert events == []


@pytest.mark.parametrize("issue", [
    "enabled read", "enabled write", "enabled fresh write", "enabled mask", "fresh mask",
    "email mask", "modified read", "modified mask", "stale field", "stale type",
    "editable Check", "Check options", "missing field", "stale roles", "stale meta",
    "unrelated role", "native level mismatch", "protected", "alias", "missing",
    "malformed state", "missing state", "malformed version", "no-op", "bad desired",
    "bad ID", "self", "protected ID", "company drift", "sid drift", "actor drift",
    "actor disabled", "workspace", "document write", "share only",
])
def test_activation_options_denies_without_disclosure(activation_read, issue):
    value, target, record, events = activation_read
    f = value.frappe
    meta, current = f.meta["User"], f.profile_current_meta
    elevated = dict(current.permissions[0], permlevel=2, write=1)
    current.permissions.append(elevated)
    meta.access[("write", None)] = (0, 2)
    desired = False
    if issue in {"enabled read", "enabled write", "enabled fresh write"}:
        meta.fields["enabled"].permlevel = current.fields["enabled"].permlevel = 3
        current.permissions.append(dict(
            elevated, permlevel=3, read=1, write=int(issue != "enabled fresh write"),
        ))
        if issue != "enabled read":
            meta.access[("read", None)] = (0, 1, 3)
        if issue != "enabled write":
            meta.access[("write", None)] += (3,)
    elif issue in {"enabled mask", "email mask", "modified mask"}:
        meta.masked.add(issue.split()[0])
    elif issue == "fresh mask":
        current.fields["enabled"].mask = 1
    elif issue == "modified read":
        definition = SimpleNamespace(fieldname="modified", permlevel=3, mask=0)
        meta.fields["modified"], current.fields["modified"] = definition, deepcopy(definition)
    elif issue == "stale field":
        current.fields["enabled"].permlevel = 1
    elif issue == "stale type":
        current.fields["enabled"].fieldtype = "Data"
    elif issue == "editable Check":
        meta.fields["enabled"].read_only = current.fields["enabled"].read_only = 0
    elif issue == "Check options":
        meta.fields["enabled"].options = current.fields["enabled"].options = "1"
    elif issue == "missing field":
        current.fields.pop("enabled")
    elif issue == "stale roles":
        f.role_rows[f.session.user].append("Uncached Role")
    elif issue == "stale meta":
        f.profile_current_meta = meta
    elif issue == "unrelated role":
        elevated["role"] = "Other Role"
    elif issue == "native level mismatch":
        meta.access[("write", None)] = (0, 3)
    elif issue == "protected":
        record["roles"].append(SimpleNamespace(role="Owner"))
    elif issue == "alias":
        record["name"] = target.upper()
    elif issue == "missing":
        f.documents.pop(("User", target))
    elif issue == "malformed state":
        record["enabled"] = True
    elif issue == "missing state":
        record.pop("enabled")
    elif issue == "malformed version":
        record["modified"] = None
    elif issue == "no-op":
        desired = True
    elif issue == "bad desired":
        desired = 0
    elif issue == "bad ID":
        target = " " + target
    elif issue == "self":
        target = f.session.user
    elif issue == "protected ID":
        target = "Administrator"
    elif issue in {"company drift", "sid drift", "actor drift", "actor disabled"}:
        check = meta.get_permlevel_access

        def permlevel_access(permission_type="read", parenttype=None, user=None):
            levels = check(permission_type, parenttype=parenttype, user=user)
            if permission_type == "write":
                if issue == "company drift":
                    f.db.count = lambda doctype, filters: 2
                elif issue == "sid drift":
                    f.session.sid = "replacement-session"
                elif issue == "actor drift":
                    f.session.user = "replacement@example.test"
                else:
                    f.accounts[f.session.user]["enabled"] = 0
            return levels

        meta.get_permlevel_access = permlevel_access
    elif issue == "workspace":
        f.local.request.headers.pop("X-Clinic-Workspace")
    elif issue == "document write":
        f.permission_rows.remove(("User", "write", target, None))
    elif issue == "share only":
        f.profile_share_only = True
        f.local.flags = SimpleNamespace(has_permission_check_logs=[])

    with pytest.raises(PermissionError) as denied:
        owner_staff._activation_options(value, target, desired)
    assert denied.value.args == ("Not permitted",)
    if issue in {"bad ID", "bad desired", "self", "protected ID", "workspace"}:
        assert not f.profile_documents
    if issue == "share only":
        assert f.profile_user_checks == [("read", True)]
        assert f.local.flags.has_permission_check_logs == []
        assert "_server_messages" not in f.local.response
    assert not f.profile_meta_publications
    assert events == []


@pytest.mark.parametrize("surname", ["Surname", None])
def test_profile_options_exact_projection_without_list_or_role_write(profile_read, surname):
    value, target, record, events = profile_read
    f = value.frappe
    record["last_name"] = surname
    assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
    assert ("Has Role", "write", None, "User") not in f.permission_rows
    assert [
        row["permlevel"] for row in f.meta["User"].permissions if row["write"]
    ] == [0]
    assert f.meta["Has Role"].get_permlevel_access("write", parenttype="User") == [0]
    assert owner_staff.profile_options(value, target) == {
        "userId": target, "firstName": "ชื่อ", "lastName": surname or "", "version": "target-v1",
    }
    assert len(f.profile_documents) == 1
    assert len(f.profile_company_checks) == 1
    assert f.profile_user_checks == [("read", True), ("write", True)]
    assert f.profile_meta_publications == []
    assert f.profile_meta_snapshots == [f.profile_current_meta]
    assert f.profile_current_meta is not f.meta["User"]
    assert f.profile_current_meta.fields["first_name"] is not f.meta["User"].fields["first_name"]
    assert events == []


@pytest.mark.parametrize("check", ["target", "projection"])
@pytest.mark.parametrize("malformed", [
    None, (), {}, [SimpleNamespace()], [SimpleNamespace(fieldname=0)],
    [SimpleNamespace(fieldname="")],
])
def test_profile_options_denies_unproven_user_mask_evidence(profile_read, check, malformed):
    value, target, _, events = profile_read
    meta = value.frappe.meta["User"]
    get_masked_fields = meta.get_masked_fields
    mask_reads = 0

    def get_masks(parenttype=None):
        nonlocal mask_reads
        mask_reads += 1
        if mask_reads == (1 if check == "target" else 2):
            return malformed
        return get_masked_fields(parenttype=parenttype)

    meta.get_masked_fields = get_masks
    with pytest.raises(PermissionError):
        owner_staff.profile_options(value, target)
    assert events == []


def test_profile_options_rejects_share_only_without_leaking_diagnostics(profile_read):
    value, _, _, events = profile_read
    f = value.frappe
    f.profile_share_only = True
    f.local.flags = SimpleNamespace(has_permission_check_logs=[])

    with pytest.raises(PermissionError) as denied:
        owner_staff.profile_options(value, "peer@example.test")
    with pytest.raises(PermissionError) as missing:
        owner_staff.profile_options(value, "missing@example.test")

    assert denied.value.args == missing.value.args
    assert f.profile_user_checks == [("read", True)]
    assert f.local.flags.has_permission_check_logs == []
    assert "_server_messages" not in f.local.response
    assert events == []


@pytest.mark.parametrize(("field", "level"), [("first_name", 0), ("last_name", 2), ("email", 1), ("modified", 2)])
@pytest.mark.parametrize(("scenario", "allowed"), [
    ("unmasked", True), ("stale list", False), ("revoked unmask", False),
    ("no native mask level", False), ("different level", False), ("different role", False),
    ("owner grant on nonowner", False), ("owner grant on owner", True), ("applicable grant", True),
    ("native list veto", False), ("malformed grant", False), ("malformed field", False),
    ("owner read on nonowner", False),
])
def test_profile_options_requires_applicable_current_field_grants(profile_read, field, level, scenario, allowed):
    value, target, record, events = profile_read
    f = value.frappe
    actor = f.session.user
    meta, current = f.meta["User"], f.profile_current_meta
    is_name = field in {"first_name", "last_name"}
    meta.fields[field] = SimpleNamespace(
        fieldname=field, fieldtype="Data", options=None, permlevel=level,
        mask={"unmasked": 0, "owner read on nonowner": 0, "malformed field": "1"}.get(scenario, 1),
    )
    current.fields[field] = deepcopy(meta.fields[field])
    owner_read = scenario == "owner read on nonowner"
    if level:
        read_write = dict(current.permissions[0], permlevel=level, if_owner=int(owner_read), write=int(is_name))
        current.permissions[:] = [row for row in current.permissions if row["permlevel"] != level]
        current.permissions.append(read_write)
        meta.access[("read", None)] = tuple(sorted({0, 1, level}))
        meta.access[("write", None)] = (0, level) if is_name else (0,)
    elif owner_read:
        current.permissions[0]["if_owner"] = 1
    if scenario not in {"unmasked", "stale list", "revoked unmask", "owner read on nonowner"}:
        grant_level = level + 1 if scenario == "different level" else level
        if scenario.startswith("owner grant") or scenario == "different role":
            role = "Other Clerk" if scenario == "different role" else current.permissions[0]["role"]
            mask_grant = dict(current.permissions[0], role=role, permlevel=grant_level,
                              if_owner=int(scenario.startswith("owner grant")), write=0)
            if role == "Other Clerk" and grant_level:
                current.permissions.append(dict(mask_grant, permlevel=0))
            current.permissions.append(mask_grant)
        elif scenario == "different level" and not any(row["permlevel"] == grant_level
                                                       for row in current.permissions):
            mask_grant = dict(current.permissions[0], permlevel=grant_level, write=0)
            current.permissions.append(mask_grant)
        else:
            mask_grant = next(row for row in current.permissions if row["permlevel"] == grant_level)
        mask_grant["mask"] = "1" if scenario == "malformed grant" else 1
    meta.permissions = [dict(row) for row in current.permissions]
    if scenario in {"revoked unmask", "different level", "different role", "malformed grant"}:
        cached_grant = next(row for row in meta.permissions if row["permlevel"] == level)
        cached_grant["mask"] = 1
    elif scenario == "no native mask level":
        next(row for row in meta.permissions if row["permlevel"] == level)["mask"] = 0
    meta.access[("mask", None)] = tuple({
        row["permlevel"] for row in meta.permissions
        if row["mask"] and row["role"] in f.get_roles(actor)
    })
    if scenario == "owner grant on owner":
        record["owner"] = actor
    if scenario == "native list veto":
        meta.masked.add(field)

    if allowed:
        assert owner_staff.profile_options(value, target)["userId"] == target
    else:
        with pytest.raises(PermissionError):
            owner_staff.profile_options(value, target)
    assert events == []


def test_profile_options_denies_stale_native_owner_only_write_to_name(profile_read):
    value, target, _, events = profile_read
    f = value.frappe
    meta = f.meta["User"]
    meta.fields["last_name"].permlevel = 2
    meta.access[("read", None)] = (0, 1, 2)
    meta.access[("write", None)] = (0, 2)
    current = f.profile_current_meta
    current.fields["last_name"].permlevel = 2
    current.permissions.extend([
        dict(current.permissions[0], permlevel=2, write=0),
        dict(current.permissions[0], permlevel=2, if_owner=1),
    ])
    with pytest.raises(PermissionError):
        owner_staff.profile_options(value, target)
    assert events == []


@pytest.mark.parametrize("issue", ["loader unavailable", "cached object"])
def test_profile_options_denies_without_distinct_meta_snapshot(profile_read, monkeypatch, issue):
    value, target, _, events = profile_read
    f = value.frappe
    if issue == "loader unavailable":
        monkeypatch.setitem(sys.modules, "frappe.model.meta", None)
    else:
        f.profile_current_meta = f.meta["User"]
    with pytest.raises(PermissionError):
        owner_staff.profile_options(value, target)
    assert f.profile_meta_publications == []
    assert events == []


@pytest.mark.parametrize("definition", ["mask", "permlevel"])
@pytest.mark.parametrize("changed", ["cached", "current"])
def test_profile_options_denies_conflicting_field_snapshots(profile_read, definition, changed):
    value, target, _, events = profile_read
    f = value.frappe
    cached, current = f.meta["User"], f.profile_current_meta
    changed_meta = cached if changed == "cached" else current
    if definition == "mask":
        changed_meta.fields["first_name"].mask = 1
        cached.access[("mask", None)] = (0,)
        current.permissions[0]["mask"] = cached.permissions[0]["mask"] = 1
    else:
        changed_meta.fields["first_name"].permlevel = 2
        cached.access[("read", None)] = (0, 1, 2)
        cached.access[("write", None)] = (0, 2)
        for meta in (cached, current):
            meta.permissions.append(dict(meta.permissions[0], permlevel=2))
    with pytest.raises(PermissionError):
        owner_staff.profile_options(value, target)
    assert f.profile_meta_publications == []
    assert events == []


@pytest.mark.parametrize("issue", [
    "name_read", "surname_write", "name_mask", "version_mask", "child_read",
    "exact_read", "exact_write", "unknown", "self", "builtin",
    "alias", "email_alias", "wrong_doctype", "profile", "protected", "role_effect",
    "malformed_name", "malformed_surname", "malformed_version",
    "missing_actor", "missing_sid", "company", "workspace", "legacy",
    "changed_sid", "changed_actor",
])
def test_profile_options_denies_without_disclosing_target(profile_read, issue):
    value, target, record, events = profile_read
    f = value.frappe
    meta = f.meta["User"]
    if issue == "name_read":
        meta.fields["first_name"].permlevel = 2
    elif issue == "surname_write":
        meta.fields["last_name"].permlevel = 1
    elif issue == "name_mask":
        meta.masked.add("first_name")
    elif issue == "version_mask":
        meta.masked.add("modified")
    elif issue == "child_read":
        f.meta["Has Role"].fields["role"].permlevel = 2
    elif issue in {"exact_read", "exact_write"}:
        f.permission_rows.remove(("User", issue.split("_")[1], target, None))
    elif issue == "unknown":
        target = "unknown@example.test"
    elif issue == "self":
        target = f.session.user
    elif issue == "builtin":
        target = "Administrator"
    elif issue == "alias":
        record["name"] = target.upper()
    elif issue == "email_alias":
        record["email"] = target.upper()
    elif issue == "wrong_doctype":
        get_doc = f.get_doc

        def fetch(doctype, name, **kwargs):
            doc = get_doc(doctype, name, **kwargs)
            if doctype == "User":
                doc.doctype = "Contact"
            return doc

        f.get_doc = fetch
    elif issue == "profile":
        record["role_profiles"] = [SimpleNamespace(role_profile="Managed")]
    elif issue == "protected":
        record["roles"].append(SimpleNamespace(role="Owner"))
        f.documents[("Role", "Owner")] = {"name": "Owner", "disabled": 0, "desk_access": 1}
        grant(f, "Role", "read", doc="Owner")
    elif issue == "role_effect":
        f.meta["User"].permissions.append({"role": "Clinic Cashier", "write": 1})
    elif issue == "malformed_name":
        record["first_name"] = ["Not a name"]
    elif issue == "malformed_surname":
        record["last_name"] = 7
    elif issue == "malformed_version":
        record["modified"] = None
    elif issue == "missing_actor":
        f.accounts.pop(f.session.user)
    elif issue == "missing_sid":
        f.session.sid = ""
    elif issue == "company":
        f.db.count = lambda doctype, filters: 2
    elif issue == "workspace":
        f.local.request.headers.pop("X-Clinic-Workspace")
    elif issue == "legacy":
        value._site_config.pop("clinic_ui_production_read_enabled")
    elif issue in {"changed_sid", "changed_actor"}:
        native_permission = f.has_permission

        def check(doctype, ptype="read", doc=None, **kwargs):
            allowed = native_permission(doctype, ptype, doc=doc, **kwargs)
            if doctype == "Role" and ptype == "read":
                if issue == "changed_sid":
                    f.session.sid = "replacement-session"
                else:
                    f.session.user = "replacement@example.test"
            return allowed

        f.has_permission = check

    with pytest.raises(PermissionError):
        owner_staff.profile_options(value, target)
    assert events == []


@pytest.mark.parametrize("bad_id", [None, 17, "", "x" * 141, " peer", "peer\x00", "peer\u200b"])
def test_profile_options_rejects_malformed_id_without_user_lookup(profile_read, bad_id):
    value, _, _, events = profile_read
    f = value.frappe
    user_reads = []
    get_doc = f.get_doc

    def fetch(doctype, name, **kwargs):
        if doctype == "User":
            user_reads.append(name)
        return get_doc(doctype, name, **kwargs)

    f.get_doc = fetch
    with pytest.raises(PermissionError):
        owner_staff.profile_options(value, bad_id)
    assert user_reads == []
    assert events == []


@pytest.fixture
def profile_writer(enrolled_role_edit, monkeypatch):
    value, _, events, body = enrolled_role_edit
    f, target = value.frappe, body["userId"]
    meta = f.meta["User"]
    for field in ("first_name", "last_name"):
        meta.fields[field].mask = 0
    writer = CurrentStaffEvidence(f)
    f.db._conn = writer
    f.local.role_permissions = {}
    f.cache = SimpleNamespace(hget=lambda key, user: {})
    for rows in (writer.standard["User"], meta.permissions):
        rows[0].update(create=0, write=1)
        rows[1]["write"] = 0
    meta.access[("write", None)] = (0,)
    value._site_config.pop("clinic_ui_owner_role_edit_enabled")
    value._site_config.pop("clinic_ui_owner_assignable_roles")
    record = f.documents["User", target]
    record.update(first_name="ชื่อ", middle_name=None, last_name="Surname", full_name="ชื่อ Surname",
                  creation="2026-12-14 10:00:00.123456")
    writer.accounts[target] = {field: record[field] for field in (
        "name", "email", "enabled", "user_type", "owner", "modified", "creation",
        "first_name", "middle_name", "last_name", "full_name",
    )}
    execute = writer.execute

    def project_target(sql, params=()):
        execute(sql, params)
        if "FROM `tabUser` FORCE INDEX" in sql and params == (target,):
            fields = sql.split(" FROM ")[0].removeprefix("SELECT ").split(", ")
            writer.rows = [{field: row[field] for field in fields} for row in writer.rows]

    writer.execute = project_target
    writer.grants[target] = [{"parent": target, "parenttype": "User",
                              "parentfield": "roles", "role": "Clinic Cashier"}]
    policy = dict(role_fields_match=True, employee_linked=False, portal_linked=False,
                  custom_permission_types=())
    monkeypatch.setattr(owner_assignment_freshness, "lock_assignment_native_policy_facts",
                        lambda *args, **kwargs: policy)
    link = {"safe": True}
    monkeypatch.setattr(value, "_owner_assignment_native_link_snapshot_safe", lambda target: link["safe"])
    return value, writer, f.get_doc("User", target), events, policy, link


@pytest.mark.parametrize("scenario", [
    "save", "stale", "noop", "role drift before", "role drift after", "duplicate",
    "writable roles", "writable old", "reset restamped", "reset actor", "reset timestamp",
    "normal actor", "normal timestamp", "baseline audit drift", "ambiguous table level", "stale high level",
    "projected role mutation",
])
def test_profile_transaction_with_locked_freshness(profile_writer, monkeypatch, scenario):
    from clinic_ui.core.staff_contact_membership import _Evidence, _Keys
    from clinic_ui.core.staff_contact_sync import _Binding
    from clinic_ui.runtime.staff_contact_store import _ContactStore

    from .test_staff_contact_store import (
        _INSERT, _KEY, _KEY_VERSION, _ROWS, _SCOPE, _STATUS, _UPDATE, _WITNESS, _raw_row, _signed,
    )

    value, writer, initial_doc, events, _, _ = profile_writer
    f, target = value.frappe, initial_doc.name
    f.local.db, f.local.session = f.db, f.session
    f.conf, f.flags = {"db_name": "offline", "db_type": "mariadb"}, {}
    f.db._cursor, f.db._disable_transaction_control, f.db.transaction_writes = object(), 0, 0
    f.db.auto_commit_on_many_writes = 0
    for name in ("before_commit", "after_commit", "before_rollback", "after_rollback"):
        queue = deque()
        setattr(f.db, name, SimpleNamespace(_functions=queue, add=queue.append))
    monkeypatch.setattr(value, "_staff_profile_edit_deployment_ready", lambda connection: connection is writer)
    grant(f, "User", "write")
    meta = f.meta["User"]
    meta.name, meta.fields["email"].mask = "User", 0
    meta.fields.update(
        roles=SimpleNamespace(fieldname="roles", fieldtype="Table", permlevel=1, options="Has Role"),
        defaults=SimpleNamespace(fieldname="defaults", fieldtype="Table", permlevel=0, options="DefaultValue"),
        user_emails=SimpleNamespace(fieldname="user_emails", fieldtype="Table", permlevel=1, options="User Email"),
        social_logins=SimpleNamespace(fieldname="social_logins", fieldtype="Table", permlevel=0,
                                      options="User Social Login"),
        role_profiles=SimpleNamespace(fieldname="role_profiles", fieldtype="Table MultiSelect", permlevel=1,
                                       options="User Role Profile"),
    )
    meta.access[("read", None)] = (0, 1)
    for child in ("DefaultValue", "User Email", "User Role Profile"):
        f.meta[child] = Meta({}, {}, istable=1)
        writer.doctype_tables[child] = 1
    writable = scenario in {"writable roles", "writable old"}
    if writable:
        meta.access[("write", None)] = (0, 1)
        meta.permissions[1]["write"] = writer.standard["User"][1]["write"] = 1
    def native_high_fields():
        fields = [field for field in meta.get_table_fields() if field.permlevel]
        if scenario == "stale high level":
            fields = deepcopy(fields)
            next(field for field in fields if field.fieldname == "roles").permlevel = 2
        return fields

    meta.get_high_permlevel_fields = native_high_fields

    def fresh_meta():
        current = deepcopy(meta)
        if scenario == "ambiguous table level":
            current.fields["roles"].permlevel = 2
        current.get_high_permlevel_fields = (
            lambda: [field for field in current.get_table_fields() if field.permlevel]
        )
        return current

    monkeypatch.setattr(value, "_staff_user_meta_snapshot", fresh_meta)

    raw = writer.accounts[target]
    record = f.documents["User", target]
    record.update(
        doctype="User", modified_by=target, social_logins=[],
        roles=[SimpleNamespace(
            role="Clinic Cashier", parent=target, parenttype="User", parentfield="roles",
            modified="target-v1", modified_by=target,
        )],
        defaults=[SimpleNamespace(
            defkey="Company", defvalue="Clinic", parent=target, parenttype="User", parentfield="defaults",
            modified="older", modified_by=target,
        )],
    )
    if scenario == "duplicate":
        record["roles"].append(deepcopy(record["roles"][0]))
    before = deepcopy(record)
    before_raw = dict(raw)
    loads, observations, previews, registry_rows = [], [], [], []
    witness, savepoint = _signed([]), None
    keys = _Keys(b"u" * 32, b"e" * 32, b"c" * 32)
    contact = SimpleNamespace(name="contact-1", creation="contact-created", child_name="child-1",
                              child_creation="child-created", email=target)
    execute = writer.execute

    def observed_sql(sql, params=()):
        nonlocal witness
        if sql == "SELECT DATABASE()":
            writer.rows = [("offline",)]
            return
        statement = " ".join(sql.split())
        if statement == _STATUS:
            writer.rows = [(int(savepoint is not None), 0)]
            return
        if statement == _WITNESS + " FOR UPDATE":
            assert params == (_SCOPE,)
            writer.rows = [witness]
            return
        if statement == _ROWS + " FOR UPDATE":
            assert params == (_SCOPE, 1025)
            writer.rows = list(registry_rows)
            return
        if statement == _INSERT:
            assert not registry_rows and savepoint is not None
            registry_rows.append(params)
            writer.rowcount = 1
            return
        if statement == _UPDATE:
            assert params[3:] == witness and savepoint is not None
            witness = (*witness[:3], *params[:3])
            writer.rowcount = 1
            return
        if "FROM `tabUser`" in sql and params == (target,):
            observations.append(raw["modified"])
        execute(sql, params)

    writer.execute = observed_sql

    def create_savepoint(name):
        nonlocal savepoint
        assert savepoint is None
        savepoint = name
        events.append("savepoint")

    def release_savepoint(name):
        nonlocal savepoint
        assert savepoint is not None and name == savepoint
        savepoint = None
        events.append(f"RELEASE SAVEPOINT {name}")

    def read_mapping(identity):
        assert identity == (record["name"], record["creation"], record["email"])
        return keys, _Evidence(
            _Binding(record["name"], record["creation"], contact.name, contact.creation),
            record["email"], contact.email, contact.child_name, contact.child_creation,
        )

    def contact_provider(identity, *, connection, cursor, scope):
        assert len(previews) == 1 and not loads and savepoint is not None
        assert connection is writer and cursor is f.db._cursor and scope[2] == "Clinic"
        events.append("contact ranges locked")
        store = _ContactStore(writer, scope=_SCOPE, key_version=_KEY_VERSION, key=_KEY, continuity=True)
        return store, read_mapping(identity), read_mapping

    monkeypatch.setattr(value, "_staff_profile_contact_provider", contact_provider)
    f.db.savepoint, f.db.release_savepoint = create_savepoint, release_savepoint
    if scenario == "role drift before":
        writer.grants[target][0]["role"] = "Clinic Reception"

    get_doc = f.get_doc

    def load(doctype, name, **kwargs):
        doc = get_doc(doctype, name, **kwargs)
        if (doctype, name) != ("User", target):
            return doc
        assert kwargs in ({"for_update": False}, {"for_update": True})
        doc.meta = meta
        doc.get_permlevel_access = lambda permission="write": meta.get_permlevel_access(permission)
        doc.flags = {}
        doc.roles = deepcopy(doc.roles)
        if not kwargs["for_update"]:
            previews.append(doc)
            return doc
        assert len(previews) == 1 and doc is not previews[0]
        if scenario == "baseline audit drift" and loads:
            doc.roles[0].modified_by = "different@example.test"
        loads.append(doc)

        def save():
            events.append("profile save")
            assert savepoint is not None
            f.db.transaction_writes += 1
            record.update(first_name=doc.first_name, last_name=doc.last_name,
                          full_name=f"{doc.first_name} {doc.last_name}",
                          modified="target-v2", modified_by=f.session.user)
            for row in record["defaults"]:
                row.modified, row.modified_by = record["modified"], record["modified_by"]
            # Pinned save restores the whole level-1 table after stamping it
            # if the actor lacks native write at that level.
            role = record["roles"][0]
            if scenario in {"writable roles", "reset restamped"}:
                role.modified, role.modified_by = record["modified"], record["modified_by"]
            if scenario == "reset actor":
                role.modified_by = record["modified_by"]
            if scenario == "reset timestamp":
                role.modified = record["modified"]
            if scenario == "normal actor":
                record["defaults"][0].modified_by = target
            if scenario == "normal timestamp":
                record["defaults"][0].modified = before["defaults"][0].modified
            if scenario == "projected role mutation":
                role.role = "Clinic Reception"
            raw.update({key: record[key] for key in raw})
            if scenario == "role drift after":
                writer.grants[target][0]["role"] = "Clinic Reception"

        doc.save = save
        return doc

    def rollback():
        nonlocal witness, savepoint
        events.append("rollback")
        record.update(before)
        raw.update(before_raw)
        registry_rows.clear()
        witness, savepoint = _signed([]), None
        f.db.transaction_writes = 0
        f.db.after_rollback._functions.popleft()()

    def commit():
        events.append("commit")
        assert savepoint is None
        f.db.transaction_writes = 0
        f.db.after_commit._functions.popleft()()

    f.get_doc, f.db.rollback, f.db.commit = load, rollback, commit
    body = {
        "userId": target, "version": "stale" if scenario == "stale" else "target-v1",
        "firstName": before["first_name"] if scenario == "noop" else "Jo",
        "lastName": before["last_name"],
    }
    if scenario in {
        "role drift before", "duplicate", "baseline audit drift", "ambiguous table level", "stale high level",
    }:
        with pytest.raises(PermissionError):
            staff_profile_edit._update_profile(value, body, "csrf")
        assert "profile save" not in events
        if scenario == "role drift before":
            assert "target-v1" in observations
    else:
        result = staff_profile_edit._update_profile(value, body, "csrf")
        assert "target-v1" in observations
        if scenario not in {"noop", "stale"}:
            assert events.count("profile save") == 1
            assert loads[-1] is not loads[-2] and loads[-1].modified == "target-v2"
        else:
            assert "profile save" not in events and "target-v2" not in observations
        if scenario in {
            "role drift after", "writable old", "reset restamped", "reset actor", "reset timestamp",
            "normal actor", "normal timestamp", "projected role mutation",
        }:
            assert result == {"code": "WRITE_UNCERTAIN"}
        elif scenario == "stale":
            assert result == {"code": "STALE_VERSION"}
        else:
            assert result == {**body, "version": "target-v1" if scenario == "noop" else "target-v2"}
        if scenario in {"save", "writable roles", "role drift after"}:
            assert "target-v2" in observations
    if scenario in {"save", "writable roles"}:
        assert events[-1] == "commit"
        row = _raw_row(*read_mapping((target, before["creation"], target)))
        assert registry_rows == [row] and witness == _signed([row], generation=5)
        assert record["first_name"] == "Jo" and record["roles"][0].role == "Clinic Cashier"
        assert record["defaults"][0].modified == record["modified"] == "target-v2"
        assert record["defaults"][0].modified_by == f.session.user
        assert (record["roles"][0].modified, record["roles"][0].modified_by) == (
            ("target-v2", f.session.user) if writable else ("target-v1", target)
        )
    else:
        assert "commit" not in events and events[-1] == "rollback"
        assert record == before
        assert registry_rows == [] and witness == _signed([])


@pytest.mark.parametrize(("change", "allowed"), [
    ("no role write", True), ("independent name levels", True), ("conditional owner", True),
    ("conditional nonowner", False), ("conditional parent nonowner", False),
    ("parent read", False), ("parent write", False), ("first name native read", False),
    ("last name native write", False), ("first name locked write", False),
    ("last name locked read", False), ("first name masked", False), ("last name masked", False),
    ("missing metadata", False), ("malformed level", False), ("malformed native levels", False),
    ("unavailable mask list", False), ("role cache unavailable", False),
    ("actor disabled", False), ("actor roles", False), ("connection", False), ("session", False),
    ("target roles", False), ("role drift", False), ("acl drift", False),
    ("name", False), ("email", False), ("owner", False), ("modified", False),
    ("creation", False),
    ("enabled", False), ("user_type", False), ("first_name", False), ("middle_name", False),
    ("last_name", False), ("full_name", False), ("alias", False),
    ("company", False), ("company share", False), ("role share", False), ("scoped permission", False),
    ("employee_linked", False), ("portal_linked", False), ("snapshot link", False),
    ("role field shape", False), ("lock unavailable", False),
])
def test_profile_freshness_corroborates_locked_evidence(profile_writer, change, allowed):
    value, writer, doc, events, policy, link = profile_writer
    f, actor = value.frappe, value.frappe.session.user
    meta = f.meta["User"]
    target = writer.accounts[doc.name]
    role = f.role_rows[actor][0]
    if change in {
        "independent name levels", "conditional owner", "conditional nonowner",
        "first name native read", "last name native write", "first name locked write", "last name locked read",
    }:
        for field, level in (("first_name", 2), ("last_name", 3)):
            meta.fields[field] = SimpleNamespace(fieldname=field, fieldtype="Data", options=None,
                                                 permlevel=level, mask=0)
            row = dict(writer.standard["User"][0], role=role, permlevel=level,
                       if_owner=int(change.startswith("conditional") and field == "last_name"))
            if (change, field) == ("first name locked write", "first_name"):
                row["write"] = 0
            if (change, field) == ("last name locked read", "last_name"):
                row["read"] = 0
            writer.standard["User"].append(row)
            meta.permissions.append(dict(row))
        meta.access[("read", None)] = (0, 1, 3) if change == "first name native read" else (0, 1, 2, 3)
        meta.access[("write", None)] = (0, 2) if change == "last name native write" else (0, 2, 3)
    if change == "conditional owner":
        doc.owner = target["owner"] = actor
    elif change in ("conditional parent nonowner", "parent read", "parent write"):
        flag = {"conditional parent nonowner": "if_owner", "parent read": "read", "parent write": "write"}[change]
        writer.standard["User"][0][flag] = meta.permissions[0][flag] = int(flag == "if_owner")
    elif change.endswith(" masked"):
        meta.masked.add(change.removesuffix(" masked").replace(" ", "_"))
    elif change == "missing metadata":
        meta.fields.pop("first_name")
    elif change == "malformed level":
        meta.fields["last_name"] = SimpleNamespace(fieldname="last_name", fieldtype="Data", options=None,
                                                   permlevel=False, mask=0)
    elif change == "malformed native levels":
        meta.access[("write", None)] = (False, 0)
    elif change == "unavailable mask list":
        meta.get_masked_fields = lambda: None
    elif change == "role cache unavailable":
        f.local.role_permissions = None
    elif change == "actor disabled":
        writer.accounts[actor]["enabled"] = 0
    elif change == "actor roles":
        writer.grants[actor] = []
    elif change == "connection":
        f.db._conn = object()
    elif change == "session":
        f.session.user = doc.name
    elif change == "target roles":
        writer.grants[doc.name][0]["role"] = "Clinic Reception"
    elif change == "role drift":
        writer.role_docs["Clinic Cashier"]["disabled"] = 1
    elif change == "acl drift":
        writer.standard["User"][0]["mask"] = 1
    elif change == "creation":
        target["creation"] = "2026-12-14 10:00:00.123457"
    elif change in ("name", "email", "owner", "modified", "first_name", "middle_name", "last_name", "full_name"):
        target[change] = "different"
    elif change == "enabled":
        target["enabled"] = 0
    elif change == "user_type":
        target["user_type"] = "Website User"
    elif change == "alias":
        doc.email = target["email"] = "alias@example.test"
    elif change == "company":
        writer.companies.append({"name": "Other", "is_group": 0})
    elif change in ("company share", "role share"):
        key = ("Company", "Clinic") if change == "company share" else ("Role", "Clinic Cashier")
        writer.share_snapshot[key] = [{"name": "share", "user": actor, "everyone": 0, "is_actor": 1,
                                       "read": 1, "write": 0, "share": 0, "submit": 0}]
    elif change == "scoped permission":
        writer.user_permission_current = [{"name": "permission", "allow": "User", "for_value": doc.name,
                                           "applicable_for": "User", "is_default": 0, "hide_descendants": 1}]
    elif change in ("employee_linked", "portal_linked"):
        policy[change] = True
    elif change == "snapshot link":
        link["safe"] = False
    elif change == "role field shape":
        policy["role_fields_match"] = False
    elif change == "lock unavailable":
        writer.lock_failure = True

    assert staff_creation_freshness.staff_profile_edit_current(
        value, writer, actor, doc, {"Clinic Cashier"}, "Clinic",
    ) is allowed
    assert events == []


@pytest.mark.parametrize(("field", "level"), [("first_name", 0), ("last_name", 2)])
@pytest.mark.parametrize(("change", "allowed"), [
    ("stale empty list", False), ("owner only nonowner", False), ("owner only owner", True),
    ("native revoked", False), ("locked revoked", False), ("unrelated level", False),
    ("unrelated role", False), ("malformed field flag", False), ("missing field flag", False),
    ("malformed locked flag", False), ("malformed native levels", False),
    ("list still masks field", False), ("proven grant", True), ("ordinary unmasked", True),
])
def test_profile_freshness_requires_applicable_unmask_grant(profile_writer, field, level, change, allowed):
    value, writer, doc, events, _, _ = profile_writer
    f = value.frappe
    actor = f.session.user
    meta = f.meta["User"]
    definition = SimpleNamespace(fieldname=field, fieldtype="Data", options=None, permlevel=level,
                                 mask={"ordinary unmasked": 0, "malformed field flag": "1"}.get(change, 1))
    if change == "missing field flag":
        del definition.mask
    meta.fields[field] = definition
    if level:
        row = dict(writer.standard["User"][0], permlevel=level)
        writer.standard["User"].append(row)
        meta.permissions.append(dict(row))
        meta.access[("read", None)] = (0, 1, level)
        meta.access[("write", None)] = (0, level)
    grant_level = 1 if change == "unrelated level" else level
    if change not in ("stale empty list", "ordinary unmasked"):
        locked_rows = writer.standard["User"]
        owner_only = change.startswith("owner only")
        other_role = change == "unrelated role"
        if owner_only or other_role:
            locked = dict(locked_rows[0], permlevel=grant_level, read=1, write=0,
                          role="Other Clerk" if other_role else f.role_rows[actor][0],
                          if_owner=int(owner_only))
            if other_role and grant_level:
                locked_rows.append(dict(locked, permlevel=0))
                meta.permissions.append(dict(locked, permlevel=0))
            native = dict(locked)
            locked_rows.append(locked)
            meta.permissions.append(native)
        else:
            locked, native = next((locked, native) for locked, native in zip(locked_rows, meta.permissions)
                                  if locked["permlevel"] == grant_level)
        native["mask"] = "1" if change == "malformed locked flag" else 1
        locked["mask"] = 0 if change == "locked revoked" else native["mask"]
    meta.access[("mask", None)] = {
        "stale empty list": (), "native revoked": (), "ordinary unmasked": (),
        "unrelated level": (grant_level,), "malformed native levels": (level, "1"),
    }.get(change, (level,))
    if change == "owner only owner":
        doc.owner = writer.accounts[doc.name]["owner"] = actor
    elif change == "list still masks field":
        meta.masked.add(field)

    assert staff_creation_freshness.staff_profile_edit_current(
        value, writer, actor, doc, {"Clinic Cashier"}, "Clinic",
    ) is allowed
    assert events == []


@pytest.fixture
def activation_writer(activation_read, monkeypatch):
    value, target, record, events = activation_read
    f = value.frappe
    writer = CurrentStaffEvidence(f)
    f.db._conn = writer
    f.local.role_permissions = {}
    f.cache = SimpleNamespace(hget=lambda key, user: {})
    meta = f.meta["User"]
    for rows in (writer.standard["User"], meta.permissions):
        rows[0].update(create=0, write=1)
        rows[1]["write"] = 0
        rows.append(dict(rows[1], permlevel=2, read=0, write=1))
    meta.access.update({("read", None): (0, 1), ("write", None): (0, 2), ("create", None): ()})
    f.profile_current_meta.permissions = deepcopy(meta.permissions)
    f.profile_current_meta.access = dict(meta.access)
    writer.accounts[target] = {field: record[field] for field in (
        "name", "email", "enabled", "user_type", "owner", "modified",
    )}
    writer.grants[target] = [{"parent": target, "parenttype": "User",
                              "parentfield": "roles", "role": "Clinic Cashier"}]
    monkeypatch.setattr(owner_assignment_freshness, "lock_assignment_native_policy_facts",
                        lambda *args, **kwargs: dict(
                            role_fields_match=True, employee_linked=False, portal_linked=False,
                            custom_permission_types=(),
                        ))
    monkeypatch.setattr(value, "_owner_assignment_native_link_snapshot_safe", lambda target: True)
    return value, writer, target, record, events


@pytest.mark.parametrize(("stored", "enabled"), [(0, True), (1, False)])
def test_activation_freshness_accepts_reviewed_transition_without_other_write_authority(
    activation_writer, stored, enabled,
):
    value, writer, target, record, events = activation_writer
    f = value.frappe
    writer.accounts[target]["enabled"] = record["enabled"] = stored
    f.meta["User"].fields.pop("first_name")
    f.meta["User"].masked.add("last_name")
    assert ("User", "create", None, None) not in f.permission_rows
    assert ("Has Role", "write", None, "User") not in f.permission_rows
    rows = writer.standard["User"]
    assert {(row["role"], row["permlevel"], row["if_owner"]) for row in rows} == {
        (f.role_rows[f.session.user][0], 0, 0), (f.role_rows[f.session.user][0], 1, 0),
        (f.role_rows[f.session.user][0], 2, 0),
    }
    for meta in (f.meta["User"], f.profile_current_meta):
        assert meta.permissions == rows
        assert {meta.get_field(name).permlevel for name in ("roles", "user_type")} == {1}
        for permission, expected in (("read", {0, 1}), ("write", {0, 2}), ("create", set())):
            assert {row["permlevel"] for row in rows if row[permission]} == expected
            assert set(meta.get_permlevel_access(permission, user=f.session.user)) == expected
    assert owner_staff._activation_options(value, target, enabled) == {
        "userId": target, "enabled": bool(stored), "version": "target-v1",
    }
    assert staff_creation_freshness.staff_activation_current(
        value, writer, f.session.user, f.profile_documents[0], {"Clinic Cashier"}, "Clinic",
        enabled=enabled,
    ) is True
    assert record["enabled"] == writer.accounts[target]["enabled"] == stored
    assert any("FROM `tabUser`" in sql and "FOR UPDATE" in sql for sql in writer.statements)
    assert events == []


@pytest.mark.parametrize(("stored", "locked", "enabled"), [
    (1, 1, 0), (0, 0, 1), (1, 1, "false"), (1, 1, None),
    (0, 0, False), (1, 1, True), (1, 0, False), (0, 1, True),
    (0, False, True), (1, True, False), (False, 0, True), (True, 1, False),
    ("1", "1", False), (1.0, 1.0, False), (2, 2, False), (None, None, True),
])
def test_activation_freshness_rejects_invalid_or_stale_state(activation_writer, stored, locked, enabled):
    value, writer, target, record, events = activation_writer
    f = value.frappe
    record["enabled"] = stored
    writer.accounts[target]["enabled"] = locked
    assert staff_creation_freshness.staff_activation_current(
        value, writer, f.session.user, f.get_doc("User", target), {"Clinic Cashier"}, "Clinic",
        enabled=enabled,
    ) is False
    assert events == []


@pytest.mark.parametrize("change", [
    "missing user", "name", "email", "owner", "user_type", "modified", "absent version",
    "duplicate roles", "missing roles", "changed roles", "wrong role parent", "role disabled",
    "document roles", "actor disabled", "actor roles", "actor changed", "actor changed late",
    "connection changed", "company changed", "wrong company", "scoped permission", "lock failure",
])
def test_activation_freshness_rejects_drift_in_locked_evidence(activation_writer, monkeypatch, change):
    value, writer, target, record, events = activation_writer
    f = value.frappe
    actor = f.session.user
    company = "Clinic"
    roles = writer.grants[target]
    if change == "missing user":
        writer.accounts.pop(target)
    elif change in ("name", "email", "owner", "user_type", "modified"):
        writer.accounts[target][change] = "changed"
    elif change == "absent version":
        record["modified"] = writer.accounts[target]["modified"] = None
    elif change == "duplicate roles":
        roles.append(dict(roles[0]))
    elif change == "missing roles":
        roles.clear()
    elif change == "changed roles":
        roles[0]["role"] = "Clinic Reception"
    elif change == "wrong role parent":
        roles[0]["parent"] = target.upper()
    elif change == "role disabled":
        writer.role_docs["Clinic Cashier"]["disabled"] = 1
    elif change == "document roles":
        record["roles"] = [SimpleNamespace(role="Clinic Reception")]
    elif change == "actor disabled":
        writer.accounts[actor]["enabled"] = 0
    elif change == "actor roles":
        writer.grants[actor].clear()
    elif change == "actor changed":
        f.session.user = target
    elif change == "actor changed late":
        def change_actor(*args):
            f.session.user = target
            return True
        monkeypatch.setattr(value, "_owner_assignment_native_link_snapshot_safe", change_actor)
    elif change == "connection changed":
        f.db._conn = object()
    elif change == "company changed":
        writer.companies.append({"name": "Other", "is_group": 0})
    elif change == "wrong company":
        company = "Other"
    elif change == "scoped permission":
        writer.user_permission_current = [{"name": "permission", "allow": "User", "for_value": target,
                                           "applicable_for": "User", "is_default": 0, "hide_descendants": 1}]
    elif change == "lock failure":
        writer.lock_failure = True
    assert staff_creation_freshness.staff_activation_current(
        value, writer, actor, f.get_doc("User", target), {"Clinic Cashier"}, company, enabled=False,
    ) is False
    assert events == []


@pytest.mark.parametrize(("change", "allowed"), [
    ("level one", True), ("actual enabled level", True), ("base read missing", False),
    ("base write missing", False), ("base native read missing", False), ("base native write missing", False),
    ("field read missing", False), ("field write missing", False),
    ("field native read missing", False), ("field native write missing", False),
    ("no elevated", False), ("elevated mismatch", False), ("unrelated elevated role", False),
    ("owner matched", True), ("owner unmatched", False), ("field owner unmatched", False),
    ("acl drift after review", False), ("masked", False), ("stale mask list", False),
    ("native unmask missing", False), ("owner unmask unmatched", False), ("unmask corroborated", True),
    ("missing definition", False), ("wrong field name", False), ("wrong field type", False),
    ("unexpected options", False), ("not read only", False), ("malformed read only", False),
    ("malformed field level", False), ("malformed mask", False), ("malformed native levels", False),
])
def test_activation_freshness_requires_applicable_user_field_authority(
    activation_writer, monkeypatch, change, allowed,
):
    value, writer, target, record, events = activation_writer
    f = value.frappe
    actor = f.session.user
    meta = f.meta["User"]
    field = meta.get_field("enabled")
    locked, native = writer.standard["User"], meta.permissions
    if change == "level one":
        locked.pop()
        native.pop()
        locked[1]["write"] = native[1]["write"] = 1
        meta.access[("write", None)] = (0, 1)
    elif change in ("base read missing", "base write missing"):
        permission = change.split()[1]
        locked[0][permission] = native[0][permission] = 0
    elif change in ("base native read missing", "base native write missing"):
        permission = change.split()[2]
        meta.access[(permission, None)] = (1,) if permission == "read" else (2,)
    elif change.startswith("field ") or change == "actual enabled level":
        field.permlevel = 3
        meta.access[("read", None)] = (0, 1) if change == "field native read missing" else (0, 1, 3)
        meta.access[("write", None)] = (0, 2) if change == "field native write missing" else (0, 2, 3)
        row = dict(locked[0], permlevel=3, read=int(change != "field read missing"),
                   write=int(change != "field write missing"), if_owner=int(change == "field owner unmatched"))
        locked.append(row)
        native.append(dict(row))
    elif change == "no elevated":
        locked[2].update(read=1, write=0)
        native[2].update(read=1, write=0)
        meta.access[("read", None)] = (0, 1, 2)
        meta.access[("write", None)] = (0,)
    elif change == "elevated mismatch":
        meta.access[("write", None)] = (0, 3)
    elif change == "unrelated elevated role":
        # Keep the stale native level hint; no applicable locked row supports it.
        other_role = "Other Clerk"
        locked.append(dict(locked[0], role=other_role, write=0))
        native.append(dict(locked[-1]))
        locked[2]["role"] = native[2]["role"] = other_role
    elif change in ("owner matched", "owner unmatched"):
        locked[2]["if_owner"] = native[2]["if_owner"] = 1
        if change == "owner matched":
            record["owner"] = writer.accounts[target]["owner"] = actor
    elif change == "acl drift after review":
        assert owner_staff._activation_options(value, target, False)["enabled"] is True
        # Valid locked ACL change, without revoking any required grant.
        locked[2]["read"] = 1
    elif change == "masked":
        meta.masked.add("enabled")
    elif change in ("stale mask list", "native unmask missing", "owner unmask unmatched", "unmask corroborated"):
        field.mask = 1
        locked[0]["mask"] = native[0]["mask"] = int(change != "stale mask list")
        meta.access[("mask", None)] = () if change == "native unmask missing" else (0,)
        if change == "owner unmask unmatched":
            locked.append(dict(locked[0], write=0, if_owner=1))
            native.append(dict(locked[-1]))
            locked[0]["mask"] = native[0]["mask"] = 0
    elif change == "missing definition":
        meta.fields.pop("enabled")
    elif change == "malformed native levels":
        meta.access[("write", None)] = (0, 2, True)
    else:
        attribute, bad = {
            "wrong field name": ("fieldname", "disabled"), "wrong field type": ("fieldtype", "Int"),
            "unexpected options": ("options", "other"), "not read only": ("read_only", 0),
            "malformed read only": ("read_only", "1"), "malformed field level": ("permlevel", True),
            "malformed mask": ("mask", "0"),
        }[change]
        setattr(field, attribute, bad)
    if change in ("unrelated elevated role", "acl drift after review"):
        write_checks = []
        get_levels = meta.get_permlevel_access

        def observe_levels(permission, *, user):
            if permission == "write":
                write_checks.append(user)
            return get_levels(permission, user=user)

        monkeypatch.setattr(meta, "get_permlevel_access", observe_levels)
    doc = f.profile_documents[0] if f.profile_documents else f.get_doc("User", target)
    assert staff_creation_freshness.staff_activation_current(
        value, writer, actor, doc, {"Clinic Cashier"}, "Clinic", enabled=False,
    ) is allowed
    if change == "unrelated elevated role":
        assert write_checks == [actor]
    elif change == "acl drift after review":
        assert write_checks == []
        native[2]["read"] = 1
        meta.access[("read", None)] = (0, 1, 2)
        assert staff_creation_freshness.staff_activation_current(
            value, writer, actor, doc, {"Clinic Cashier"}, "Clinic", enabled=False,
        ) is True
        assert write_checks == [actor]
    assert events == []


def test_profile_options_stays_internal(profile_read, monkeypatch):
    value, _, _, _ = profile_read
    f = value.frappe
    whitelisted = []

    def whitelist(**options):
        def register(fn):
            whitelisted.append(fn.__name__)
            return fn
        return register

    f.whitelist = whitelist
    monkeypatch.setitem(sys.modules, "frappe", f)
    for module in ("clinic_ui.api.patients", "clinic_ui.api.owner_staff"):
        monkeypatch.setitem(sys.modules, module, None)
        sys.modules.pop(module)
    rpc = importlib.import_module("clinic_ui.api.owner_staff")
    assert not hasattr(rpc, "profile_options")
    assert not hasattr(rpc, "staff_profile_edit_current")
    assert not hasattr(rpc, "_activation_options")
    assert not hasattr(rpc, "_update_activation")
    assert hasattr(rpc, "activation_options")
    assert hasattr(rpc, "activation_status")
    assert hasattr(rpc, "update_activation")
    assert "profile_options" not in whitelisted
    assert "staff_profile_edit_current" not in whitelisted
    assert "activation_options" in whitelisted
    assert "activation_status" in whitelisted
    assert "update_activation" in whitelisted
    assert "role_options" in whitelisted


def test_fresh_role_revocation_denies_while_account_remains_enabled():
    value = gateway()
    grant(value.frappe, "User", "create")
    assert staff_allowed(value, "create")
    value.frappe.role_rows["manager@example.test"] = []
    assert value.frappe.accounts["manager@example.test"]["enabled"] == 1
    assert not staff_allowed(value, "create")
    value.frappe.role_rows["manager@example.test"] = ["Manager", "Manager"]
    assert not staff_allowed(value, "create")


def test_manager_admin_custom_and_owner_names_have_no_extra_authority():
    for principal in ("Manager", "Clinic Admin", "Custom Role", "Owner", "System Manager"):
        actor = f"{principal.lower().replace(' ', '.')}@example.test"
        value = gateway(actor=actor, roles=(principal,))
        value.frappe.accounts[actor] = {"name": actor, "enabled": 1, "user_type": "System User"}
        value.frappe.documents[("User", actor)]["name"] = actor
        assert not staff_allowed(value, "create")
        assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
        grant(value.frappe, "User", "create")
        assert staff_allowed(value, "create")
        assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
        grant(value.frappe, "User", "read")
        grant(value.frappe, "Has Role", "read", parent_doctype="User")
        assert staff_allowed(value, "list", fields=DIRECTORY_FIELDS)


def test_builtin_administrator_and_guest_are_explicitly_excluded():
    for actor in ("Administrator", "Guest"):
        value = gateway(actor=actor, roles=("System Manager",))
        value.frappe.cached_roles[actor] = ("System Manager", "All", "Desk User")
        grant(value.frappe, "User", "create")
        grant(value.frappe, "User", "read")
        grant(value.frappe, "Has Role", "read", parent_doctype="User")
        assert not value._staff_active_actor()
        assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
        assert not staff_allowed(value, "create")
        if actor == "Administrator":
            value.frappe.cached_roles[actor] += ("Role Catalog Entry",)
            assert not staff_allowed(value, "list", fields=DIRECTORY_FIELDS)
            value.frappe.get_roles = lambda user: (_ for _ in ()).throw(
                AssertionError("Administrator roles must not be resolved")
            )
            assert not value._staff_active_actor()


def test_missing_sid_disabled_actor_and_unknown_action_deny():
    value = gateway()
    grant(value.frappe, "User", "create")
    assert staff_allowed(value, "create")
    assert not staff_allowed(value, "unknown")
    value.frappe.session.sid = ""
    assert not staff_allowed(value, "create")
    value.frappe.session.sid = "sid-1"
    value.frappe.accounts[value.frappe.session.user]["enabled"] = 0
    assert not staff_allowed(value, "create")


def test_roles_fail_before_native_reads_and_privileged_targets_reject_with_control():
    value = gateway()
    assert not staff_allowed(value, "roles", target="peer@example.test",
                             roles=("Clinic Reception",), fields=("roles",))
    assert not staff_allowed(value, "activation", target="peer@example.test")
    assert not staff_allowed(value, "reset", target="peer@example.test")
    assert value.frappe.calls == []
    add_role_user_target(value, name="Administrator")
    grant(value.frappe, "User", "write")
    assert not staff_allowed(value, "edit", target="Administrator", fields=("first_name",))
    add_role_user_target(value)
    assert staff_allowed(value, "edit", target="peer@example.test", fields=("first_name",))


def test_practitioner_draft_uses_exact_native_create_checks():
    value = gateway()
    for doctype, ptype in (
        ("Healthcare Practitioner", "read"),
        ("Healthcare Practitioner", "create"),
        ("Medical Department", "read"),
    ):
        grant(value.frappe, doctype, ptype)
    assert staff_allowed(value, "practitioner")
    assert not staff_allowed(value, "practitioner", fields=("email",))
    value.frappe.documents[("Medical Department", "D-1")] = {"name": "D-1"}
    assert not staff_allowed(value, "practitioner", target="D-1")
    grant(value.frappe, "Medical Department", "read", doc="D-1")
    assert staff_allowed(value, "practitioner", target="D-1")
    grant(value.frappe, "Medical Department", "read", doc="D-missing")
    assert not staff_allowed(value, "practitioner", target="D-missing")

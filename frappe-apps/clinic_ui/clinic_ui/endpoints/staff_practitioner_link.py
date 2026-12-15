"""Internal preflight and writer evidence for linking a new User."""

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from clinic_ui.core import doctor_hours, owner_doctor_profile
from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import owner_doctor_access, owner_doctor_finish
from clinic_ui.runtime import staff_access, staff_creation_freshness


_PRACTITIONER = "Healthcare Practitioner"
_TABLE = "practitioner_schedules"
_CHILD = "Practitioner Service Unit Schedule"
_ATTACHMENT_KEYS = ("name", "parent", "parenttype", "parentfield", "schedule", "service_unit")
_LINK = {"user_id": doctor_hours._PRACTITIONER["user_id"]}
_READ_FIELDS = {
    key: owner_doctor_profile._PRACTITIONER[key]
    for key in ("first_name", "last_name", "practitioner_name", "status", "user_id")
}
_BYPASS_FLAGS = (
    "ignore_permissions", "ignore_validate", "ignore_links", "ignore_mandatory",
    "ignore_validate_update_after_submit",
)
_SAVEPOINT = "clinic_staff_practitioner_link"
_PASSWORD_EXISTS = "select 1 from `__Auth` where doctype = 'User' and name = %s limit 1"


@dataclass(frozen=True)
class PractitionerLinkIntent:
    practitioner_name: str
    expected_modified: str


def require_create_authority(gateway, actor, sid, roles):
    """A mapped DOC role never substitutes for independent User/role authority."""
    frappe = gateway.frappe
    _require_actor(frappe, actor, sid)
    gateway.refresh_site_config()
    role_map = gateway._staff_role_map()
    prefix = "clinic_ui_owner_staff_create"
    site = gateway.site
    if (
        not _identifier(site) or len(roles) != 1 or not isinstance(role_map, dict)
        or gateway.setting(prefix + "_enabled") is not True
        or gateway.setting(prefix + "_site") != site
        or gateway.setting(prefix + "_hooks_reviewed_site") != site
        or not gateway._staff_active_actor()
        or not gateway.owner_staff_create_authorized(actor)
        or not gateway._staff_create_fields_authorized(staff_access.CREATE_FIELDS, user=actor)
    ):
        raise frappe.PermissionError
    role, = roles
    mapped = role_map.get("DOC")
    if (
        not isinstance(mapped, (list, tuple)) or tuple(mapped) != roles
        or not all(isinstance(values, (tuple, list)) for values in role_map.values())
        or any(role.casefold() in {name.casefold() for name in values}
               for code, values in role_map.items() if code != "DOC")
        or not staff_access.eligible_role(role)
        or not gateway.staff_role_edit_effects_safe(roles)
    ):
        raise frappe.PermissionError
    role_doc = doctor_hours.exact_doc(frappe, "Role", role, lock=True)
    _require_normal_doc(frappe, role_doc, "Role")
    role_doc.check_permission("read")
    if (role_doc.disabled != 0 or role_doc.desk_access != 1
            or not gateway._fields_readable(frappe.get_meta("Role"), ("disabled", "desk_access"))):
        raise frappe.PermissionError
    _require_actor(frappe, actor, sid)


def stock_link_runtime(gateway):
    """Check reviewed source/dispatch overlap, not deployment qualification."""
    from frappe import permissions
    from frappe.core.doctype.user_permission import user_permission
    from frappe.model.document import get_controller
    from frappe.model import naming
    from healthcare.healthcare.doctype.healthcare_practitioner import healthcare_practitioner

    from clinic_ui.runtime.owner_assignment_site_policy import _hook_graph

    f = gateway.frappe
    site = gateway.site
    if (
        not _identifier(site)
        or gateway.setting("clinic_ui_owner_doctor_finish_hooks_reviewed_site") != site
        or gateway.setting("clinic_ui_owner_doctor_finish_reuse_hooks_reviewed_site") != site
        or f.in_test or _hook_graph(f) is None
    ):
        return False
    if any(sha256(Path(module.__file__).read_bytes()).hexdigest() != digest for module, digest in (
        (healthcare_practitioner, "55f01ecd6a3dd1c2954a9e9c79cb6ecccf8e78add473fec907c126b02c18a0b2"),
        (permissions, "403a611e0c4d65b0a91eefe633b8700e8550e5ac6cd20ce2c53df6c15d9167cb"),
        (user_permission, "79331ad9c35f82701975111eaad8dd572a31d6039876509f6b200b0c0cdf610d"),
        (naming, "9cf7a22f359c975fec3e6fcd3b71fe056b1d2906675ea5487ce060829793572f"),
    )):
        return False
    if (get_controller(_PRACTITIONER) is not healthcare_practitioner.HealthcarePractitioner
            or get_controller("User Permission") is not user_permission.UserPermission):
        return False
    scopes = (_PRACTITIONER, "User Permission")
    for hooks in (f.get_doc_hooks(), *(f.get_hooks(key, default={}) for key in (
        "doc_events", "override_doctype_class", "extend_doctype_class", "has_permission",
    ))):
        if not isinstance(hooks, dict) or any(hooks.get(scope) for scope in scopes):
            return False
    return True


def require_user_proposal(frappe, user, email, roles):
    _require_normal_doc(frappe, user, "User")
    user._set_defaults()
    if (
        user.name or user.flags.get("name_set") or user.email != email or user.get("amended_from")
        or user.get("enabled") != 1 or user.get("user_type") != "System User"
        or user.get("new_password") or user.get("send_welcome_email") != 0
        or user.get("is_admin") or user.get("is_guest")
        or user.get("role_profile_name") or user.get("role_profiles")
        or not isinstance(user.roles, list) or tuple(row.get("role") for row in user.roles) != roles
    ):
        raise frappe.PermissionError
    _require_no_attachment_effect(frappe, user)


def require_insert_naming(frappe, doctype):
    """Deny competing naming rules, including observed native cached rules."""
    meta = frappe.get_meta(doctype)
    hooks = frappe.get_doc_hooks()
    if (
        meta.autoname not in (None, "") or meta.issingle or meta.is_virtual
        or any(hooks.get(target, {}).get(event) for target in (doctype, "*")
               for event in ("before_insert", "before_naming", "autoname"))
        or frappe.db.exists("Document Naming Rule", {"document_type": doctype, "disabled": 0})
        or frappe.client_cache.get_value(f"document_naming_rule_map::{doctype}") not in (None, [])
        or frappe.db.exists("Server Script", {
            "reference_doctype": doctype, "script_type": "DocType Event",
            "doctype_event": "Before Insert", "disabled": 0,
        })
    ):
        raise frappe.PermissionError
    scripts = frappe.client_cache.get_value("server_script_map")
    if scripts is not None and (not isinstance(scripts, dict)
            or not isinstance(scripts.get(doctype, {}), dict)
            or scripts.get(doctype, {}).get("Before Insert")):
        raise frappe.PermissionError


def require_grant_scope(frappe):
    require_insert_naming(frappe, "User Permission")
    meta = frappe.get_meta("User Permission")
    if meta.get_table_fields(include_computed=True) or any(
        field.fieldtype in ("Attach", "Attach Image") or getattr(field, "is_virtual", 0)
        for field in meta.fields
    ):
        raise frappe.PermissionError


def _require_no_attachment_effect(frappe, doc):
    # The stock wildcard on_update hook may create or reattach Files.
    if any(doc.get(field.fieldname) or getattr(field, "default", None) or getattr(field, "fetch_from", None)
           for field in frappe.get_meta(doc.doctype).fields
           if field.fieldtype in ("Attach", "Attach Image")):
        raise frappe.PermissionError


def _strip_audit(frappe, row, *, actor, modified):
    if actor is not None and (row.get("modified_by") != actor or row.get("modified") != modified):
        raise frappe.PermissionError
    row.pop("modified", None)
    row.pop("modified_by", None)


def _practitioner_effect(frappe, doc, *, actor=None):
    """Take a detached persisted-field projection, not a reference to the proposal."""
    _require_native(frappe, _PRACTITIONER, doc, "read")
    doc.check_permission("read")
    meta = frappe.get_meta(_PRACTITIONER)
    if any(getattr(field, "is_virtual", 0) for field in meta.fields):
        raise frappe.PermissionError
    tables = {field.fieldname: field.options for field in meta.get_table_fields(include_computed=True)}
    snapshot = deepcopy(doc.as_dict(no_private_properties=True, ignore_computed_child_tables=True))
    if (set(tables) != {key for key, value in snapshot.items() if isinstance(value, list)}
            or len(tables) != len(set(tables.values()))):
        raise frappe.PermissionError

    _strip_audit(frappe, snapshot, actor=actor, modified=doc.modified)
    for field, child in tables.items():
        child_meta = frappe.get_meta(child)
        rows = getattr(doc, field)
        if child_meta.istable != 1 or child_meta.is_virtual != 0 or len(rows) != len(snapshot[field]):
            raise frappe.PermissionError
        for row, values in zip(rows, snapshot[field], strict=True):
            _require_native(frappe, child, row, "read")
            if (row.parent, row.parenttype, row.parentfield) != (doc.name, _PRACTITIONER, field):
                raise frappe.PermissionError
            _strip_audit(frappe, values, actor=actor, modified=doc.modified)
    return snapshot, tables


def _practitioner_raw_effect(frappe, connection, doc, snapshot, tables, *, actor=None):
    """Corroborate full stored state, including columns native hydration can normalize."""
    cursor = connection.cursor()

    def rows(doctype, column, limit):
        ev = staff_creation_freshness
        index = ev._tree_index(cursor, doctype, column)
        cursor.execute(
            f"SELECT * FROM {ev._tree_table(doctype)} FORCE INDEX ({index}) "
            f"WHERE `{column}` = %s LIMIT {limit + 1} LOCK IN SHARE MODE",
            (doc.name,),
        )
        return ev._fetch_dicts(cursor)

    try:
        parents = rows(_PRACTITIONER, "name", 1)
        if len(parents) != 1 or any(parents[0][key] != getattr(doc, key) for key in (
            "name", "user_id", "modified", "modified_by", "owner", "status", "docstatus",
        )):
            raise frappe.PermissionError
        parent = parents[0]
        _strip_audit(frappe, parent, actor=actor, modified=doc.modified)
        children = {}
        for field, child in tables.items():
            native = [(row["name"], row["idx"]) for row in snapshot[field]]
            raw = rows(child, "parent", staff_creation_freshness._MAX_PARENT_ROWS)
            if (len(raw) > staff_creation_freshness._MAX_PARENT_ROWS or len(raw) != len(native)
                    or len({row["name"] for row in raw}) != len(raw)
                    or sorted((row["name"], row["idx"]) for row in raw) != sorted(native)):
                raise frappe.PermissionError
            for row in raw:
                if (row["parent"], row["parenttype"], row["parentfield"]) != (doc.name, _PRACTITIONER, field):
                    raise frappe.PermissionError
                _strip_audit(frappe, row, actor=actor, modified=doc.modified)
            children[field] = {row["name"]: row for row in raw}
        return parent, children
    finally:
        cursor.close()


class PractitionerLinkTransaction:
    """Compose reviewed evidence on the same writer as the shared User insert."""

    def __init__(self, gateway, intent, *, actor, sid, email, roles):
        self.gateway = gateway
        self.frappe = gateway.frappe
        self.intent = intent
        self.actor = actor
        self.sid = sid
        self.email = email
        self.roles = roles
        self.database = self.frappe.db
        self.connection = self.database._conn

    def _writer(self):
        _require_actor(self.frappe, self.actor, self.sid)
        if (self.frappe.db is not self.database or self.connection is None
                or self.database._conn is not self.connection):
            raise self.frappe.PermissionError

    def begin(self):
        self._writer()
        self.frappe.db.savepoint(_SAVEPOINT)
        self._writer()

    def _fence(self, *, renew):
        self._writer()
        if not staff_creation_freshness.practitioner_link_writer_current(
            self.frappe, self.connection, self.actor, self.sid,
        ):
            raise self.frappe.PermissionError
        self.frappe.db.sql(f"RELEASE SAVEPOINT {_SAVEPOINT}")
        self._writer()
        if renew:
            self.begin()

    def confirm_duplicate(self):
        """A missing fence cannot support a definite duplicate result."""
        self._fence(renew=False)

    def _scope_and_empty(self):
        if staff_access.single_company(self.gateway) != self.company:
            raise self.frappe.PermissionError
        require_practitioner_link_current(
            self.gateway, self.proposal, actor=self.actor, sid=self.sid,
            connection=self.connection, company=self.company,
        )
        if not staff_creation_freshness.practitioner_link_empty_current(
            self.frappe, self.connection, self.actor, self.sid, email=self.email,
        ):
            raise self.frappe.PermissionError

    def _practitioner_state(self, doc, *, actor=None):
        native, tables = _practitioner_effect(self.frappe, doc, actor=actor)
        parent, children = _practitioner_raw_effect(
            self.frappe, self.connection, doc, native, tables, actor=actor,
        )
        return native, parent, children

    def _unlinked_state(self):
        name, version = self.intent.practitioner_name, self.intent.expected_modified
        current = doctor_hours.exact_doc(self.frappe, _PRACTITIONER, name, lock=True)
        _profile(self.frappe, current, name, version)
        state = self._practitioner_state(current)
        proposal, _ = _practitioner_effect(self.frappe, self.proposal)
        if (
            current is self.proposal or current.user_id not in (None, "")
            or self.proposal.user_id != self.email
            or proposal != (state[0] | {"user_id": self.email})
        ):
            raise self.frappe.PermissionError
        _require_no_attachment_effect(self.frappe, self.proposal)
        return state

    def prepare(self):
        self.company = staff_access.single_company(self.gateway)
        if not _identifier(self.company):
            raise self.frappe.PermissionError
        name, version = self.intent.practitioner_name, self.intent.expected_modified
        self.proposal = preflight_practitioner_link(
            self.frappe, name, version, self.email, actor=self.actor, sid=self.sid,
        )
        self._scope_and_empty()
        self.baseline = self._unlinked_state()
        self._fence(renew=True)

    def _read_user(self):
        f = self.frappe
        after = doctor_hours.exact_doc(f, "User", self.email, lock=True)
        _require_normal_doc(f, after, "User")
        after.check_permission("read")
        rows = after.roles
        if (
            not isinstance(rows, list)
            or not self.gateway.owner_staff_creation_matches(
                after, self.email, [row.role for row in rows], strict_roles=self.roles,
            )
            or type(after.enabled) is not int or after.is_new() or after.docstatus != 0
            or (after.owner, after.modified_by) != (self.actor, self.actor)
            or after.get("new_password") or after.get("send_welcome_email") != 0
            or after.get("role_profile_name") or after.get("role_profiles")
            or not self.gateway._fields_readable(
                f.get_meta("User"), ("email", "roles", "enabled", "user_type", "send_welcome_email",
                                     "role_profile_name", "role_profiles"),
            )
            or not self.gateway._fields_readable(f.get_meta("Has Role"), ("role",), parenttype="User")
            or f.db.sql(_PASSWORD_EXISTS, (self.email,))
        ):
            raise f.PermissionError
        for row in rows:
            _require_native(f, "Has Role", row, "read")
            if (
                not _identifier(row.name)
                or (row.parent, row.parenttype, row.parentfield) != (self.email, "User", "roles")
                or (row.owner, row.modified_by) != (self.actor, self.actor)
            ):
                raise f.PermissionError
        return after

    def _read_grant(self, name):
        f = self.frappe
        doc = doctor_hours.exact_doc(f, "User Permission", name, lock=True)
        _require_native(f, "User Permission", doc, "read")
        doc.check_permission("read")
        doctor_hours._check_fields(
            f, "User Permission", owner_doctor_finish._PERMISSION_FIELDS, "read", staging=True,
        )
        if (
            doc.is_new() or doc.docstatus != 0 or (doc.owner, doc.modified_by) != (self.actor, self.actor)
            or (doc.user, doc.allow, doc.for_value) != (
                self.email, _PRACTITIONER, self.intent.practitioner_name,
            )
            or doc.applicable_for not in (None, "")
            or any(type(doc.get(field)) is not int or doc.get(field) != value for field, value in (
                ("is_default", 0), ("hide_descendants", 0), ("apply_to_all_doctypes", 1),
            ))
        ):
            raise f.PermissionError

    def save_and_confirm(self, inserted, require_authority):
        self._fence(renew=True)
        if inserted.name != self.email or inserted.email != self.email:
            raise self.frappe.PermissionError
        if not staff_creation_freshness.staff_creation_current(
            self.gateway, self.connection, self.actor, self.roles,
        ):
            raise self.frappe.PermissionError
        require_authority()
        self._read_user()
        self._scope_and_empty()
        require_grant_scope(self.frappe)
        if self._unlinked_state() != self.baseline:
            raise self.frappe.PermissionError
        self._fence(renew=True)
        self.proposal.save()
        self._fence(renew=True)
        name = staff_creation_freshness.practitioner_link_saved_permission_current(
            self.frappe, self.connection, self.actor, self.sid, email=self.email,
            practitioner=self.intent.practitioner_name,
        )
        if not _identifier(name):
            raise self.frappe.PermissionError
        user = self._read_user()
        self._read_grant(name)
        doc = doctor_hours.exact_doc(
            self.frappe, _PRACTITIONER, self.intent.practitioner_name, lock=True,
        )
        native, parent, children = self.baseline
        if (doc is self.proposal or not isinstance(doc.modified, (datetime, str))
                or not _identifier(str(doc.modified)) or str(doc.modified) == self.intent.expected_modified
                or self._practitioner_state(doc, actor=self.actor) != (
                    native | {"user_id": user.name}, parent | {"user_id": user.name}, children,
                )):
            raise self.frappe.PermissionError
        self._fence(renew=False)
        return {"userId": user.name, "practitionerId": doc.name}


def _require_actor(frappe, actor, sid):
    if (
        not is_valid_text(actor) or actor in ("Administrator", "Guest")
        or not is_valid_text(sid)
        or (frappe.session.user, frappe.session.sid) != (actor, sid)
        or any(frappe.flags.get(flag) for flag in ("in_install", "in_patch", "in_migrate", "in_import"))
    ):
        raise frappe.PermissionError


def _require_normal_doc(frappe, doc, doctype):
    flags = getattr(doc, "flags", None)
    if (getattr(doc, "doctype", None) != doctype or not isinstance(flags, dict)
            or any(flags.get(flag) for flag in _BYPASS_FLAGS)):
        raise frappe.PermissionError


def _require_native(frappe, doctype, doc, *rights):
    _require_normal_doc(frappe, doc, doctype)
    if any(not doctor_hours._native_allowed(frappe, doctype, right, doc) for right in rights):
        raise frappe.PermissionError


def _profile(frappe, doc, name, version):
    _require_normal_doc(frappe, doc, _PRACTITIONER)
    modified = getattr(doc, "modified", None)
    first = getattr(doc, "first_name", None)
    last = getattr(doc, "last_name", None)
    full_name = getattr(doc, "practitioner_name", None)
    department = getattr(doc, "department", None)
    if (
        doc.name != name or doc.is_new() or getattr(doc, "docstatus", None) != 0
        or getattr(doc, "status", None) != "Active"
        or not isinstance(modified, (datetime, str)) or str(modified) != version
        or not is_valid_text(first, 140)
        or (last not in (None, "") and not is_valid_text(last, 140))
        or full_name != (f"{first} {last}" if last else first)
    ):
        raise frappe.PermissionError
    return first, last, full_name, department


def preflight_practitioner_link(frappe, practitioner_name, expected_modified, email, *, actor, sid):
    """Return the locked native instance with only its User link proposed.

    Caller supplies a verified session and canonical new-User email. Caller
    owns current role/User/Company and child-scope proofs, all transaction
    fences and any write/effect verification. This does not query User rows.
    """
    _require_actor(frappe, actor, sid)
    if (
        any(not is_valid_text(value, 140) or value != value.strip()
            for value in (practitioner_name, expected_modified, email))
        or email != email.lower() or email.count("@") != 1 or "," in email
        or frappe.utils.validate_email_address(email) != email
    ):
        raise frappe.PermissionError

    doc = doctor_hours.exact_doc(frappe, _PRACTITIONER, practitioner_name, lock=True)
    _require_actor(frappe, actor, sid)
    _require_native(frappe, _PRACTITIONER, doc, "read", "write")
    doctor_hours._check_fields(frappe, _PRACTITIONER, _READ_FIELDS, "read", staging=True)
    doctor_hours._check_fields(frappe, _PRACTITIONER, _LINK, "write", staging=True)
    department = owner_doctor_access.require_practitioner_department(frappe, doc, lock=True)
    profile = _profile(frappe, doc, practitioner_name, expected_modified)
    original_user = getattr(doc, "user_id", False)
    if original_user not in (None, "") or profile[-1] != department:
        raise frappe.PermissionError

    _require_actor(frappe, actor, sid)
    doc.user_id = email
    try:
        _require_native(frappe, _PRACTITIONER, doc, "read", "write")
        _require_actor(frappe, actor, sid)
        grant = owner_doctor_finish._permission_insert_proposal(frappe, email, practitioner_name, actor)
        _require_actor(frappe, actor, sid)
        _require_native(frappe, "User Permission", grant, "create")
        _require_actor(frappe, actor, sid)
        if _profile(frappe, doc, practitioner_name, expected_modified) != profile or doc.user_id != email:
            raise frappe.PermissionError
    except Exception:
        doc.user_id = original_user
        raise
    return doc


def _identifier(value):
    return is_valid_text(value) and value == value.strip()


def _attachments(frappe, doc):
    rows = getattr(doc, _TABLE, None)
    if not isinstance(rows, list):
        raise frappe.PermissionError
    tuples = {}
    for row in rows:
        _require_normal_doc(frappe, row, _CHILD)
        values = tuple(getattr(row, key, None) for key in _ATTACHMENT_KEYS)
        name, parent, parenttype, parentfield, schedule, unit = values
        parent_doc = getattr(row, "parent_doc", None)
        if (
            (parent, parenttype, parentfield) != (doc.name, _PRACTITIONER, _TABLE)
            or (parent_doc is not None and parent_doc is not doc)
            or not all(_identifier(value) for value in (name, schedule, unit))
            or name in tuples
        ):
            raise frappe.PermissionError
        tuples[name] = values
    return tuple(tuples.values())


def require_practitioner_link_current(gateway, doc, *, actor, sid, connection, company):
    """Veto linking unless the caller's exact preflight instance is in scope.

    Call on the same writer transaction, before any mutation. Caller supplies
    the verified single company and owns stock runtime and transaction continuity.
    """
    frappe = gateway.frappe
    _require_actor(frappe, actor, sid)
    if not _identifier(company) or not staff_creation_freshness.practitioner_link_writer_current(
        frappe, connection, actor, sid,
    ):
        raise frappe.PermissionError
    name = getattr(doc, "name", None)
    email = getattr(doc, "user_id", None)
    version = str(getattr(doc, "modified", None))
    if not _identifier(name) or not _identifier(email):
        raise frappe.PermissionError
    profile = _profile(frappe, doc, name, version)
    current = doctor_hours.exact_doc(frappe, _PRACTITIONER, name, lock=True)
    if current is doc or _profile(frappe, current, name, version) != profile or (
        getattr(current, "user_id", False) not in (None, "")
    ):
        raise frappe.PermissionError

    attachments = _attachments(frappe, doc)
    child_meta = frappe.get_meta(_CHILD)
    if child_meta.istable != 1 or child_meta.is_virtual != 0:
        raise frappe.PermissionError
    # Native hydration may normalize parent metadata or omit misfiled rows.
    # Compare to the bounded current raw range for this exact parent.
    try:
        raw = staff_creation_freshness.practitioner_link_attachment_rows(connection, name)
        persisted = [tuple(row[key] for key in _ATTACHMENT_KEYS) for row in raw]
        if sorted(attachments) != sorted(persisted):
            raise frappe.PermissionError
    except (AssertionError, frappe.PermissionError):
        raise
    except Exception as exc:
        raise frappe.PermissionError from exc

    department = profile[-1]
    if not _identifier(department):
        raise frappe.PermissionError
    targets = dict.fromkeys((
        (_PRACTITIONER, name), ("Medical Department", department), ("Company", company),
        *((doctype, target) for _, _, _, _, schedule, unit in attachments
          for doctype, target in (("Practitioner Schedule", schedule), ("Healthcare Service Unit", unit))),
    ))
    # Take the current exact row before the topology share lock; no lock upgrade.
    company_doc = doctor_hours.exact_doc(frappe, "Company", company, lock=True)
    if not staff_creation_freshness.practitioner_link_current(
        gateway, connection, actor, sid, targets=targets, company=company, attached=bool(attachments),
    ):
        raise frappe.PermissionError

    _require_actor(frappe, actor, sid)
    _require_native(frappe, _PRACTITIONER, current, "read", "write")
    _require_native(frappe, _PRACTITIONER, doc, "read", "write")
    doctor_hours._check_fields(frappe, _PRACTITIONER, _READ_FIELDS, "read", staging=True)
    doctor_hours._check_fields(frappe, _PRACTITIONER, _LINK, "write", staging=True)
    doctor_hours._check_fields(
        frappe, _PRACTITIONER, {_TABLE: doctor_hours._PRACTITIONER[_TABLE]}, "read", staging=True,
    )
    if owner_doctor_access.require_practitioner_department(frappe, doc, lock=True) != department:
        raise frappe.PermissionError
    if attachments:
        doctor_hours._check_fields(
            frappe, _CHILD, doctor_hours._ATTACHMENT, "read", _PRACTITIONER, staging=True,
        )
        doctor_hours._check_fields(
            frappe, "Healthcare Service Unit", {"company": doctor_hours._UNIT["company"]},
            "read", staging=True,
        )
        for row in doc.practitioner_schedules:
            _require_native(frappe, _CHILD, row, "read")
    doctor_hours._check_fields(frappe, "Company", {"is_group": ("Check", None)}, "read", staging=True)
    _require_native(frappe, "Company", company_doc, "read")
    if getattr(company_doc, "is_group", None) != 0:
        raise frappe.PermissionError
    for doctype, target in targets:
        if doctype in (_PRACTITIONER, "Medical Department", "Company"):
            continue
        linked = doctor_hours.exact_doc(frappe, doctype, target, lock=True)
        _require_native(frappe, doctype, linked, "read")
        if doctype == "Healthcare Service Unit" and getattr(linked, "company", None) != company:
            raise frappe.PermissionError
    grant = owner_doctor_finish._permission_insert_proposal(frappe, email, name, actor)
    _require_native(frappe, "User Permission", grant, "create")
    _require_actor(frappe, actor, sid)
    if (
        _profile(frappe, doc, name, version) != profile or doc.user_id != email
        or _attachments(frappe, doc) != attachments
        or not staff_creation_freshness.practitioner_link_writer_current(frappe, connection, actor, sid)
    ):
        raise frappe.PermissionError

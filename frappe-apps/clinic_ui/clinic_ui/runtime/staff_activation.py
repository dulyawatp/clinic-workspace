"""Isolated native User controller and read-only activation qualification."""

from collections import deque
from hashlib import sha256
from hmac import compare_digest
from importlib import import_module
from json import loads
from pathlib import Path

import frappe
from frappe.core.doctype.user.user import User as NativeUser
from frappe.model.document import get_controller
from frappe.sessions import delete_session

from clinic_ui.core import policy
from clinic_ui.core.owner_clinic_role_assignment import native_permission_mapping
from clinic_ui.core.production_enrollment import _unique_object
from clinic_ui.core.text import is_valid_text, is_wire_safe_text
from clinic_ui.runtime.owner_assignment_automation import (
    _LINKED_NAMING_SCOPES, _LINKED_SCOPES, _RULES, _linked_caches_safe,
)
from clinic_ui.runtime.staff_creation_freshness import (
    _ACL_FLAGS, _IMPLICIT_ROLES, _acl_projection, _cached_user_permission_projection,
    _refresh_staff_role_permission_cache, _user_permission_projection,
)

_LOGOUT_SOURCE_PINS = {
    "frappe.auth": "5fd8aad82713694ae1a3a5a803d2309ed26d36b0640d2d83f512092f8d132b82",
    "frappe.sessions": "3a8a2e1cc12b16b6ab4d4f001110cb25c8ec293fff132f4dd9068ebe4d69d8cf",
    "frappe.core.doctype.session_default_settings.session_default_settings":
        "e501d23342609c261fb58ac4cf5e2ad0814ee55889b3e83ca8f7762e63b8089a",
    "frappe.defaults": "a47bd6fcd3c38a799e18784220817f744a9abdddb67ab5f2f7b72ef64ba31401",
    "frappe.database.database": "dc9fe0620ab7ceb300bee2b5da5c247d8979727139c785bb591e0a54e3bebf15",
    "frappe.utils": "b4e95c7a298f97f0bb02b48b9e696212665a568ad2a981ddd427335a50679e92",
}


def logout_runtime_matches(frappe):
    modules = {name: import_module(name) for name in _LOGOUT_SOURCE_PINS}
    return (
        all(sha256(Path(module.__file__).read_bytes()).hexdigest() == _LOGOUT_SOURCE_PINS[name]
            for name, module in modules.items())
        and type(frappe.local.login_manager) is modules["frappe.auth"].LoginManager
        and modules["frappe.auth"].delete_session is modules["frappe.sessions"].delete_session is delete_session
        and frappe.db.commit.__func__ is modules["frappe.database.database"].Database.commit
    )


class ActivationGuardError(RuntimeError):
    """The isolated controller or native continuity marker is unavailable."""


class IsolatedActivationUser(NativeUser):
    """Module-level User controller used only by the private activation write."""

    def validate(self):
        guard = getattr(frappe.local, "_clinic_staff_activation", None)
        if guard is None or not guard.database_current or guard.runs != 0:
            raise ActivationGuardError("activation guard is not bound to this connection")
        super().validate()
        if (not guard.database_current
                or getattr(frappe.local, "_clinic_staff_activation", None) is not guard):
            raise ActivationGuardError("activation validation boundary changed")
        guard.verify_after_validation(self)

    def check_enable_disable(self):
        if self.enabled:
            return super().check_enable_disable()
        # Native method also toggles notifications; only its logout may commit.
        guard = frappe.local._clinic_staff_activation
        guard.open_logout_window(self)
        try:
            return super().check_enable_disable()
        finally:
            guard.close_logout_window()


def activation_controller():
    """Return the one module-registered controller for this activation write."""
    if (
        IsolatedActivationUser.__module__ != __name__
        or IsolatedActivationUser.__qualname__ != "IsolatedActivationUser"
        or IsolatedActivationUser.__bases__ != (NativeUser,)
        or get_controller("User") is not NativeUser
    ):
        raise ActivationGuardError("activation controller identity is unavailable")
    return IsolatedActivationUser


def save_activation_user(doc, *, guard, connection):
    """Save exactly the reviewed User while the same guard and connection hold."""
    if (
        type(doc) is not IsolatedActivationUser or guard is None or connection is None
        or getattr(guard, "connection", None) is not connection
        or not guard.database_current
        or getattr(getattr(frappe, "local", None), "_clinic_staff_activation", None)
        is not guard
    ):
        raise ActivationGuardError("activation save boundary changed")
    doc.save()


class ContinuityMarker:
    """Veto commits except a qualified logout of one reviewed target session."""

    def __init__(self, database, connection, queues, logout_target):
        self.database = database
        self.connection = connection
        self.queues = queues
        self.logout_target = logout_target
        self.sessions = None
        self.notifications = None
        self.broken = False
        self.awaiting_after = False

    def _target_sessions(self):
        rows = _current_rows(frappe, "Sessions", {"user": self.logout_target}, ["sid"])
        sessions = {sid for sid, in rows if isinstance(sid, str) and sid}
        if len(sessions) != len(rows):
            raise ActivationGuardError("unproven activation session state")
        return sessions

    def _target_notifications(self):
        return _current_rows(
            frappe, "Notification Settings", {"name": self.logout_target}, ["*"], as_dict=True,
        )

    def open_logout_window(self):
        sessions = self._target_sessions()
        notifications = self._target_notifications()
        if len(notifications) != 1 or not self.pending():
            raise ActivationGuardError("unproven activation logout state")
        self.sessions, self.notifications = sessions, notifications

    def close_logout_window(self):
        self.sessions = self.notifications = None

    def before(self):
        try:
            if self.sessions is None or self.broken or self.awaiting_after or not self._current():
                raise ActivationGuardError("unexpected activation commit")
            sessions = self._target_sessions()
            removed = self.sessions - sessions
            if (
                len(removed) != 1 or sessions - self.sessions
                or _current_rows(frappe, "Sessions", {"sid": next(iter(removed))}, ["sid"])
                or self._target_notifications() != self.notifications or not self._current()
            ):
                raise ActivationGuardError("unexpected activation commit")
        except Exception:
            self.broken = True
            raise
        self.sessions = sessions
        self.awaiting_after = True
        # Re-arm before native Activity Log cache/realtime callbacks run.
        self.queues[1][2].appendleft(self.after)

    def after(self):
        if not self._current():
            self.broken = True
            raise ActivationGuardError("activation commit continuity lost")
        self.queues[0][1].add(self.before)
        self.awaiting_after = False

    def _current(self):
        return database_current(self.database, self.connection) and all(
            getattr(self.database, name, None) is manager and manager._functions is queue
            for name, manager, queue in self.queues
        )

    def pending(self):
        return (
            not self.broken and not self.awaiting_after and self._current()
            and self.before in self.queues[0][2]
        )

    def detach(self):
        for (_, _, pending), callback in zip(self.queues, (self.before, self.after)):
            try:
                pending.remove(callback)
            except ValueError:
                pass


def database_current(database, connection):
    return (
        database is not None and connection is not None
        and getattr(frappe.local, "db", None) is database
        and getattr(database, "_conn", None) is connection
    )


def install_continuity_marker(database, connection, *, logout_target):
    """Arm native before-commit veto before the single save."""
    try:
        if not database_current(database, connection):
            return None
        queues = []
        for name in ("before_commit", "after_commit"):
            manager = getattr(database, name, None)
            queue = getattr(manager, "_functions", None)
            if type(queue) is not deque or not callable(getattr(manager, "add", None)):
                return None
            queues.append((name, manager, queue))
        marker = ContinuityMarker(database, connection, queues, logout_target)
        try:
            queues[0][1].add(marker.before)
        except Exception:
            marker.detach()
            return None
        return marker
    except Exception:
        return None


def _deployment_ready(gateway, connection):
    try:
        return (
            connection is not None
            and frappe.db._conn is connection
            and gateway.staff_activation_deployment_ready(connection) is True
            and frappe.db._conn is connection
        )
    except Exception:
        return False


def automation_safe(frappe):
    """Reject active automation in the native write closure and dispatcher caches."""
    for table, (active, (flag, scope, *_)) in _RULES.items():
        scopes = (*_LINKED_SCOPES, "Company", "*", "All", "")
        if table == "tabNotification":
            scopes += _LINKED_NAMING_SCOPES
        filters = {flag: active, scope: ["in", scopes]}
        if table == "tabServer Script":
            filters["script_type"] = ["in", ["DocType Event", "Permission Query"]]
        rows = _current_rows(frappe, table[3:], filters, ["name"])
        if rows:
            return False
    return _linked_caches_safe(frappe)


def _current_rows(frappe, doctype, filters, fields, *, as_dict=False, limit=None):
    rows = frappe.db.get_values(
        doctype, filters, fields, as_dict=as_dict, cache=False, for_update=True,
        order_by="sid asc" if doctype == "Sessions" else "name asc", limit=limit,
    )
    if not isinstance(rows, (list, tuple)):
        raise ActivationGuardError("native current read unavailable")
    return rows


def _exact_contact_state_ready(frappe, target, user_doc):
    rows = _current_rows(
        frappe, "Contact Email", {"email_id": target, "parenttype": "Contact"},
        ["parent", "parentfield", "email_id"], as_dict=True, limit=2,
    )
    if len(rows) != 1:
        return False
    row = rows[0]
    if not isinstance(row, dict) or (row.get("parentfield"), row.get("email_id")) != ("email_ids", target):
        return False
    contact_id = row.get("parent")
    if not isinstance(contact_id, str) or not contact_id or contact_id != contact_id.strip():
        return False
    # ERPNext's User hooks also find Contact by its parent email field.
    for field in ("email_id", "user"):
        if tuple(_current_rows(frappe, "Contact", {field: target}, ["name"], limit=2)) != ((contact_id,),):
            return False

    contact = frappe.get_doc("Contact", contact_id, for_update=True)
    if (
        contact is None or contact.doctype != "Contact" or contact.name != contact_id
        or getattr(contact, "email_id", None) != target
        or getattr(contact, "user", None) != target
        or not all(
            frappe.has_permission(
                "Contact", ptype=permission, user=frappe.session.user, doc=contact,
                ignore_share_permissions=True, throw=False,
            ) is True for permission in ("read", "write")
        )
    ):
        return False
    for field in ("first_name", "last_name", "gender"):
        if getattr(contact, field, None) != getattr(user_doc, field, None):
            return False

    phone_nos = getattr(contact, "phone_nos", None)
    if not isinstance(phone_nos, (list, tuple)):
        return False
    existing = {getattr(phone, "phone", None) for phone in phone_nos}
    for field in ("phone", "mobile_no"):
        value = getattr(user_doc, field, None)
        if value in (None, ""):
            continue
        if not isinstance(value, str) or value not in existing:
            return False

    links = getattr(contact, "links", None)
    if not isinstance(links, (list, tuple)) or links:
        return False

    if _current_rows(frappe, "Employee", {"user_id": target}, ["name"], limit=1):
        return False
    # ERPNext's callbacks use ordinary reads as well. An old snapshot must
    # not show an Employee or a different Contact that the current read hid.
    if frappe.db.exists("Employee", {"user_id": target}, cache=False):
        return False
    snapshot = frappe.db.get_values(
        "Contact", {"email_id": target}, ["name"], cache=False, order_by="name asc", limit=2,
    )
    return (
        isinstance(snapshot, (list, tuple)) and tuple(snapshot) == ((contact_id,),)
        and not frappe.get_doc("Contact", contact_id).links
    )


def activation_business_state_safe(
    gateway, connection, target, *, user_doc=None, notification_enabled=None,
):
    """Check exact current target links and storage through the native ORM."""
    try:
        frappe = gateway.frappe
        if (
            connection is None or frappe.db._conn is not connection
            or not isinstance(target, str) or not target
            or target != target.strip()
        ):
            return False
        if user_doc is None:
            user_doc = frappe.get_doc("User", target, for_update=True)
        if (
            user_doc is None or user_doc.doctype != "User" or user_doc.name != target
            or getattr(user_doc, "email", None) != target
            or frappe.db._conn is not connection
        ):
            return False
        if not _exact_contact_state_ready(frappe, target, user_doc):
            return False
        notifications = _current_rows(frappe, "Notification Settings", {"name": target}, ["name", "enabled"])
        if len(notifications) != 1:
            return False
        name, enabled = notifications[0]
        if (name != target or type(enabled) is not int or enabled not in (0, 1)
                or notification_enabled is not None and enabled != notification_enabled):
            return False
        return frappe.db._conn is connection
    except Exception:
        return False


def activation_write_ready(gateway, connection, *, target=None, desired=None):
    """Qualify deployment metadata and exact native target state before a write."""
    try:
        frappe = gateway.frappe
        if (
            connection is None or frappe.db._conn is not connection
            or not _deployment_ready(gateway, connection)
            or not is_wire_safe_text(target, 140)
            or type(desired) is not bool
        ):
            return False
        if not automation_safe(frappe) or not activation_business_state_safe(gateway, connection, target):
            return False
        return frappe.db._conn is connection
    except Exception:
        return False


def activation_logout_defaults_safe(gateway, actor, connection=None):
    """Lock any acting-user default rows matching native logout clearing keys."""
    try:
        frappe = gateway.frappe
        if connection is None:
            connection = frappe.db._conn
        if connection is None or frappe.db._conn is not connection:
            return False
        hooks = frappe.get_hooks("on_logout")
        if (
            not isinstance(hooks, (list, tuple))
            or len(hooks) != 1
            or hooks[0] != (
                "frappe.core.doctype.session_default_settings."
                "session_default_settings.clear_session_defaults"
            )
            or not is_valid_text(actor, 140)
        ):
            return False
        settings = frappe.get_single("Session Default Settings")
        rows = settings.session_defaults
        current = frappe.get_doc("Session Default Settings", for_update=True).session_defaults
        if (not isinstance(rows, (list, tuple)) or not isinstance(current, (list, tuple))
                or [row.ref_doctype for row in current] != [row.ref_doctype for row in rows]):
            return False
        for entry in rows:
            doctype = getattr(entry, "ref_doctype", None)
            key = frappe.scrub(doctype) if is_valid_text(doctype, 140) else None
            if not is_valid_text(key, 140):
                return False
            if _current_rows(frappe, "DefaultValue", {"parent": actor, "defkey": key}, ["name"]):
                return False
        return frappe.db._conn is connection
    except Exception:
        return False


def _native_authority_current(frappe, actor, roles):
    for parent in ("User", "Company"):
        fields = ["role", "permlevel", *_ACL_FLAGS]
        custom = _current_rows(frappe, "Custom DocPerm", {"parent": parent}, fields, as_dict=True)
        current = custom or _current_rows(
            frappe, "DocPerm", {"parent": parent, "parenttype": "DocType", "parentfield": "permissions"},
            fields, as_dict=True,
        )
        native = [native_permission_mapping(row) for row in frappe.get_meta(parent).permissions]
        grants = _acl_projection(current, roles)
        if not grants or grants != _acl_projection(native, roles):
            return False
    rules = _current_rows(
        frappe, "User Permission", {"user": actor},
        ["allow", "for_value", "applicable_for", "is_default", "hide_descendants"], as_dict=True,
    )
    expected = _user_permission_projection(rules)
    cached = frappe.permissions.get_user_permissions(actor)
    if expected != _cached_user_permission_projection(cached, {row[0] for row in expected} | set(cached)):
        return False
    return _refresh_staff_role_permission_cache(frappe, actor, ("User", "Company"))


def activation_fresh_state_safe(
    gateway, connection, *, actor, sid, csrf, company, role_map, workspace, target, controller,
):
    """Re-read actor, authority, session, Company and target on the writer."""
    try:
        frappe = gateway.frappe
        if (
            connection is None or frappe.db._conn is not connection
            or not is_valid_text(actor, 140) or actor in ("Administrator", "Guest")
            or not is_valid_text(sid, 140)
            or not is_valid_text(company, 140)
            or not isinstance(role_map, dict) or not role_map
            or not is_wire_safe_text(target, 140) or target in (actor, "Administrator", "Guest")
        ):
            return None
        session = frappe.session
        if (session.user, session.sid) != (actor, sid):
            return None

        actor_doc = frappe.get_doc("User", actor, for_update=True)
        if (
            actor_doc is None or actor_doc.doctype != "User" or actor_doc.name != actor
            or actor_doc.email != actor or type(actor_doc.enabled) is not int or actor_doc.enabled != 1
            or actor_doc.user_type != "System User"
        ):
            return None

        role_rows = _current_rows(
            frappe, "Has Role", {"parent": actor, "parenttype": "User"}, ["role"],
        )
        roles = []
        for row in role_rows:
            if (
                not isinstance(row, (list, tuple)) or len(row) != 1
                or not isinstance(row[0], str) or not row[0] or row[0] != row[0].strip()
            ):
                return None
            if row[0] in policy.AUTOMATIC_FRAMEWORK_ROLES:
                continue
            roles.append(row[0])
        if len(roles) != len(set(roles)):
            return None
        stored = gateway.fresh_user_roles(actor)
        if not isinstance(stored, (tuple, list)) or set(stored) != set(roles):
            return None
        cached = frappe.get_roles(actor)
        if (
            not isinstance(cached, (list, tuple))
            or any(not isinstance(role, str) or not role for role in cached)
            or len(cached) != len(set(cached))
            or set(cached) - set(policy.AUTOMATIC_FRAMEWORK_ROLES) != set(roles)
        ):
            return None
        if workspace not in policy._matching_codes(set(roles), role_map):
            return None
        if set(cached) != set(roles) | _IMPLICIT_ROLES:
            return None
        for role in roles:
            if _current_rows(frappe, "Role", {"name": role}, ["name", "disabled"]) not in (
                [(role, 0)], ((role, 0),),
            ):
                return None
        if not _native_authority_current(frappe, actor, set(cached)):
            return None

        session_rows = _current_rows(
            frappe, "Sessions", {"user": actor, "sid": sid, "status": "Active"},
            ["user", "status", "sessiondata"],
        )
        if len(session_rows) != 1 or tuple(session_rows[0][:2]) != (actor, "Active"):
            return None
        sessiondata = session_rows[0][2]
        if type(sessiondata) is not str:
            return None
        data = loads(sessiondata, object_pairs_hook=_unique_object)
        token = data.get("csrf_token") if isinstance(data, dict) else None
        if (type(token) is not str or not token or type(csrf) is not str or not csrf
                or not compare_digest(token.encode("utf-8"), csrf.encode("utf-8"))):
            return None

        companies = _current_rows(frappe, "Company", {"is_group": 0}, ["name"], limit=2)
        if tuple(companies) != ((company,),):
            return None
        company_doc = frappe.get_doc("Company", company, for_update=True)
        if (
            company_doc is None or company_doc.doctype != "Company"
            or company_doc.name != company or company_doc.is_group != 0
            or frappe.has_permission(
                "Company", ptype="read", user=actor, doc=company_doc, ignore_share_permissions=True,
            ) is not True
        ):
            return None

        target_doc = controller("User", target, for_update=True)
        if (
            target_doc is None or target_doc.doctype != "User" or target_doc.name != target
            or target_doc.email != target
        ):
            return None
        if frappe.db._conn is not connection:
            return None
        return {
            "actor": actor_doc,
            "roles": tuple(roles),
            "company": company_doc,
            "target": target_doc,
        }
    except Exception:
        return None

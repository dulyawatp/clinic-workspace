from types import SimpleNamespace

from clinic_ui.runtime.staff_access import staff_allowed


class NativeGateway:
    """Small surface matching FrappeGateway's native runtime contracts."""

    def __init__(self, permissions=(), *, actor="staff@example.test"):
        self.permissions = set(permissions)
        self.actor = actor
        self.calls = []
        self.accounts = {
            actor: {"name": actor, "enabled": 1, "user_type": "System User"},
            "peer@example.test": {
                "name": "peer@example.test", "enabled": 1, "user_type": "System User"
            },
        }
        self.roles = {
            "Clinic Reception": {"name": "Clinic Reception", "disabled": 0},
            "System Manager": {"name": "System Manager", "disabled": 0},
        }
        self.fields = {
            "User": {"email": (0, True), "first_name": (0, True), "roles": (0, True),
                     "enabled": (0, True), "new_password": (0, True)},
            "Has Role": {"role": (0, True)},
        }
        self.frappe = SimpleNamespace(
            session=SimpleNamespace(user=actor, sid="fresh-session"),
            db=SimpleNamespace(get_value=self._get_value),
            has_permission=self._has_permission,
            get_meta=self._get_meta,
            get_doc=self._get_doc,
        )

    def _has_permission(self, doctype, ptype="read", **kwargs):
        self.calls.append((doctype, ptype, kwargs))
        return (doctype, ptype, kwargs.get("doc"), kwargs.get("parent_doctype")) in self.permissions

    def _get_value(self, doctype, name, fields, *, as_dict=False, cache=True):
        assert cache is False
        row = self.accounts.get(name) if doctype == "User" else None
        return row if as_dict else (row or {}).get(fields)

    def _get_doc(self, doctype, name):
        row = self.roles.get(name) if doctype == "Role" else (
            self.accounts.get(name) if doctype == "User" else {"name": name}
        )
        if row is None:
            raise LookupError(name)
        doc = SimpleNamespace(**row)
        doc.check_permission = lambda permission: (
            None if self._has_permission(
                doctype, permission, doc=name
            ) else (_ for _ in ()).throw(PermissionError())
        )
        return doc

    def _get_meta(self, doctype):
        values = self.fields[doctype]
        return SimpleNamespace(
            get_field=lambda field: (
                SimpleNamespace(permlevel=values[field][0]) if field in values else None
            ),
            get_permlevel_access=lambda permission, **kwargs: (
                [0] if (doctype, permission, None, kwargs.get("parenttype")) in self.permissions
                else []
            ),
        )

    def _staff_fields_authorized(self, doctype, permission, fields, *, user, parenttype=None):
        if not self._has_permission(doctype, permission, parent_doctype=parenttype):
            return False
        if not fields:
            return True
        meta = self._get_meta(doctype)
        levels = set(meta.get_permlevel_access(permission, parenttype=parenttype))
        return all(
            field in self.fields[doctype]
            and self.fields[doctype][field][1]
            and self.fields[doctype][field][0] in levels
            for field in fields
        )

    def _staff_active_actor(self):
        actor = self.frappe.session.user
        if actor == "Guest" or not actor or not self.frappe.session.sid:
            return False
        row = self._get_value("User", actor, ["name", "enabled", "user_type"], as_dict=True, cache=False)
        return bool(row and row.get("name") == actor and row.get("enabled") == 1
                    and row.get("user_type") == "System User")

    def staff_target(self, doctype, target):
        if doctype == "User" and (target in {"Administrator", "Guest"} or target == self.actor):
            return False
        self.frappe.get_doc(doctype, target).check_permission("read")
        return True


def perms(*entries):
    return set(entries)


def test_create_does_not_imply_directory_discovery_or_role_assignment():
    gateway = NativeGateway(perms(("User", "create", None, None)))
    assert staff_allowed(gateway, "create")
    assert staff_allowed(gateway, "create", fields=("email",))
    assert not staff_allowed(gateway, "create", roles=("Clinic Reception",))
    assert not staff_allowed(gateway, "create", fields=("enabled",))
    assert not staff_allowed(gateway, "list")
    editor = NativeGateway(perms(("User", "write", None, None),
                                 ("User", "write", "peer@example.test", None),
                                 ("User", "read", "peer@example.test", None)))
    assert not staff_allowed(editor, "edit", target="peer@example.test", fields=("roles",))


def test_list_fields_need_native_read_field_authority():
    gateway = NativeGateway(perms(("User", "read", None, None)))
    assert staff_allowed(gateway, "list", fields=("email",))
    assert not staff_allowed(gateway, "list", fields=("new_password",))
    assert not staff_allowed(gateway, "list", fields=("unknown",))


def test_activation_and_reset_fail_closed_until_native_paths_are_reviewed():
    gateway = NativeGateway(perms(("User", "write", None, None)))
    assert not staff_allowed(gateway, "activation", target="peer@example.test")
    assert not staff_allowed(gateway, "reset", target="peer@example.test")


def test_role_changes_require_user_target_child_parent_and_field_authority():
    base = perms(("Has Role", "write", None, "User"),
                 ("User", "write", None, None),
                 ("User", "write", "peer@example.test", None),
                 ("User", "read", "peer@example.test", None),
                 ("Role", "read", "Clinic Reception", None),
                 ("Role", "read", "System Manager", None),
                 ("Has Role", "write", None, "User"))
    gateway = NativeGateway(base)
    assert not staff_allowed(gateway, "roles", target="peer@example.test",
                             roles=("Clinic Reception",), fields=("roles",))
    assert ("Role", "read", {"doc": "Clinic Reception"}) in gateway.calls
    assert not staff_allowed(gateway, "roles", target="peer@example.test",
                             roles=("System Manager",), fields=("roles",))
    assert not staff_allowed(gateway, "roles", target="peer@example.test",
                             roles=("Clinic Reception",), fields=("enabled",))


def test_roles_rejects_missing_role_document_read_and_child_parent_authority():
    gateway = NativeGateway(perms(("User", "write", "peer@example.test", None),
                                  ("User", "read", "peer@example.test", None),
                                  ("Role", "read", "Clinic Reception", None)))
    assert not staff_allowed(gateway, "roles", target="peer@example.test",
                             roles=("Clinic Reception",), fields=("roles",))


def test_practitioner_and_schedule_use_their_own_target_doctype():
    gateway = NativeGateway(perms(
        ("Healthcare Practitioner", "write", None, None),
        ("Healthcare Practitioner", "write", "P-1", None),
        ("Healthcare Practitioner", "read", "P-1", None),
        ("Practitioner Schedule", "write", None, None),
        ("Practitioner Schedule", "write", "S-1", None),
        ("Practitioner Schedule", "read", "S-1", None),
    ))
    gateway.accounts["P-1"] = {"name": "P-1"}
    assert staff_allowed(gateway, "practitioner", target="P-1")
    assert staff_allowed(gateway, "schedule", target="S-1")
    assert ("Healthcare Practitioner", "write", {"doc": "P-1", "user": "staff@example.test"}) in gateway.calls
    assert ("Practitioner Schedule", "write", {"doc": "S-1", "user": "staff@example.test"}) in gateway.calls


def test_inactive_guest_protected_self_and_unknown_actions_deny():
    permissions = perms(("User", "write", "peer@example.test", None),
                        ("User", "read", "peer@example.test", None))
    gateway = NativeGateway(permissions)
    assert not staff_allowed(gateway, "unknown")
    assert not staff_allowed(gateway, "edit", target="staff@example.test")
    assert not staff_allowed(gateway, "edit", target="Administrator")
    gateway.accounts[gateway.actor]["enabled"] = 0
    assert not staff_allowed(gateway, "edit", target="peer@example.test")
    guest = NativeGateway(actor="Guest")
    assert not staff_allowed(guest, "list")
    gateway.frappe.session.sid = ""
    assert not staff_allowed(gateway, "list")

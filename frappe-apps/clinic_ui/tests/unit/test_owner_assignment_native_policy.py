from types import SimpleNamespace
import unittest
from unittest.mock import patch

from clinic_ui.runtime import owner_assignment_freshness, staff_creation_freshness
from clinic_ui.runtime.frappe_gateway import Gateway


ACTOR = "custom@example.test"
TARGET = "worker@example.test"
ACTOR_ROLE = "Custom Staff Editor"


class _Meta:
    def __init__(self, fields, permissions=()):
        self.fields = fields
        self.permissions = permissions

    def get_field(self, name):
        return self.fields[name]

    def get_permlevel_access(self, ptype, parenttype=None, *, user):
        return (0, 1) if user == ACTOR else ()


class NativeOwnerAssignmentPolicyTests(unittest.TestCase):
    def setUp(self):
        role = {"role": ACTOR_ROLE, "permlevel": 0, "if_owner": 0,
                "read": 1, "write": 1}
        field_grant = dict(role, permlevel=1)
        self.locked = {
            "database_facts_match": True, "actor": ACTOR, "target": TARGET,
            "actor_roles": (ACTOR_ROLE,), "target_roles": (),
            "user_permissions": (role, field_grant),
        }
        self.policy = {
            "user_permission_rules": (), "custom_permission_types": (),
            "employee_linked": False, "portal_linked": False, "role_fields_match": True,
        }
        self.user_meta = _Meta({
            "roles": SimpleNamespace(fieldtype="Table", options="Has Role",
                                     permlevel=1, read_only=1),
        }, (role.copy(), field_grant.copy()))
        self.role_meta = _Meta({
            "role": SimpleNamespace(fieldtype="Link", options="Role",
                                    permlevel=0, read_only=0),
        })
        self.doc = SimpleNamespace(
            doctype="User", name=TARGET, email=TARGET, roles=[], meta=self.user_meta,
            get_all_children=lambda **kwargs: [],
        )
        self.user_permissions = {}
        self.permission_types = {}
        self.native_roles = [ACTOR_ROLE, "All", "Guest", "Desk User"]
        self.native_rights = {"read": 1, "write": 1}
        self.permission_calls = []
        self.share_only = False
        self.impersonate_share = False
        self.has_role_denied = False
        self.actor = SimpleNamespace(user=ACTOR)
        self.gateway = Gateway(SimpleNamespace(
            session=self.actor,
            db=SimpleNamespace(
                _conn=SimpleNamespace(cursor=lambda: SimpleNamespace(close=lambda: None)),
                get_value=lambda *args: None,
            ),
            get_meta=lambda doctype: {"User": self.user_meta, "Has Role": self.role_meta}[doctype],
            get_doc=lambda *args, **kwargs: self.doc,
            get_roles=lambda user: self.native_roles if user == ACTOR else ["All", "Guest", "Desk User"],
            has_permission=self._has_permission,
            permissions=SimpleNamespace(
                get_role_permissions=lambda *args, **kwargs: self.native_rights,
                get_user_permissions=lambda user: self.user_permissions,
                get_doctype_ptype_map=lambda: self.permission_types,
            ),
        ))

    def _has_permission(self, doctype, /, **kwargs):
        self.assertLessEqual(set(kwargs), {
            "ptype", "doc", "user", "parent_doctype", "ignore_share_permissions",
        })
        self.permission_calls.append((doctype, kwargs))
        if doctype == "Has Role":
            return not self.has_role_denied and kwargs.get("parent_doctype") == "User"
        if kwargs["ptype"] == "impersonate":
            return self.impersonate_share
        return not (self.share_only and kwargs.get("ignore_share_permissions"))

    def assert_attested(self, expected):
        with (
            patch.object(owner_assignment_freshness, "lock_assignment_native_policy_facts",
                         return_value=self.policy, create=True),
            patch.object(staff_creation_freshness, "staff_reviewed_assignment_user_permissions_current",
                         return_value=True),
        ):
            result = self.gateway.owner_assignment_native_policy_attested(
                self.locked, actor=ACTOR, target=TARGET
            )
        self.assertIs(result, expected)

    def test_requires_direct_user_and_native_child_permissions_as_session_actor(self):
        self.assert_attested(True)
        for ptype in ("read", "write"):
            self.assertIn(("User", {
                "ptype": ptype, "doc": self.doc, "user": ACTOR,
                "ignore_share_permissions": True,
            }), self.permission_calls)
            self.assertIn(("Has Role", {
                "ptype": ptype, "parent_doctype": "User", "user": ACTOR,
            }), self.permission_calls)

    def test_denies_share_only_even_when_child_check_can_fall_back_to_shares(self):
        self.share_only = True
        self.assert_attested(False)

    def test_denies_missing_native_child_permission(self):
        self.has_role_denied = True
        self.assert_attested(False)

    def test_denies_mismatched_session(self):
        self.actor.user = TARGET
        self.assert_attested(False)
        self.assertEqual(self.permission_calls, [])

    def test_denies_cached_role_or_permission_discrepancy(self):
        self.native_roles.append("Stale Role")
        self.assert_attested(False)
        self.native_roles.pop()
        self.native_rights["write"] = 0
        self.assert_attested(False)
        self.native_rights["write"] = 1
        self.user_meta.permissions[1]["write"] = 0
        self.assert_attested(False)

    def test_denies_missing_locked_direct_role_field_grant(self):
        self.user_meta.permissions = self.locked["user_permissions"][:1]
        self.locked["user_permissions"] = self.user_meta.permissions
        self.assert_attested(False)

    def test_denies_cached_roles_field_when_locked_definition_disagrees(self):
        self.policy["role_fields_match"] = False
        self.assert_attested(False)

    def test_denies_db_or_cached_applicable_user_permission(self):
        self.policy["user_permission_rules"] = ({"allow": "User", "applicable_for": None},)
        self.assert_attested(False)
        self.policy["user_permission_rules"] = ()
        self.user_permissions["User"] = [{"doc": TARGET, "applicable_for": None}]
        self.assert_attested(False)

    def test_denies_db_or_cached_custom_permission_type(self):
        self.policy["custom_permission_types"] = ("User",)
        self.assert_attested(False)
        self.policy["custom_permission_types"] = ()
        self.permission_types["Has Role"] = ["custom"]
        self.assert_attested(False)

    def _reviewed_impersonate_definition(self):
        self.policy["custom_permission_types"] = (("user_impersonate", "User", "impersonate", 0),)
        self.permission_types["User"] = ["impersonate"]
        self.native_rights["impersonate"] = 0
        for row in (*self.locked["user_permissions"], *self.user_meta.permissions):
            row["impersonate"] = 0

    def test_accepts_only_reviewed_impersonate_definition_with_zero_effective_grants(self):
        self._reviewed_impersonate_definition()
        self.assert_attested(True)

    def test_denies_enabled_or_malformed_impersonate_for_owner_target_or_release_roles(self):
        self._reviewed_impersonate_definition()
        self.locked["target_roles"] = ("Item Manager",)
        self.doc.roles = [SimpleNamespace(role="Item Manager")]
        self.gateway.frappe.get_roles = lambda user: (
            self.native_roles if user == ACTOR else ["Item Manager", "All", "Guest", "Desk User"]
        )
        self.assert_attested(True)
        original = self.locked["user_permissions"]
        for role in (ACTOR_ROLE, "Item Manager", "Clinic Reception Patient Reader"):
            for value in (1, "0", None):
                with self.subTest(role=role, value=value):
                    row = dict(original[0], role=role, impersonate=value)
                    self.locked["user_permissions"] = (*original, row)
                    self.user_meta.permissions = self.locked["user_permissions"]
                    self.assert_attested(False)

    def test_denies_permission_type_cache_mismatch_or_cached_impersonate_grant(self):
        self._reviewed_impersonate_definition()
        self.permission_types.clear()
        self.assert_attested(False)
        self.permission_types["User"] = ["impersonate"]
        self.native_rights["impersonate"] = 1
        self.assert_attested(False)
        self.native_rights["impersonate"] = 0
        self.user_meta.permissions[0]["impersonate"] = 1
        self.assert_attested(False)

    def test_denies_unknown_or_noncanonical_impersonate_definition(self):
        self._reviewed_impersonate_definition()
        self.policy["custom_permission_types"] += (("patient_test", "Patient", "test", 0),)
        self.permission_types["Patient"] = ["test"]
        self.assert_attested(False)
        self.policy["custom_permission_types"] = (("malformed", "User", "impersonate", 0),)
        self.permission_types.pop("Patient")
        self.assert_attested(False)

    def test_denies_native_impersonate_share_fallback(self):
        self._reviewed_impersonate_definition()
        self.impersonate_share = True
        self.assert_attested(False)

    def test_denies_orphaned_impersonate_because_definition_absent_is_not_cache_proof(self):
        self.native_rights["impersonate"] = 1
        self.assert_attested(False)
        self.native_rights.pop("impersonate")
        self.locked["user_permissions"][0]["impersonate"] = 1
        self.assert_attested(False)

    def test_denies_employee_or_portal_link(self):
        self.policy["employee_linked"] = True
        self.assert_attested(False)
        self.policy["employee_linked"] = False
        self.policy["portal_linked"] = True
        self.assert_attested(False)

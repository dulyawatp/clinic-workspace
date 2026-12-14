"""Test-double proof for fresh temporary-tester native authority."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call


ACTOR = "rec-add-patient-uat@example.invalid"
ROLE = "Clinic UAT Reception Registration"
FLAGS = (
    "if_owner", "select", "read", "write", "create", "delete", "submit", "cancel",
    "amend", "print", "email", "report", "import", "export", "share", "mask", "impersonate",
)


def grant(**fields):
    return {"role": ROLE, "permlevel": 0, **dict.fromkeys(FLAGS, 0), **fields}


class RegistrationAuthorityTests(unittest.TestCase):
    def setUp(self):
        pm = [grant(create=1), grant(read=1, if_owner=1)]
        self.active = [{"parent": "Patient", **row} for row in pm]
        self.fresh = SimpleNamespace(name="Patient", permissions=[row.copy() for row in pm])
        self.cached = SimpleNamespace(name="Patient", permissions=[row.copy() for row in reversed(pm)])
        self.cache = {
            ("Patient", ACTOR, False): {"stale": True},
            ("Patient", ACTOR, True): {"stale": True},
            ("Patient", "another@example.test", False): {"unrelated": 1},
            ("Contact", ACTOR, True): {"unrelated": 2},
        }
        self.db = SimpleNamespace(get_values=Mock(side_effect=self.get_values))
        self.frappe = SimpleNamespace(
            local=SimpleNamespace(role_permissions=self.cache),
            session=SimpleNamespace(user=ACTOR),
            db=self.db,
            get_roles=Mock(return_value=["All", ROLE]),
            get_meta=Mock(side_effect=lambda doctype, *, cached=True: self.cached if cached else self.fresh),
            permissions=SimpleNamespace(
                get_user_permissions=Mock(return_value={}),
                get_role_permissions=Mock(side_effect=self.role_permissions),
            ),
            has_permission=Mock(return_value=True),
        )
        self.gateway = SimpleNamespace(frappe=self.frappe)
        self.context = SimpleNamespace(actor=ACTOR, owner_only=True)
        self.raw_rows = {}

    def get_values(self, doctype, filters, fields, **kwargs):
        expected = dict(as_dict=True, cache=False, for_update=True, wait=False, order_by=None)
        self.assertEqual({key: kwargs[key] for key in expected}, expected)
        if doctype == "Custom DocPerm":
            self.assertEqual(filters, {"parent": "Patient"})
            self.assertEqual(set(fields), {"parent", "role", "permlevel", *FLAGS})
            self.assertGreater(kwargs["limit"], len(self.active))
            return self.active
        self.assertEqual(fields, "name")
        self.assertEqual(kwargs["limit"], 1)
        return self.raw_rows.get((doctype, tuple(sorted(filters.items()))), [])

    def role_permissions(self, meta, *, user, is_owner):
        self.assertIs(meta, self.cached)
        self.assertEqual(user, ACTOR)
        key = ("Patient", user, is_owner)
        self.assertNotIn(key, self.cache)
        shape = {"read": 1, "select": 0, "if_owner": {"read": int(is_owner)}, "has_if_owner_enabled": True}
        self.cache[key] = shape
        return shape

    def check(self):
        from clinic_ui.runtime import patient_registration_authority

        verify = getattr(patient_registration_authority, "registration_native_authority_current", None)
        self.assertTrue(callable(verify), "fresh authority verifier is missing")
        return verify(self.gateway, self.context)

    def test_current_owner_only_parity_refreshes_only_same_actor_patient_cache(self):
        self.assertIs(self.check(), True)
        self.assertEqual(self.frappe.permissions.get_role_permissions.call_args_list, [
            call(self.cached, user=ACTOR, is_owner=False),
            call(self.cached, user=ACTOR, is_owner=True),
        ])
        self.frappe.has_permission.assert_called_once_with("Patient", ptype="create", user=ACTOR)
        self.assertEqual(self.cache[("Patient", "another@example.test", False)], {"unrelated": 1})
        self.assertEqual(self.cache[("Contact", ACTOR, True)], {"unrelated": 2})
        self.assertEqual(
            [(c.args[0], c.args[1]) for c in self.db.get_values.call_args_list],
            [
                ("User Permission", {"user": ACTOR}),
                ("DocShare", {"share_doctype": "Patient", "user": ACTOR}),
                ("DocShare", {"share_doctype": "Patient", "everyone": 1}),
                ("Custom DocPerm", {"parent": "Patient"}),
            ],
        )

    def test_wrong_actor_or_context_refuses_before_native_checks(self):
        for attribute, value in (("actor", "other@example.test"), ("owner_only", False), ("owner_only", 1)):
            with self.subTest(attribute=attribute, value=value):
                self.setUp()
                setattr(self.context, attribute, value)
                self.assertIs(self.check(), False)
                self.db.get_values.assert_not_called()
        self.setUp()
        self.frappe.session.user = "Administrator"
        self.assertIs(self.check(), False)
        self.db.get_values.assert_not_called()

    def test_any_direct_or_everyone_share_or_user_permission_refuses(self):
        for doctype, filters in (
            ("User Permission", {"user": ACTOR}),
            ("DocShare", {"share_doctype": "Patient", "user": ACTOR}),
            ("DocShare", {"share_doctype": "Patient", "everyone": 1}),
        ):
            with self.subTest(doctype=doctype, filters=filters):
                self.setUp()
                self.raw_rows[(doctype, tuple(sorted(filters.items())))] = [{"name": "private-record"}]
                self.assertIs(self.check(), False)
                self.frappe.has_permission.assert_not_called()

    def test_snapshot_or_cached_acl_drift_denies_without_touching_role_cache(self):
        for grants in ("cached", "fresh", "active"):
            with self.subTest(grants=grants):
                self.setUp()
                rows = self.active if grants == "active" else getattr(self, grants).permissions
                rows[0]["export"] = 1
                self.assertIs(self.check(), False)
                self.assertEqual(self.cache[("Patient", ACTOR, False)], {"stale": True})
                self.frappe.permissions.get_role_permissions.assert_not_called()

    def test_current_acl_row_must_match_exact_patient_parent(self):
        self.active[0]["parent"] = "Patient "
        self.assertIs(self.check(), False)
        self.frappe.permissions.get_role_permissions.assert_not_called()

    def test_native_nonowner_and_owner_shape_and_create_are_exact(self):
        for owner, field, value in (
            (False, "read", True), (False, "select", 1), (True, "read", 0),
            (True, "select", None), (False, "if_owner", {"read": 1}),
            (True, "if_owner", {"read": 0}), (True, "if_owner", {}),
        ):
            with self.subTest(owner=owner, field=field, value=value):
                self.setUp()

                def role_permissions(meta, *, user, is_owner):
                    result = self.role_permissions(meta, user=user, is_owner=is_owner)
                    if is_owner is owner:
                        result[field] = value
                    return result

                self.frappe.permissions.get_role_permissions.side_effect = role_permissions
                self.assertIs(self.check(), False)
        self.setUp()
        self.frappe.has_permission.return_value = 1
        self.assertIs(self.check(), False)

    def test_missing_metadata_lock_or_user_permission_cache_proof_refuses(self):
        self.frappe.local.role_permissions = None
        self.assertIs(self.check(), False)
        self.setUp()
        self.active.clear()
        self.assertIs(self.check(), False)
        self.setUp()
        self.db.get_values.side_effect = RuntimeError("lock unavailable")
        self.assertIs(self.check(), False)
        for result in (None, [], {"Patient": []}):
            with self.subTest(result=result):
                self.setUp()
                self.frappe.permissions.get_user_permissions.return_value = result
                self.assertIs(self.check(), False)

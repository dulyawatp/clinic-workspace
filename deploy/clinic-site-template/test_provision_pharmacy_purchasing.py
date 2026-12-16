import copy
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "frappe-apps/clinic_ui"))
import provision_pharmacy_purchasing as provision


class FakeFrappe:
    def __init__(self):
        self.rows = {"Role": [], "DocPerm": [], "Custom DocPerm": [],
                     "Role Profile": [], "Has Role": []}
        self.permissions = SimpleNamespace(
            get_rights=lambda _: ("read", "create", "write", "submit", "delete", "share"),
            setup_custom_perms=self.setup_custom_perms,
        )
        self.cache_events = []
        self.after_commit = []
        self.db = SimpleNamespace(rollback=lambda: None,
                                  after_commit=SimpleNamespace(add=self.after_commit.append))

    def get_all(self, dt, filters, fields=None):
        return copy.deepcopy([r for r in self.rows[dt]
                              if all(r.get(k) == v for k, v in filters.items())])

    def get_meta(self, dt, cached=False):
        if dt == "Role Profile":
            return SimpleNamespace(fields=[], permissions=[])
        overlay = [r for r in self.rows["Custom DocPerm"] if r.get("parent") == dt]
        rows = overlay or [r for r in self.rows["DocPerm"] if r.get("parent") == dt]
        return SimpleNamespace(fields=[
            {"fieldname": key, "fieldtype": "Check"}
            for key in ("read", "create", "write", "submit", "delete", "share")
        ], permissions=copy.deepcopy(rows))

    def get_doc(self, row, name=None):
        if isinstance(row, str):
            return {"roles": copy.deepcopy(next(
                r.get("roles", []) for r in self.rows["Role Profile"] if r["name"] == name
            ))}
        def insert():
            if row["doctype"] == "Role":
                self.rows["Role"].append({"name": row["role_name"], **row})
                return
            if row["doctype"] == "Role Profile":
                self.rows["Role Profile"].append({
                    "name": row["role_profile"], **row,
                })
                return
            self.rows[row["doctype"]].append({
                **({"read": 1} if row["doctype"] == "Custom DocPerm" else {}), **row
            })
        return SimpleNamespace(insert=insert)

    def setup_custom_perms(self, dt):
        if not any(r.get("parent") == dt for r in self.rows["Custom DocPerm"]):
            self.rows["Custom DocPerm"].extend(
                copy.deepcopy([r for r in self.rows["DocPerm"] if r.get("parent") == dt])
            )

    def get_attr(self, _):
        return lambda meta: None

    def clear_cache(self, **_):
        self.cache_events.append("clear")


class PharmacyPurchasingTests(unittest.TestCase):
    def test_installs_exact_native_permissions_and_is_idempotent(self):
        fake = FakeFrappe()
        for role in provision.REQUIRED_ROLES[:-1]:
            fake.rows["Role"].append({"name": role})
        self.assertEqual(provision.install(fake)["status"], "pending")
        self.assertEqual(fake.rows["Role Profile"], [])
        report = provision.install(fake, apply=True)
        self.assertEqual(report, {"role": provision.ROLE, "profile": provision.PROFILE,
                                  "status": "ready", "doctypes": list(provision.DOCTYPES)})
        self.assertEqual(provision.install(fake, apply=True), report)
        snapshot = copy.deepcopy(fake.rows)
        self.assertEqual(sum(r["name"] == provision.ROLE for r in fake.rows["Role"]), 1)
        for doctype in provision.DOCTYPES:
            rows = [r for r in fake.rows["Custom DocPerm"]
                    if r.get("parent") == doctype and r.get("role") == provision.ROLE]
            self.assertEqual(len(rows), 1)
            self.assertEqual(
                {k for k in ("read", "create", "write", "submit", "delete", "share") if rows[0][k]},
                provision.ENABLED,
            )
            self.assertEqual(rows[0]["permlevel"], 0)
            self.assertNotIn("parenttype", rows[0])
            self.assertNotIn("parentfield", rows[0])
        provision.install(fake)
        self.assertEqual(fake.rows, snapshot)
        self.assertEqual(sum(r["name"] == provision.ROLE for r in fake.rows["Role"]), 1)
        self.assertEqual(len(fake.rows["Role Profile"]), 1)
        self.assertEqual(
            {row["role"] for row in fake.rows["Role Profile"][0]["roles"]},
            set(provision.REQUIRED_ROLES),
        )
        self.assertEqual(fake.cache_events, [])
        for callback in fake.after_commit:
            callback()
        self.assertEqual(fake.cache_events, ["clear"] * len(provision.DOCTYPES))

    def _installed_standalone_permissions(self):
        fake = FakeFrappe()
        fake.rows["Role"] = [{"name": role} for role in provision.REQUIRED_ROLES[:-1]]
        fake.rows["Role"].append({"name": provision.ROLE, **provision.METADATA})
        fake.rows["Role Profile"] = [{
            "name": provision.PROFILE,
            "roles": [{"role": role} for role in provision.REQUIRED_ROLES],
        }]
        fake.rows["Custom DocPerm"] = [{
            "parent": dt, "role": provision.ROLE, "permlevel": 0,
            "if_owner": 0, "read": 1, "create": 1, "write": 1, "submit": 1,
            "delete": 0, "share": 0,
        } for dt in provision.DOCTYPES]
        return fake

    def test_reads_back_installed_standalone_permissions(self):
        fake = self._installed_standalone_permissions()
        snapshot = copy.deepcopy(fake.rows)
        self.assertEqual(provision.install(fake)["status"], "ready")
        self.assertEqual(provision.install(fake, apply=True)["status"], "ready")
        self.assertEqual(fake.rows, snapshot)

    def test_refuses_contradictory_child_metadata_when_supplied(self):
        for field, value in (("parenttype", "Role"), ("parentfield", "roles")):
            with self.subTest(field=field):
                fake = self._installed_standalone_permissions()
                fake.rows["Custom DocPerm"][0][field] = value
                with self.assertRaisesRegex(ValueError, "Conflicting Pharmacy Purchasing permissions"):
                    provision.install(fake)

    def test_refuses_drift_in_stored_standalone_permission(self):
        for field, value in (("submit", 0), ("share", 1), ("if_owner", 1)):
            with self.subTest(field=field):
                fake = self._installed_standalone_permissions()
                fake.rows["Custom DocPerm"][0][field] = value
                with self.assertRaisesRegex(ValueError, "Conflicting Pharmacy Purchasing permissions"):
                    provision.install(fake)

    def test_refuses_drift_in_effective_permissions_despite_matching_stored_rows(self):
        for apply in (False, True):
            for change in (None, ("submit", 0), ("share", 1), ("if_owner", 1)):
                with self.subTest(apply=apply, change=change):
                    fake = self._installed_standalone_permissions()
                    for row in fake.rows["Custom DocPerm"]:
                        row.update(parenttype="DocType", parentfield="permissions")
                    get_meta = fake.get_meta

                    def drift(dt, cached=False):
                        meta = get_meta(dt, cached=cached)
                        if dt == "Purchase Order":
                            if change is None:
                                meta.permissions.clear()
                            else:
                                field, value = change
                                meta.permissions[0][field] = value
                        return meta

                    fake.get_meta = drift
                    with self.assertRaisesRegex(ValueError, "Effective permissions changed unexpectedly"):
                        provision.install(fake, apply=apply)

    def test_read_only_does_not_create_roles_or_profile(self):
        fake = FakeFrappe()
        fake.rows["Role"] = [{"name": role} for role in provision.REQUIRED_ROLES[:-1]]
        self.assertEqual(provision.install(fake)["status"], "pending")
        self.assertEqual(fake.rows["Role Profile"], [])
        self.assertEqual(fake.rows["Custom DocPerm"], [])

    def test_conflicting_role_profile_is_refused(self):
        fake = FakeFrappe()
        fake.rows["Role"] = [{"name": role} for role in provision.REQUIRED_ROLES[:-1]]
        fake.rows["Role Profile"] = [{
            "name": provision.PROFILE, "role_profile": provision.PROFILE,
            "roles": [{"role": "Stock Manager"}],
        }]
        with self.assertRaises(ValueError):
            provision.install(fake, apply=True)

    def test_unrelated_permission_for_supplemental_role_is_refused(self):
        fake = FakeFrappe()
        fake.rows["Role"] = [{"name": role} for role in provision.REQUIRED_ROLES[:-1]]
        fake.rows["Custom DocPerm"] = [{
            "parent": "Item", "role": provision.ROLE, "permlevel": 0,
        }]
        with self.assertRaises(ValueError):
            provision.install(fake, apply=True)

    def test_existing_effective_rows_are_preserved_across_first_overlay(self):
        fake = FakeFrappe()
        fake.rows["Role"] = [{"name": role} for role in provision.REQUIRED_ROLES[:-1]]
        fake.rows["DocPerm"] = [{
            "parent": dt, "role": "Stock Manager", "permlevel": 0,
            "if_owner": 0, "read": 1, "create": 0, "write": 1,
            "submit": 0, "delete": 0, "share": 0,
        } for dt in provision.DOCTYPES]
        original = copy.deepcopy(fake.rows["DocPerm"])
        provision.install(fake, apply=True)
        for dt, row in zip(provision.DOCTYPES, original):
            copied = [r for r in fake.rows["Custom DocPerm"] if r.get("parent") == dt]
            self.assertIn(row, copied)
        self.assertEqual(fake.rows["DocPerm"], original)

    def test_unrelated_effective_permission_drift_after_overlay_is_refused(self):
        fake = FakeFrappe()
        fake.rows["Role"] = [{"name": role} for role in provision.REQUIRED_ROLES[:-1]]
        fake.rows["DocPerm"] = [{
            "parent": dt, "role": "Stock Manager", "permlevel": 0,
            "if_owner": 0, "read": 1, "create": 0, "write": 1,
            "submit": 0, "delete": 0, "share": 0,
        } for dt in provision.DOCTYPES]
        setup = fake.setup_custom_perms

        def drift(doctype):
            setup(doctype)
            row = next(r for r in fake.rows["Custom DocPerm"]
                       if r.get("parent") == doctype and r.get("role") == "Stock Manager")
            row["write"] = 0

        fake.permissions.setup_custom_perms = drift
        with self.assertRaises(ValueError):
            provision.install(fake, apply=True)

    def test_refuses_mismatched_existing_permission(self):
        fake = FakeFrappe()
        fake.rows["Role"] = [{"name": role} for role in provision.REQUIRED_ROLES[:-1]]
        fake.rows["Custom DocPerm"] = [{
            "parent": "Purchase Order", "role": provision.ROLE,
            "parenttype": "DocType", "parentfield": "permissions", "permlevel": 0,
            "if_owner": 0, "read": 1, "create": 1, "write": 1, "submit": 1,
            "delete": 1, "share": 1,
        }]
        with self.assertRaisesRegex(ValueError, "Conflicting Pharmacy Purchasing permissions"):
            provision.install(fake, apply=True)

    def test_refuses_to_grant_missing_permissions_to_existing_role_assignee(self):
        fake = FakeFrappe()
        fake.rows["Role"] = [{"name": role} for role in provision.REQUIRED_ROLES[:-1]]
        fake.rows["Has Role"] = [{
            "parent": "existing-pharmacy@example.invalid", "parenttype": "User",
            "parentfield": "roles", "role": provision.ROLE,
        }]
        fake.rows["Custom DocPerm"] = [{
            "parent": "Purchase Order", "parenttype": "DocType",
            "parentfield": "permissions", "role": provision.ROLE,
            "permlevel": 0, "if_owner": 0,
            "read": 1, "create": 1, "write": 1, "submit": 1,
            "delete": 0, "share": 0,
        }]
        with self.assertRaisesRegex(ValueError, "assigned"):
            provision.install(fake, apply=True)

    def test_refuses_duplicate_roles_in_existing_profile(self):
        fake = FakeFrappe()
        fake.rows["Role"] = [{"name": role} for role in provision.REQUIRED_ROLES[:-1]]
        roles = [{"role": role} for role in provision.REQUIRED_ROLES]
        fake.rows["Role Profile"] = [{
            "name": provision.PROFILE, "role_profile": provision.PROFILE,
            "roles": roles + [roles[0]],
        }]
        with self.assertRaisesRegex(ValueError, "Role Profile"):
            provision.install(fake)


if __name__ == "__main__":
    unittest.main()

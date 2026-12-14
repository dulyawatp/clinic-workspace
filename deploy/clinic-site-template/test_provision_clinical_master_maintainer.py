import copy
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "frappe-apps/clinic_ui"))
PATH = Path(__file__).with_name("provision_clinical_master_maintainer.py")
SPEC = importlib.util.spec_from_file_location("provision_clinical_master_maintainer", PATH)
provision = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(provision)


class FakeFrappe:
    def __init__(self):
        self.rows = {
            "Role": [],
            "Role Profile": [],
            "DocPerm": [],
            "Custom DocPerm": [],
            "Has Role": [],
        }
        self.cache_events = []
        self.after_commit = []
        self.db = SimpleNamespace(
            rollback=lambda: None,
            after_commit=SimpleNamespace(add=self.after_commit.append),
        )
        self.permissions = SimpleNamespace(
            get_rights=lambda _doctype: (
                "read", "create", "write", "submit", "delete", "share", "export",
            ),
            setup_custom_perms=self.setup_custom_perms,
        )

    def get_all(self, doctype, filters=None, fields=None):
        filters = filters or {}
        return [
            copy.deepcopy(row)
            for row in self.rows[doctype]
            if all(row.get(key) == value for key, value in filters.items())
        ]

    def setup_custom_perms(self, doctype):
        existing = [
            row for row in self.rows["Custom DocPerm"]
            if row.get("parent") == doctype
        ]
        if existing:
            return
        self.rows["Custom DocPerm"].extend(
            copy.deepcopy(row)
            for row in self.rows["DocPerm"]
            if row.get("parent") == doctype
        )

    def get_meta(self, doctype, cached=False):
        rows = [
            row for row in self.rows["Custom DocPerm"]
            if row.get("parent") == doctype
        ]
        if not rows:
            rows = [
                row for row in self.rows["DocPerm"]
                if row.get("parent") == doctype
            ]
        return SimpleNamespace(
            fields=[
                {"fieldname": right, "fieldtype": "Check"}
                for right in (
                    "read", "create", "write", "submit", "delete", "share", "export",
                )
            ],
            permissions=copy.deepcopy(rows),
        )

    def get_doc(self, row):
        def insert():
            if row["doctype"] == "Role":
                self.rows["Role"].append({"name": row["role_name"], **row})
            else:
                self.rows[row["doctype"]].append(
                    {"read": 1, **copy.deepcopy(row)}
                )
        return SimpleNamespace(insert=insert)

    def get_attr(self, path):
        if path != "frappe.core.doctype.doctype.doctype.validate_permissions":
            raise AssertionError(path)
        return lambda _meta: None

    def clear_cache(self, **_kwargs):
        self.cache_events.append("clear")


class ClinicalMasterMaintainerProvisionTests(unittest.TestCase):
    def test_dry_run_is_read_only_and_reports_pending(self):
        fake = FakeFrappe()
        snapshot = copy.deepcopy(fake.rows)
        report = provision.install(fake)
        self.assertEqual(report["status"], "pending")
        self.assertEqual(fake.rows, snapshot)
        self.assertEqual(fake.cache_events, [])

    def test_installs_exact_role_matrix_and_is_idempotent(self):
        fake = FakeFrappe()
        report = provision.install(fake, apply=True)
        self.assertEqual(report["status"], "ready")
        self.assertEqual(len(fake.rows["Role"]), 1)
        self.assertEqual(fake.rows["Role"][0]["role_name"], provision.ROLE)
        self.assertEqual(fake.rows["Role"][0]["desk_access"], 0)
        self.assertEqual(fake.rows["Role"][0]["is_custom"], 0)
        self.assertEqual(fake.rows["Has Role"], [])
        self.assertEqual(fake.get_all("Role Profile"), [])
        for doctype, enabled in provision.PERMISSION_MATRIX.items():
            rows = [
                row for row in fake.rows["Custom DocPerm"]
                if row.get("parent") == doctype and row.get("role") == provision.ROLE
            ]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["permlevel"], 0)
            self.assertEqual(rows[0]["if_owner"], 0)
            self.assertEqual(
                {right for right in provision.RIGHTS if rows[0][right]},
                enabled,
            )
        snapshot = copy.deepcopy(fake.rows)
        self.assertEqual(provision.install(fake, apply=True), report)
        self.assertEqual(fake.rows, snapshot)
        self.assertEqual(fake.cache_events, [])

    def test_first_overlay_preserves_existing_native_rows(self):
        fake = FakeFrappe()
        fake.rows["DocPerm"] = [
            {
                "parent": doctype, "role": "Healthcare Administrator",
                "permlevel": 0, "if_owner": 0, "read": 1, "create": 0,
                "write": 1, "submit": 0, "delete": 0, "share": 0, "export": 0,
            }
            for doctype in provision.PERMISSION_MATRIX
        ]
        original = copy.deepcopy(fake.rows["DocPerm"])
        provision.install(fake, apply=True)
        for doctype in provision.PERMISSION_MATRIX:
            self.assertIn(
                next(row for row in original if row["parent"] == doctype),
                [row for row in fake.rows["Custom DocPerm"] if row["parent"] == doctype],
            )
        self.assertEqual(fake.rows["DocPerm"], original)

    def test_refuses_to_backfill_assigned_role_when_permissions_are_missing(self):
        fake = FakeFrappe()
        fake.rows["Role"] = [{"name": provision.ROLE, **provision.METADATA}]
        fake.rows["Has Role"] = [{
            "role": provision.ROLE, "parent": "admin@example.invalid",
            "parenttype": "User", "parentfield": "roles",
        }]
        with self.assertRaisesRegex(ValueError, "already assigned"):
            provision.install(fake, apply=True)

    def test_refuses_unexpected_role_permission_or_doctype_drift(self):
        fake = FakeFrappe()
        fake.rows["Custom DocPerm"] = [{
            "parent": "Item", "role": provision.ROLE, "permlevel": 0,
        }]
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            provision.install(fake, apply=True)

    def test_refuses_existing_permission_with_extra_privileges(self):
        fake = FakeFrappe()
        doctype, enabled = next(iter(provision.PERMISSION_MATRIX.items()))
        fake.rows["Role"] = [{"name": provision.ROLE, **provision.METADATA}]
        fake.rows["Custom DocPerm"] = [{
            "parent": doctype, "parenttype": "DocType", "parentfield": "permissions",
            "role": provision.ROLE, "permlevel": 0, "if_owner": 0,
            **{right: int(right in enabled or right == "delete") for right in provision.RIGHTS},
        }]
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            provision.install(fake, apply=True)

    def test_refuses_effective_permission_drift(self):
        fake = FakeFrappe()
        setup = fake.setup_custom_perms

        def drift(doctype):
            setup(doctype)
            row = next(
                row for row in fake.rows["Custom DocPerm"]
                if row.get("parent") == doctype
                and row.get("role") == "Healthcare Administrator"
            )
            row["write"] = 0

        fake.rows["DocPerm"] = [{
            "parent": doctype, "role": "Healthcare Administrator",
            "permlevel": 0, "if_owner": 0, "read": 1, "create": 0,
            "write": 1, "submit": 0, "delete": 0, "share": 0, "export": 0,
        } for doctype in provision.PERMISSION_MATRIX]
        fake.permissions.setup_custom_perms = drift
        with self.assertRaisesRegex(ValueError, "changed unexpectedly"):
            provision.install(fake, apply=True)


if __name__ == "__main__":
    unittest.main()

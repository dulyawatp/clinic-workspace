import importlib.util
import pathlib
import unittest


SCRIPT = pathlib.Path(__file__).with_name("inspect_clinic_job_role_grants.py")
SPEC = importlib.util.spec_from_file_location("inspect_clinic_job_role_grants", SCRIPT)
inventory = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(inventory)


class FakeFrappe:
    __version__ = "16.54.0"

    class local:
        site = inventory.EXPECTED_SITE

    conf = {
        inventory.ROLE_MAP_KEY: {
            "REC": ["Healthcare Administrator"],
            "DOC": ["Physician"],
            "PHA": ["Stock Manager"],
            "CAS": ["Accounts User"],
            "MGR": ["Purchase User"],
            "ADM": ["Item Manager"],
        }
    }
    missing_role = None

    class permissions:
        @staticmethod
        def get_all_perms(role):
            # Frappe v16 returns row objects from get_all_perms. Its rows can
            # carry the helper-only `match` marker; neither leaks to output.
            return [FrappeRow({
                "role": role, "parent": "Patient", "read": 1,
                "permlevel": 0, "match": "role", "impersonate": 0,
                "_assign": "must-not-leak", "_comments": "must-not-leak",
                "_liked_by": "must-not-leak", "_user_tags": "must-not-leak",
            })]

        @staticmethod
        def get_rights(doctype):
            return ["read", "write", "create", "delete", "submit", "cancel", "amend",
                    "print", "email", "report", "import", "export", "share"]

    def get_all(self, doctype, filters, fields, **kwargs):
        if filters["name"] == self.missing_role:
            return []
        return [{
            "name": filters["name"], "role_name": filters["name"], "is_custom": 0,
            "disabled": 0, "desk_access": 1, "two_factor_auth": 0,
            "home_page": None, "restrict_to_domain": None,
        }]

    def get_meta(self, doctype, cached=False):
        return type("Meta", (), {
            "permissions": [type("Perm", (), {
                "get": lambda self, key, default=None:
                {"role": "Healthcare Administrator"}.get(key, default)
            })()],
            "fields": [{"fieldname": name, "fieldtype": "Check"}
                       for name in inventory.RIGHTS],
        })()


class FrappeRow(dict):
    """Offline stand-in for the mapping/as_dict row API used by Frappe."""

    def as_dict(self):
        return dict(self)


class FrappeDict(dict):
    """Frappe _dict-style missing-attribute lookup through dict.get."""

    __getattr__ = dict.get


class InventoryTests(unittest.TestCase):
    def test_exact_six_roles_and_separate_supplemental_provisioning(self):
        result = inventory.inspect(FakeFrappe())
        self.assertEqual([row["key"] for row in result["roles"]], list(inventory.ROLE_KEYS))
        self.assertNotIn("NUR", {row["key"] for row in result["roles"]})
        self.assertEqual(result["assignment_authority"], "not_established_by_observed_mapping")
        pha = next(row for row in result["roles"] if row["key"] == "PHA")
        self.assertEqual(len(pha["supplemental_provisioning"]), 2)
        self.assertEqual(pha["native_role"]["status"], "available")
        self.assertEqual(len(pha["native_role"]["effective_flags_constraints_sha256"]), 64)
        self.assertNotIn("match", str(result))
        for metadata in ("must-not-leak", "_assign", "_comments", "_liked_by", "_user_tags"):
            self.assertNotIn(metadata, str(result))

    def test_frappe_dict_missing_as_dict_does_not_call_none(self):
        probe = FrappeDict()
        self.assertTrue(hasattr(probe, "as_dict"))
        self.assertIsNone(probe.as_dict)
        original = FakeFrappe.permissions.get_all_perms
        FakeFrappe.permissions.get_all_perms = staticmethod(
            lambda role: [FrappeDict({
                "role": role, "parent": "Patient", "read": 1,
                "permlevel": 0, "match": "role", "impersonate": 0,
            })]
        )
        try:
            result = inventory.inspect(FakeFrappe())
        finally:
            FakeFrappe.permissions.get_all_perms = staticmethod(original)
        self.assertEqual(result["roles"][0]["native_role"]["status"], "available")
        self.assertNotIn("diagnostic", result["roles"][0]["native_role"])

    def test_impersonate_zero_is_classified_but_nonzero_refused(self):
        original = FakeFrappe.permissions.get_all_perms
        FakeFrappe.permissions.get_all_perms = staticmethod(
            lambda role: [FrappeRow({
                "role": role, "parent": "Patient", "read": 1,
                "permlevel": 0, "impersonate": 1,
            })]
        )
        try:
            result = inventory.inspect(FakeFrappe())
        finally:
            FakeFrappe.permissions.get_all_perms = staticmethod(original)
        observed = result["roles"][0]["native_role"]
        self.assertEqual(observed["status"], "unsupported_semantics")
        self.assertEqual(observed["reason_codes"], ["IMPERSONATE_ENABLED"])
        self.assertEqual(observed["effective_permission_row_count"], 1)

    def test_unrecognized_row_semantics_get_sanitized_reason_code(self):
        original = FakeFrappe.permissions.get_all_perms
        FakeFrappe.permissions.get_all_perms = staticmethod(
            lambda role: [FrappeRow({
                "role": role, "parent": "Patient", "read": 1,
                "permlevel": 0, "future_sensitive_field": "secret-value",
            })]
        )
        try:
            result = inventory.inspect(FakeFrappe())
        finally:
            FakeFrappe.permissions.get_all_perms = staticmethod(original)
        observed = result["roles"][0]["native_role"]
        self.assertEqual(observed["status"], "unsupported_semantics")
        self.assertEqual(observed["reason_codes"], ["UNRECOGNIZED_ROW_FIELD"])
        self.assertNotIn("secret-value", str(result))

    def test_disabled_role_is_not_reported_available(self):
        original = FakeFrappe.get_all

        def disabled(self, doctype, filters, fields, **kwargs):
            rows = original(self, doctype, filters, fields, **kwargs)
            for row in rows:
                row["disabled"] = 1
            return rows

        FakeFrappe.get_all = disabled
        try:
            result = inventory.inspect(FakeFrappe())
        finally:
            FakeFrappe.get_all = original
        self.assertEqual(result["roles"][0]["native_role"]["status"], "role_disabled")
        self.assertEqual(result["roles"][0]["native_role"]["reason_codes"], ["ROLE_DISABLED"])
        self.assertNotIn("effective_flags_constraints_sha256",
                         result["roles"][0]["native_role"])

    def test_missing_mapping_is_distinct_from_missing_role(self):
        FakeFrappe.conf = {}
        result = inventory.inspect(FakeFrappe())
        self.assertEqual(result["roles"][0]["mapping"]["status"], "mapping_unavailable")
        self.assertEqual(result["roles"][0]["native_role"]["status"], "available")

    def test_wrong_site_is_refused(self):
        FakeFrappe.local.site = "other-site"
        with self.assertRaisesRegex(ValueError, "site identity mismatch"):
            inventory.inspect(FakeFrappe())

    def test_missing_native_role_is_distinct(self):
        FakeFrappe.local.site = inventory.EXPECTED_SITE
        FakeFrappe.missing_role = "Healthcare Administrator"
        result = inventory.inspect(FakeFrappe())
        self.assertEqual(result["roles"][0]["native_role"]["status"], "role_unavailable")

    def test_unknown_right_semantics_are_flagged(self):
        FakeFrappe.missing_role = None
        FakeFrappe.permissions.get_rights = staticmethod(lambda doctype: ["read", "unreviewed"])
        result = inventory.inspect(FakeFrappe())
        self.assertEqual(result["roles"][0]["native_role"]["status"], "unsupported_semantics")
        FakeFrappe.permissions.get_rights = staticmethod(
            lambda doctype: ["read", "write", "create", "delete", "submit", "cancel", "amend",
                             "print", "email", "report", "import", "export", "share"]
        )

    def test_exception_diagnostic_is_sanitized_and_names_stage(self):
        original = FakeFrappe.permissions.get_rights
        FakeFrappe.permissions.get_rights = staticmethod(
            lambda doctype: (_ for _ in ()).throw(RuntimeError("sensitive details"))
        )
        result = inventory.inspect(FakeFrappe())
        diagnostic = result["roles"][0]["native_role"]["diagnostic"]
        self.assertEqual(diagnostic, {
            "stage": "read_native_rights",
            "exception_class": "RuntimeError",
        })
        self.assertNotIn("sensitive details", str(result))
        FakeFrappe.permissions.get_rights = staticmethod(original)

    def test_hash_is_canonical(self):
        self.assertEqual(inventory._hash({"a": 1, "b": 2}), inventory._hash({"b": 2, "a": 1}))


if __name__ == "__main__":
    unittest.main()

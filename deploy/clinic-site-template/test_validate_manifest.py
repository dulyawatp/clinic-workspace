import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import validate_manifest


ROOT = Path(__file__).resolve().parent


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads((ROOT / "manifest.json").read_text())

    def reject(self, data):
        with self.assertRaises(ValueError) as error:
            validate_manifest.validate(data)
        self.assertNotIn("SECRET_SENTINEL", str(error.exception))

    def test_checked_in_manifest_and_cli(self):
        validate_manifest.validate(self.manifest)
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "validate_manifest.py"), "--check"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_required_keys_and_versions(self):
        for key in self.manifest:
            with self.subTest(key=key):
                data = copy.deepcopy(self.manifest)
                del data[key]
                self.reject(data)
        data = copy.deepcopy(self.manifest)
        data["schema_version"] = 2
        self.reject(data)

    def test_exact_pins_and_observed_lineage(self):
        for section in ("sit_components", "reference_18093"):
            for key in self.manifest[section]:
                with self.subTest(section=section, key=key):
                    data = copy.deepcopy(self.manifest)
                    data[section][key] = "SECRET_SENTINEL"
                    self.reject(data)

    def test_exact_roles_and_fenced_reception(self):
        roles = self.manifest["role_mappings"]
        self.assertEqual(set(roles), {"REC", "DOC", "PHA", "CAS", "MGR", "ADM"})
        for role in roles:
            data = copy.deepcopy(self.manifest)
            data["role_mappings"][role]["native_role"] = "SECRET_SENTINEL"
            self.reject(data)
        data = copy.deepcopy(self.manifest)
        data["role_mappings"]["REC"]["assignment"] = "generic"
        self.reject(data)

    def test_pharmacy_requires_both_native_roles(self):
        primary = "Stock Manager"
        additional = "Purchase Master Manager"
        required = "required_additional_native_roles"
        status = "observed_uat_assumption_only"
        pharmacy = {"native_role": primary, required: [additional], "status": status}
        data = copy.deepcopy(self.manifest)
        data["role_mappings"]["PHA"] = pharmacy
        validate_manifest.validate(data)
        self.assertEqual(self.manifest["role_mappings"]["PHA"], pharmacy)

    def test_stock_setup_defaults_are_independent_and_create_only(self):
        supplement = self.manifest.get("supplemental_native_roles")
        self.assertEqual(supplement, {
            "PHA": {"role": "Clinic Pharmacy Batch Creator", "doctype": "Batch",
                    "permission": "create", "desk_access": 0},
        })
        self.assertNotIn("Clinic Pharmacy Batch Creator", repr(self.manifest["role_mappings"]))
        settings = self.manifest["settings"]
        for flag in ("clinic_ui_receipt_batch_create_enabled",
                     "clinic_ui_purchase_stock_item_create_enabled"):
            self.assertIs(settings[flag]["intended"], True)
            data = copy.deepcopy(self.manifest)
            data["settings"][flag]["intended"] = 1
            self.reject(data)
        self.assertNotIn("clinic_ui_receipt_batch_master_write_enabled", settings)

    def test_pharmacy_rejects_incomplete_or_incorrect_native_roles(self):
        primary = "Stock Manager"
        additional = "Purchase Master Manager"
        required = "required_additional_native_roles"
        for case, mapping in (
            ("missing primary", {required: [additional]}),
            ("missing additional", {"native_role": primary}),
            ("empty additional", {"native_role": primary, required: []}),
            ("swapped", {"native_role": additional, required: [primary]}),
            ("duplicate primary", {"native_role": primary, required: [primary]}),
            ("duplicate additional", {"native_role": primary, required: [additional, additional]}),
            ("optional only", {"native_role": primary, "optional_additional_native_roles": [additional]}),
        ):
            with self.subTest(case=case):
                data = copy.deepcopy(self.manifest)
                data["role_mappings"]["PHA"] = {"status": "observed_uat_assumption_only", **mapping}
                self.reject(data)

    def test_required_symbolic_selectors_and_settings(self):
        self.assertEqual(set(self.manifest["selectors"]), {"company", "warehouse", "practitioner"})
        for section in ("selectors", "settings"):
            for key in self.manifest[section]:
                data = copy.deepcopy(self.manifest)
                data[section][key] = "SECRET_SENTINEL"
                self.reject(data)

    def test_settings_are_fixed_deltas_with_reference_and_precondition(self):
        settings = self.manifest["settings"]
        expected = {
            "clinic_ui_production_booking_enabled": {
                "expected_current": {"state": "absent"},
                "intended": True,
                "source": "reference_18093",
            },
            "clinic_ui_manager_appointments_company": {
                "expected_current": {"state": "absent"},
                "intended": {"type": "Company", "selector": "company"},
                "source": "reference_18093",
            },
            "clinic_ui_receipt_batch_create_enabled": {
                "expected_current": {"state": "absent"},
                "intended": True,
                "source": "reviewed_stock_item_setup_default",
            },
            "clinic_ui_purchase_stock_item_create_enabled": {
                "expected_current": {"state": "absent"},
                "intended": True,
                "source": "reviewed_stock_item_setup_default",
            },
        }
        self.assertEqual(settings, expected)
        self.assertIn("reference_18093", self.manifest)
        validate_manifest.validate(self.manifest)

        for name, delta in expected.items():
            for field in delta:
                with self.subTest(setting=name, missing=field):
                    data = copy.deepcopy(self.manifest)
                    del data["settings"][name][field]
                    self.reject(data)
                with self.subTest(setting=name, wrong=field):
                    data = copy.deepcopy(self.manifest)
                    data["settings"][name][field] = "SECRET_SENTINEL"
                    self.reject(data)
            data = copy.deepcopy(self.manifest)
            data["settings"][name]["extra"] = "SECRET_SENTINEL"
            self.reject(data)
            data = copy.deepcopy(self.manifest)
            data["settings"][name]["expected_current"]["extra"] = "SECRET_SENTINEL"
            self.reject(data)
        data = copy.deepcopy(self.manifest)
        data["settings"]["clinic_ui_manager_appointments_company"]["intended"]["extra"] = "SECRET_SENTINEL"
        self.reject(data)

    def test_unknown_fields_at_all_levels(self):
        additions = [
            (), ("sit_components",), ("reference_18093",), ("reference_18093", "observed_versions"),
            ("reference_18093", "lineage"), ("role_mappings",), ("role_mappings", "REC"),
            ("supplemental_native_roles",), ("supplemental_native_roles", "PHA"),
            ("selectors",), ("selectors", "company"), ("settings",),
            ("settings", "clinic_ui_manager_appointments_company"),
        ]
        for path in additions:
            for forbidden in ("password", "secret", "patient", "business_records",
                              "sessions", "queues", "user_permissions", "policy"):
                with self.subTest(path=path, forbidden=forbidden):
                    data = copy.deepcopy(self.manifest)
                    node = data
                    for part in path:
                        node = node[part]
                    node[forbidden] = "SECRET_SENTINEL"
                    self.reject(data)

    def test_malformed_and_duplicate_json_are_safe(self):
        for text in ('{"secret":"SECRET_SENTINEL",', '{"x":"SECRET_SENTINEL","x":1}', '[]'):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "manifest.json"
                path.write_text(text)
                with self.assertRaises(ValueError) as error:
                    validate_manifest.load_validate(path)
                self.assertNotIn("SECRET_SENTINEL", str(error.exception))

    def test_cli_rejects_bad_input_without_echo(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            path.write_text('{"SECRET_SENTINEL":')
            result = subprocess.run(
                [sys.executable, "-B", str(ROOT / "validate_manifest.py"), "--check", str(path)],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("SECRET_SENTINEL", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()

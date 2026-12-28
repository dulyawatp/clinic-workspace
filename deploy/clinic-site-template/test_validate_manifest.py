import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import validate_manifest


ROOT = Path(__file__).resolve().parent
MEDICATION_CATALOG = {
    "PHA_ITEM_CREATOR": ("Clinic Pharmacy Item Creator", "Item", "create"),
    "PHA_ITEM_PRICE_CREATOR": ("Clinic Pharmacy Item Price Creator", "Item Price", "create"),
    "PHA_PRICE_LIST_READER": ("Clinic Pharmacy Price List Reader", "Price List", "read"),
    "PHA_MEDICATION_READER": ("Clinic Pharmacy Medication Reader", "Medication", "read"),
    "PHA_MEDICATION_CREATOR": ("Clinic Pharmacy Medication Creator", "Medication", "create"),
    "PHA_MEDICATION_WRITER": ("Clinic Pharmacy Medication Writer", "Medication", "write"),
    "PHA_MEDICATION_CLASS_READER": ("Clinic Pharmacy Medication Class Reader", "Medication Class", "read"),
    "PHA_DOSAGE_FORM_READER": ("Clinic Pharmacy Dosage Form Reader", "Dosage Form", "read"),
    "DOC_MEDICATION_READER": ("Clinic Doctor Medication Reader", "Medication", "read"),
    "DOC_ITEM_READER": ("Clinic Doctor Item Reader", "Item", "read"),
}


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

    def test_doctor_catalog_reads_belong_to_physician_on_deploy(self):
        key = "required_custom_docperms"
        self.assertEqual(self.manifest.get(key, {}).get("DOC"), {
            "role": "Physician",
            "doctypes": ["Medication", "Item", "UOM"], "permlevel": 0, "permissions": ["read"],
        })

    def test_validator_requires_exact_physician_catalog_grant(self):
        for field, value in (("role", "Clinic Doctor Item Reader"),
                             ("doctypes", ["Medication", "Item"]),
                             ("doctypes", ["Medication", "Item", "UOM", "Item Group"]),
                             ("permissions", ["read", "write"]), ("permlevel", 1)):
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.manifest)
                data["required_custom_docperms"]["DOC"][field] = value
                self.reject(data)

    def test_pharmacy_requires_both_native_roles(self):
        primary = "Stock Manager"
        additional = "Purchase Master Manager"
        required = "required_additional_native_roles"
        status = "observed_uat_assumption_only"
        pharmacy = {"native_role": primary, required: [additional, "Clinic Pharmacy Purchasing"], "status": status}
        data = copy.deepcopy(self.manifest)
        data["role_mappings"]["PHA"] = pharmacy
        validate_manifest.validate(data)
        self.assertEqual(self.manifest["role_mappings"]["PHA"], pharmacy)

    def test_stock_setup_defaults_are_independent_and_create_only(self):
        supplement = self.manifest.get("supplemental_native_roles")
        self.assertEqual(supplement, {
            "PHA": {"role": "Clinic Pharmacy Batch Creator", "doctype": "Batch",
                    "permission": "create", "desk_access": 0,
                    "purchasing": {"role": "Clinic Pharmacy Purchasing",
                                   "doctypes": ["Purchase Order", "Purchase Invoice", "Payment Entry"],
                                   "permissions": ["read", "create", "write", "submit"],
                                   "permlevel": 0, "desk_access": 0}},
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

    def test_pharmacy_purchasing_role_is_a_standard_supplemental_default(self):
        self.assertEqual(
            self.manifest["supplemental_native_roles"]["PHA"]["purchasing"],
            {"role": "Clinic Pharmacy Purchasing",
             "doctypes": ["Purchase Order", "Purchase Invoice", "Payment Entry"],
             "permissions": ["read", "create", "write", "submit"], "permlevel": 0,
             "desk_access": 0},
        )

    def test_accounting_setup_is_optional_and_cannot_post_or_grant_itself(self):
        key = "ACCOUNTING_SETUP"
        expected = {
            "role": "Clinic Accounting Setup", "desk_access": 0, "permlevel": 0,
            "permissions": {
                "Company": {"read": True},
                "Account": {"read": True, "create": True},
                "Mode of Payment": {"read": True, "write": True},
                "Bank": {"read": True, "create": True},
                "Bank Account": {"read": True, "create": True, "write": True},
            },
        }
        self.assertEqual(self.manifest["owner_assignment_catalog"].get(key), expected)
        self.assertNotIn(expected["role"], repr(self.manifest["role_mappings"]))
        for doctype, right in (("Payment Entry", "submit"), ("Account", "delete"),
                               ("Journal Entry", "create"), ("Bank Account", "share")):
            data = copy.deepcopy(self.manifest)
            rights = data["owner_assignment_catalog"][key]["permissions"]
            rights.setdefault(doctype, {})[right] = True
            self.reject(data)

    def test_assignment_catalog_has_exact_reviewed_supplemental_effects(self):
        catalog = self.manifest["owner_assignment_catalog"]
        self.assertEqual(set(catalog), {
            "CAS_ACCOUNT_SELECTOR", "CAS_CUSTOMER_SELECTOR", "CAS_ITEM_READER",
            "CAS_INVOICE_POSTER", "CAS_PAYMENT_POSTER",
            "PHA_ACCOUNT_READER", "PHA_BATCH_CREATOR", "PHA_BATCH_READER",
            "PHA_PAYMENT_METHOD_SELECTOR", "PHA_PURCHASING",
            "CLINICAL_MASTER_MAINTAINER", "ACCOUNTING_SETUP", "REC_PATIENT_READER", "REC_PATIENT_CREATOR",
            "REC_PATIENT_EDITOR",
            "PHA_ITEM_CREATOR", "PHA_ITEM_PRICE_CREATOR", "PHA_PRICE_LIST_READER",
            "PHA_MEDICATION_READER", "PHA_MEDICATION_CREATOR", "PHA_MEDICATION_WRITER",
            "PHA_MEDICATION_CLASS_READER", "PHA_DOSAGE_FORM_READER",
            "DOC_MEDICATION_READER", "DOC_ITEM_READER", "PHA_DISPENSING_LINK",
            "DOC_OWN_MEDICATION_SUBMITTER", "PHA_PICK_LIST_LINK", "CAS_OWN_PAYMENT_PRINTER",
        })
        self.assertEqual(len(catalog), 29)
        self.assertEqual(catalog["REC_PATIENT_CREATOR"], {
            "role": "Clinic Reception Patient Creator", "desk_access": 0,
            "permlevel": 0, "permissions": {"Patient": {"create": True}},
        })
        self.assertEqual(catalog["REC_PATIENT_EDITOR"], {
            "role": "Clinic Reception Patient Editor", "desk_access": 0,
            "permlevel": 0, "permissions": {"Patient": {"write": True}},
        })
        for key in catalog:
            data = copy.deepcopy(self.manifest)
            data["owner_assignment_catalog"][key]["permissions"] = {"System Settings": {"write": True}}
            self.reject(data)

    def test_own_medication_submitter_requires_one_exact_owner_scoped_grant(self):
        key = "DOC_OWN_MEDICATION_SUBMITTER"
        expected = {
            "role": "Clinic Doctor Own Medication Submitter", "desk_access": 0,
            "permlevel": 0, "if_owner": True,
            "permissions": {"Medication Request": {"read": True, "write": True, "submit": True}},
        }
        self.assertEqual(self.manifest["owner_assignment_catalog"].get(key), expected)
        for field, value in (
            ("desk_access", 1), ("permlevel", 1), ("if_owner", False), ("if_owner", 1),
            ("additional_permissions", []),
            ("permissions", {"Medication Request": {"submit": True}}),
            ("permissions", {"Medication Request": {"read": True, "write": True, "submit": 1}}),
            ("permissions", {"Medication Request": {"read": True, "write": True, "submit": True,
                                                    "cancel": True}}),
        ):
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.manifest)
                data["owner_assignment_catalog"][key][field] = value
                self.reject(data)

    def test_dispensing_link_accepts_only_two_exact_delivery_note_rows(self):
        key = "PHA_DISPENSING_LINK"
        expected = {
            "role": "Clinic Pharmacy Dispensing Link", "desk_access": 0,
            "permlevel": 0, "if_owner": True, "permissions": {"Delivery Note": {"read": True}},
            "additional_permissions": [
                {"doctype": "Delivery Note", "permlevel": 2, "if_owner": False,
                 "read": True, "write": True},
            ],
        }
        self.assertEqual(self.manifest["owner_assignment_catalog"].get(key), expected)
        for field, value in (
            ("if_owner", False),
            ("permissions", {"Delivery Note": {"read": True, "write": True}}),
            ("additional_permissions", []),
            ("additional_permissions", expected["additional_permissions"] * 2),
            *(("additional_permissions", [{**expected["additional_permissions"][0], prop: val}])
              for prop, val in (("permlevel", 1), ("if_owner", True), ("if_owner", 0),
                                ("read", 1), ("write", False), ("export", True),
                                ("doctype", "Delivery Note Item"))),
        ):
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.manifest)
                data["owner_assignment_catalog"][key][field] = value
                self.reject(data)

    def test_pick_list_link_accepts_only_two_exact_pick_list_rows(self):
        key = "PHA_PICK_LIST_LINK"
        expected = {
            "role": "Clinic Pharmacy Pick List Link", "desk_access": 0,
            "permlevel": 0, "if_owner": True, "permissions": {"Pick List": {"read": True}},
            "additional_permissions": [
                {"doctype": "Pick List", "permlevel": 2, "if_owner": False,
                 "read": True, "write": True},
            ],
        }
        self.assertEqual(self.manifest["owner_assignment_catalog"].get(key), expected)
        self.assertNotIn(key, self.manifest["settings"][
            "clinic_ui_owner_role_assignment_catalog"]["intended"]["keys"])
        for field, value in (
            ("desk_access", False), ("permlevel", 2), ("if_owner", False), ("if_owner", 1),
            ("permissions", {"Pick List": {"read": True, "write": True}}),
            ("additional_permissions", []),
            ("additional_permissions", expected["additional_permissions"] * 2),
            *(("additional_permissions", [{**expected["additional_permissions"][0], prop: val}])
              for prop, val in (("doctype", "Pick List Item"), ("permlevel", 0), ("if_owner", 0),
                                ("read", 1), ("write", False), ("export", True))),
        ):
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.manifest)
                data["owner_assignment_catalog"][key][field] = value
                self.reject(data)

    def test_own_payment_printer_requires_one_exact_opt_in_grant(self):
        key = "CAS_OWN_PAYMENT_PRINTER"
        setting = "clinic_ui_owner_role_assignment_catalog"
        expected = {
            "role": "Clinic Cashier Own Payment Printer", "desk_access": 0,
            "permlevel": 0, "if_owner": True,
            "permissions": {"Payment Entry": {"read": True, "print": True}},
        }
        catalog = self.manifest["owner_assignment_catalog"]
        self.assertEqual(catalog.get(key), expected)
        self.assertEqual(list(catalog)[-2:], ["PHA_PICK_LIST_LINK", key])
        self.assertNotIn(key, self.manifest["settings"][setting]["intended"]["keys"])
        validate_manifest.validate(self.manifest)

        rights = expected["permissions"]["Payment Entry"]
        for field, value in (
            ("role", "Clinic Cashier Payment Poster"),
            ("desk_access", 1), ("desk_access", False),
            ("permlevel", 1), ("permlevel", False),
            ("if_owner", False), ("if_owner", 1),
            ("additional_permissions", [
                {"doctype": "Payment Entry", "permlevel": 0, "if_owner": False, "print": True},
            ]),
            ("permissions", {"Payment Entry": {"read": True}}),
            ("permissions", {"Payment Entry": {"print": True}}),
            ("permissions", {"Payment Entry": {**rights, "print": 1}}),
            ("permissions", {"Payment Entry": rights, "Sales Invoice": {"print": True}}),
            *(("permissions", {"Payment Entry": {**rights, right: True}})
              for right in ("create", "write", "submit", "cancel", "export")),
        ):
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.manifest)
                data["owner_assignment_catalog"][key][field] = value
                self.reject(data)
        data = copy.deepcopy(self.manifest)
        del data["owner_assignment_catalog"][key]["if_owner"]
        self.reject(data)
        data = copy.deepcopy(self.manifest)
        data["settings"][setting]["intended"]["keys"].append(key)
        self.reject(data)

    def test_medication_catalog_entries_are_independent_single_right_grants(self):
        catalog = self.manifest["owner_assignment_catalog"]
        setting = "clinic_ui_owner_role_assignment_catalog"
        for key, (role, doctype, right) in MEDICATION_CATALOG.items():
            with self.subTest(key=key):
                self.assertEqual(catalog.get(key), {
                    "role": role, "desk_access": 0, "permlevel": 0,
                    "permissions": {doctype: {right: True}},
                })
                self.assertEqual(set(catalog[key]["permissions"]), {doctype})
                self.assertEqual(set(catalog[key]["permissions"][doctype]), {right})
                for section in ("role_mappings", "supplemental_native_roles"):
                    self.assertNotIn(role, repr(self.manifest[section]))
                self.assertNotIn(key, self.manifest["settings"][setting]["intended"]["keys"])
                for field, value in (
                    ("desk_access", 1), ("desk_access", False), ("permlevel", 1),
                    ("role", "SECRET_SENTINEL"),
                    ("permissions", {doctype: {right: False}}),
                    ("permissions", {doctype: {right: 1}}),
                    ("permissions", {doctype: {right: True, "share": True}}),
                ):
                    with self.subTest(field=field, value=value):
                        data = copy.deepcopy(self.manifest)
                        data["owner_assignment_catalog"][key][field] = value
                        self.reject(data)
                if doctype != "Item":
                    data = copy.deepcopy(self.manifest)
                    data["owner_assignment_catalog"][key]["permissions"] = {"Item": {right: True}}
                    self.reject(data)
                data = copy.deepcopy(self.manifest)
                del data["owner_assignment_catalog"][key]
                self.reject(data)
                data = copy.deepcopy(self.manifest)
                data["settings"][setting]["intended"]["keys"].append(key)
                self.reject(data)

    def test_batch_reader_catalog_entry_is_inventory_only_and_exact(self):
        key = "PHA_BATCH_READER"
        role = "Clinic Pharmacy Batch Reader"
        self.assertEqual(self.manifest["owner_assignment_catalog"][key], {
            "role": role, "desk_access": 0, "permlevel": 0, "permissions": {"Batch": {"read": True}},
        })
        for section in ("role_mappings", "supplemental_native_roles"):
            self.assertNotIn(role, repr(self.manifest[section]))
        for field, value in (("desk_access", False), ("permlevel", 1),
                             ("permissions", {"Batch": {"read": 1}}),
                             ("permissions", {"Batch": {"read": True, "write": True}})):
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.manifest)
                data["owner_assignment_catalog"][key][field] = value
                self.reject(data)

    def test_payment_selector_catalog_entry_is_inventory_only_and_exact(self):
        key = "PHA_PAYMENT_METHOD_SELECTOR"
        role = "Clinic Pharmacy Payment Method Selector"
        self.assertEqual(self.manifest["owner_assignment_catalog"].get(key), {
            "role": role, "desk_access": 0, "permlevel": 0,
            "permissions": {"Mode of Payment": {"select": True}},
        })
        for section in ("role_mappings", "supplemental_native_roles"):
            self.assertNotIn(role, repr(self.manifest[section]))
        self.assertNotIn(key, self.manifest["settings"][
            "clinic_ui_owner_role_assignment_catalog"]["intended"]["keys"])
        for permissions in ({"select": 1}, {"select": True, "read": True}):
            with self.subTest(permissions=permissions):
                data = copy.deepcopy(self.manifest)
                data["owner_assignment_catalog"][key]["permissions"] = {"Mode of Payment": permissions}
                self.reject(data)

    def test_account_reader_catalog_entry_is_inventory_only_and_read_only(self):
        key = "PHA_ACCOUNT_READER"
        role = "Clinic Pharmacy Account Reader"
        self.assertEqual(self.manifest["owner_assignment_catalog"].get(key), {
            "role": role, "desk_access": 0, "permlevel": 0,
            "permissions": {"Account": {"read": True}},
        })
        for section in ("role_mappings", "supplemental_native_roles"):
            self.assertNotIn(role, repr(self.manifest[section]))
        self.assertNotIn(key, self.manifest["settings"][
            "clinic_ui_owner_role_assignment_catalog"]["intended"]["keys"])
        for permissions in ({"read": 1}, {"read": True, "share": True}, {"select": True}):
            with self.subTest(permissions=permissions):
                data = copy.deepcopy(self.manifest)
                data["owner_assignment_catalog"][key]["permissions"] = {"Account": permissions}
                self.reject(data)

    def test_account_selector_catalog_entry_is_inventory_only_and_exact(self):
        key = "CAS_ACCOUNT_SELECTOR"
        role = "Clinic Cashier Account Selector"
        self.assertEqual(self.manifest["owner_assignment_catalog"].get(key), {
            "role": role, "desk_access": 0, "permlevel": 0,
            "permissions": {"Account": {"select": True}},
        })
        for section in ("role_mappings", "supplemental_native_roles"):
            self.assertNotIn(role, repr(self.manifest[section]))
        setting = "clinic_ui_owner_role_assignment_catalog"
        self.assertNotIn(key, self.manifest["settings"][setting]["intended"]["keys"])
        for field, value in (("desk_access", 1), ("permlevel", 1),
                             ("permissions", {"Account": {"select": 1}}),
                             ("permissions", {"Account": {"select": True, "read": True}})):
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.manifest)
                data["owner_assignment_catalog"][key][field] = value
                self.reject(data)
        data = copy.deepcopy(self.manifest)
        data["settings"][setting]["intended"]["keys"].append(key)
        self.reject(data)

    def test_customer_selector_catalog_entry_is_inventory_only_and_exact(self):
        key = "CAS_CUSTOMER_SELECTOR"
        role = "Clinic Cashier Customer Selector"
        self.assertEqual(self.manifest["owner_assignment_catalog"].get(key), {
            "role": role, "desk_access": 0, "permlevel": 0,
            "permissions": {"Customer": {"select": True}},
        })
        for section in ("role_mappings", "supplemental_native_roles"):
            self.assertNotIn(role, repr(self.manifest[section]))
        setting = "clinic_ui_owner_role_assignment_catalog"
        self.assertNotIn(key, self.manifest["settings"][setting]["intended"]["keys"])
        for field, value in (("desk_access", 1), ("permlevel", 1),
                             ("permissions", {"Customer": {"select": 1}}),
                             ("permissions", {"Customer": {"select": True, "read": True}})):
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.manifest)
                data["owner_assignment_catalog"][key][field] = value
                self.reject(data)
        data = copy.deepcopy(self.manifest)
        data["settings"][setting]["intended"]["keys"].append(key)
        self.reject(data)

    def test_item_reader_catalog_entry_is_inventory_only_and_exact(self):
        key = "CAS_ITEM_READER"
        role = "Clinic Cashier Item Reader"
        self.assertEqual(self.manifest["owner_assignment_catalog"].get(key), {
            "role": role, "desk_access": 0, "permlevel": 0,
            "permissions": {"Item": {"read": True}},
        })
        for section in ("role_mappings", "supplemental_native_roles"):
            self.assertNotIn(role, repr(self.manifest[section]))
        setting = "clinic_ui_owner_role_assignment_catalog"
        self.assertNotIn(key, self.manifest["settings"][setting]["intended"]["keys"])
        for field, value in (("desk_access", 1), ("permlevel", 1),
                             ("permissions", {"Item": {"read": 1}}),
                             ("permissions", {"Item": {"select": True}}),
                             ("permissions", {"Item": {"read": True, "write": True}})):
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.manifest)
                data["owner_assignment_catalog"][key][field] = value
                self.reject(data)
        data = copy.deepcopy(self.manifest)
        data["settings"][setting]["intended"]["keys"].append(key)
        self.reject(data)

    def test_cashier_posters_are_inventory_only_and_exact(self):
        setting = "clinic_ui_owner_role_assignment_catalog"
        for key, role, doctype in (
            ("CAS_INVOICE_POSTER", "Clinic Cashier Invoice Poster", "Sales Invoice"),
            ("CAS_PAYMENT_POSTER", "Clinic Cashier Payment Poster", "Payment Entry"),
        ):
            with self.subTest(key=key):
                self.assertEqual(self.manifest["owner_assignment_catalog"].get(key), {
                    "role": role, "desk_access": 0, "permlevel": 0,
                    "permissions": {doctype: {"read": True, "create": True, "write": True, "submit": True}},
                })
                for section in ("role_mappings", "supplemental_native_roles"):
                    self.assertNotIn(role, repr(self.manifest[section]))
                self.assertNotIn(key, self.manifest["settings"][setting]["intended"]["keys"])
                for field, value in (("desk_access", 1), ("permlevel", 1), (
                    "permissions", {doctype: {"read": True, "create": True, "write": True,
                                              "submit": True, "cancel": True}},
                ), ("permissions", {doctype: {"read": True, "create": True, "write": True}})):
                    data = copy.deepcopy(self.manifest)
                    data["owner_assignment_catalog"][key][field] = value
                    self.reject(data)
                data = copy.deepcopy(self.manifest)
                data["settings"][setting]["intended"]["keys"].append(key)
                self.reject(data)

    def test_assignment_site_wiring_is_explicit_site_bound_and_closed(self):
        settings = self.manifest["settings"]
        names = (
            "clinic_ui_owner_role_assignment_enabled",
            "clinic_ui_owner_role_assignment_site",
            "clinic_ui_owner_role_assignment_owner_user",
            "clinic_ui_owner_role_assignment_catalog",
        )
        for name in names:
            self.assertEqual(settings[name]["expected_current"], {"state": "absent"})
        self.assertEqual(settings[names[1]]["intended"],
                         {"source": "operator_supplied_site_identity", "required": True})
        self.assertEqual(settings[names[2]]["intended"],
                         {"source": "operator_supplied_named_owner", "required": True})
        for name in names:
            changed = copy.deepcopy(self.manifest)
            changed["settings"][name]["source"] = "implicit_default"
            self.reject(changed)
        self.assertIn(
            "Clinic Pharmacy Purchasing",
            self.manifest["role_mappings"]["PHA"]["required_additional_native_roles"],
        )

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
            "clinic_ui_owner_role_assignment_enabled": {
                "expected_current": {"state": "absent"},
                "intended": True,
                "source": "owner_assignment_review_gate",
            },
            "clinic_ui_owner_role_assignment_site": {
                "expected_current": {"state": "absent"},
                "intended": {"source": "operator_supplied_site_identity", "required": True},
                "source": "owner_assignment_review_gate",
            },
            "clinic_ui_owner_role_assignment_owner_user": {
                "expected_current": {"state": "absent"},
                "intended": {"source": "operator_supplied_named_owner", "required": True},
                "source": "owner_assignment_review_gate",
            },
            "clinic_ui_owner_role_assignment_catalog": {
                "expected_current": {"state": "absent"},
                "intended": {
                    "source": "owner_assignment_catalog",
                    "keys": ["CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"],
                },
                "source": "owner_assignment_review_gate",
            },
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

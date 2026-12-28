import unittest
import json
from types import SimpleNamespace
from unittest.mock import Mock
from pathlib import Path
from itertools import combinations

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.core import policy
from clinic_ui.runtime.frappe_gateway import Gateway


class NativeFrappeDict(dict):
    __getattr__ = dict.get


class NativeMeta:
    def __init__(self, fields):
        self.fields = {
            field: SimpleNamespace(permlevel=0, read_only=False)
            for field in fields
        }

    def get_field(self, field):
        return self.fields.get(field)

    def get_permlevel_access(self, permission, **kwargs):
        return {0}

    def get_masked_fields(self, **kwargs):
        return ()


class OwnerClinicRoleAssignmentTest(unittest.TestCase):
    creator = {
        "role": "Clinic Reception Patient Creator",
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Patient": {"create": True}},
    }
    pharmacy_batch = {
        "role": "Clinic Pharmacy Batch Creator",
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Batch": {"create": True}},
    }
    pharmacy_batch_reader = {
        "role": "Clinic Pharmacy Batch Reader",
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Batch": {"read": True}},
    }
    pharmacy_purchasing = {
        "role": "Clinic Pharmacy Purchasing",
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {
            doctype: {"read": True, "create": True, "write": True, "submit": True}
            for doctype in ("Purchase Order", "Purchase Invoice", "Payment Entry")
        },
    }

    def _pharmacy_catalog(self):
        return dict(
            assignment.release_catalog_definition(),
            REC_PATIENT_CREATOR=self.creator,
            PHA_BATCH_CREATOR=self.pharmacy_batch,
            PHA_PURCHASING=self.pharmacy_purchasing,
        )

    def setUp(self):
        self.site = {
            "CLINICAL_MASTER_MAINTAINER": {
                "role": "Clinic Clinical Master Maintainer", "desk_access": 0,
                "permissions": {
                    "Healthcare Practitioner": {"read", "write"},
                    "Lab Test Template": {"read", "create"},
                    "Item Price": {"read", "create"},
                    "Medical Department": {"read"},
                    "Price List": {"read"},
                },
            },
            "PHA_BATCH_CREATOR": {
                "role": "Clinic Pharmacy Batch Creator", "desk_access": 0,
                "permissions": {"Batch": {"create"}},
            },
            "REC_PATIENT_READER": {
                "role": "Clinic Reception Patient Reader", "desk_access": 0,
                "permissions": {"Patient": {"read"}},
            },
        }
        self.roles = {
            "Clinic Clinical Master Maintainer", "Clinic Pharmacy Batch Creator",
            "Clinic Reception Patient Reader",
        }
        self.effects = {name: dict(value, permlevel=0) for key, value in self.site.items()
                        for name in (value["role"],)}

    def test_reviewed_supplemental_catalog_resolves_exact_native_definitions(self):
        expected = {
            "CLINICAL_MASTER_MAINTAINER": ("Clinic Clinical Master Maintainer",),
            "PHA_BATCH_CREATOR": ("Clinic Pharmacy Batch Creator",),
            "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
        }
        self.assertEqual(assignment.resolved_catalog(self.site, self.roles, self.effects), expected)

    def test_manifest_catalog_matches_gateway_site_setting_contract(self):
        manifest = json.loads(Path("deploy/clinic-site-template/manifest.json").read_text())
        self.assertEqual(manifest["owner_assignment_catalog"], assignment.site_catalog_definition())
        self.assertEqual(manifest["owner_assignment_catalog"], assignment.release_catalog_definition(
            **self._PICK_LIST_FLAGS, include_own_payment_printer=True, include_accounting_setup=True,
            include_editor=True,
        ))
        dispensing_release = {
            key: manifest["owner_assignment_catalog"][key]
            for key in assignment.DISPENSING_RELEASE_KEYS
        }
        self.assertEqual(len(dispensing_release), 24)
        self.assertTrue(assignment.release_catalog_matches(json.loads(json.dumps(dispensing_release))))

    def test_optional_accounting_setup_does_not_reinterpret_previous_pins(self):
        old = assignment.release_catalog_definition(**self._PICK_LIST_FLAGS, include_own_payment_printer=True)
        self.assertEqual(len(old), 27)
        self.assertNotIn("ACCOUNTING_SETUP", old)
        self.assertTrue(assignment.release_catalog_matches(old))
        new = assignment.release_catalog_definition(
            **self._PICK_LIST_FLAGS, include_own_payment_printer=True, include_accounting_setup=True,
        )
        self.assertEqual(len(new), 28)
        self.assertEqual({k: v for k, v in assignment.site_catalog_definition().items()
                          if k != "REC_PATIENT_EDITOR"}, new)
        self.assertTrue(assignment.release_catalog_matches(new))
        self.assertEqual({k: v for k, v in new.items() if k != "ACCOUNTING_SETUP"}, old)
        self.assertFalse(assignment.release_catalog_matches({"ACCOUNTING_SETUP": new["ACCOUNTING_SETUP"]}))
        new["ACCOUNTING_SETUP"]["permissions"]["Payment Entry"] = {"submit": True}
        self.assertFalse(assignment.release_catalog_matches(new))
        for flags in ({"include_accounting_setup": True},
                      {**self._PICK_LIST_FLAGS, "include_own_payment_printer": True, "include_accounting_setup": 1}):
            with self.assertRaises(ValueError):
                assignment.release_catalog_definition(**flags)

    def test_manifest_has_exact_25_key_own_medication_submitter_release(self):
        catalog = json.loads(Path("deploy/clinic-site-template/manifest.json").read_text())["owner_assignment_catalog"]
        prior = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
            include_customer_selector=True, include_item_reader=True, include_account_selector=True,
            include_cashier_posting=True, include_medication_catalog=True, include_dispensing_link=True,
        )
        keys = set(prior) | {"DOC_OWN_MEDICATION_SUBMITTER"}
        self.assertTrue(keys <= set(catalog))
        release = {key: catalog[key] for key in keys}
        self.assertEqual(len(release), 25)
        self.assertTrue(assignment.release_catalog_matches(release))

    def test_pick_list_link_release_adds_only_one_exact_trailing_grant(self):
        flags = {
            "include_creator": True, "include_pharmacy": True, "include_batch_reader": True,
            "include_payment_method_selector": True, "include_account_reader": True,
            "include_customer_selector": True, "include_item_reader": True,
            "include_account_selector": True, "include_cashier_posting": True,
            "include_medication_catalog": True, "include_dispensing_link": True,
            "include_own_medication_submitter": True,
        }
        prior = assignment.release_catalog_definition(**flags)
        catalog = assignment.release_catalog_definition(**flags, include_pick_list_link=True)
        key = "PHA_PICK_LIST_LINK"
        expected = {
            "role": "Clinic Pharmacy Pick List Link", "desk_access": 0,
            "permlevel": 0, "if_owner": True, "permissions": {"Pick List": {"read": True}},
            "additional_permissions": [{
                "doctype": "Pick List", "permlevel": 2, "if_owner": False, "read": True, "write": True,
            }],
        }
        assert len(catalog) == 26
        self.assertEqual(len(prior), 25)
        self.assertEqual(list(catalog), [*prior, key])
        self.assertEqual(catalog, prior | {key: expected})
        self.assertTrue(assignment.release_catalog_matches(catalog))
        self.assertTrue(assignment.release_catalog_matches(prior))
        self.assertFalse(assignment.release_catalog_matches(
            catalog | {key: dict(expected, if_owner=1)},
        ))
        self.assertFalse(assignment.release_catalog_matches(
            catalog | {key: dict(expected, additional_permissions=[
                dict(expected["additional_permissions"][0], write=1),
            ])},
        ))

    def test_pick_list_link_release_requires_all_earlier_opt_ins(self):
        flags = {
            "include_creator": True, "include_pharmacy": True, "include_batch_reader": True,
            "include_payment_method_selector": True, "include_account_reader": True,
            "include_customer_selector": True, "include_item_reader": True,
            "include_account_selector": True, "include_cashier_posting": True,
            "include_medication_catalog": True, "include_dispensing_link": True,
            "include_own_medication_submitter": True, "include_pick_list_link": True,
        }
        for flag in flags.keys() - {"include_pick_list_link"}:
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                assignment.release_catalog_definition(**(flags | {flag: False}))
        with self.assertRaisesRegex(
            ValueError, "^Pick List Link release requires the Own Medication Submitter release$",
        ):
            assignment.release_catalog_definition(**(flags | {"include_own_medication_submitter": False}))
        for value in (1, 0, "true", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                assignment.release_catalog_definition(**(flags | {"include_pick_list_link": value}))

    def test_pick_list_link_release_rejects_truthy_non_boolean_dependencies_only_on_opt_in(self):
        prior_flags = {
            "include_creator": True, "include_pharmacy": True, "include_batch_reader": True,
            "include_payment_method_selector": True, "include_account_reader": True,
            "include_customer_selector": True, "include_item_reader": True,
            "include_account_selector": True, "include_cashier_posting": True,
            "include_medication_catalog": True, "include_dispensing_link": True,
            "include_own_medication_submitter": True,
        }
        prior = assignment.release_catalog_definition(**prior_flags)
        for flag in prior_flags:
            for value in ("false", 1):
                with self.subTest(flag=flag, value=value):
                    malformed = prior_flags | {flag: value}
                    self.assertEqual(assignment.release_catalog_definition(**malformed), prior)
                    with self.assertRaises(ValueError):
                        assignment.release_catalog_definition(**malformed, include_pick_list_link=True)

    def test_pick_list_link_native_effect_refuses_drifted_rows(self):
        key = "PHA_PICK_LIST_LINK"
        role = "Clinic Pharmacy Pick List Link"
        rights = set(assignment.KNOWN_PERMISSION_FLAGS)
        owner = dict(self._native_target_row(role, "Pick List", ("read",)), if_owner=1)
        link = dict(self._native_target_row(role, "Pick List", ("read", "write")), permlevel=2)

        def matches(*rows):
            normalized = [
                assignment.normalize_native_permission_row(role, row, rights) for row in rows
            ]
            return None not in normalized and assignment.reviewed_native_permissions_match(key, normalized)

        self.assertTrue(matches(owner, link))
        self.assertFalse(matches(owner))
        self.assertFalse(matches(owner, link, link))
        for drift in (
            dict(link, parent="Pick List Item"),
            dict(link, write=0),
            dict(link, write=1.0),
            dict(link, create=1),
            dict(link, if_owner=1),
            dict(link, permlevel=1),
        ):
            with self.subTest(drift=drift):
                self.assertFalse(matches(owner, drift))
        self.assertFalse(matches(dict(owner, if_owner=0), link))

    def test_pick_list_link_cannot_establish_workspace_access(self):
        role = "Clinic Pharmacy Pick List Link"
        self.assertTrue(policy.is_supplemental_only_role(role))
        view = policy.SessionView("session", "pharmacy@example.test", "Pharmacy", True, (role,))
        self.assertIsNone(policy.resolve_role(view, {"PHA": (role,)}))

    _PICK_LIST_FLAGS = {
        "include_creator": True, "include_pharmacy": True, "include_batch_reader": True,
        "include_payment_method_selector": True, "include_account_reader": True,
        "include_customer_selector": True, "include_item_reader": True,
        "include_account_selector": True, "include_cashier_posting": True,
        "include_medication_catalog": True, "include_dispensing_link": True,
        "include_own_medication_submitter": True, "include_pick_list_link": True,
    }
    _PRINTER_KEY = "CAS_OWN_PAYMENT_PRINTER"
    _PRINTER_ROLE = "Clinic Cashier Own Payment Printer"

    def test_own_payment_printer_release_adds_exact_trailing_grant(self):
        prior = assignment.release_catalog_definition(**self._PICK_LIST_FLAGS)
        catalog = assignment.release_catalog_definition(
            **self._PICK_LIST_FLAGS, include_own_payment_printer=True,
        )
        key = self._PRINTER_KEY
        expected = {
            "role": self._PRINTER_ROLE, "desk_access": 0, "permlevel": 0, "if_owner": True,
            "permissions": {"Payment Entry": {"read": True, "print": True}},
        }
        self.assertEqual(len(prior), 26)
        self.assertEqual(list(catalog), [*prior, key])
        self.assertEqual(catalog, prior | {key: expected})
        self.assertTrue(assignment.release_catalog_matches(catalog))
        self.assertTrue(assignment.release_catalog_matches(prior))
        for drift in (
            dict(expected, desk_access=1), dict(expected, permlevel=1),
            dict(expected, if_owner=False), dict(expected, if_owner=1),
            dict(expected, permissions={"Payment Entry": {"read": True, "print": 1}}),
            dict(expected, permissions={"Payment Entry": {"read": True, "print": True, "email": True}}),
        ):
            with self.subTest(drift=drift):
                self.assertFalse(assignment.release_catalog_matches(catalog | {key: drift}))

    def test_own_payment_printer_release_requires_pick_list_opt_in_and_boolean_flag(self):
        for value in (False, 1, 0, "true", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                assignment.release_catalog_definition(
                    **(self._PICK_LIST_FLAGS | {"include_pick_list_link": value}),
                    include_own_payment_printer=True,
                )
        for value in (1, 0, "true", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                assignment.release_catalog_definition(
                    **self._PICK_LIST_FLAGS, include_own_payment_printer=value,
                )

    def test_own_payment_printer_native_effect_refuses_drifted_rows(self):
        role = self._PRINTER_ROLE
        rights = set(assignment.KNOWN_PERMISSION_FLAGS)
        row = dict(self._native_target_row(role, "Payment Entry", ("read", "print")), if_owner=1)

        def matches(*rows):
            normalized = [
                assignment.normalize_native_permission_row(role, value, rights) for value in rows
            ]
            return None not in normalized and assignment.reviewed_native_permissions_match(
                self._PRINTER_KEY, normalized,
            )

        self.assertTrue(matches(row))
        self.assertFalse(matches(row, row))
        for drift in (
            dict(row, parent="Sales Invoice"), dict(row, if_owner=0), dict(row, permlevel=2),
            dict(row, read=0), dict(row, print=0), dict(row, print=1.0), dict(row, write=1),
            dict(row, email=1), dict(row, share=1), dict(row, mask=1),
        ):
            with self.subTest(drift=drift):
                self.assertFalse(matches(drift))
        ordinary_role = "Clinic Cashier Payment Poster"
        self.assertIsNone(assignment.normalize_native_permission_row(
            ordinary_role, dict(row, role=ordinary_role), rights,
        ))

    def test_own_payment_printer_only_offered_to_cashier_with_existing_poster(self):
        prior = assignment.release_catalog_definition(**self._PICK_LIST_FLAGS)
        catalog = assignment.release_catalog_definition(
            **self._PICK_LIST_FLAGS, include_own_payment_printer=True,
        )
        cashier = "Clinic Cashier"
        poster = "Clinic Cashier Payment Poster"
        printer = self._PRINTER_ROLE
        key = self._PRINTER_KEY
        eligible = assignment.assignment_allowed_keys
        prior_cashier_keys = eligible((cashier, poster), prior)
        self.assertEqual(eligible((cashier, poster), catalog), prior_cashier_keys | {key})
        self.assertEqual(eligible((cashier, poster, printer), catalog), prior_cashier_keys | {key})
        self.assertEqual(eligible((cashier,), catalog), eligible((cashier,), prior))
        self.assertIn("CAS_PAYMENT_POSTER", eligible((cashier,), catalog))
        for roles in ((cashier, printer), (poster,), (printer,), (cashier, poster.lower()),
                      ("Stock Manager", printer)):
            with self.subTest(roles=roles):
                self.assertEqual(eligible(roles, catalog), frozenset())
        for roles in (("Stock Manager",), ("Physician",), ("Healthcare Administrator",)):
            with self.subTest(roles=roles):
                self.assertEqual(eligible(roles, catalog), eligible(roles, prior))

    def test_combined_workspaces_offer_only_their_own_supplements(self):
        catalog = assignment.release_catalog_definition(
            **self._PICK_LIST_FLAGS, include_own_payment_printer=True,
        )
        eligible = assignment.assignment_allowed_keys
        pha = ["Stock Manager", *(catalog[key]["role"] for key in assignment.PHARMACY_PICK_LIST_LINK_SUPPLEMENT_KEYS)]
        cashier = ["Clinic Cashier"]
        rec = ["Healthcare Administrator"]
        for groups in ((pha, cashier), (rec, pha, cashier), (["Physician"], pha), (rec, cashier)):
            roles = sum(groups, [])
            expected = frozenset().union(*(eligible(group, catalog) for group in groups))
            self.assertEqual(eligible(roles, catalog), expected)
            self.assertNotIn(self._PRINTER_KEY, expected)
            for extra in ("System Manager", "Administrator", "stock manager", roles[0], self._PRINTER_ROLE):
                self.assertFalse(eligible([*roles, extra], catalog))
        self.assertIn(self._PRINTER_KEY, eligible(pha + cashier + ["Clinic Cashier Payment Poster"], catalog))

    def test_combined_supplements_check_each_native_mapping(self):
        gateway = Gateway.__new__(Gateway)
        mapping = {"CAS": ["Clinic Cashier"], "PHA": ["Stock Manager"]}
        gateway.setting = lambda key: mapping
        keys = assignment.CASHIER_POSTING_SUPPLEMENT_KEYS | assignment.PHARMACY_PICK_LIST_LINK_SUPPLEMENT_KEYS
        self.assertTrue(gateway._owner_assignment_target_mapped(keys, mapping))
        for workspace in mapping:
            self.assertFalse(gateway._owner_assignment_target_mapped(keys, {**mapping, workspace: ["Other"]}))

    def test_own_payment_printer_cannot_establish_workspace_access(self):
        role = self._PRINTER_ROLE
        self.assertTrue(policy.is_supplemental_only_role(role))
        view = policy.SessionView("session", "cashier@example.test", "Cashier", True, (role,))
        self.assertIsNone(policy.resolve_role(view, {"CAS": (role,)}))

    def test_full_catalog_is_preserved_but_only_two_assignment_keys_are_verified(self):
        expected = {
            "CLINICAL_MASTER_MAINTAINER",
            "REC_PATIENT_READER",
        }
        self.assertTrue(expected.issubset(assignment.REVIEWED_CATALOG))
        self.assertEqual(assignment.OWNER_ASSIGNMENT_VERIFIED_KEYS, expected)
        self.assertEqual(
            set(assignment.site_catalog_definition()),
            {key for key, definition in assignment.REVIEWED_CATALOG.items()
             if definition is not None},
        )

    def test_release_catalog_opts_in_to_create_only_without_changing_legacy_keys(self):
        legacy = assignment.release_catalog_definition()
        self.assertEqual(set(legacy), {"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"})
        self.assertEqual(
            assignment.release_catalog_definition(include_creator=True),
            dict(legacy, REC_PATIENT_CREATOR=self.creator),
        )

    def test_reception_editor_is_an_exact_separate_catalog_opt_in(self):
        key = "REC_PATIENT_EDITOR"
        role = "Clinic Reception Patient Editor"
        flags = dict(self._PICK_LIST_FLAGS, include_own_payment_printer=True, include_accounting_setup=True)
        base = assignment.release_catalog_definition(**flags)
        editor = assignment.release_catalog_definition(**flags, include_editor=True)
        self.assertEqual(editor, dict(base, REC_PATIENT_EDITOR={
            "role": role, "desk_access": 0, "permlevel": 0,
            "permissions": {"Patient": {"write": True}},
        }))
        self.assertTrue(assignment.release_catalog_matches(editor))
        self.assertFalse(assignment.release_catalog_matches(dict(editor, REC_PATIENT_EDITOR={
            **editor[key], "permissions": {"Patient": {"read": True, "write": True}},
        })))
        self.assertTrue(policy.is_supplemental_only_role(role))
        view = policy.SessionView("session", "rec@example.test", "Reception", True, (role,))
        self.assertIsNone(policy.resolve_role(view, {"REC": (role,)}))
        allowed = assignment.assignment_allowed_keys
        reception = "Healthcare Administrator"
        self.assertEqual(allowed((reception,), editor), allowed((reception,), base) | {key})
        self.assertEqual(allowed((reception, role, self.creator["role"]), editor),
                         allowed((reception,), editor))
        self.assertFalse(allowed((reception, role), base))
        for roles in ((role,), ("Physician", role), (reception, role.lower()),
                      ("Stock Manager", role), (reception, role, "System Manager")):
            with self.subTest(roles=roles):
                self.assertFalse(allowed(roles, editor))
        pharmacy = assignment.release_catalog_definition(include_creator=True, include_pharmacy=True)
        expanded = dict(pharmacy, REC_PATIENT_EDITOR=editor[key])
        self.assertFalse(assignment.release_catalog_matches(expanded))
        self.assertNotIn(key, allowed((reception,), expanded))
        with self.assertRaises(ValueError):
            assignment.release_catalog_definition(include_creator=True, include_editor=True)
        for roles in (("Stock Manager",), ("Clinic Cashier",), ("Physician",)):
            self.assertEqual(allowed(roles, editor), allowed(roles, base))

    def test_exact_catalog_match_accepts_legacy_and_reception_releases(self):
        legacy = assignment.release_catalog_definition()
        reception = dict(legacy, REC_PATIENT_CREATOR=self.creator)
        self.assertTrue(assignment.release_catalog_matches(legacy))
        self.assertTrue(assignment.release_catalog_matches(reception))
        for catalog in (
            {"REC_PATIENT_READER": legacy["REC_PATIENT_READER"]},
            dict(reception, REC={}),
            dict(legacy, REC_PATIENT_CREATOR=dict(self.creator, desk_access=False)),
            dict(legacy, REC_PATIENT_CREATOR=dict(self.creator, permlevel=False)),
            dict(legacy, REC_PATIENT_CREATOR=dict(self.creator, role="Patient Creator")),
            dict(legacy, REC_PATIENT_CREATOR=dict(
                self.creator, permissions={"Patient": {"create": 1}},
            )),
            dict(legacy, REC_PATIENT_CREATOR=dict(
                self.creator, permissions={"Patient": {"create": True, "read": False}},
            )),
        ):
            with self.subTest(catalog=catalog):
                self.assertFalse(assignment.release_catalog_matches(catalog))

    def test_pharmacy_release_opts_in_to_both_exact_definitions(self):
        pharmacy = self._pharmacy_catalog()
        self.assertTrue(assignment.release_catalog_matches(pharmacy))
        self.assertEqual(
            assignment.release_catalog_definition(include_creator=True, include_pharmacy=True),
            pharmacy,
        )
        legacy = frozenset({"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"})
        reception = legacy | {"REC_PATIENT_CREATOR"}
        supplements = frozenset({"PHA_BATCH_CREATOR", "PHA_PURCHASING"})
        self.assertEqual(assignment.PHARMACY_SUPPLEMENT_KEYS, supplements)
        self.assertEqual(assignment.PHARMACY_RELEASE_KEYS, reception | supplements)
        reader_supplements = supplements | {"PHA_BATCH_READER"}
        self.assertEqual(assignment.PHARMACY_READER_SUPPLEMENT_KEYS, reader_supplements)
        self.assertEqual(assignment.PHARMACY_READER_RELEASE_KEYS, reception | reader_supplements)
        old_releases = (
            legacy, reception, reception | supplements, reception | reader_supplements,
            reception | reader_supplements | {"PHA_PAYMENT_METHOD_SELECTOR"},
            reception | reader_supplements | {"PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER"},
            reception | reader_supplements | {"PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER",
                                              "CAS_CUSTOMER_SELECTOR"},
            reception | reader_supplements | {"PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER",
                                              "CAS_CUSTOMER_SELECTOR", "CAS_ITEM_READER"},
            reception | reader_supplements | {"PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER",
                                              "CAS_CUSTOMER_SELECTOR", "CAS_ITEM_READER", "CAS_ACCOUNT_SELECTOR"},
            reception | reader_supplements | {"PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER",
                                              "CAS_CUSTOMER_SELECTOR", "CAS_ITEM_READER", "CAS_ACCOUNT_SELECTOR",
                                              "CAS_INVOICE_POSTER", "CAS_PAYMENT_POSTER"},
            reception | reader_supplements | {"PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER",
                                              "CAS_CUSTOMER_SELECTOR", "CAS_ITEM_READER", "CAS_ACCOUNT_SELECTOR",
                                              "CAS_INVOICE_POSTER", "CAS_PAYMENT_POSTER"}
            | set(self._MEDICATION_DEFINITIONS),
            assignment.MEDICATION_RELEASE_KEYS | {"PHA_DISPENSING_LINK"},
            assignment.DISPENSING_RELEASE_KEYS | {"DOC_OWN_MEDICATION_SUBMITTER"},
            assignment.OWN_MEDICATION_SUBMITTER_RELEASE_KEYS | {"PHA_PICK_LIST_LINK"},
            assignment.PICK_LIST_LINK_RELEASE_KEYS | {"CAS_OWN_PAYMENT_PRINTER"},
            assignment.OWN_PAYMENT_PRINTER_RELEASE_KEYS | {"ACCOUNTING_SETUP"},
        )
        self.assertEqual(assignment.RELEASE_KEY_SETS, old_releases + (
            old_releases[-1] | {"REC_PATIENT_EDITOR"},
        ))
        with self.assertRaises(ValueError):
            assignment.release_catalog_definition(include_pharmacy=True)

    def test_pharmacy_release_rejects_partial_and_drifted_definitions(self):
        pharmacy = self._pharmacy_catalog()
        for catalog in (
            {key: value for key, value in pharmacy.items() if key != "REC_PATIENT_CREATOR"},
            {key: value for key, value in pharmacy.items() if key != "PHA_BATCH_CREATOR"},
            {key: value for key, value in pharmacy.items() if key != "PHA_PURCHASING"},
            dict(pharmacy, PHA={}),
            dict(pharmacy, PHA_BATCH_CREATOR=dict(self.pharmacy_batch, desk_access=False)),
            dict(pharmacy, PHA_BATCH_CREATOR=dict(self.pharmacy_batch, role="Stock Manager")),
            dict(pharmacy, PHA_BATCH_CREATOR=dict(
                self.pharmacy_batch, permissions={"Batch": {"create": 1}},
            )),
            dict(pharmacy, PHA_PURCHASING=dict(self.pharmacy_purchasing, permlevel=False)),
            dict(pharmacy, PHA_PURCHASING=dict(
                self.pharmacy_purchasing,
                permissions=dict(self.pharmacy_purchasing["permissions"], **{
                    "Payment Entry": {"read": True, "create": True, "write": True, "submit": False},
                }),
            )),
        ):
            with self.subTest(catalog=catalog):
                self.assertFalse(assignment.release_catalog_matches(catalog))

    def test_batch_reader_release_requires_both_earlier_opt_ins(self):
        for flags in (
            {},
            {"include_creator": True},
            {"include_pharmacy": True},
        ):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                assignment.release_catalog_definition(include_batch_reader=True, **flags)

    def test_exact_batch_reader_release_accepts_only_read_at_level_zero(self):
        catalog = dict(self._pharmacy_catalog(), PHA_BATCH_READER=self.pharmacy_batch_reader)
        self.assertTrue(assignment.release_catalog_matches(catalog))
        self.assertEqual(assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
        ), catalog)
        for key, value in (
            ("role", "Stock Manager"),
            ("desk_access", False),
            ("desk_access", 1),
            ("permlevel", 1),
            ("permissions", {"Batch": {"read": 1}}),
            ("permissions", {"Batch": {"read": True, "create": False}}),
            ("permissions", {"Batch": {"read": True, "create": True}}),
            ("permissions", {"Item": {"read": True}}),
        ):
            with self.subTest(key=key, value=value):
                self.assertFalse(assignment.release_catalog_matches(dict(
                    catalog, PHA_BATCH_READER=dict(self.pharmacy_batch_reader, **{key: value}),
                )))
        for other_key in self._pharmacy_catalog():
            with self.subTest(missing=other_key):
                self.assertFalse(assignment.release_catalog_matches({
                    key: value for key, value in catalog.items() if key != other_key
                }))

    def test_batch_reader_targets_require_six_and_exact_pharmacy_roles(self):
        pharmacy = self._pharmacy_catalog()
        catalog = dict(pharmacy, PHA_BATCH_READER=self.pharmacy_batch_reader)
        reader = self.pharmacy_batch_reader["role"]
        batch = self.pharmacy_batch["role"]
        purchasing = self.pharmacy_purchasing["role"]
        pharmacy_keys = frozenset({"PHA_BATCH_READER", "PHA_BATCH_CREATOR", "PHA_PURCHASING"})
        for supplements in ((), (reader,), (batch,), (purchasing,), (reader, batch),
                            (reader, purchasing), (batch, purchasing), (reader, batch, purchasing)):
            with self.subTest(supplements=supplements):
                self.assertEqual(
                    assignment.assignment_allowed_keys(("Stock Manager", *supplements), catalog),
                    pharmacy_keys,
                )
        for roles in (
            (reader,),
            ("Physician", reader),
            ("Healthcare Administrator", reader),
            ("Stock Manager", reader.lower()),
            ("Stock Manager", reader, reader),
            ("Stock Manager", reader, self.creator["role"]),
        ):
            with self.subTest(roles=roles):
                self.assertEqual(assignment.assignment_allowed_keys(roles, catalog), frozenset())
        for roles in (("Stock Manager", reader), (reader,), (reader.lower(),)):
            with self.subTest(roles=roles):
                self.assertEqual(assignment.assignment_allowed_keys(roles, pharmacy), frozenset())
        self.assertEqual(
            assignment.assignment_allowed_keys(("Healthcare Administrator",), catalog),
            frozenset({"REC_PATIENT_READER", "REC_PATIENT_CREATOR"}),
        )
        self.assertEqual(
            assignment.assignment_allowed_keys(("Physician",), catalog),
            frozenset({"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"}),
        )

    def test_batch_reader_role_cannot_establish_a_workspace_role(self):
        reader = self.pharmacy_batch_reader["role"]
        self.assertTrue(policy.is_supplemental_only_role(f" {reader.lower()} "))
        self.assertEqual(policy.PHARMACY_BATCH_READER_ROLE, reader)
        view = policy.SessionView("session", "pharmacy@example.test", "Pharmacy", True, (reader,))
        self.assertIsNone(policy.resolve_role(view, {"PHA": (reader,)}))

    def test_payment_method_selector_requires_complete_opt_in(self):
        for flags in (
            {},
            {"include_creator": True, "include_pharmacy": True},
            {"include_creator": True, "include_batch_reader": True},
            {"include_pharmacy": True, "include_batch_reader": True},
        ):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                assignment.release_catalog_definition(include_payment_method_selector=True, **flags)

    def test_exact_payment_method_selector_release_is_select_only(self):
        reader_release = dict(self._pharmacy_catalog(), PHA_BATCH_READER=self.pharmacy_batch_reader)
        selector = {
            "role": "Clinic Pharmacy Payment Method Selector", "desk_access": 0, "permlevel": 0,
            "permissions": {"Mode of Payment": {"select": True}},
        }
        key = "PHA_PAYMENT_METHOD_SELECTOR"
        catalog = dict(reader_release, **{key: selector})
        self.assertTrue(assignment.release_catalog_matches(catalog))
        self.assertEqual(assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True,
        ), catalog)
        for field, value in (
            ("role", "Stock Manager"),
            ("desk_access", 1),
            ("permlevel", 1),
            ("permissions", {"Mode of Payment": {"select": 1}}),
            ("permissions", {"Mode of Payment": {"select": True, "read": True}}),
            ("permissions", {"Mode of Payment": {"read": True}}),
        ):
            with self.subTest(field=field, value=value):
                self.assertFalse(assignment.release_catalog_matches(dict(
                    catalog, **{key: dict(selector, **{field: value})},
                )))
        for other_key in reader_release:
            with self.subTest(missing=other_key):
                self.assertFalse(assignment.release_catalog_matches({
                    k: definition for k, definition in catalog.items() if k != other_key
                }))

    def test_payment_method_selector_is_pharmacy_supplement_only(self):
        reader_release = dict(self._pharmacy_catalog(), PHA_BATCH_READER=self.pharmacy_batch_reader)
        selector = "Clinic Pharmacy Payment Method Selector"
        catalog = dict(reader_release, PHA_PAYMENT_METHOD_SELECTOR={
            "role": selector, "desk_access": 0, "permlevel": 0,
            "permissions": {"Mode of Payment": {"select": True}},
        })
        supplements = (
            self.pharmacy_batch["role"], self.pharmacy_purchasing["role"],
            self.pharmacy_batch_reader["role"], selector,
        )
        for length in range(len(supplements) + 1):
            for roles in combinations(supplements, length):
                with self.subTest(roles=roles):
                    self.assertEqual(
                        assignment.assignment_allowed_keys(("Stock Manager", *roles), catalog),
                        {"PHA_BATCH_CREATOR", "PHA_PURCHASING", "PHA_BATCH_READER", "PHA_PAYMENT_METHOD_SELECTOR"},
                    )
        for roles in ((selector,), ("Physician", selector), ("Stock Manager", selector.lower()),
                      ("Stock Manager", selector, selector), ("Stock Manager", selector, "Reception")):
            with self.subTest(roles=roles):
                self.assertEqual(assignment.assignment_allowed_keys(roles, catalog), frozenset())
        self.assertEqual(
            assignment.assignment_allowed_keys(("Stock Manager", selector), reader_release), frozenset(),
        )
        self.assertTrue(policy.is_supplemental_only_role(f" {selector.lower()} "))
        view = policy.SessionView("session", "pharmacy@example.test", "Pharmacy", True, (selector,))
        self.assertIsNone(policy.resolve_role(view, {"PHA": (selector,)}))

    def test_account_reader_requires_all_prior_release_flags(self):
        flags = dict(include_creator=True, include_pharmacy=True, include_batch_reader=True,
                     include_payment_method_selector=True)
        for flag in flags:
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                assignment.release_catalog_definition(include_account_reader=True, **dict(flags, **{flag: False}))

    def test_account_reader_release_is_exact_and_preserves_target_families(self):
        flags = dict(include_creator=True, include_pharmacy=True, include_batch_reader=True,
                     include_payment_method_selector=True)
        prior = assignment.release_catalog_definition(**flags)
        key, role = "PHA_ACCOUNT_READER", "Clinic Pharmacy Account Reader"
        reader = {"role": role, "desk_access": 0, "permlevel": 0,
                  "permissions": {"Account": {"read": True}}}
        catalog = dict(prior, **{key: reader})
        self.assertTrue(assignment.release_catalog_matches(catalog))
        self.assertEqual(assignment.release_catalog_definition(include_account_reader=True, **flags), catalog)
        for field, value in (
            ("desk_access", 1),
            ("permlevel", 1),
            ("permissions", {"Account": {"read": 1}}),
            ("permissions", {"Account": {"select": True}}),
            ("permissions", {"Account": {"read": True, "write": True}}),
        ):
            with self.subTest(field=field):
                self.assertFalse(assignment.release_catalog_matches(dict(
                    catalog, **{key: dict(reader, **{field: value})},
                )))
        for other in prior:
            with self.subTest(missing=other):
                self.assertFalse(assignment.release_catalog_matches({
                    k: definition for k, definition in catalog.items() if k != other
                }))
        pharmacy = {"PHA_BATCH_CREATOR", "PHA_PURCHASING", "PHA_BATCH_READER", "PHA_PAYMENT_METHOD_SELECTOR", key}
        all_supplements = tuple(catalog[k]["role"] for k in sorted(pharmacy))
        for roles in (("Stock Manager",), ("Stock Manager", role), ("Stock Manager", *all_supplements)):
            with self.subTest(roles=roles):
                self.assertEqual(assignment.assignment_allowed_keys(roles, catalog), pharmacy)
        for roles in ((role,), ("Physician", role), ("Stock Manager", role.lower()), ("Stock Manager", role, role)):
            with self.subTest(roles=roles):
                self.assertEqual(assignment.assignment_allowed_keys(roles, catalog), frozenset())
        self.assertEqual(assignment.assignment_allowed_keys(("Stock Manager", role), prior), frozenset())
        for roles in (("Physician",), ("Healthcare Administrator",)):
            self.assertEqual(assignment.assignment_allowed_keys(roles, catalog),
                             assignment.assignment_allowed_keys(roles, prior))
        self.assertTrue(policy.is_supplemental_only_role(role.lower()))
        view = policy.SessionView("session", "pharmacy@example.test", "Pharmacy", True, (role,))
        self.assertIsNone(policy.resolve_role(view, {"PHA": (role,)}))

    def test_customer_selector_release_requires_all_prior_opt_ins(self):
        flags = dict(include_creator=True, include_pharmacy=True, include_batch_reader=True,
                     include_payment_method_selector=True, include_account_reader=True)
        for flag in flags:
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, "Account Reader"):
                assignment.release_catalog_definition(include_customer_selector=True, **dict(flags, **{flag: False}))

    def test_customer_selector_release_is_exact_customer_select_only(self):
        flags = dict(include_creator=True, include_pharmacy=True, include_batch_reader=True,
                     include_payment_method_selector=True, include_account_reader=True)
        prior = assignment.release_catalog_definition(**flags)
        key = "CAS_CUSTOMER_SELECTOR"
        selector = {"role": "Clinic Cashier Customer Selector", "desk_access": 0, "permlevel": 0,
                    "permissions": {"Customer": {"select": True}}}
        catalog = dict(prior, **{key: selector})
        self.assertEqual(assignment.release_catalog_definition(include_customer_selector=True, **flags), catalog)
        self.assertEqual(assignment.CASHIER_SELECTOR_RELEASE_KEYS, set(catalog))
        self.assertTrue(assignment.release_catalog_matches(catalog))
        self.assertTrue(assignment.release_catalog_matches(prior))
        for field, value in (
            ("role", selector["role"].lower()),
            ("desk_access", 1),
            ("permlevel", 1),
            ("permissions", {"Customer": {"select": 1}}),
            ("permissions", {"Customer": {"read": True, "select": True}}),
            ("permissions", {"Supplier": {"select": True}}),
        ):
            with self.subTest(field=field, value=value):
                self.assertFalse(assignment.release_catalog_matches(dict(
                    catalog, **{key: dict(selector, **{field: value})},
                )))
        for other in prior:
            with self.subTest(missing=other):
                self.assertFalse(assignment.release_catalog_matches({
                    k: definition for k, definition in catalog.items() if k != other
                }))

    def test_customer_selector_release_follows_cashier_membership(self):
        prior = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
        )
        cashier, selector = "Clinic Cashier", "Clinic Cashier Customer Selector"
        key = "CAS_CUSTOMER_SELECTOR"
        catalog = dict(prior, **{key: {
            "role": selector, "desk_access": 0, "permlevel": 0,
            "permissions": {"Customer": {"select": True}},
        }})
        pharmacy = {"PHA_BATCH_CREATOR", "PHA_PURCHASING", "PHA_BATCH_READER",
                    "PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER"}
        all_supplements = tuple(prior[k]["role"] for k in sorted(pharmacy))
        for release in (catalog, {k: (definition["role"],) for k, definition in catalog.items()}):
            for roles, expected in (
                ((cashier,), {key}),
                ((selector, cashier), {key}),
                (("Stock Manager",), pharmacy),
                (("Stock Manager", *all_supplements), pharmacy),
                (("Physician",), {"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"}),
                (("Healthcare Administrator",), {"REC_PATIENT_READER", "REC_PATIENT_CREATOR"}),
                ((selector,), set()),
                ((cashier.lower(),), set()),
                ((cashier, selector.lower()), set()),
                ((cashier, selector, selector), set()),
                ((cashier, cashier), set()),
                ((cashier, "Physician"), set()),
                ((cashier, "Owner"), set()),
                ((cashier, "Stock Manager"), pharmacy | {key}),
                (("Stock Manager", selector), set()),
                (("Healthcare Administrator", selector), set()),
            ):
                with self.subTest(roles=roles):
                    self.assertEqual(assignment.assignment_allowed_keys(roles, release), expected)
        self.assertEqual(assignment.assignment_allowed_keys((cashier,), prior),
                         {"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"})
        self.assertEqual(assignment.assignment_allowed_keys((cashier, selector), prior), set())

    def test_customer_selector_cannot_establish_a_workspace_role(self):
        role = "Clinic Cashier Customer Selector"
        self.assertTrue(policy.is_supplemental_only_role(f" {role.lower()} "))
        view = policy.SessionView("session", "cashier@example.test", "Cashier", True, (role,))
        self.assertIsNone(policy.resolve_role(view, {"CAS": (role,)}))

    def test_cashier_item_reader_release_is_exact_and_requires_customer_selector(self):
        flags = dict(include_creator=True, include_pharmacy=True, include_batch_reader=True,
                     include_payment_method_selector=True, include_account_reader=True)
        with self.assertRaisesRegex(ValueError, "Customer Selector"):
            assignment.release_catalog_definition(include_item_reader=True, **flags)
        prior = assignment.release_catalog_definition(include_customer_selector=True, **flags)
        key = "CAS_ITEM_READER"
        reader = {"role": "Clinic Cashier Item Reader", "desk_access": 0, "permlevel": 0,
                  "permissions": {"Item": {"read": True}}}
        catalog = dict(prior, **{key: reader})
        self.assertEqual(
            assignment.release_catalog_definition(include_customer_selector=True, include_item_reader=True, **flags),
            catalog,
        )
        self.assertEqual(assignment.CASHIER_ITEM_READER_RELEASE_KEYS, set(catalog))
        self.assertEqual(assignment.CASHIER_ITEM_READER_SUPPLEMENT_KEYS, {"CAS_CUSTOMER_SELECTOR", key})
        self.assertEqual(assignment.CASHIER_SUPPLEMENT_KEY_SETS,
                         ({"CAS_CUSTOMER_SELECTOR"}, {"CAS_CUSTOMER_SELECTOR", key},
                          {"CAS_CUSTOMER_SELECTOR", key, "CAS_ACCOUNT_SELECTOR"},
                          {"CAS_CUSTOMER_SELECTOR", key, "CAS_ACCOUNT_SELECTOR",
                           "CAS_INVOICE_POSTER", "CAS_PAYMENT_POSTER"},
                          {"CAS_CUSTOMER_SELECTOR", key, "CAS_ACCOUNT_SELECTOR",
                           "CAS_INVOICE_POSTER", "CAS_PAYMENT_POSTER", self._PRINTER_KEY}))
        self.assertTrue(assignment.release_catalog_matches(catalog))
        self.assertTrue(assignment.release_catalog_matches(prior))
        for other in prior:
            with self.subTest(missing=other):
                self.assertFalse(assignment.release_catalog_matches({
                    k: definition for k, definition in catalog.items() if k != other
                }))
        for field, value in (
            ("desk_access", 1), ("permlevel", 1),
            ("permissions", {"Item": {"read": 1}}),
            ("permissions", {"Item": {"read": True, "select": True}}),
            ("permissions", {"Item Group": {"read": True}}),
        ):
            with self.subTest(field=field, value=value):
                self.assertFalse(assignment.release_catalog_matches(dict(
                    catalog, **{key: dict(reader, **{field: value})},
                )))

    def test_cashier_item_reader_targets_allow_each_supplement_independently(self):
        prior = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True, include_customer_selector=True,
        )
        cashier, selector, reader = "Clinic Cashier", "Clinic Cashier Customer Selector", "Clinic Cashier Item Reader"
        catalog = dict(prior, CAS_ITEM_READER={
            "role": reader, "desk_access": 0, "permlevel": 0, "permissions": {"Item": {"read": True}},
        })
        both = {"CAS_CUSTOMER_SELECTOR", "CAS_ITEM_READER"}
        pharmacy = {"PHA_BATCH_CREATOR", "PHA_PURCHASING", "PHA_BATCH_READER",
                    "PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER"}
        all_pharmacy = tuple(prior[key]["role"] for key in sorted(pharmacy))
        for release in (catalog, {k: (definition["role"],) for k, definition in catalog.items()}):
            for roles, expected in (
                ((cashier,), both),
                ((cashier, reader), both),
                ((selector, cashier), both),
                ((reader, cashier, selector), both),
                (("Stock Manager", *all_pharmacy), pharmacy),
                (("Healthcare Administrator",), {"REC_PATIENT_READER", "REC_PATIENT_CREATOR"}),
                (("Physician",), {"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"}),
                ((reader,), set()),
                ((selector, reader), set()),
                ((cashier.lower(), reader), set()),
                ((cashier, reader.lower()), set()),
                ((cashier, reader, reader), set()),
                ((cashier, reader, "Stock Manager"), pharmacy | both),
                (("Stock Manager", reader), set()),
            ):
                with self.subTest(roles=roles):
                    self.assertEqual(assignment.assignment_allowed_keys(roles, release), expected)
        self.assertEqual(assignment.assignment_allowed_keys((cashier, selector), prior), {"CAS_CUSTOMER_SELECTOR"})
        self.assertEqual(assignment.assignment_allowed_keys((cashier, reader), prior), set())

    def test_cashier_item_reader_cannot_establish_a_workspace_role(self):
        role = "Clinic Cashier Item Reader"
        self.assertTrue(policy.is_supplemental_only_role(f" {role.lower()} "))
        view = policy.SessionView("session", "cashier@example.test", "Cashier", True, (role,))
        self.assertIsNone(policy.resolve_role(view, {"CAS": (role,)}))

    def test_cashier_account_selector_release_is_exact_and_requires_item_reader(self):
        flags = dict(include_creator=True, include_pharmacy=True, include_batch_reader=True,
                     include_payment_method_selector=True, include_account_reader=True,
                     include_customer_selector=True)
        with self.assertRaisesRegex(ValueError, "Item Reader"):
            assignment.release_catalog_definition(include_account_selector=True, **flags)
        prior = assignment.release_catalog_definition(include_item_reader=True, **flags)
        key = "CAS_ACCOUNT_SELECTOR"
        selector = {"role": "Clinic Cashier Account Selector", "desk_access": 0, "permlevel": 0,
                    "permissions": {"Account": {"select": True}}}
        catalog = dict(prior, **{key: selector})
        self.assertEqual(assignment.release_catalog_definition(
            include_item_reader=True, include_account_selector=True, **flags,
        ), catalog)
        self.assertEqual(assignment.CASHIER_ACCOUNT_SELECTOR_RELEASE_KEYS, set(catalog))
        self.assertEqual(assignment.CASHIER_ACCOUNT_SELECTOR_SUPPLEMENT_KEYS,
                         {"CAS_CUSTOMER_SELECTOR", "CAS_ITEM_READER", key})
        self.assertTrue(assignment.release_catalog_matches(catalog))
        self.assertTrue(assignment.release_catalog_matches(prior))
        for other in prior:
            with self.subTest(missing=other):
                self.assertFalse(assignment.release_catalog_matches({
                    k: definition for k, definition in catalog.items() if k != other
                }))
        for field, value in (
            ("desk_access", 1), ("permlevel", 1),
            ("permissions", {"Account": {"select": 1}}),
            ("permissions", {"Account": {"read": True, "select": True}}),
            ("permissions", {"Customer": {"select": True}}),
        ):
            with self.subTest(field=field, value=value):
                self.assertFalse(assignment.release_catalog_matches(dict(
                    catalog, **{key: dict(selector, **{field: value})},
                )))

    def test_cashier_account_selector_targets_allow_each_supplement_independently(self):
        prior = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
            include_customer_selector=True, include_item_reader=True,
        )
        cashier, account = "Clinic Cashier", "Clinic Cashier Account Selector"
        catalog = dict(prior, CAS_ACCOUNT_SELECTOR={
            "role": account, "desk_access": 0, "permlevel": 0, "permissions": {"Account": {"select": True}},
        })
        prior_cashier = {"CAS_CUSTOMER_SELECTOR", "CAS_ITEM_READER"}
        all_cashier = prior_cashier | {"CAS_ACCOUNT_SELECTOR"}
        roles = ("Clinic Cashier Customer Selector", "Clinic Cashier Item Reader", account)
        pharmacy = {"PHA_BATCH_CREATOR", "PHA_PURCHASING", "PHA_BATCH_READER",
                    "PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER"}
        all_pharmacy = tuple(prior[key]["role"] for key in sorted(pharmacy))
        for release in (catalog, {k: (definition["role"],) for k, definition in catalog.items()}):
            for length in range(len(roles) + 1):
                for supplements in combinations(roles, length):
                    with self.subTest(supplements=supplements):
                        self.assertEqual(assignment.assignment_allowed_keys((cashier, *supplements), release),
                                         all_cashier)
            for target, expected in (
                (("Stock Manager", *all_pharmacy), pharmacy),
                (("Healthcare Administrator",), {"REC_PATIENT_READER", "REC_PATIENT_CREATOR"}),
                (("Physician",), {"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"}),
                ((account,), set()),
                ((cashier.lower(), account), set()),
                ((cashier, account.lower()), set()),
                ((cashier, account, account), set()),
                ((cashier, account, "Stock Manager"), pharmacy | all_cashier),
                (("Stock Manager", account), set()),
            ):
                with self.subTest(target=target):
                    self.assertEqual(assignment.assignment_allowed_keys(target, release), expected)
        self.assertEqual(assignment.assignment_allowed_keys((cashier, account), prior), set())
        self.assertEqual(assignment.assignment_allowed_keys((cashier,), prior), prior_cashier)

    def test_cashier_account_selector_cannot_establish_a_workspace_role(self):
        role = "Clinic Cashier Account Selector"
        self.assertTrue(policy.is_supplemental_only_role(f" {role.lower()} "))
        view = policy.SessionView("session", "cashier@example.test", "Cashier", True, (role,))
        self.assertIsNone(policy.resolve_role(view, {"CAS": (role,)}))

    def _cashier_posting_catalogs(self):
        flags = dict(include_creator=True, include_pharmacy=True, include_batch_reader=True,
                     include_payment_method_selector=True, include_account_reader=True,
                     include_customer_selector=True, include_item_reader=True)
        prior = assignment.release_catalog_definition(include_account_selector=True, **flags)
        rights = {"read": True, "create": True, "write": True, "submit": True}
        catalog = dict(prior, CAS_INVOICE_POSTER={
            "role": "Clinic Cashier Invoice Poster", "desk_access": 0, "permlevel": 0,
            "permissions": {"Sales Invoice": rights},
        }, CAS_PAYMENT_POSTER={
            "role": "Clinic Cashier Payment Poster", "desk_access": 0, "permlevel": 0,
            "permissions": {"Payment Entry": rights},
        })
        return flags, prior, catalog

    def test_cashier_posting_release_requires_account_selector_and_both_exact_grants(self):
        flags, prior, catalog = self._cashier_posting_catalogs()
        with self.assertRaisesRegex(ValueError, "Account Selector"):
            assignment.release_catalog_definition(include_cashier_posting=True, **flags)
        self.assertEqual(assignment.release_catalog_definition(
            include_account_selector=True, include_cashier_posting=True, **flags,
        ), catalog)
        self.assertEqual(assignment.CASHIER_POSTING_RELEASE_KEYS, set(catalog))
        self.assertTrue(assignment.release_catalog_matches(catalog))
        self.assertTrue(assignment.release_catalog_matches(prior))
        for key in catalog:
            with self.subTest(missing=key):
                self.assertFalse(assignment.release_catalog_matches({
                    k: definition for k, definition in catalog.items() if k != key
                }))
        for key, parent in (("CAS_INVOICE_POSTER", "Sales Invoice"), ("CAS_PAYMENT_POSTER", "Payment Entry")):
            definition = catalog[key]
            rights = definition["permissions"][parent]
            for drift in (
                {"desk_access": 1}, {"permlevel": 1},
                {"permissions": {parent: dict(rights, select=True)}},
                {"permissions": {parent: dict(rights, submit=False)}},
                {"permissions": {parent: dict(rights, create=1)}},
                {"permissions": {"Sales Order": rights}},
            ):
                with self.subTest(key=key, drift=drift):
                    self.assertFalse(assignment.release_catalog_matches(
                        dict(catalog, **{key: dict(definition, **drift)}),
                    ))

    def test_cashier_posting_targets_allow_each_supplement_independently(self):
        _, prior, catalog = self._cashier_posting_catalogs()
        cashier = "Clinic Cashier"
        invoice, payment = "Clinic Cashier Invoice Poster", "Clinic Cashier Payment Poster"
        prior_cashier = {"CAS_CUSTOMER_SELECTOR", "CAS_ITEM_READER", "CAS_ACCOUNT_SELECTOR"}
        all_cashier = prior_cashier | {"CAS_INVOICE_POSTER", "CAS_PAYMENT_POSTER"}
        roles = ("Clinic Cashier Customer Selector", "Clinic Cashier Item Reader",
                 "Clinic Cashier Account Selector", invoice, payment)
        pharmacy = {"PHA_BATCH_CREATOR", "PHA_PURCHASING", "PHA_BATCH_READER",
                    "PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER"}
        pharmacy_roles = tuple(prior[key]["role"] for key in sorted(pharmacy))
        for release in (catalog, {key: (definition["role"],) for key, definition in catalog.items()}):
            for length in range(len(roles) + 1):
                for supplements in combinations(roles, length):
                    with self.subTest(supplements=supplements):
                        self.assertEqual(assignment.assignment_allowed_keys((cashier, *supplements), release),
                                         all_cashier)
            for target, expected in (
                (("Stock Manager", *pharmacy_roles), pharmacy),
                (("Healthcare Administrator",), {"REC_PATIENT_READER", "REC_PATIENT_CREATOR"}),
                ((invoice, payment), set()),
                ((cashier.lower(), invoice), set()),
                ((cashier, payment.lower()), set()),
                ((cashier, invoice, invoice), set()),
                ((cashier, invoice, "Stock Manager"), pharmacy | all_cashier),
                (("Stock Manager", payment), set()),
            ):
                with self.subTest(target=target):
                    self.assertEqual(assignment.assignment_allowed_keys(target, release), expected)
        self.assertEqual(assignment.assignment_allowed_keys((cashier,), prior), prior_cashier)
        for poster in (invoice, payment):
            self.assertEqual(assignment.assignment_allowed_keys((cashier, poster), prior), set())

    def test_cashier_posting_roles_cannot_establish_workspace_access(self):
        for role in ("Clinic Cashier Invoice Poster", "Clinic Cashier Payment Poster"):
            with self.subTest(role=role):
                self.assertTrue(policy.is_supplemental_only_role(f" {role.lower()} "))
                view = policy.SessionView("session", "cashier@example.test", "Cashier", True, (role,))
                self.assertIsNone(policy.resolve_role(view, {"CAS": (role,)}))

    _MEDICATION_DEFINITIONS = {
        "PHA_ITEM_CREATOR": ("Clinic Pharmacy Item Creator", "Item", "create"),
        "PHA_ITEM_PRICE_CREATOR": ("Clinic Pharmacy Item Price Creator", "Item Price", "create"),
        "PHA_PRICE_LIST_READER": ("Clinic Pharmacy Price List Reader", "Price List", "read"),
        "PHA_MEDICATION_READER": ("Clinic Pharmacy Medication Reader", "Medication", "read"),
        "PHA_MEDICATION_CREATOR": ("Clinic Pharmacy Medication Creator", "Medication", "create"),
        "PHA_MEDICATION_WRITER": ("Clinic Pharmacy Medication Writer", "Medication", "write"),
        "PHA_MEDICATION_CLASS_READER": (
            "Clinic Pharmacy Medication Class Reader", "Medication Class", "read",
        ),
        "PHA_DOSAGE_FORM_READER": (
            "Clinic Pharmacy Dosage Form Reader", "Dosage Form", "read",
        ),
        "DOC_MEDICATION_READER": ("Clinic Doctor Medication Reader", "Medication", "read"),
        "DOC_ITEM_READER": ("Clinic Doctor Item Reader", "Item", "read"),
    }

    def _medication_definitions(self):
        return {
            key: {"role": role, "desk_access": 0, "permlevel": 0,
                  "permissions": {doctype: {right: True}}}
            for key, (role, doctype, right) in self._MEDICATION_DEFINITIONS.items()
        }

    def _cashier_posting_flags(self):
        return dict(include_creator=True, include_pharmacy=True, include_batch_reader=True,
                    include_payment_method_selector=True, include_account_reader=True,
                    include_customer_selector=True, include_item_reader=True,
                    include_account_selector=True, include_cashier_posting=True)

    def _medication_catalog(self):
        prior = assignment.release_catalog_definition(**self._cashier_posting_flags())
        return dict(prior, **self._medication_definitions())

    def test_medication_catalog_release_requires_cashier_posting_and_exact_23_keys(self):
        flags = self._cashier_posting_flags()
        prior = assignment.release_catalog_definition(**flags)
        catalog = self._medication_catalog()
        with self.assertRaisesRegex(ValueError, "Cashier Posting"):
            assignment.release_catalog_definition(include_medication_catalog=True)
        self.assertEqual(
            assignment.release_catalog_definition(include_medication_catalog=True, **flags),
            catalog,
        )
        self.assertEqual(len(catalog), 23)
        self.assertEqual(assignment.MEDICATION_RELEASE_KEYS, set(catalog))
        self.assertEqual(assignment.MEDICATION_SUPPLEMENT_KEYS,
                         set(self._MEDICATION_DEFINITIONS))
        self.assertEqual(assignment.DOCTOR_MEDICATION_SUPPLEMENT_KEYS,
                         {"DOC_MEDICATION_READER", "DOC_ITEM_READER"})
        self.assertTrue(assignment.release_catalog_matches(catalog))
        self.assertTrue(assignment.release_catalog_matches(prior))
        self.assertEqual(assignment.release_catalog_definition(**flags), prior)
        self.assertEqual(
            assignment.release_catalog_definition(),
            {key: assignment.site_catalog_definition()[key]
             for key in ("CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER")},
        )
        for key in catalog:
            with self.subTest(missing=key):
                self.assertFalse(assignment.release_catalog_matches({
                    name: definition for name, definition in catalog.items() if name != key
                }))
        for key, (role, doctype, right) in self._MEDICATION_DEFINITIONS.items():
            definition = catalog[key]
            other = "read" if right != "read" else "write"
            for drift in (
                {"desk_access": 1}, {"permlevel": 1}, {"role": role + " "},
                {"permissions": {doctype: {right: False}}},
                {"permissions": {doctype: {right: True, other: True}}},
                {"permissions": {doctype: {right: 1}}},
                {"permissions": {"Patient": {right: True}}},
            ):
                with self.subTest(key=key, drift=drift):
                    self.assertFalse(assignment.release_catalog_matches(
                        dict(catalog, **{key: dict(definition, **drift)}),
                    ))

    def test_medication_catalog_targets_allow_each_supplement_independently(self):
        catalog = self._medication_catalog()
        resolved = {key: (definition["role"],) for key, definition in catalog.items()}
        physician = "Physician"
        doctor_roles = tuple(
            catalog[key]["role"] for key in sorted(assignment.DOCTOR_MEDICATION_SUPPLEMENT_KEYS)
        )
        doctor_keys = set(assignment.DOCTOR_MEDICATION_SUPPLEMENT_KEYS)
        pharmacy_keys = set(assignment.PHARMACY_MEDICATION_SUPPLEMENT_KEYS)
        pharmacy_roles = tuple(catalog[key]["role"] for key in sorted(pharmacy_keys))
        for release in (catalog, resolved):
            for length in range(len(doctor_roles) + 1):
                for supplements in combinations(doctor_roles, length):
                    with self.subTest(target=(physician, *supplements)):
                        self.assertEqual(
                            assignment.assignment_allowed_keys((physician, *supplements), release),
                            doctor_keys,
                        )
            self.assertEqual(
                assignment.assignment_allowed_keys(("Stock Manager", *pharmacy_roles), release),
                pharmacy_keys,
            )
            self.assertEqual(
                assignment.assignment_allowed_keys((physician, doctor_roles[0], "Stock Manager"), release),
                doctor_keys | pharmacy_keys,
            )
            for target in (
                (doctor_roles[0],),
                ("physician",),
                (physician, doctor_roles[0], doctor_roles[0]),
                (physician, doctor_roles[0], doctor_roles[1].lower()),
                (physician, doctor_roles[0], catalog["PHA_MEDICATION_CREATOR"]["role"]),
                (physician, doctor_roles[0], "Reception"),
                ("Stock Manager", doctor_roles[0]),
                ("Stock Manager", doctor_roles[0], "Clinic Pharmacy Medication Reader"),
                ("Stock Manager", catalog["PHA_MEDICATION_CREATOR"]["role"],
                 catalog["DOC_ITEM_READER"]["role"]),
                ("Stock Manager", "Pharmacist"),
                ("Stock Manager", "Stock Manager"),
                (catalog["PHA_MEDICATION_CREATOR"]["role"],),
                ("Clinic Pharmacy Purchasing", catalog["DOC_ITEM_READER"]["role"]),
            ):
                with self.subTest(target=target):
                    self.assertEqual(assignment.assignment_allowed_keys(target, release), set())
        legacy = assignment.release_catalog_definition(**self._cashier_posting_flags())
        self.assertEqual(
            assignment.assignment_allowed_keys(("Physician",), legacy),
            {"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"},
        )
        self.assertEqual(
            assignment.assignment_allowed_keys(("Physician", doctor_roles[0]), legacy),
            {"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"},
        )

    def test_medication_catalog_roles_are_supplemental_only(self):
        for definition in self._medication_definitions().values():
            role = definition["role"]
            with self.subTest(role=role):
                self.assertTrue(policy.is_supplemental_only_role(role))
                self.assertTrue(policy.is_supplemental_only_role(f" {role.lower()} "))
                view = policy.SessionView("session", "staff@example.test", "Staff", True, (role,))
                self.assertIsNone(policy.resolve_role(view, {"PHA": (role,), "DOC": (role,)}))

    def test_medication_catalog_grants_no_practitioner_or_user_permission_rights(self):
        catalog = self._medication_catalog()
        for key in assignment.MEDICATION_SUPPLEMENT_KEYS:
            _, doctype, right = self._MEDICATION_DEFINITIONS[key]
            with self.subTest(key=key):
                self.assertEqual(catalog[key]["permissions"], {doctype: {right: True}})
                self.assertNotIn(doctype, {
                    "Healthcare Practitioner", "User Permission", "Patient",
                    "Patient Appointment", "Patient Encounter", "Clinical Procedure",
                    "Sales Invoice", "Payment Entry", "User", "Role", "Has Role",
                })
                self.assertFalse({right}.intersection(assignment.FORBIDDEN_RIGHTS))

    def test_exact_pharmacy_release_combines_rec_and_pha_choices(self):
        pharmacy = self._pharmacy_catalog()
        resolved = {key: (definition["role"],) for key, definition in pharmacy.items()}
        batch = self.pharmacy_batch["role"]
        purchasing = self.pharmacy_purchasing["role"]
        for catalog in (pharmacy, resolved):
            for roles, expected in (
                (("Stock Manager",), {"PHA_BATCH_CREATOR", "PHA_PURCHASING"}),
                (("Stock Manager", batch), {"PHA_BATCH_CREATOR", "PHA_PURCHASING"}),
                (("Stock Manager", purchasing), {"PHA_BATCH_CREATOR", "PHA_PURCHASING"}),
                (("Stock Manager", batch, purchasing), {"PHA_BATCH_CREATOR", "PHA_PURCHASING"}),
                (("Healthcare Administrator",), {"REC_PATIENT_READER", "REC_PATIENT_CREATOR"}),
                (("Healthcare Administrator", self.creator["role"]),
                 {"REC_PATIENT_READER", "REC_PATIENT_CREATOR"}),
                (("Physician",), {"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"}),
                (("stock manager",), set()),
                (("Stock Manager ",), set()),
                (("Stock Manager", "stock manager"), set()),
                (("Stock Manager", "Stock Manager"), set()),
                (("Stock Manager", batch, batch), set()),
                (("Stock Manager", purchasing.lower()), set()),
                (("Stock Manager", "Physician"), set()),
                (("Stock Manager", self.creator["role"]), set()),
                (("Healthcare Administrator", "Stock Manager"),
                 {"REC_PATIENT_READER", "REC_PATIENT_CREATOR", "PHA_BATCH_CREATOR", "PHA_PURCHASING"}),
                (("Healthcare Administrator", batch), set()),
                ((batch,), set()),
                (("Physician", purchasing.lower()), set()),
            ):
                with self.subTest(roles=roles):
                    self.assertEqual(assignment.assignment_allowed_keys(roles, catalog), expected)

    def test_legacy_and_reception_releases_keep_stock_manager_semantics(self):
        legacy = assignment.release_catalog_definition()
        for catalog in (legacy, dict(legacy, REC_PATIENT_CREATOR=self.creator)):
            for roles in (("Stock Manager",), ("Stock Manager", self.pharmacy_batch["role"])):
                with self.subTest(roles=roles):
                    self.assertEqual(
                        assignment.assignment_allowed_keys(roles, catalog),
                        frozenset({"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"}),
                    )

    def test_pharmacy_purchasing_is_supplemental_only(self):
        for role in ("Clinic Pharmacy Purchasing", " clinic pharmacy purchasing "):
            with self.subTest(role=role):
                self.assertTrue(policy.is_supplemental_only_role(role))
        self.assertFalse(policy.is_supplemental_only_role("Stock Manager"))

    def test_pharmacy_purchasing_cannot_establish_a_workspace_role(self):
        purchasing = self.pharmacy_purchasing["role"]
        view = policy.SessionView("session", "pharmacy@example.test", "Pharmacy", True, (purchasing,))
        self.assertIsNone(policy.resolve_role(view, {"PHA": (purchasing,)}))

    def test_catalog_resolves_creator_only_with_exact_native_create_effect(self):
        role = self.creator["role"]
        site = {"REC_PATIENT_CREATOR": self.creator}
        effect = dict(self.creator, permissions={"Patient": {"create"}})
        self.assertEqual(
            assignment.resolved_catalog(site, {role}, {role: effect}),
            {"REC_PATIENT_CREATOR": (role,)},
        )
        effect["permissions"]["Patient"].add("read")
        self.assertEqual(assignment.resolved_catalog(site, {role}, {role: effect}), {})

    def test_healthcare_administrator_only_gets_supplements_in_exact_opt_in(self):
        legacy = assignment.release_catalog_definition()
        reception = dict(legacy, REC_PATIENT_CREATOR=self.creator)
        resolved = {key: (definition["role"],) for key, definition in reception.items()}
        expected = frozenset({"REC_PATIENT_READER", "REC_PATIENT_CREATOR"})
        for supplements in (
            (),
            ("Clinic Reception Patient Reader",),
            ("Clinic Reception Patient Creator",),
            ("Clinic Reception Patient Reader", "Clinic Reception Patient Creator"),
        ):
            roles = ("Healthcare Administrator", *supplements)
            with self.subTest(roles=roles):
                self.assertFalse(assignment.target_eligible("owner", "reception", roles))
                for catalog in (reception, resolved):
                    self.assertEqual(assignment.assignment_allowed_keys(roles, catalog), expected)
                for catalog in (legacy, set(reception), dict(reception, REC=()),
                                {key: resolved[key] for key in expected}):
                    self.assertEqual(assignment.assignment_allowed_keys(roles, catalog), frozenset())

    def test_role_policy_rejects_ha_aliases_and_unrelated_roles_on_ha(self):
        reception = dict(assignment.release_catalog_definition(), REC_PATIENT_CREATOR=self.creator)
        for roles in (
            ("healthcare administrator",),
            ("Healthcare Administrator ",),
            ("Healthcare Administrator", "Healthcare Administrator"),
            ("Healthcare Administrator", "healthcare administrator"),
            ("Healthcare Administrator", "Physician"),
            ("Healthcare Administrator", "clinic reception patient reader"),
            ("Healthcare Administrator", "Clinic Reception Patient CreatoR"),
            ("Healthcare Administrator", "System Manager"),
            ("Healthcare Administrator", None),
            ("System Manager",),
        ):
            with self.subTest(roles=roles):
                self.assertEqual(assignment.assignment_allowed_keys(roles, reception), frozenset())

    def test_ordinary_role_policy_keeps_legacy_keys_intersected_with_catalog(self):
        legacy = assignment.release_catalog_definition()
        roles = ("Physician",)
        for catalog in (legacy, dict(legacy, REC_PATIENT_CREATOR=self.creator)):
            self.assertEqual(
                assignment.assignment_allowed_keys(roles, catalog),
                frozenset({"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"}),
            )
        self.assertEqual(
            assignment.assignment_allowed_keys(roles, {
                "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
                "REC_PATIENT_CREATOR": ("Clinic Reception Patient Creator",),
            }),
            frozenset({"REC_PATIENT_READER"}),
        )

    def test_native_effect_builder_captures_all_known_flags_and_rejects_unknown_flags(self):
        native_dict = NativeFrappeDict({"role": "Clinic Reception Patient Reader"})
        self.assertTrue(hasattr(native_dict, "as_dict"))
        self.assertIsNone(native_dict.as_dict)
        self.assertEqual(
            assignment.native_permission_mapping(native_dict),
            {"role": "Clinic Reception Patient Reader"},
        )
        effects = assignment.effective_role_definition("Clinic Reception Patient Reader", [
            {"role": "Clinic Reception Patient Reader", "parent": "Patient",
             "permlevel": 0, "if_owner": False, "read": True, "write": False,
             "cancel": False, "amend": False, "report": False, "print": False,
             "email": False, "import": False, "export": False, "share": False,
             "submit": False, "delete": False, "create": False,
             "set_user_permissions": False, "select": False},
        ])
        self.assertEqual(effects, {"Patient": {"read"}})
        self.assertIsNone(assignment.effective_role_definition(
            "Clinic Reception Patient Reader", [{
                "role": "Clinic Reception Patient Reader", "parent": "Patient",
                "permlevel": 0, "if_owner": False, "read": True,
                "unreviewed_native_flag": True,
            }]
        ))
        native_row = {
            "role": "Clinic Reception Patient Reader", "parent": "Patient",
            "permlevel": 0, "if_owner": 0, "mask": 0, "read": 1, "print": 1,
        }
        self.assertIsNone(assignment.normalize_native_permission_row(
            "Clinic Reception Patient Reader", native_row, {"read"}
        ))
        native_row.pop("print")
        self.assertEqual(
            assignment.normalize_native_permission_row(
                "Clinic Reception Patient Reader", native_row, {"read"}
            )["mask"],
            0,
        )
        native_row["custom_scope"] = "unreviewed"
        self.assertIsNone(assignment.normalize_native_permission_row(
            "Clinic Reception Patient Reader", native_row, {"read"}
        ))
        native_row.pop("custom_scope")
        native_row["match"] = "unreviewed scope"
        self.assertIsNone(assignment.normalize_native_permission_row(
            "Clinic Reception Patient Reader", native_row, {"read"}
        ))
        native_row.pop("match")
        native_row["mask"] = 1
        self.assertIsNone(assignment.normalize_native_permission_row(
            "Clinic Reception Patient Reader", native_row, {"read"}
        ))

    def test_standard_roles_without_reviewed_exact_effect_are_unavailable(self):
        for key, native in (
            ("REC", "Healthcare Administrator"), ("DOC", "Physician"),
            ("PHA", "Stock Manager"), ("CAS", "Accounts User"),
            ("MGR", "Purchase User"), ("ADM", "Item Manager"),
        ):
            self.assertIsNone(assignment.resolve(
                key, {key: {"role": native, "desk_access": 1, "permissions": {}}},
                {native}, {native: {"role": native, "desk_access": 1, "permissions": {}}},
            ))

    def test_nurse_unavailable_without_reviewed_mapping(self):
        self.assertIsNone(assignment.resolve(
            "NUR", {"NUR": {"role": "Nurse", "desk_access": 1, "permissions": {}}},
            {"Nurse"}, {"Nurse": {"role": "Nurse", "desk_access": 1, "permissions": {}}},
        ))

    def test_unreviewed_key_member_or_extra_effect_rejects_whole_entry(self):
        catalog = dict(self.site)
        catalog["CLINICAL_MASTER_MAINTAINER"] = {
            "role": "Clinic Clinical Master Maintainer + System Manager",
            "desk_access": 0, "permissions": {},
        }
        self.assertIsNone(assignment.resolve(
            "CLINICAL_MASTER_MAINTAINER", catalog, self.roles, self.effects
        ))
        drifted = dict(self.effects)
        drifted["Clinic Pharmacy Batch Creator"] = {
            "role": "Clinic Pharmacy Batch Creator", "desk_access": 0,
            "permissions": {"Batch": {"create", "delete"}},
        }
        self.assertIsNone(assignment.resolve("PHA_BATCH_CREATOR", self.site, self.roles, drifted))

    def test_missing_native_role_rejects_without_partial_assignment(self):
        self.assertIsNone(assignment.resolve(
            "PHA_PURCHASING", self.site, self.roles, self.effects
        ))

    def test_supplemental_role_effect_drift_and_privileged_permission_are_rejected(self):
        drifted_site = dict(self.site)
        drifted_site["REC_PATIENT_READER"] = {
            "role": "Clinic Reception Patient Reader", "desk_access": 0,
            "permissions": {"Patient": {"read", "write"}},
        }
        self.assertIsNone(assignment.resolve(
            "REC_PATIENT_READER", drifted_site, self.roles, self.effects
        ))

    def test_unreviewed_catalog_key_invalidates_site_catalog(self):
        self.assertEqual(
            assignment.resolved_catalog(
                dict(self.site, arbitrary={"role": "System Manager"}),
                self.roles, self.effects,
            ),
            {},
        )

    def test_effects_with_other_doctype_or_additional_native_flag_are_rejected(self):
        extra_doctype = dict(self.effects["Clinic Reception Patient Reader"])
        extra_doctype["permissions"] = {
            "Patient": {"read"}, "User": {"read", "write"},
        }
        changed = dict(self.effects, **{"Clinic Reception Patient Reader": extra_doctype})
        self.assertIsNone(assignment.resolve(
            "REC_PATIENT_READER", self.site, self.roles, changed
        ))
        extra_flag = dict(self.effects["Clinic Reception Patient Reader"])
        extra_flag["permissions"] = {"Patient": {"read", "print"}}
        changed = dict(self.effects, **{"Clinic Reception Patient Reader": extra_flag})
        self.assertIsNone(assignment.resolve(
            "REC_PATIENT_READER", self.site, self.roles, changed
        ))

    def test_owner_identity_must_be_explicit_and_site_bound_not_editor_marker(self):
        self.assertFalse(assignment.site_owner_identity_matches(
            "staff@example.test", "staff@example.test", "clinic-a", "clinic-b"
        ))
        self.assertFalse(assignment.site_owner_identity_matches(
            "staff@example.test", None, "clinic-a", "clinic-a"
        ))
        self.assertFalse(assignment.site_owner_identity_matches(
            "staff@example.test", "owner@example.test", "clinic-a", "clinic-a"
        ))
        self.assertFalse(assignment.site_owner_identity_matches(
            "Administrator", "Administrator", "clinic-a", "clinic-a"
        ))
        self.assertTrue(assignment.site_owner_identity_matches(
            "owner@example.test", "owner@example.test", "clinic-a", "clinic-a"
        ))

    def test_target_validation_rejects_bad_roles_and_protected_equivalent_roles(self):
        for roles in (None, (), ("Doctor", 3), ["Clinic Owner Practitioner Editor"],
                      frozenset({"Site Administrator"}), {"System Manager"}):
            self.assertFalse(assignment.target_eligible("owner@example.test", "staff@example.test", roles))
        self.assertFalse(assignment.target_eligible("x", "x", ("Physician",)))
        self.assertTrue(assignment.target_eligible(
            "owner@example.test", "manager@example.test", ("Purchase User",)
        ))
        self.assertTrue(assignment.target_eligible(
            "owner@example.test", "admin@example.test", ("Item Manager",)
        ))

    def test_reviewed_actor_potential_requires_native_role_field_authority_in_scope(self):
        from unittest.mock import patch

        gateway = Gateway.__new__(Gateway)
        view = SimpleNamespace(user="custom@example.test", sid="session")
        gateway._frappe = SimpleNamespace(
            has_permission=Mock(return_value=True),
            db=SimpleNamespace(get_all=lambda *args, **kwargs: []),
            permissions=SimpleNamespace(get_user_permissions=lambda user: {}),
        )
        gateway.staff_role_fields_potential = Mock(return_value=True)
        with patch("clinic_ui.runtime.staff_access.role_actor_company", return_value="Clinic Co") as scope:
            self.assertEqual(gateway.owner_assignment_actor_authorized(view), "Clinic Co")
            scope.return_value = None
            self.assertIsNone(gateway.owner_assignment_actor_authorized(view))
            scope.return_value = "Clinic Co"
            gateway.staff_role_fields_potential.return_value = False
            self.assertIsNone(gateway.owner_assignment_actor_authorized(view))

    def test_actor_gate_denies_when_native_business_field_is_missing(self):
        gateway = Gateway.__new__(Gateway)
        native_meta = {
            "User": NativeMeta(("user_type",)),
            "Has Role": NativeMeta(("role",)),
        }
        gateway._frappe = SimpleNamespace(
            session=SimpleNamespace(user="owner@example.test"),
            local=SimpleNamespace(site="clinic-a"),
            has_permission=Mock(return_value=True),
            get_meta=Mock(side_effect=lambda doctype: native_meta[doctype]),
            db=SimpleNamespace(
                get_value=Mock(return_value={
                    "name": "owner@example.test", "enabled": 1, "user_type": "System User",
                }),
                get_values=Mock(return_value=[("System Manager",), ("Purchase User",)]),
            ),
        )
        gateway.setting = Mock(side_effect=lambda name: {
            "clinic_ui_owner_role_assignment_enabled": True,
            "clinic_ui_owner_role_assignment_site": "clinic-a",
            "clinic_ui_owner_role_assignment_owner_user": "owner@example.test",
        }.get(name))
        self.assertIsNone(gateway.owner_assignment_actor_authorized(
            SimpleNamespace(user="owner@example.test", sid="session")
        ))

    def test_gateway_catalog_resolution_uses_read_only_site_definition_hook(self):
        gateway = Gateway.__new__(Gateway)
        gateway.setting = Mock(return_value=self.site)
        gateway._frappe = SimpleNamespace(
            db=SimpleNamespace(get_value=Mock(return_value=0)),
            get_doc=Mock(side_effect=lambda doctype, name: SimpleNamespace(
                name=name, check_permission=Mock(), desk_access=0
            )),
            get_all=Mock(side_effect=lambda doctype, filters, fields: [{
                "parent": next(iter(filters.values())) if "parent" in filters else "",
                "permlevel": 0, "if_owner": 0,
                "read": int("read" in self.effects[filters["role"]]["permissions"].get(
                    filters.get("parent"), set())),
                "create": int("create" in self.effects[filters["role"]]["permissions"].get(
                    filters.get("parent"), set())),
                "write": int("write" in self.effects[filters["role"]]["permissions"].get(
                    filters.get("parent"), set())),
                "submit": int("submit" in self.effects[filters["role"]]["permissions"].get(
                    filters.get("parent"), set())),
                "delete": 0, "share": 0, "export": 0,
            }]),
        )
        # The real method reads native rows; the fake rows above intentionally
        # exercise fail-closed drift handling rather than inventing site state.
        self.assertIsNone(gateway.owner_assignment_role_choices())

    def test_gateway_full_resolution_returns_supplemental_with_native_zero_mask(self):
        gateway = self._gateway_with_native_assignment_rows(mask=0)
        choices = gateway.owner_assignment_role_choices()
        self.assertEqual(
            choices["REC_PATIENT_READER"],
            ("Clinic Reception Patient Reader",),
        )
        self.assertEqual(
            set(choices),
            {"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"},
        )

    def test_gateway_full_resolution_refuses_same_native_row_with_nonzero_mask(self):
        gateway = self._gateway_with_native_assignment_rows(mask=1)
        self.assertIsNone(gateway.owner_assignment_role_choices())
        gateway.frappe.permissions.get_rights.assert_any_call("Patient")

    def test_gateway_full_resolution_refuses_enabled_impersonate_permission(self):
        gateway = self._gateway_with_native_assignment_rows(mask=0, impersonate=1)
        self.assertIsNone(gateway.owner_assignment_role_choices())
        gateway.frappe.permissions.get_rights.assert_any_call("Patient")

    def test_target_effect_risk_allows_manager_rights_on_ordinary_doctypes(self):
        rights = (
            "select", "read", "write", "create", "delete", "submit", "cancel",
            "amend", "print", "email", "report", "import", "export", "share",
        )
        rows = [
            self._native_target_row("Item Manager", doctype, rights)
            for doctype in ("Item", "Item Group", "UOM", "Batch")
        ]
        gateway = self._target_effect_gateway(rows, rights)
        self.assertTrue(gateway.owner_assignment_target_effects_safe(["Item Manager"]))

    def test_target_effect_risk_rejects_admin_doctype_effects(self):
        rights = ("select", "read", "write", "create", "delete", "print", "email")
        rows = [
            self._native_target_row("Item Manager", "Item", ("read", "write", "print", "email")),
            self._native_target_row("Item Manager", "User", ("read",)),
        ]
        self.assertFalse(self._target_effect_gateway(
            rows, rights
        ).owner_assignment_target_effects_safe(["Item Manager"]))

    def test_target_effect_risk_rejects_impersonation_and_malformed_grants(self):
        rights = ("select", "read", "write", "create", "delete", "print", "email", "impersonate")
        impersonate = self._native_target_row(
            "Item Manager", "Item", ("read",), impersonate=1
        )
        self.assertFalse(self._target_effect_gateway(
            [impersonate], rights
        ).owner_assignment_target_effects_safe(["Item Manager"]))
        malformed = self._native_target_row("Item Manager", "Item", ("read",))
        malformed["unexpected_grant"] = 1
        self.assertFalse(self._target_effect_gateway(
            [malformed], rights
        ).owner_assignment_target_effects_safe(["Item Manager"]))
        masked = self._native_target_row("Item Manager", "Item", ("read",), mask=1)
        self.assertFalse(self._target_effect_gateway(
            [masked], rights
        ).owner_assignment_target_effects_safe(["Item Manager"]))

    @staticmethod
    def _native_target_row(role, doctype, granted, *, impersonate=0, mask=0):
        flags = (
            "select", "read", "write", "create", "delete", "submit", "cancel",
            "amend", "print", "email", "report", "import", "export", "share",
        )
        return NativeFrappeDict({
            "name": f"{role}-{doctype}", "role": role, "parent": doctype,
            "idx": 1, "owner": "Administrator", "creation": "2026-01-01",
            "modified": "2026-01-01", "modified_by": "Administrator",
            "docstatus": 0, "permlevel": 0, "if_owner": 0, "mask": mask,
            "match": None, "_assign": None, "_comments": None,
            "_liked_by": None, "_user_tags": None,
            **{flag: int(flag in granted) for flag in flags},
            "impersonate": impersonate,
        })

    @staticmethod
    def _target_effect_gateway(rows, rights):
        return Gateway(SimpleNamespace(
            permissions=SimpleNamespace(
                get_all_perms=lambda role: [row for row in rows if row["role"] == role],
                get_rights=lambda doctype: rights,
            ),
            get_meta=lambda doctype: SimpleNamespace(permissions=(), istable=0),
            db=SimpleNamespace(exists=lambda *args: False),
        ))

    def test_gateway_refuses_missing_extra_and_drifted_release_config(self):
        full = assignment.site_catalog_definition()
        key = "REC_PATIENT_READER"
        for bad in (
            {key: full[key]},
            dict(full, PHA={}),
            {"CLINICAL_MASTER_MAINTAINER": full["CLINICAL_MASTER_MAINTAINER"],
             key: dict(full[key], permissions={"Patient": {"read": 1}})},
        ):
            with self.subTest(catalog=bad):
                gateway = self._gateway_with_native_assignment_rows(mask=0, catalog=bad)
                self.assertIsNone(gateway.owner_assignment_role_choices())
                gateway.frappe.db.get_value.assert_not_called()

    def test_gateway_refuses_entire_release_if_one_native_role_is_disabled(self):
        gateway = self._gateway_with_native_assignment_rows(mask=0)
        gateway.frappe.db.get_value.side_effect = lambda doctype, name, field: (
            int(name == "Clinic Reception Patient Reader")
        )
        self.assertIsNone(gateway.owner_assignment_role_choices())

    def _gateway_with_native_assignment_rows(self, mask, impersonate=0, catalog=None):
        if catalog is None:
            full = assignment.site_catalog_definition()
            catalog = {
                key: full[key] for key in ("CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER")
            }
        matrices = {
            "Clinic Pharmacy Batch Creator": {"Batch": {"create"}},
            "Clinic Pharmacy Purchasing": {
                doctype: {"read", "create", "write", "submit"}
                for doctype in ("Purchase Order", "Purchase Invoice", "Payment Entry")
            },
            "Clinic Clinical Master Maintainer": {
                "Healthcare Practitioner": {"read", "write"},
                "Lab Test Template": {"read", "create"},
                "Item Price": {"read", "create"},
                "Medical Department": {"read"},
                "Price List": {"read"},
            },
            "Clinic Reception Patient Reader": {"Patient": {"read"}},
        }
        all_rights = (
            "select", "read", "write", "create", "delete", "submit", "cancel",
            "amend", "print", "email", "report", "import", "export", "share",
            "impersonate",
        )
        role_rows = {}
        for role, permissions in matrices.items():
            rows = []
            for doctype, enabled_rights in permissions.items():
                rows.append(NativeFrappeDict({
                    "name": f"{role}-{doctype}", "role": role, "parent": doctype,
                    "idx": 1,
                    "owner": "Administrator", "creation": "2026-01-01",
                    "modified": "2026-01-01", "modified_by": "Administrator",
                    "docstatus": 0, "permlevel": 0, "if_owner": 0,
                    "mask": mask if role == "Clinic Reception Patient Reader" else 0,
                    "match": None,
                    "_assign": None, "_comments": None, "_liked_by": None, "_user_tags": None,
                    **{right: int(right in enabled_rights) for right in all_rights},
                    "impersonate": impersonate if role == "Clinic Reception Patient Reader" else 0,
                }))
            role_rows[role] = rows
        fake_frappe = SimpleNamespace(
            local=SimpleNamespace(site="clinic-a"),
            db=SimpleNamespace(get_value=Mock(return_value=0)),
            permissions=SimpleNamespace(
                get_all_perms=lambda role: role_rows[role],
                get_rights=Mock(side_effect=lambda doctype: list(all_rights)),
            ),
            get_doc=lambda doctype, name: SimpleNamespace(
                name=name, desk_access=0, check_permission=lambda permission: None
            ),
        )
        gateway = Gateway(fake_frappe)
        setting_values = {
            "clinic_ui_owner_role_assignment_enabled": True,
            "clinic_ui_owner_role_assignment_site": "clinic-a",
            "clinic_ui_owner_role_assignment_owner_user": "owner@example.test",
            "clinic_ui_owner_role_assignment_catalog": catalog,
        }
        gateway.setting = lambda name: setting_values.get(name)
        return gateway

    def test_read_only_target_seam_preserves_native_field_profile_link_and_manager_checks(self):
        for role in ("Purchase User", "Item Manager"):
            with self.subTest(role=role):
                gateway = Gateway.__new__(Gateway)
                user_fields = (
                    "roles", "enabled", "user_type", "role_profile_name", "role_profiles",
                    "social_logins", "user_emails", "user_image", "banner_image",
                )
                user_meta = NativeMeta(user_fields)
                child_meta = NativeMeta(("role",))
                user_meta.fields["roles"] = SimpleNamespace(
                    fieldtype="Table", options="Has Role", permlevel=1, read_only=True,
                )
                user_meta.get_permlevel_access = lambda *args, **kwargs: {0, 1}
                user_meta.permissions = [
                    {"role": "System Manager", "permlevel": level, "if_owner": 0,
                     "read": 1, "write": 1, "create": 0, "mask": 0, "select": 0}
                    for level in (0, 1)
                ]
                child_meta.fields["role"] = SimpleNamespace(
                    fieldtype="Link", options="Role", permlevel=0, read_only=False,
                )
                child_meta.istable = 1
                social_meta = NativeMeta(("provider",))
                native_meta = {"User": user_meta, "Has Role": child_meta,
                               "User Social Login": social_meta}
                target = SimpleNamespace(
                    name="staff@example.test", email="staff@example.test",
                    enabled=1, user_type="System User", owner="Administrator",
                    role_profile_name=None, role_profiles=[], user_emails=[],
                    user_image=None, banner_image=None, social_logins=[],
                    roles=[SimpleNamespace(role=role)],
                    check_permission=Mock(),
                )
                gateway._frappe = SimpleNamespace(
                    session=SimpleNamespace(user="owner@example.test"),
                    local=SimpleNamespace(site="clinic-a"),
                    has_permission=Mock(return_value=True),
                    get_roles=Mock(return_value=["System Manager"]),
                    get_meta=Mock(side_effect=lambda doctype: native_meta[doctype]),
                    get_doc=Mock(return_value=target),
                    get_all=Mock(),
                )
                gateway.owner_assignment_target_effects_safe = Mock(return_value=True)
                gateway.owner_roles_keep_desk = Mock(return_value=True)
                gateway.setting = Mock(side_effect=lambda name: {
                    "clinic_ui_owner_role_assignment_owner_user": "owner@example.test",
                    "clinic_ui_owner_role_assignment_site": "clinic-a",
                }.get(name))
                doc, roles = gateway.owner_assignment_target(
                    "staff@example.test", "owner@example.test", {"MGR": ("Purchase User",)}
                )
                self.assertIs(doc, target)
                self.assertEqual(roles, [role])
                self.assertTrue(gateway._fields_readable(
                    user_meta, ("enabled", "user_type")
                ))
                target.check_permission.assert_any_call("read")
                target.check_permission.assert_any_call("write")

        target.role_profile_name = "Unreviewed Profile"
        with self.assertRaises(ValueError):
            gateway.owner_assignment_target(
                "staff@example.test", "owner@example.test", {"MGR": ("Purchase User",)}
            )


if __name__ == "__main__":
    unittest.main()

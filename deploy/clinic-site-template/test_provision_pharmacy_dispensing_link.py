import copy
from pathlib import Path
from types import SimpleNamespace
import unittest

from test_provision_pharmacy_payment_selector import FakeFrappe


SCRIPT = Path(__file__).with_name("provision_pharmacy_payment_selector.py")
ROLE = "Clinic Pharmacy Dispensing Link"
DN = "Delivery Note"
ITEM = "Delivery Note Item"
LINK = {"fieldname": "custom_medication_request", "permlevel": 2,
        "fieldtype": "Link", "options": "Medication Request"}
POSTING = dict.fromkeys(
    ("amend", "cancel", "create", "delete", "email", "print", "read", "report",
     "share", "submit", "write"), 1,
)
NATIVE = [
    {"parent": DN, "role": role, "permlevel": 0, "if_owner": 0, **POSTING}
    for role in ("Stock User", "Stock Manager", "Sales User")
] + [
    {"parent": DN, "role": "Accounts User", "permlevel": 0, "if_owner": 0, "read": 1, "report": 1},
    {"parent": DN, "role": "Stock Manager", "permlevel": 1, "if_owner": 0, "read": 1, "write": 1},
] + [
    {"parent": DN, "role": role, "permlevel": 0, "if_owner": 0, "export": 1, **POSTING}
    for role in ("Delivery User", "Delivery Manager")
]


class DispensingFrappe(FakeFrappe):
    def __init__(self):
        super().__init__()
        self.rows["DocPerm"].extend(copy.deepcopy(NATIVE))
        self.committed = copy.deepcopy(self.rows)
        self.meta[DN] = SimpleNamespace(fields=[
            {"fieldname": "items", "fieldtype": "Table", "options": ITEM, "permlevel": 0},
            {"fieldname": "sales_team", "fieldtype": "Table", "options": "Sales Team", "permlevel": 0},
            {"fieldname": "other_rows", "fieldtype": "Table MultiSelect",
             "options": "Other Row", "permlevel": 0},
        ])
        self.meta[ITEM] = SimpleNamespace(fields=[LINK.copy()], istable=1)
        self.meta["Sales Team"] = SimpleNamespace(fields=[], istable=1)
        self.meta["Other Row"] = SimpleNamespace(fields=[], istable=1)
        self.can_create_permissions = True
        self.install_hook = lambda: None
        self.deny_copy_role = None
        self.checked_copies = []

    def get_doc(self, row):
        doc = super().get_doc(row)
        if row["doctype"] == "Custom DocPerm" and row["role"] != ROLE:
            original_insert = doc.insert

            def insert():
                self.checked_copies.append(row.copy())
                if row["role"] == self.deny_copy_role:
                    raise PermissionError("Individual Custom DocPerm insert denied")
                original_insert()

            doc.insert = insert
        return doc

    def get_attr(self, path):
        if path == "frappe.model.meta.Meta":
            effective = super().get_attr(path)

            def meta(doctype):
                result = effective(doctype)
                result.fields = self.meta[doctype].fields
                result.istable = getattr(self.meta[doctype], "istable", 0)
                return result

            return meta
        if path == "frappe.core.doctype.doctype.doctype.validate_permissions":
            return lambda meta: self.install_hook()
        return super().get_attr(path)

    def get_rights(self, doctype):
        return (*POSTING, "select", "export", "audit")

    def has_permission(self, doctype, right):
        assert (doctype, right) == ("Custom DocPerm", "create")
        return self.can_create_permissions


class DispensingLinkTests(unittest.TestCase):
    def setUp(self):
        namespace = {}
        exec(compile(SCRIPT.read_text(), SCRIPT, "exec"), namespace)
        self.reconcile = namespace.get("reconcile_dispensing_link")
        self.assertIsNotNone(self.reconcile, "Dispensing Link provisioner missing")
        self.frappe = DispensingFrappe()

    def test_status_does_not_change_rows_and_apply_copies_native_permissions_without_commit(self):
        site = self.frappe
        before = copy.deepcopy(site.rows)
        self.assertEqual(self.reconcile(site), {"status": "pending"})
        self.assertEqual(site.rows, before)
        self.assertEqual(self.reconcile(site, apply=True), {"status": "ready"})
        self.assertEqual(site.committed, before)
        self.assertEqual(site.rows["DocPerm"], before["DocPerm"])
        self.assertEqual(site.rows["Has Role"], before["Has Role"])
        self.assertEqual(site.rows["Role"], [
            {"name": ROLE, "role_name": ROLE, "desk_access": 0, "disabled": 0, "is_custom": 1,
             "two_factor_auth": 0, "home_page": None, "restrict_to_domain": None},
        ])
        rows = site.rows["Custom DocPerm"]
        for row, native in zip((row for row in rows if row["role"] != ROLE), NATIVE, strict=True):
            self.assertEqual({key: value for key, value in row.items() if value or key in
                              {"parent", "role", "permlevel", "if_owner"}}, native)
        ours = [row for row in rows if row["role"] == ROLE]
        self.assertEqual([(row["parent"], row["permlevel"], row["if_owner"],
                           {right for right, bit in row.items()
                            if bit == 1 and right not in {"permlevel", "if_owner"}})
                          for row in ours],
                         [(DN, 0, 1, {"read"}), (DN, 2, 0, {"read", "write"})])
        self.assertTrue(all(row["export"] == 0 and row["audit"] == 0 for row in ours))
        site.commit()
        self.assertEqual(site.clears, [DN])
        site.rows["Has Role"].append({"role": ROLE, "parenttype": "User", "parentfield": "roles"})
        new = copy.deepcopy(site.rows)
        self.assertEqual(self.reconcile(site), {"status": "ready"})
        self.assertEqual(self.reconcile(site, apply=True), {"status": "ready"})
        self.assertEqual(site.rows, new)

    def test_existing_baseline_overlay_remains_unchanged(self):
        site = self.frappe
        site.rows["Custom DocPerm"] = copy.deepcopy(NATIVE)
        self.assertEqual(self.reconcile(site, apply=True), {"status": "ready"})
        self.assertEqual([row for row in site.rows["Custom DocPerm"] if row["role"] != ROLE], NATIVE)
        self.assertEqual(site.checked_copies, [])

    def test_refuses_field_and_level_two_inventory_drift(self):
        for target, mutate in (
            (ITEM, lambda fields: fields.clear()),
            (ITEM, lambda fields: fields[0].update(permlevel=1)),
            (ITEM, lambda fields: fields[0].update(fieldtype="Data")),
            (ITEM, lambda fields: fields[0].update(options="Patient")),
            (ITEM, lambda fields: fields.extend([LINK.copy()])),
            (DN, lambda fields: fields.pop(0)),
            (DN, lambda fields: fields.append({**LINK, "fieldname": "unexpected"})),
            ("Sales Team", lambda fields: fields.append({**LINK, "fieldname": "unexpected"})),
            ("Other Row", lambda fields: fields.append({**LINK, "fieldname": "unexpected"})),
        ):
            with self.subTest(target=target, mutate=mutate):
                site = DispensingFrappe()
                mutate(site.meta[target].fields)
                before = copy.deepcopy(site.rows)
                with self.assertRaises(ValueError):
                    self.reconcile(site, apply=True)
                self.assertEqual(site.rows, before)

    def test_refuses_baseline_overlay_and_partial_role_drift_without_writes(self):
        for mutate in (
            lambda site: site.rows["DocPerm"].pop(),
            lambda site: site.rows["Custom DocPerm"].extend(copy.deepcopy(NATIVE[:1])),
            lambda site: site.rows["Role"].append({"name": ROLE}),
            lambda site: site.rows["Has Role"].append(
                {"role": ROLE, "parenttype": "User", "parentfield": "roles"}),
        ):
            with self.subTest(mutate=mutate):
                site = DispensingFrappe()
                mutate(site)
                before = copy.deepcopy(site.rows)
                for apply in (False, True):
                    with self.assertRaises(ValueError):
                        self.reconcile(site, apply=apply)
                self.assertEqual(site.rows, before)

    def test_refuses_pre_existing_broadened_or_duplicate_grants(self):
        for mutate in (
            lambda rows: rows.pop(),
            lambda rows: rows[-1].update(permlevel=1),
            lambda rows: rows[-1].update(if_owner=1),
            lambda rows: rows[-2].update(if_owner=0),
            lambda rows: rows[-2].update(write=1),
            lambda rows: rows[-1].update(audit=1),
            lambda rows: rows.append(rows[-1].copy()),
            lambda rows: rows.append({**rows[-1], "parent": "Medication Request"}),
        ):
            with self.subTest(mutate=mutate):
                site = DispensingFrappe()
                self.reconcile(site, apply=True)
                mutate(site.rows["Custom DocPerm"])
                before = copy.deepcopy(site.rows)
                with self.assertRaises(ValueError):
                    self.reconcile(site, apply=True)
                self.assertEqual(site.rows, before)

    def test_refuses_overlay_when_native_create_is_denied(self):
        site = self.frappe
        site.can_create_permissions = False
        with self.assertRaises(ValueError):
            self.reconcile(site, apply=True)
        self.assertEqual(site.rows, site.committed)

    def test_post_install_check_rolls_back_if_native_rows_change(self):
        site = self.frappe
        site.install_hook = lambda: site.rows["Custom DocPerm"][0].update(export=1)
        with self.assertRaises(ValueError):
            self.reconcile(site, apply=True)
        self.assertEqual(site.rows, site.committed)
        self.assertEqual(site.clears, [DN])

    def test_first_overlay_copies_seven_rows_with_checked_allowlisted_inserts(self):
        site = self.frappe
        site.rows["DocPerm"][-1].update(
            name="stock-row-id", owner="stock-owner", modified_by="stock-editor",
            unrelated_column="must-not-copy",
        )
        self.assertEqual(self.reconcile(site, apply=True), {"status": "ready"})
        self.assertEqual(len(site.checked_copies), 7)
        allowed = {"doctype", "parent", "role", "permlevel", "if_owner", *POSTING,
                   "select", "export", "audit", "mask"}
        self.assertTrue(all(copy.keys() <= allowed for copy in site.checked_copies))
        self.assertTrue(all(copy["doctype"] == "Custom DocPerm" and copy["export"] in (0, 1)
                            for copy in site.checked_copies))

    def test_individual_copy_denial_rolls_back_role_and_earlier_copies(self):
        site = self.frappe
        site.deny_copy_role = "Sales User"
        with self.assertRaisesRegex(PermissionError, "Individual Custom DocPerm insert denied"):
            self.reconcile(site, apply=True)
        self.assertEqual([row["role"] for row in site.checked_copies],
                         ["Stock User", "Stock Manager", "Sales User"])
        self.assertEqual(site.rows, site.committed)
        self.assertEqual(site.clears, [DN])

    def test_refuses_non_binary_flags_in_stock_overlay_and_supplement(self):
        for layer in ("stock", "overlay", "supplement"):
            for flag, bad in (("read", 2), ("read", "1"), ("read", True),
                              ("if_owner", False), ("if_owner", 0.0), ("if_owner", None),
                              ("audit", None)):
                with self.subTest(layer=layer, flag=flag, bad=bad):
                    site = DispensingFrappe()
                    if layer == "stock":
                        row = site.rows["DocPerm"][-1]
                    elif layer == "overlay":
                        site.rows["Custom DocPerm"] = copy.deepcopy(NATIVE)
                        row = site.rows["Custom DocPerm"][0]
                    else:
                        self.reconcile(site, apply=True)
                        row = site.rows["Custom DocPerm"][-1]
                    row[flag] = bad
                    before = copy.deepcopy(site.rows)
                    with self.assertRaises(ValueError):
                        self.reconcile(site, apply=True)
                    self.assertEqual(site.rows, before)

    def test_first_install_rolls_back_direct_membership_injected_by_hook(self):
        site = self.frappe
        site.install_hook = lambda: site.rows["Has Role"].append(
            {"role": ROLE, "parenttype": "User", "parentfield": "roles"}
        )
        with self.assertRaises(ValueError):
            self.reconcile(site, apply=True)
        self.assertEqual(site.rows, site.committed)
        self.assertEqual(site.clears, [DN])

    def test_non_boolean_apply_is_refused_before_mutation(self):
        for value in (1, 0, "false", None):
            with self.subTest(value=value):
                site = DispensingFrappe()
                with self.assertRaises(ValueError):
                    self.reconcile(site, apply=value)
                self.assertEqual(site.rows, site.committed)

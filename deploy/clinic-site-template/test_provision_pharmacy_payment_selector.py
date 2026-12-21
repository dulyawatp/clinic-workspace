import copy
import unittest
from pathlib import Path
from types import SimpleNamespace


SCRIPT = Path(__file__).with_name("provision_pharmacy_payment_selector.py")
ROLE = "Clinic Pharmacy Payment Method Selector"
DOCTYPE = "Mode of Payment"
ACCOUNT_ROLE = "Clinic Pharmacy Account Reader"
ACCOUNT_SELECTOR_ROLE = "Clinic Cashier Account Selector"
CUSTOMER_ROLE = "Clinic Cashier Customer Selector"
ITEM_ROLE = "Clinic Cashier Item Reader"
STOCK_ROLES = (
    "Accounts Manager", "Accounts User", "HR User", "HR Manager", "Maintenance Manager",
    "Maintenance User", "Purchase Manager", "Purchase User", "Sales Manager", "Sales User",
)
CHECKS = ("if_owner", "select", "read", "write", "create", "delete", "export", "mask")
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


class FakeFrappe:
    def __init__(self):
        self.rows = {
            "DocPerm": [
                {"parent": DOCTYPE, "role": role, "permlevel": 0, "if_owner": 0,
                 "read": int(index < 2), "select": int(index >= 2)}
                for index, role in enumerate(STOCK_ROLES)
            ] + [
                {"parent": "Account", "role": "Accounts Manager", "permlevel": 0,
                 "if_owner": 0, "read": 1, "write": 1, "share": 1},
            ],
            "Role": [], "Custom DocPerm": [], "Has Role": [], "DocField": [], "Custom Field": [],
        }
        self.meta = {
            table: SimpleNamespace(fields=[
                {"fieldname": check, "fieldtype": "Check"} for check in CHECKS
            ])
            for table in ("DocPerm", "Custom DocPerm")
        }
        self.meta["Role"] = SimpleNamespace(fields=[])
        self.clears = []
        self.committed = copy.deepcopy(self.rows)
        self.after_commit = []
        self.after_rollback = []
        self.db = SimpleNamespace(
            table_exists=lambda doctype: doctype in self.rows,
            after_commit=SimpleNamespace(add=self.after_commit.append),
            after_rollback=SimpleNamespace(add=self.after_rollback.append),
            commit=self.commit, rollback=self.rollback,
        )
        self.permissions = SimpleNamespace(
            get_rights=self.get_rights, setup_custom_perms=self.setup_custom_perms,
        )

    def get_all(self, doctype, *, filters, fields):
        return copy.deepcopy([
            row for row in self.rows[doctype]
            if all(row.get(key) == value for key, value in filters.items())
        ])

    def get_doc(self, row):
        def insert():
            row = payload.copy()
            doctype = row.pop("doctype")
            if doctype not in ("Role", "Custom DocPerm"):
                raise AssertionError(f"Unexpected write: {doctype}")
            if doctype == "Custom DocPerm":
                row.setdefault("read", 1)
                row.setdefault("export", 1)
            else:
                row["name"] = row["role_name"]
            self.rows[doctype].append(row)

        payload = row
        return SimpleNamespace(insert=insert)

    def get_meta(self, doctype, *, cached=False):
        return self.meta[doctype]

    def get_attr(self, path):
        if path == "frappe.model.meta.Meta":
            return lambda doctype: SimpleNamespace(permissions=(
                self.get_all("Custom DocPerm", filters={"parent": doctype}, fields=["*"])
                or self.get_all("DocPerm", filters={"parent": doctype}, fields=["*"])))
        raise AssertionError(f"Unexpected attribute lookup: {path}")

    def get_rights(self, doctype):
        return {
            DOCTYPE: ("select", "read", "write", "audit"),
            "Account": ("select", "read", "write", "share", "account_audit"),
            "Customer": ("select", "read", "write", "share"),
            "Item": ("select", "read", "write", "share", "report"),
            "Sales Invoice": ("select", "read", "create", "write", "submit", "cancel", "amend"),
            "Payment Entry": ("select", "read", "create", "write", "submit", "cancel", "amend"),
            "Item Price": ("select", "read", "write", "create", "export"),
            "Price List": ("select", "read", "write", "create", "delete", "share"),
            "Medication": ("select", "read", "write", "create", "delete", "share"),
            "Medication Class": ("select", "read", "write", "create", "delete"),
            "Dosage Form": ("select", "read", "write", "create", "delete"),
        }[doctype]

    def setup_custom_perms(self, doctype):
        if not self.get_all("Custom DocPerm", filters={"parent": doctype}, fields=["*"]):
            self.rows["Custom DocPerm"].extend(
                self.get_all("DocPerm", filters={"parent": doctype}, fields=["*"]))

    def clear_cache(self, *, doctype):
        self.clears.append(doctype)

    def commit(self):
        self.committed = copy.deepcopy(self.rows)
        for clear in self.after_commit:
            clear()
        self.after_commit.clear()
        self.after_rollback.clear()

    def rollback(self):
        self.rows = copy.deepcopy(self.committed)
        for clear in self.after_rollback:
            clear()
        self.after_commit.clear()
        self.after_rollback.clear()


class PaymentSelectorTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "Payment selector provisioner not implemented")
        namespace = {}
        exec(compile(SCRIPT.read_text(), str(SCRIPT), "exec"), namespace)
        self.reconcile = namespace["reconcile"]
        self.frappe = FakeFrappe()

    def test_pending_is_read_only(self):
        before = copy.deepcopy(self.frappe.rows)
        self.assertEqual(self.reconcile(self.frappe), {"status": "pending"})
        self.assertEqual(self.frappe.rows, before)
        self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])

    def test_first_overlay_preserves_ten_stock_rows_and_adds_only_select(self):
        before = copy.deepcopy(self.frappe.rows)
        self.assertEqual(self.reconcile(self.frappe, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows["DocPerm"], before["DocPerm"])
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], before["DocPerm"][:10])
        grant = self.frappe.rows["Custom DocPerm"][-1]
        self.assertEqual(grant, {
            "parent": DOCTYPE, "role": ROLE, "permlevel": 0, "if_owner": 0,
            "select": 1, "read": 0, "write": 0, "create": 0, "delete": 0,
            "export": 0, "mask": 0, "audit": 0,
        })
        role, = self.frappe.rows["Role"]
        self.assertEqual((role["name"], role["desk_access"], role["disabled"]), (ROLE, 0, 0))
        self.assertEqual(self.frappe.rows["Has Role"], [])
        self.assertEqual(self.frappe.committed, before)
        after = copy.deepcopy(self.frappe.rows)
        self.assertEqual(self.reconcile(self.frappe), {"status": "ready"})
        self.assertEqual(self.reconcile(self.frappe, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows, after)
        self.frappe.commit()
        self.assertEqual(self.frappe.clears, [DOCTYPE])

    def test_existing_overlay_preserved_even_when_different_from_stock(self):
        overlay = [
            {"name": "existing", "parent": DOCTYPE, "role": "Existing Role", "permlevel": 1,
             "select": 0, "if_owner": 1, "read": 1, "mask": 1, "audit": 1},
        ]
        self.frappe.rows["Custom DocPerm"] = copy.deepcopy(overlay)
        self.reconcile(self.frappe, apply=True)
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], overlay)
        self.frappe.rollback()
        self.assertEqual(self.frappe.clears, [DOCTYPE])

    def test_refuses_role_without_owned_grant(self):
        self.reconcile(self.frappe, apply=True)
        self.frappe.rows["Custom DocPerm"].pop()
        before = copy.deepcopy(self.frappe.rows)
        with self.assertRaises(ValueError):
            self.reconcile(self.frappe, apply=True)
        self.assertEqual(self.frappe.rows, before)

    def test_refuses_conflicting_metadata_or_grant(self):
        for doctype, drift in (
            ("Role", {"desk_access": 1}),
            ("Custom DocPerm", {"read": 1}),
            ("Custom DocPerm", {"audit": 1}),
            ("Custom DocPerm", {"mask": 1}),
            ("Custom DocPerm", {"parent": "Batch"}),
            ("Custom DocPerm", {"permlevel": 1}),
            ("Custom DocPerm", {"if_owner": 1}),
        ):
            with self.subTest(drift=drift):
                frappe = FakeFrappe()
                self.reconcile(frappe, apply=True)
                frappe.rows[doctype][-1].update(drift)
                with self.assertRaises(ValueError):
                    self.reconcile(frappe)

    def test_refuses_foreign_references_but_preserves_exact_direct_user_membership(self):
        self.reconcile(self.frappe, apply=True)
        self.frappe.rows["Has Role"].append(
            {"role": ROLE, "parenttype": "User", "parentfield": "roles", "parent": "pham@example.test"})
        before = copy.deepcopy(self.frappe.rows)
        self.assertEqual(self.reconcile(self.frappe, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows, before)
        for doctype, foreign in (
            ("DocPerm", {"role": ROLE, "parent": "Batch"}),
            ("Has Role", {"role": ROLE, "parenttype": "Role Profile", "parentfield": "roles"}),
        ):
            with self.subTest(doctype=doctype):
                self.frappe.rows = copy.deepcopy(before)
                self.frappe.rows[doctype].append(foreign)
                with self.assertRaises(ValueError):
                    self.reconcile(self.frappe, apply=True)
        self.frappe.rows = before
        self.frappe.rows["Custom Field"].append(
            {"dt": "Page Role Link", "fieldname": "access_role", "fieldtype": "Link", "options": "Role"})
        self.frappe.rows["Page Role Link"] = [{"name": "foreign", "access_role": ROLE}]
        with self.assertRaises(ValueError):
            self.reconcile(self.frappe, apply=True)

    def test_refuses_effective_acl_drift_and_leaves_rollback_to_caller(self):
        def drift(doctype):
            self.frappe.setup_custom_perms(doctype)
            self.frappe.rows["Custom DocPerm"][0]["audit"] = 1

        self.frappe.permissions.setup_custom_perms = drift
        before = copy.deepcopy(self.frappe.rows)
        with self.assertRaises(ValueError):
            self.reconcile(self.frappe, apply=True)
        self.assertNotEqual(self.frappe.rows, before)
        self.assertEqual(self.frappe.committed, before)
        self.frappe.rollback()
        self.assertEqual(self.frappe.rows, before)
        self.assertEqual(self.frappe.clears, [DOCTYPE])

    def test_account_reader_is_independent_optional_native_read(self):
        before = copy.deepcopy(self.frappe.rows)
        reconcile = self.reconcile
        self.assertEqual(reconcile(self.frappe, account_reader=True), {"status": "pending"})
        self.assertEqual(self.frappe.rows, before)
        self.assertEqual(reconcile(self.frappe, account_reader=True, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows["DocPerm"], before["DocPerm"])
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], before["DocPerm"][10:])
        self.assertEqual(self.frappe.rows["Custom DocPerm"][-1], {
            "parent": "Account", "role": ACCOUNT_ROLE, "permlevel": 0, "if_owner": 0,
            "read": 1, "select": 0, "write": 0, "create": 0, "delete": 0,
            "mask": 0, "export": 0, "share": 0, "account_audit": 0,
        })
        role, = self.frappe.rows["Role"]
        self.assertEqual((role["name"], role["desk_access"], role["disabled"]), (ACCOUNT_ROLE, 0, 0))
        after = copy.deepcopy(self.frappe.rows)
        self.assertEqual(reconcile(self.frappe), {"status": "pending"})
        self.assertEqual(reconcile(self.frappe, account_reader=True, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows, after)
        self.assertEqual(reconcile(self.frappe, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:2], after["Custom DocPerm"])
        self.assertEqual(self.frappe.rows["Has Role"], [])
        self.assertEqual(self.frappe.committed, before)
        self.frappe.commit()
        self.assertEqual(self.frappe.clears, ["Account", DOCTYPE])

    def test_account_reader_preserves_prior_overlay_and_rejects_share_drift(self):
        overlay = {"name": "existing", "parent": "Account", "role": "Accounts User",
                   "permlevel": 0, "if_owner": 1, "read": 1, "mask": 1}
        self.frappe.rows["Custom DocPerm"].append(overlay.copy())
        self.reconcile(self.frappe, account_reader=True, apply=True)
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], [overlay])
        self.frappe.rows["Custom DocPerm"][-1]["share"] = 1
        with self.assertRaises(ValueError):
            self.reconcile(self.frappe, account_reader=True)
        self.frappe.rollback()
        self.assertEqual(self.frappe.clears, ["Account"])

    def test_customer_selector_first_overlay_is_independent_and_adds_only_select(self):
        stock = [
            {"parent": "Customer", "role": "Sales User", "permlevel": 0, "if_owner": 0,
             "read": 1, "write": 1, "share": 1},
            {"parent": "Customer", "role": "Accounts User", "permlevel": 1, "if_owner": 1,
             "select": 1, "mask": 1},
        ]
        self.frappe.rows["DocPerm"].extend(stock)
        self.frappe.commit()
        before = copy.deepcopy(self.frappe.rows)
        reconcile = self.reconcile
        self.assertEqual(reconcile(self.frappe, customer_selector=True), {"status": "pending"})
        self.assertEqual(self.frappe.rows, before)
        self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])
        self.assertEqual(reconcile(self.frappe, customer_selector=True, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows["DocPerm"], before["DocPerm"])
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], stock)
        self.assertEqual(self.frappe.rows["Custom DocPerm"][-1], {
            "parent": "Customer", "role": CUSTOMER_ROLE, "permlevel": 0, "if_owner": 0,
            "select": 1, "read": 0, "write": 0, "create": 0, "delete": 0,
            "mask": 0, "export": 0, "share": 0,
        })
        self.assertEqual(self.frappe.rows["Role"], [{
            "name": CUSTOMER_ROLE, "role_name": CUSTOMER_ROLE, "is_custom": 1,
            "desk_access": 0, "disabled": 0, "two_factor_auth": 0,
            "home_page": None, "restrict_to_domain": None,
        }])
        after = copy.deepcopy(self.frappe.rows)
        self.assertEqual(reconcile(self.frappe, customer_selector=True, apply=True), {"status": "ready"})
        self.assertEqual(reconcile(self.frappe, account_reader=True), {"status": "pending"})
        self.assertEqual(reconcile(self.frappe), {"status": "pending"})
        self.assertEqual(self.frappe.rows, after)
        self.assertEqual(self.frappe.rows["Has Role"], [])
        self.assertEqual(self.frappe.committed, before)
        self.frappe.commit()
        self.assertEqual(self.frappe.clears, ["Customer"])

    def test_customer_selector_preserves_existing_overlay_and_refuses_drift(self):
        overlay = {"name": "existing", "parent": "Customer", "role": "Sales User",
                   "permlevel": 1, "if_owner": 1, "read": 1, "mask": 1}
        self.frappe.rows["Custom DocPerm"].append(overlay.copy())
        self.reconcile(self.frappe, customer_selector=True, apply=True)
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], [overlay])
        self.frappe.rows["Custom DocPerm"][-1]["read"] = 1
        with self.assertRaises(ValueError):
            self.reconcile(self.frappe, customer_selector=True)
        self.frappe.rows["Custom DocPerm"][-1]["read"] = 0
        self.frappe.rows["Has Role"].append(
            {"role": CUSTOMER_ROLE, "parenttype": "Role Profile", "parentfield": "roles"})
        with self.assertRaises(ValueError):
            self.reconcile(self.frappe, customer_selector=True)
        self.frappe.rollback()
        self.assertEqual(self.frappe.clears, ["Customer"])

    def test_item_reader_first_overlay_preserves_nine_standard_rows_and_adds_only_read(self):
        stock = [
            {"parent": "Item", "role": role, "permlevel": int(index == 8),
             "if_owner": int(index == 8), "read": 1, "select": int(index == 7),
             "write": int(index < 4), "share": int(index == 0), "report": int(index == 1)}
            for index, role in enumerate((
                "Item Manager", "Stock Manager", "Stock User", "Purchase Manager",
                "Purchase User", "Sales Manager", "Sales User", "Accounts User", "Item Manager",
            ))
        ]
        self.frappe.rows["DocPerm"].extend(stock)
        before = copy.deepcopy(self.frappe.rows)
        reconcile = self.reconcile
        self.assertEqual(reconcile(self.frappe, item_reader=True), {"status": "pending"})
        self.assertEqual(self.frappe.rows, before)
        self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])
        self.assertEqual(reconcile(self.frappe, item_reader=True, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows["DocPerm"], before["DocPerm"])
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], stock)
        self.assertEqual(self.frappe.rows["Custom DocPerm"][-1], {
            "parent": "Item", "role": ITEM_ROLE, "permlevel": 0, "if_owner": 0,
            "read": 1, "select": 0, "write": 0, "create": 0, "delete": 0,
            "mask": 0, "export": 0, "share": 0, "report": 0,
        })
        role, = self.frappe.rows["Role"]
        self.assertEqual((role["name"], role["desk_access"], role["disabled"]), (ITEM_ROLE, 0, 0))
        self.assertEqual(self.frappe.rows["Has Role"], [])
        after = copy.deepcopy(self.frappe.rows)
        self.assertEqual(reconcile(self.frappe, item_reader=True), {"status": "ready"})
        self.assertEqual(reconcile(self.frappe, item_reader=True, apply=True), {"status": "ready"})
        self.assertEqual(reconcile(self.frappe, customer_selector=True), {"status": "pending"})
        self.assertEqual(reconcile(self.frappe, account_reader=True), {"status": "pending"})
        self.assertEqual(reconcile(self.frappe), {"status": "pending"})
        self.assertEqual(self.frappe.rows, after)
        self.frappe.commit()
        self.assertEqual(self.frappe.clears, ["Item"])

    def test_item_reader_preserves_existing_overlay_and_refuses_select_drift(self):
        overlay = {"name": "existing", "parent": "Item", "role": "Stock User",
                   "permlevel": 0, "if_owner": 1, "read": 1, "mask": 1}
        self.frappe.rows["Custom DocPerm"].append(overlay.copy())
        self.reconcile(self.frappe, item_reader=True, apply=True)
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], [overlay])
        self.frappe.rows["Custom DocPerm"][-1]["select"] = 1
        with self.assertRaises(ValueError):
            self.reconcile(self.frappe, item_reader=True)
        self.frappe.rollback()
        self.assertEqual(self.frappe.clears, ["Item"])

    def test_account_selector_preserves_eighteen_overlay_rows_and_adds_only_select(self):
        self.frappe.rows["DocPerm"].extend(
            {"parent": "Account", "role": stock_role, "permlevel": level,
             "if_owner": level, "read": 1, "select": level, "write": int(index < 4)}
            for index, stock_role in enumerate(STOCK_ROLES[:8])
            for level in (0, 1)
        )
        reconcile = self.reconcile
        self.assertEqual(reconcile(self.frappe, account_reader=True, apply=True), {"status": "ready"})
        self.frappe.rows["Has Role"].append(
            {"role": ACCOUNT_ROLE, "parenttype": "User", "parentfield": "roles", "parent": "pham@example.test"})
        self.frappe.commit()
        self.frappe.clears.clear()
        before = copy.deepcopy(self.frappe.rows)
        self.assertEqual(len(before["Custom DocPerm"]), 18)
        self.assertEqual(before["Custom DocPerm"][-1]["role"], ACCOUNT_ROLE)
        self.assertEqual(reconcile(self.frappe, account_selector=True), {"status": "pending"})
        self.assertEqual(self.frappe.rows, before)
        self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])
        self.assertEqual(reconcile(self.frappe, account_selector=True, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows["DocPerm"], before["DocPerm"])
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], before["Custom DocPerm"])
        self.assertEqual(self.frappe.rows["Custom DocPerm"][-1], {
            "parent": "Account", "role": ACCOUNT_SELECTOR_ROLE, "permlevel": 0, "if_owner": 0,
            "select": 1, "read": 0, "write": 0, "create": 0, "delete": 0,
            "mask": 0, "export": 0, "share": 0, "account_audit": 0,
        })
        self.assertEqual(self.frappe.rows["Role"][:-1], before["Role"])
        role = self.frappe.rows["Role"][-1]
        self.assertEqual((role["name"], role["desk_access"], role["disabled"]), (ACCOUNT_SELECTOR_ROLE, 0, 0))
        self.assertEqual(self.frappe.rows["Has Role"], before["Has Role"])
        after = copy.deepcopy(self.frappe.rows)
        self.assertEqual(reconcile(self.frappe, account_selector=True, apply=True), {"status": "ready"})
        self.assertEqual(reconcile(self.frappe, account_reader=True, apply=True), {"status": "ready"})
        self.assertEqual(reconcile(self.frappe), {"status": "pending"})
        self.assertEqual(self.frappe.rows, after)
        self.frappe.commit()
        self.assertEqual(self.frappe.clears, ["Account"])

    def test_account_selector_rejects_read_drift_and_profile_membership(self):
        self.reconcile(self.frappe, account_selector=True, apply=True)
        self.frappe.rows["Custom DocPerm"][-1]["read"] = 1
        with self.assertRaises(ValueError):
            self.reconcile(self.frappe, account_selector=True)
        self.frappe.rows["Custom DocPerm"][-1]["read"] = 0
        self.frappe.rows["Has Role"].append(
            {"role": ACCOUNT_SELECTOR_ROLE, "parenttype": "Role Profile", "parentfield": "roles"})
        with self.assertRaises(ValueError):
            self.reconcile(self.frappe, account_selector=True)

    def test_cashier_posters_preserve_both_overlays_and_add_only_the_four_posting_rights(self):
        posters = (
            ("invoice_poster", "Sales Invoice", "Clinic Cashier Invoice Poster", 5),
            ("payment_poster", "Payment Entry", "Clinic Cashier Payment Poster", 4),
        )
        for _, doctype, _, count in posters:
            self.frappe.rows["DocPerm"].append(
                {"parent": doctype, "role": "Stock Role Not In Overlay", "permlevel": 0, "if_owner": 0, "read": 1})
            self.frappe.rows["Custom DocPerm"].extend(
                {"name": f"{doctype}-{index}", "parent": doctype, "role": stock_role,
                 "permlevel": int(index == 0), "if_owner": int(index == 0),
                 "read": 1, "cancel": int(index == 1), "amend": int(index == 2)}
                for index, stock_role in enumerate(STOCK_ROLES[:count])
            )
        self.frappe.commit()
        reconcile = self.reconcile
        for option, doctype, role_name, _ in posters:
            with self.subTest(option=option):
                target = {option: True}
                before = copy.deepcopy(self.frappe.rows)
                self.assertEqual(reconcile(self.frappe, **target), {"status": "pending"})
                self.assertEqual(self.frappe.rows, before)
                self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])
                self.assertEqual(reconcile(self.frappe, apply=True, **target), {"status": "ready"})
                self.assertEqual(self.frappe.rows["DocPerm"], before["DocPerm"])
                self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], before["Custom DocPerm"])
                grant = self.frappe.rows["Custom DocPerm"][-1]
                self.assertEqual(grant, {
                    "parent": doctype, "role": role_name, "permlevel": 0, "if_owner": 0,
                    "read": 1, "create": 1, "write": 1, "submit": 1, "select": 0, "delete": 0,
                    "cancel": 0, "amend": 0, "export": 0, "mask": 0,
                })
                self.assertEqual(self.frappe.rows["Role"][:-1], before["Role"])
                role = self.frappe.rows["Role"][-1]
                self.assertEqual((role["name"], role["desk_access"], role["disabled"]), (role_name, 0, 0))
                self.assertEqual(self.frappe.rows["Has Role"], before["Has Role"])
                after = copy.deepcopy(self.frappe.rows)
                self.assertEqual(reconcile(self.frappe, **target), {"status": "ready"})
                self.assertEqual(reconcile(self.frappe, apply=True, **target), {"status": "ready"})
                self.assertEqual(self.frappe.rows, after)
                grant["cancel"] = 1
                with self.assertRaises(ValueError):
                    reconcile(self.frappe, **target)
                grant["cancel"] = 0
                self.frappe.commit()
        self.assertEqual(self.frappe.clears, ["Sales Invoice", "Payment Entry"])

    def test_rejects_multiple_optional_roles_without_writes(self):
        before = copy.deepcopy(self.frappe.rows)
        options = ("account_reader", "customer_selector", "item_reader", "account_selector",
                   "invoice_poster", "payment_poster")
        for index, first in enumerate(options):
            for second in options[index + 1:]:
                with self.subTest(first=first, second=second):
                    with self.assertRaises(ValueError):
                        self.reconcile(self.frappe, apply=True, **{first: True, second: True})
                    self.assertEqual(self.frappe.rows, before)
                    self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])


class MedicationCatalogTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "Payment selector provisioner not implemented")
        namespace = {}
        exec(compile(SCRIPT.read_text(), str(SCRIPT), "exec"), namespace)
        self.reconcile = namespace["reconcile"]

    def grant(self, frappe, doctype, role, right):
        rights = sorted((set(CHECKS) - {"if_owner"}) | set(frappe.get_rights(doctype)))
        return {"parent": doctype, "role": role, "permlevel": 0, "if_owner": 0,
                **{name: int(name == right) for name in rights}}

    def test_each_catalog_key_reports_pending_without_writes(self):
        for key in MEDICATION_CATALOG:
            with self.subTest(key=key):
                frappe = FakeFrappe()
                before = copy.deepcopy(frappe.rows)
                self.assertEqual(
                    self.reconcile(frappe, medication_catalog_key=key), {"status": "pending"})
                self.assertEqual(frappe.rows, before)
                self.assertEqual(frappe.after_commit + frappe.after_rollback, [])

    def test_each_catalog_key_adds_only_its_single_grant(self):
        for key, (role, doctype, right) in MEDICATION_CATALOG.items():
            with self.subTest(key=key):
                frappe = FakeFrappe()
                stock = [
                    {"parent": doctype, "role": stock_role, "permlevel": int(index == 1),
                     "if_owner": int(index == 1), "read": 1, "select": int(index == 2)}
                    for index, stock_role in enumerate(STOCK_ROLES[:4])
                ]
                overlay = {"name": "existing", "parent": doctype, "role": "Existing Role",
                           "permlevel": 1, "if_owner": 1, "read": 1, "mask": 1}
                frappe.rows["DocPerm"].extend(stock)
                frappe.rows["Custom DocPerm"].append(overlay.copy())
                frappe.commit()
                before = copy.deepcopy(frappe.rows)
                self.assertEqual(
                    self.reconcile(frappe, medication_catalog_key=key, apply=True),
                    {"status": "ready"})
                self.assertEqual(frappe.rows["DocPerm"], before["DocPerm"])
                self.assertEqual(frappe.rows["Custom DocPerm"][:-1], before["Custom DocPerm"])
                self.assertEqual(
                    frappe.rows["Custom DocPerm"][-1], self.grant(frappe, doctype, role, right))
                self.assertEqual(frappe.rows["Role"], [{
                    "name": role, "role_name": role, "is_custom": 1, "desk_access": 0,
                    "disabled": 0, "two_factor_auth": 0, "home_page": None,
                    "restrict_to_domain": None,
                }])
                self.assertEqual(frappe.rows["Has Role"], before["Has Role"])
                after = copy.deepcopy(frappe.rows)
                self.assertEqual(
                    self.reconcile(frappe, medication_catalog_key=key), {"status": "ready"})
                self.assertEqual(
                    self.reconcile(frappe, medication_catalog_key=key, apply=True),
                    {"status": "ready"})
                self.assertEqual(frappe.rows, after)
                self.assertEqual(self.reconcile(frappe), {"status": "pending"})
                frappe.commit()
                self.assertEqual(frappe.clears, [doctype])

    def test_second_catalog_grant_preserves_first_and_refuses_drift(self):
        frappe = FakeFrappe()
        self.assertEqual(
            self.reconcile(frappe, medication_catalog_key="PHA_MEDICATION_READER", apply=True),
            {"status": "ready"})
        first = copy.deepcopy(frappe.rows)
        frappe.commit()
        frappe.clears.clear()
        self.assertEqual(
            self.reconcile(frappe, medication_catalog_key="PHA_MEDICATION_WRITER", apply=True),
            {"status": "ready"})
        self.assertEqual(frappe.rows["DocPerm"], first["DocPerm"])
        self.assertEqual(frappe.rows["Custom DocPerm"][:-1], first["Custom DocPerm"])
        self.assertEqual(frappe.rows["Custom DocPerm"][-1], self.grant(
            frappe, "Medication", "Clinic Pharmacy Medication Writer", "write"))
        self.assertEqual(len(frappe.rows["Role"]), 2)
        self.assertEqual(frappe.rows["Has Role"], [])
        frappe.rows["Custom DocPerm"][-1]["read"] = 1
        with self.assertRaises(ValueError):
            self.reconcile(frappe, medication_catalog_key="PHA_MEDICATION_WRITER")
        frappe.rollback()
        self.assertEqual(frappe.clears, ["Medication"])

    def test_rejects_unknown_or_combined_selection_without_writes(self):
        for options in (
            {"medication_catalog_key": "PHA_UNKNOWN"},
            {"medication_catalog_key": ""},
            {"medication_catalog_key": True},
            {"medication_catalog_key": "PHA_ITEM_CREATOR", "item_reader": True},
            {"medication_catalog_key": "DOC_ITEM_READER", "payment_poster": True},
            {"medication_catalog_key": "PHA_MEDICATION_READER", "account_reader": True},
        ):
            with self.subTest(options=options):
                frappe = FakeFrappe()
                before = copy.deepcopy(frappe.rows)
                with self.assertRaises(ValueError):
                    self.reconcile(frappe, apply=True, **options)
                self.assertEqual(frappe.rows, before)
                self.assertEqual(frappe.after_commit + frappe.after_rollback, [])

    def test_refuses_orphan_role_and_profile_membership(self):
        frappe = FakeFrappe()
        self.reconcile(frappe, medication_catalog_key="DOC_ITEM_READER", apply=True)
        frappe.rows["Custom DocPerm"].pop()
        before = copy.deepcopy(frappe.rows)
        with self.assertRaises(ValueError):
            self.reconcile(frappe, medication_catalog_key="DOC_ITEM_READER", apply=True)
        self.assertEqual(frappe.rows, before)
        frappe = FakeFrappe()
        self.reconcile(frappe, medication_catalog_key="PHA_ITEM_CREATOR", apply=True)
        frappe.rows["Has Role"].append({
            "role": "Clinic Pharmacy Item Creator", "parenttype": "Role Profile",
            "parentfield": "roles"})
        with self.assertRaises(ValueError):
            self.reconcile(frappe, medication_catalog_key="PHA_ITEM_CREATOR", apply=True)


class OwnPaymentPrinterTests(unittest.TestCase):
    doctype = "Payment Entry"
    poster = "Clinic Cashier Payment Poster"
    printer = "Clinic Cashier Own Payment Printer"

    def setUp(self):
        self.frappe = FakeFrappe()
        self.frappe.rows["DocPerm"].append({
            "name": "stock", "parent": self.doctype, "role": "Stock Role", "permlevel": 0,
            "if_owner": 0, "read": 1,
        })
        self.frappe.rows["Custom DocPerm"].append({
            "name": "existing", "parent": self.doctype, "role": "Accounts User", "permlevel": 0,
            "if_owner": 0, "read": 1, "mask": 1,
        })
        for meta in self.frappe.meta.values():
            meta.fields.append({"fieldname": "print", "fieldtype": "Check"})
        namespace = {}
        exec(compile(SCRIPT.read_text(), str(SCRIPT), "exec"), namespace)
        namespace["reconcile"](self.frappe, payment_poster=True, apply=True)
        self.frappe.commit()
        self.frappe.clears.clear()
        del self.frappe.permissions.setup_custom_perms
        self.reconcile = namespace.get("reconcile_own_payment_printer")
        self.assertIsNotNone(self.reconcile, "Own Payment Entry printer provisioner not implemented")
        self.frappe.has_permission = lambda doctype, right: (doctype, right) == ("Custom DocPerm", "create")
        get_attr = self.frappe.get_attr
        self.validate = lambda meta: None
        self.frappe.get_attr = lambda path: (
            self.validate if path == "frappe.core.doctype.doctype.doctype.validate_permissions"
            else get_attr(path)
        )

    def test_dry_run_and_checked_apply_add_only_exact_printer_grant(self):
        before = copy.deepcopy(self.frappe.rows)
        self.assertEqual(self.reconcile(self.frappe), {"status": "pending"})
        self.assertEqual(self.frappe.rows, before)
        self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])
        validated = []
        self.validate = lambda meta: validated.append(meta.permissions)

        self.assertEqual(self.reconcile(self.frappe, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows["DocPerm"], before["DocPerm"])
        self.assertEqual(self.frappe.rows["Custom DocPerm"][:-1], before["Custom DocPerm"])
        self.assertEqual(self.frappe.rows["Custom DocPerm"][-1], {
            "parent": self.doctype, "role": self.printer, "permlevel": 0, "if_owner": 1,
            "read": 1, "print": 1, "create": 0, "write": 0, "submit": 0, "select": 0,
            "delete": 0, "cancel": 0, "amend": 0, "export": 0, "mask": 0,
        })
        self.assertEqual(validated, [self.frappe.rows["Custom DocPerm"]])
        self.assertEqual(self.frappe.rows["Role"][:-1], before["Role"])
        self.assertEqual(self.frappe.rows["Role"][-1]["name"], self.printer)
        self.assertEqual(self.frappe.rows["Role"][-1]["desk_access"], 0)
        self.assertEqual(self.frappe.rows["Has Role"], before["Has Role"])
        self.assertEqual(self.frappe.committed, before)
        after = copy.deepcopy(self.frappe.rows)
        self.assertEqual(self.reconcile(self.frappe), {"status": "ready"})
        self.assertEqual(self.reconcile(self.frappe, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows, after)

    def test_refuses_missing_or_inexact_poster(self):
        pristine = copy.deepcopy(self.frappe.rows)
        for change in ("missing", "print", "duplicate", "desk_access"):
            with self.subTest(change=change):
                self.frappe.rows = copy.deepcopy(pristine)
                grant = self.frappe.rows["Custom DocPerm"][-1]
                if change == "missing":
                    self.frappe.rows["Role"].pop()
                    self.frappe.rows["Custom DocPerm"].pop()
                elif change == "duplicate":
                    self.frappe.rows["Custom DocPerm"].append(grant.copy())
                elif change == "desk_access":
                    self.frappe.rows["Role"][-1]["desk_access"] = 1
                else:
                    grant["print"] = 1
                before = copy.deepcopy(self.frappe.rows)
                with self.assertRaisesRegex(ValueError, self.poster):
                    self.reconcile(self.frappe, apply=True)
                self.assertEqual(self.frappe.rows, before)
                self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])

    def test_refuses_bad_flags_duplicate_overlay_and_non_boolean_apply(self):
        pristine = copy.deepcopy(self.frappe.rows)
        for change in ("bad flag", "duplicate", "bad apply"):
            with self.subTest(change=change):
                self.frappe.rows = copy.deepcopy(pristine)
                if change == "bad flag":
                    self.frappe.rows["Custom DocPerm"][0]["mask"] = True
                elif change == "duplicate":
                    self.frappe.rows["Custom DocPerm"].append(
                        dict(self.frappe.rows["Custom DocPerm"][0], name="duplicate", write=1))
                before = copy.deepcopy(self.frappe.rows)
                with self.assertRaises(ValueError):
                    self.reconcile(self.frappe, apply=1 if change == "bad apply" else True)
                self.assertEqual(self.frappe.rows, before)
                self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])

    def test_refuses_conflicting_printer(self):
        self.reconcile(self.frappe, apply=True)
        pristine = copy.deepcopy(self.frappe.rows)
        for change in ("duplicate", "foreign permission", "profile", "not owner", "export"):
            with self.subTest(change=change):
                self.frappe.rows = copy.deepcopy(pristine)
                grant = self.frappe.rows["Custom DocPerm"][-1]
                if change == "duplicate":
                    self.frappe.rows["Custom DocPerm"].append(grant.copy())
                elif change == "foreign permission":
                    self.frappe.rows["Custom DocPerm"].append(dict(grant, parent="Sales Invoice"))
                elif change == "profile":
                    self.frappe.rows["Has Role"].append({
                        "role": self.printer, "parenttype": "Role Profile", "parentfield": "roles",
                    })
                elif change == "not owner":
                    grant["if_owner"] = 0
                else:
                    grant["export"] = 1
                before = copy.deepcopy(self.frappe.rows)
                with self.assertRaisesRegex(ValueError, self.printer):
                    self.reconcile(self.frappe, apply=True)
                self.assertEqual(self.frappe.rows, before)

    def test_refuses_effective_drift_without_writes(self):
        before = copy.deepcopy(self.frappe.rows)
        get_attr = self.frappe.get_attr

        def missing_first_permission(doctype):
            meta = get_attr("frappe.model.meta.Meta")(doctype)
            meta.permissions.pop(0)
            return meta

        self.frappe.get_attr = lambda path: (
            missing_first_permission if path == "frappe.model.meta.Meta" else get_attr(path)
        )
        with self.assertRaisesRegex(ValueError, "Effective Payment Entry"):
            self.reconcile(self.frappe, apply=True)
        self.assertEqual(self.frappe.rows, before)
        self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])

    def test_refuses_apply_without_native_create(self):
        before = copy.deepcopy(self.frappe.rows)
        self.frappe.has_permission = lambda doctype, right: False
        with self.assertRaisesRegex(ValueError, "Custom DocPerm Create"):
            self.reconcile(self.frappe, apply=True)
        self.assertEqual(self.frappe.rows, before)
        self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])

    def test_rolls_back_assignment_injected_during_validation(self):
        before = copy.deepcopy(self.frappe.rows)
        assignment = {
            "role": self.printer, "parenttype": "User", "parentfield": "roles",
            "parent": "cashier@example.test",
        }
        self.validate = lambda meta: self.frappe.rows["Has Role"].append(assignment)
        with self.assertRaisesRegex(ValueError, self.printer):
            self.reconcile(self.frappe, apply=True)
        self.assertEqual(self.frappe.rows, before)
        self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])
        self.assertEqual(self.frappe.clears, [self.doctype])

    def test_existing_printer_allows_direct_user_assignment(self):
        self.reconcile(self.frappe, apply=True)
        self.frappe.rows["Has Role"].append({
            "role": self.printer, "parenttype": "User", "parentfield": "roles",
            "parent": "cashier@example.test",
        })
        before = copy.deepcopy(self.frappe.rows)
        self.assertEqual(self.reconcile(self.frappe), {"status": "ready"})
        self.assertEqual(self.reconcile(self.frappe, apply=True), {"status": "ready"})
        self.assertEqual(self.frappe.rows, before)

    def test_rolls_back_insert_failure_or_native_validation_failure_and_drift(self):
        before = copy.deepcopy(self.frappe.rows)
        get_doc = self.frappe.get_doc

        def refused_insert(row):
            if row["doctype"] == "Custom DocPerm":
                raise PermissionError("Native insert refused")
            return get_doc(row)

        def refused_validation(meta):
            raise ValueError("Native validator refused")

        for get_doc_fn, validator, error, message in (
            (refused_insert, self.validate, PermissionError, "Native insert refused"),
            (get_doc, refused_validation, ValueError, "Native validator refused"),
            (get_doc, lambda meta: self.frappe.rows["Custom DocPerm"][0].update(name="changed"),
             ValueError, "changed unexpectedly"),
            (get_doc, lambda meta: self.frappe.rows["DocPerm"][-1].update(name="changed"),
             ValueError, "changed unexpectedly"),
            (get_doc, lambda meta: self.frappe.rows["Custom DocPerm"][-1].update(print=0),
             ValueError, self.printer),
        ):
            with self.subTest(message=message):
                self.frappe.clears.clear()
                self.frappe.get_doc = get_doc_fn
                self.validate = validator
                with self.assertRaisesRegex(error, message):
                    self.reconcile(self.frappe, apply=True)
                self.assertEqual(self.frappe.rows, before)
                self.assertEqual(self.frappe.after_commit + self.frappe.after_rollback, [])
                self.assertEqual(self.frappe.clears, [self.doctype])

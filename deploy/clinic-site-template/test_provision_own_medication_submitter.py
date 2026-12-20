import copy
import unittest
from types import SimpleNamespace

import provision_pharmacy_payment_selector as provisioner
from test_provision_pharmacy_payment_selector import FakeFrappe


ROLE = "Clinic Doctor Own Medication Submitter"
MR = "Medication Request"
READ = {"email", "export", "print", "read", "report", "share"}
EDIT = READ | {"create", "write"}
NATIVE = [
    {"parent": MR, "role": role, "permlevel": 0, "if_owner": 0, **dict.fromkeys(rights, 1)}
    for role, rights in (
        ("Physician", EDIT), ("Nursing User", READ),
        ("System Manager", EDIT | {"delete"}), ("Healthcare Administrator", EDIT | {"delete"}),
    )
]


class MedicationFrappe(FakeFrappe):
    def __init__(self):
        super().__init__()
        self.rows["DocPerm"].extend(copy.deepcopy(NATIVE))
        self.committed = copy.deepcopy(self.rows)
        self.checked = []
        self.denied_role = None
        self.can_create = True
        self.validate_hook = lambda: None

    def get_rights(self, doctype):
        assert doctype == MR
        return (*EDIT, "delete", "submit", "cancel", "amend", "audit")

    def has_permission(self, doctype, right):
        assert (doctype, right) == ("Custom DocPerm", "create")
        return self.can_create

    def get_doc(self, row):
        doc = super().get_doc(row)
        if row["doctype"] != "Custom DocPerm":
            return doc

        def insert():
            self.checked.append(row.copy())
            if row["role"] == self.denied_role:
                raise PermissionError("Individual Custom DocPerm insert denied")
            doc.insert()

        return SimpleNamespace(insert=insert)

    def get_attr(self, path):
        if path == "frappe.core.doctype.doctype.doctype.validate_permissions":
            return lambda meta: self.validate_hook()
        return super().get_attr(path)


class OwnMedicationSubmitterTests(unittest.TestCase):
    def setUp(self):
        self.reconcile = getattr(provisioner, "reconcile_own_medication_submitter", None)
        self.assertIsNotNone(self.reconcile, "Medication Request Submitter provisioner missing")
        self.site = MedicationFrappe()

    def test_dry_run_and_exact_allowlisted_checked_install_preserve_native_rows(self):
        site = self.site
        site.rows["DocPerm"][-1].update(name="stock-row", owner="stock-user", unknown="not-a-right")
        before = copy.deepcopy(site.rows)
        committed = copy.deepcopy(site.committed)
        self.assertEqual(self.reconcile(site), {"status": "pending"})
        self.assertEqual(site.rows, before)
        self.assertEqual(site.checked, [])
        self.assertEqual(self.reconcile(site, apply=True), {"status": "ready"})
        self.assertEqual(site.committed, committed)
        self.assertEqual(site.rows["DocPerm"], before["DocPerm"])
        self.assertEqual(site.rows["Has Role"], [])
        self.assertEqual(site.rows["Role"], [
            {"name": ROLE, "role_name": ROLE, "desk_access": 0, "disabled": 0, "is_custom": 1,
             "two_factor_auth": 0, "home_page": None, "restrict_to_domain": None},
        ])
        allowed = {"doctype", "parent", "role", "permlevel", "if_owner", *EDIT, "delete",
                   "submit", "cancel", "amend", "audit", "select", "mask"}
        for row in site.checked:
            self.assertLessEqual(set(row), allowed)
        self.assertEqual([row["role"] for row in site.checked], [*(r["role"] for r in NATIVE), ROLE])
        overlay = site.rows["Custom DocPerm"]
        for row, stock in zip(overlay[:4], NATIVE, strict=True):
            self.assertEqual({key: value for key, value in row.items()
                              if value or key in {"parent", "role", "permlevel", "if_owner"}}, stock)
        grant = overlay[-1]
        self.assertEqual((grant["parent"], grant["role"], grant["permlevel"], grant["if_owner"]),
                         (MR, ROLE, 0, 1))
        self.assertEqual({key for key in allowed - {"permlevel", "if_owner"} if grant.get(key) == 1},
                         {"read", "write", "submit"})
        self.assertEqual(site.clears, [])
        site.commit()
        self.assertEqual(site.clears, [MR])

    def test_idempotency_preserves_explicit_user_membership(self):
        self.reconcile(self.site, apply=True)
        self.site.rows["Has Role"].append(
            {"role": ROLE, "parenttype": "User", "parentfield": "roles"},
        )
        before = copy.deepcopy(self.site.rows)
        for apply in (False, True):
            self.assertEqual(self.reconcile(self.site, apply=apply), {"status": "ready"})
        self.assertEqual(self.site.rows, before)
        self.assertEqual(len(self.site.checked), 5)

    def test_complete_native_overlay_is_not_copied_again(self):
        self.site.rows["Custom DocPerm"] = copy.deepcopy(NATIVE)
        self.assertEqual(self.reconcile(self.site, apply=True), {"status": "ready"})
        self.assertEqual([row["role"] for row in self.site.checked], [ROLE])
        self.assertEqual(self.site.rows["Custom DocPerm"][:4], NATIVE)

    def test_refuses_baseline_drift_partial_overlay_or_preexisting_membership(self):
        for mutate in (
            lambda site: site.rows["DocPerm"].pop(),
            lambda site: site.rows["DocPerm"][-1].update(submit=1),
            lambda site: site.rows["Custom DocPerm"].extend(copy.deepcopy(NATIVE[:2])),
            lambda site: site.rows["Custom DocPerm"].append({**NATIVE[-1], "role": ROLE}),
            lambda site: site.rows["Role"].append({"name": ROLE}),
            lambda site: site.rows["Has Role"].append(
                {"role": ROLE, "parenttype": "User", "parentfield": "roles"}),
        ):
            with self.subTest(mutate=mutate):
                site = MedicationFrappe()
                mutate(site)
                before = copy.deepcopy(site.rows)
                for apply in (False, True):
                    with self.assertRaises(ValueError):
                        self.reconcile(site, apply=apply)
                self.assertEqual(site.rows, before)

    def test_refuses_missing_duplicate_extra_or_broadened_installed_grants(self):
        for mutate in (
            lambda rows: rows.pop(),
            lambda rows: rows.append(rows[-1].copy()),
            lambda rows: rows.append({**rows[-1], "parent": "Delivery Note"}),
            lambda rows: rows[-1].update(if_owner=0),
            lambda rows: rows[-1].update(permlevel=1),
            lambda rows: rows[-1].update(write=0),
            lambda rows: rows[-1].update(cancel=1),
            lambda rows: rows[-1].update(amend=1),
        ):
            with self.subTest(mutate=mutate):
                site = MedicationFrappe()
                self.reconcile(site, apply=True)
                mutate(site.rows["Custom DocPerm"])
                before = copy.deepcopy(site.rows)
                with self.assertRaises(ValueError):
                    self.reconcile(site, apply=True)
                self.assertEqual(site.rows, before)

    def test_refuses_nonbinary_flags_in_stock_overlay_or_supplement(self):
        for layer in ("stock", "overlay", "supplement"):
            for flag, bit in (("read", 2), ("read", "1"), ("read", True),
                              ("if_owner", 0.0), ("if_owner", None), ("audit", None)):
                with self.subTest(layer=layer, flag=flag, bit=bit):
                    site = MedicationFrappe()
                    if layer == "stock":
                        row = site.rows["DocPerm"][-1]
                    elif layer == "overlay":
                        site.rows["Custom DocPerm"] = copy.deepcopy(NATIVE)
                        row = site.rows["Custom DocPerm"][0]
                    else:
                        self.reconcile(site, apply=True)
                        row = site.rows["Custom DocPerm"][-1]
                    row[flag] = bit
                    before = copy.deepcopy(site.rows)
                    with self.assertRaises(ValueError):
                        self.reconcile(site, apply=True)
                    self.assertEqual(site.rows, before)

    def test_refuses_nonboolean_apply_or_denied_create_before_any_write(self):
        for value in (0, 1, "false", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.reconcile(self.site, apply=value)
        self.site.can_create = False
        with self.assertRaises(ValueError):
            self.reconcile(self.site, apply=True)
        self.assertEqual(self.site.checked, [])
        self.assertEqual(self.site.rows, self.site.committed)

    def test_denied_stock_copy_or_supplement_rolls_back_transaction(self):
        for role in ("Nursing User", ROLE):
            with self.subTest(role=role):
                site = MedicationFrappe()
                site.denied_role = role
                with self.assertRaises(PermissionError):
                    self.reconcile(site, apply=True)
                self.assertEqual(site.checked[-1]["role"], role)
                self.assertEqual(site.rows, site.committed)
                self.assertEqual(site.clears, [MR])

    def test_post_install_injected_membership_or_permission_drift_rolls_back(self):
        for mutate in (
            lambda site: site.rows["Has Role"].append(
                {"role": ROLE, "parenttype": "User", "parentfield": "roles"}),
            lambda site: site.rows["Custom DocPerm"][0].update(submit=1),
        ):
            with self.subTest(mutate=mutate):
                site = MedicationFrappe()
                site.validate_hook = lambda: mutate(site)
                with self.assertRaises(ValueError):
                    self.reconcile(site, apply=True)
                self.assertEqual(site.rows, site.committed)
                self.assertEqual(site.clears, [MR])

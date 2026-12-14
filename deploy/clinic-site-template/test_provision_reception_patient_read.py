import copy
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] /
                                   "frappe-apps/clinic_ui"), *sys.path]):
    import provision_reception_patient_read as provision


ROLE = "Clinic Reception Patient Reader"
READ = {"parent": "Patient", "role": ROLE, "permlevel": 0, "if_owner": 0, "read": 1}
RIGHTS = ("read", "write", "create", "delete", "select", "report", "share")
# Pinned v16.54.0 Custom DocPerm/DocPerm permission flags. Custom DocPerm has no
# parenttype/parentfield: ``parent`` is its standalone link to the DocType.
CHECK_FIELDS = ("read", "write", "create", "delete", "submit", "cancel", "amend",
                "report", "export", "import", "share", "print", "email", "select", "mask")
CUSTOM_DOCPERM_FIELDS = ("role", "if_owner", "permlevel", "parent", *CHECK_FIELDS)
# Native DocType field defaults applied when the document omits them.
CUSTOM_DOCPERM_DEFAULTS = {"if_owner": 0, "permlevel": 0, "read": 1, "export": 1}
for _field in CHECK_FIELDS:
    CUSTOM_DOCPERM_DEFAULTS.setdefault(_field, 0)


class FakeFrappe:
    """Database boundary with pinned whole-DocType overlay and insert behavior."""

    def __init__(self):
        self.rows = {
            "DocPerm": [
                {"parent": "Patient", "role": "Healthcare Administrator", "permlevel": 0,
                 "if_owner": 0, "read": 1, "write": 1, "create": 1, "delete": 1,
                 "report": 1, "share": 1, "mask": 1},
                {"parent": "Patient", "role": "Physician", "permlevel": 0,
                 "if_owner": 0, "read": 1, "write": 1, "create": 1},
                {"parent": "Patient", "role": "Physician", "permlevel": 1,
                 "if_owner": 1, "read": 1},
            ],
            "Custom DocPerm": [],
            "Role": [],
            "Has Role": [{"parent": "staff@example.invalid", "parenttype": "User",
                          "parentfield": "roles", "role": "Healthcare Administrator"}],
            "DocField": [{"parent": "Workflow Transition", "fieldname": "allowed",
                          "fieldtype": "Link", "options": "Role"}],
            "Custom Field": [],
            "Workflow Transition": [],
            "User Role Profile": [],
        }
        self.calls = []
        self.cache_events = []
        self.after_commit_callbacks = []
        self.patient_get_meta_calls = 0
        self.meta_snapshots = []
        self.validated_metas = []
        self.reject_validation = False
        self._rollback_rows = None
        self.permissions = SimpleNamespace(setup_custom_perms=self.setup_custom_perms,
                                           get_rights=lambda _: RIGHTS)
        self.db = SimpleNamespace(
            commit=self.commit, rollback=self.rollback,
            table_exists=lambda name: name in self.rows,
            after_commit=SimpleNamespace(add=self.add_after_commit),
        )
        self.local = SimpleNamespace(site="clinic.example")
        self.conf = {"clinic_ui_production_read_enabled": True,
                     "clinic_ui_production_site": "clinic.example",
                     "clinic_ui_production_marker_sha256": "0" * 64}

    def _remember_rows(self):
        if self._rollback_rows is None:
            self._rollback_rows = copy.deepcopy(self.rows)

    def get_all(self, doctype, filters, fields=None, **kwargs):
        return copy.deepcopy([row for row in self.rows[doctype]
                              if all(row.get(key) == value for key, value in filters.items())])

    def get_meta(self, doctype, cached=False):
        if doctype == "Patient":
            self.patient_get_meta_calls += 1
        if doctype in ("DocPerm", "Custom DocPerm"):
            fields = [{"fieldname": field, "fieldtype": "Check"} for field in CHECK_FIELDS]
            if doctype == "Custom DocPerm":
                fields.append({"fieldname": "local_privilege", "fieldtype": "Check",
                               "is_custom_field": True})
            return SimpleNamespace(fields=fields)
        if doctype == "Role":
            return SimpleNamespace(fields=[{"fieldname": "local_metadata", "is_custom_field": True}])
        perms = (self.rows["Custom DocPerm"] or self.rows["DocPerm"])
        return SimpleNamespace(permissions=copy.deepcopy(perms))

    def get_attr(self, path):
        if path == "frappe.model.meta.Meta":
            return self.make_meta
        if path == "frappe.core.doctype.doctype.doctype.validate_permissions":
            return self.validate_permissions
        return lambda meta: None

    def make_meta(self, doctype):
        snapshot = SimpleNamespace(
            name=doctype,
            permissions=copy.deepcopy(self.rows["Custom DocPerm"] or self.rows["DocPerm"]),
        )
        self.meta_snapshots.append(snapshot)
        return snapshot

    def validate_permissions(self, meta):
        self.validated_metas.append(meta)
        # Native v16.54.0 normalize_permissions: default the level and clear
        # higher-level create/submit/cancel/amend on the in-memory rows.
        for row in meta.permissions:
            if not row.get("permlevel"):
                row["permlevel"] = 0
            if ((row.get("permlevel") or 0) > 0
                    and row.get("role") not in ("All", "System Manager")):
                for field in ("create", "submit", "cancel", "amend"):
                    if row.get(field):
                        row[field] = 0
        if self.reject_validation:
            raise ValueError("native validator refused")

    def get_doc(self, row):
        def insert():
            if row["doctype"] == "Role":
                self._remember_rows()
                self.calls.append("role insert")
                self.rows["Role"].append({"name": row["role_name"], **row})
            elif row["doctype"] == "Custom DocPerm":
                self._remember_rows()
                self.calls.append("permission insert")
                persisted = {field: row[field] for field in CUSTOM_DOCPERM_FIELDS
                             if field in row}
                for field, value in CUSTOM_DOCPERM_DEFAULTS.items():
                    persisted.setdefault(field, value)
                self.rows["Custom DocPerm"].append(
                    {"name": f"custom-{len(self.rows['Custom DocPerm'])}", **persisted}
                )
            else:
                raise AssertionError(f"unexpected insert of {row['doctype']}")
        return SimpleNamespace(insert=insert)

    def clear_cache(self, **kwargs):
        self.cache_events.append(("clear", kwargs))

    def add_after_commit(self, callback):
        self.cache_events.append("register")
        self.after_commit_callbacks.append(callback)

    def commit(self):
        self.cache_events.append("commit")
        self._rollback_rows = None
        while self.after_commit_callbacks:
            self.after_commit_callbacks.pop(0)()

    def setup_custom_perms(self, doctype):
        self.calls.append("setup overlay")
        if not any(row.get("parent") == doctype for row in self.rows["Custom DocPerm"]):
            self._remember_rows()
            self.rows["Custom DocPerm"] = copy.deepcopy(self.rows["DocPerm"])

    def rollback(self):
        self.calls.append("rollback")
        if self._rollback_rows is not None:
            self.rows = copy.deepcopy(self._rollback_rows)
            self._rollback_rows = None
        self.after_commit_callbacks.clear()

    def get_site_path(self, name):
        return "/sites/clinic.example/private"


class ProvisionTests(unittest.TestCase):
    def test_status_is_read_only_by_default(self):
        fake = FakeFrappe()
        before = copy.deepcopy(fake.rows)
        self.assertEqual(provision.reconcile(fake)["status"], "pending")
        self.assertEqual(fake.calls, [])
        self.assertEqual(fake.cache_events, [])
        self.assertEqual(fake.rows, before)
        self.assertEqual(fake.patient_get_meta_calls, 0)

    def test_apply_requires_explicit_single_clinic_confirmation(self):
        fake = FakeFrappe()
        with self.assertRaises(ValueError):
            provision.reconcile(fake, apply=True)
        with self.assertRaises(ValueError):
            provision.reconcile(fake, confirm_single_clinic=True)
        self.assertEqual(fake.calls, [])
        self.assertEqual(fake.cache_events, [])

    def test_apply_requires_exact_enrollment(self):
        fake = FakeFrappe()
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=False):
            with self.assertRaises(ValueError):
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)
        fake.conf["clinic_ui_production_read_enabled"] = False
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            with self.assertRaises(ValueError):
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)
        self.assertEqual(fake.calls, [])
        self.assertEqual(fake.cache_events, [])

    def test_first_apply_preserves_stock_patient_rules_and_grants_only_level_zero_read(self):
        fake = FakeFrappe()
        before = copy.deepcopy(fake.rows["DocPerm"])
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            self.assertEqual(
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)["status"],
                "ready",
            )
        self.assertEqual(fake.rows["Custom DocPerm"][:-1], before)
        row = fake.rows["Custom DocPerm"][-1]
        self.assertTrue(all(row[key] == value for key, value in READ.items()))
        self.assertNotIn("parenttype", row)
        self.assertNotIn("parentfield", row)
        self.assertEqual(row["export"], 0)
        self.assertEqual({key for key in (*RIGHTS, *CHECK_FIELDS, "local_privilege")
                          if row.get(key)}, {"read"})
        self.assertEqual(fake.rows["DocPerm"], before)
        role = fake.rows["Role"][0]
        self.assertEqual((role["desk_access"], role["disabled"]), (0, 0))
        self.assertEqual(fake.patient_get_meta_calls, 0)

    def test_apply_reads_patient_metadata_without_the_publishing_getter(self):
        fake = FakeFrappe()
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            provision.reconcile(fake, apply=True, confirm_single_clinic=True)
        self.assertEqual(fake.patient_get_meta_calls, 0)
        self.assertTrue(fake.validated_metas)
        self.assertTrue(all(any(validated is snapshot for snapshot in fake.meta_snapshots)
                            for validated in fake.validated_metas))

    def test_native_validator_normalization_keeps_raw_rows_and_succeeds(self):
        fake = FakeFrappe()
        fake.rows["DocPerm"][2]["create"] = 1
        stock = copy.deepcopy(fake.rows["DocPerm"])
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            self.assertEqual(
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)["status"],
                "ready",
            )
        self.assertEqual(fake.rows["DocPerm"], stock)
        higher = [row for row in fake.rows["Custom DocPerm"]
                  if (row.get("permlevel") or 0) > 0]
        self.assertEqual([row["create"] for row in higher], [1])
        # The validator normalizes only its private snapshot, not persisted rows.
        self.assertFalse(any(row.get("create") for row in fake.meta_snapshots[-1].permissions
                             if (row.get("permlevel") or 0) > 0))
        self.assertEqual(fake.patient_get_meta_calls, 0)

    def test_validator_normalization_does_not_hide_persisted_overlay_drift(self):
        fake = FakeFrappe()
        before = copy.deepcopy(fake.rows)
        original_setup = fake.setup_custom_perms

        def drift(*args):
            original_setup(*args)
            for row in fake.rows["Custom DocPerm"]:
                if (row.get("permlevel") or 0) > 0 and row.get("role") == "Physician":
                    row["create"] = 1

        fake.permissions.setup_custom_perms = drift
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            with self.assertRaises(ValueError):
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)
        self.assertEqual(fake.calls[-1], "rollback")
        self.assertEqual(fake.rows, before)
        self.assertEqual(fake.cache_events, [("clear", {"doctype": "Patient"})])
        self.assertEqual(fake.after_commit_callbacks, [])
        self.assertEqual(fake.patient_get_meta_calls, 0)

    def test_validator_refusal_rolls_back_exact_rows(self):
        fake = FakeFrappe()
        fake.reject_validation = True
        before = copy.deepcopy(fake.rows)
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            with self.assertRaises(ValueError):
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)
        self.assertTrue(fake.validated_metas)
        self.assertEqual(fake.calls[-1], "rollback")
        self.assertEqual(fake.rows, before)
        self.assertEqual(fake.cache_events, [("clear", {"doctype": "Patient"})])
        self.assertEqual(fake.after_commit_callbacks, [])

    def test_existing_overlay_is_preserved_and_extends_with_only_read(self):
        fake = FakeFrappe()
        prior = {"parent": "Patient", "role": "Physician", "permlevel": 0,
                 "if_owner": 0, "read": 1, "write": 1}
        fake.rows["Custom DocPerm"] = [prior]
        stock = copy.deepcopy(fake.rows["DocPerm"])
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            provision.reconcile(fake, apply=True, confirm_single_clinic=True)
        self.assertEqual(fake.rows["Custom DocPerm"][:-1], [prior])
        self.assertEqual(fake.rows["DocPerm"], stock)
        self.assertEqual(fake.rows["Custom DocPerm"][-1]["read"], 1)
        self.assertEqual(fake.patient_get_meta_calls, 0)

    def test_repeated_apply_is_a_noop_and_cache_clears_only_after_a_change(self):
        fake = FakeFrappe()
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            self.assertEqual(
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)["status"],
                "ready",
            )
            self.assertEqual(fake.cache_events, ["register"])
            fake.db.commit()
            self.assertEqual(fake.cache_events,
                             ["register", "commit", ("clear", {"doctype": "Patient"})])

            fake.cache_events.clear()
            self.assertEqual(provision.reconcile(fake)["status"], "ready")
            self.assertEqual(
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)["status"],
                "ready",
            )
        self.assertEqual(fake.cache_events, [])
        self.assertEqual(fake.calls, ["role insert", "setup overlay", "permission insert"])
        self.assertEqual(fake.patient_get_meta_calls, 0)

    def test_never_writes_a_user_or_a_setting(self):
        fake = FakeFrappe()
        users = copy.deepcopy(fake.rows["Has Role"])
        settings = copy.deepcopy(fake.conf)
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            provision.reconcile(fake, apply=True, confirm_single_clinic=True)
        self.assertEqual(fake.rows["Has Role"], users)
        self.assertEqual(fake.conf, settings)
        self.assertEqual(fake.calls, ["role insert", "setup overlay", "permission insert"])

    def test_refuses_conflicting_same_name_role_or_grants(self):
        for doctype, row, replace in (
            ("Custom DocPerm", {"write": 1}, True),
            ("Custom DocPerm", {"read": 0}, True),
            ("Custom DocPerm", {"mask": 1}, True),
            ("Custom DocPerm", {"export": 1}, True),
            ("Custom DocPerm", {"local_privilege": 1}, True),
            ("Custom DocPerm", {**READ, "parent": "Item"}, True),
            ("DocPerm", {**READ, "mask": 0}, False),
            ("Has Role", {"role": ROLE, "parenttype": "Workspace",
                          "parentfield": "roles"}, False),
            ("Workflow Transition", {"allowed": ROLE}, False),
            ("Role", {"desk_access": 1}, True),
            ("Role", {"disabled": 1}, True),
            ("Role", {"local_metadata": "unexpected"}, True),
        ):
            with self.subTest(doctype=doctype, row=row):
                fake = FakeFrappe()
                with patch.object(provision.production_enrollment,
                                  "verify_production_enrollment", return_value=True):
                    provision.reconcile(fake, apply=True, confirm_single_clinic=True)
                fake.calls.clear()
                if replace:
                    fake.rows[doctype][-1].update(row)
                else:
                    fake.rows[doctype].append(row)
                with patch.object(provision.production_enrollment,
                                  "verify_production_enrollment", return_value=True):
                    with self.assertRaises(ValueError):
                        provision.reconcile(fake, apply=True, confirm_single_clinic=True)
                self.assertEqual(fake.calls, [])

    def test_refuses_preexisting_same_name_role_without_the_installer_grant(self):
        fake = FakeFrappe()
        fake.rows["Role"].append({
            "name": ROLE, "role_name": ROLE, "is_custom": 1, "disabled": 0,
            "desk_access": 0, "two_factor_auth": 0, "home_page": None,
            "restrict_to_domain": None,
        })
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            with self.assertRaises(ValueError):
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)
        self.assertEqual(fake.calls, [])

    def test_refuses_dangling_assignment_without_installer_rows(self):
        fake = FakeFrappe()
        fake.rows["Has Role"].append({"parent": "rec@example.invalid", "parenttype": "User",
                                      "parentfield": "roles", "role": ROLE})
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            with self.assertRaises(ValueError):
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)
        self.assertEqual(fake.calls, [])

    def test_readback_refuses_any_other_effective_patient_change_and_restores_rows(self):
        fake = FakeFrappe()
        before = copy.deepcopy(fake.rows)
        original_setup = fake.setup_custom_perms

        def drift(*args):
            original_setup(*args)
            fake.rows["Custom DocPerm"][0]["mask"] = 0

        fake.permissions.setup_custom_perms = drift
        with patch.object(provision.production_enrollment,
                          "verify_production_enrollment", return_value=True):
            with self.assertRaises(ValueError):
                provision.reconcile(fake, apply=True, confirm_single_clinic=True)
        self.assertEqual(fake.calls[-1], "rollback")
        self.assertEqual(fake.cache_events, [("clear", {"doctype": "Patient"})])
        self.assertEqual(fake.after_commit_callbacks, [])
        self.assertEqual(fake.rows, before)
        self.assertEqual(fake.patient_get_meta_calls, 0)


if __name__ == "__main__":
    unittest.main()

import copy
import io
import json
from pathlib import Path
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch


with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2] /
                                   "frappe-apps/clinic_ui"), *sys.path]):
    import provision_pharmacy_batch_create as provision


ROLE = "Clinic Pharmacy Batch Creator"
READER = "Clinic Pharmacy Batch Reader"
TARGET = "pharmacy@example.invalid"
CREATE = {"parent": "Batch", "role": ROLE, "permlevel": 0, "if_owner": 0, "create": 1}
RIGHTS = ("create", "read", "select", "report", "write", "delete", "share")


class FakeFrappe:
    """Database boundary with the pinned Frappe whole-DocType overlay behavior."""

    def __init__(self):
        self.rows = {
            "DocPerm": [
                {**CREATE, "role": "Item Manager", "create": 1, "read": 1, "write": 1,
                 "delete": 1, "report": 1, "mask": 1},
                {**CREATE, "role": "Stock Manager", "create": 0, "read": 1, "select": 1},
                {**CREATE, "role": "Stock Manager", "create": 0, "permlevel": 1,
                 "if_owner": 1, "read": 1},
            ],
            "Custom DocPerm": [],
            "Role": [],
            "Has Role": [{"parent": TARGET, "parenttype": "User",
                          "parentfield": "roles", "role": "Stock Manager"}],
            "DocField": [{"parent": "Workflow Transition", "fieldname": "allowed",
                          "fieldtype": "Link", "options": "Role"}],
            "Custom Field": [],
            "Workflow Transition": [],
            "User Role Profile": [],
        }
        self.calls = []
        self.cache_events = []
        self.after_commit_callbacks = []
        self.permissions = SimpleNamespace(setup_custom_perms=self.setup_custom_perms,
                                           get_rights=lambda _: RIGHTS)
        self.db = SimpleNamespace(
            commit=self.commit, rollback=self.rollback, table_exists=lambda name: name in self.rows,
            after_commit=SimpleNamespace(add=self.add_after_commit),
        )
        self.local = SimpleNamespace(site="clinic.example")
        self.conf = {"clinic_ui_production_read_enabled": True,
                     "clinic_ui_production_role_map": {"PHA": ["Stock Manager"]}}
        self.user = {"name": TARGET, "user_type": "System User", "enabled": 1}
        self.native = {"read": True, "select": True}

    def get_all(self, doctype, filters, fields=None):
        return copy.deepcopy([row for row in self.rows[doctype]
                              if all(row.get(key) == value for key, value in filters.items())])

    def get_meta(self, doctype, cached=False):
        if doctype == "DocPerm":
            return SimpleNamespace(fields=[{"fieldname": "mask", "fieldtype": "Check"}])
        if doctype == "Custom DocPerm":
            return SimpleNamespace(fields=[
                {"fieldname": "mask", "fieldtype": "Check"},
                {"fieldname": "local_privilege", "fieldtype": "Check", "is_custom_field": True},
            ])
        if doctype == "Role":
            return SimpleNamespace(fields=[{"fieldname": "local_metadata", "is_custom_field": True}])
        perms = (self.rows["Custom DocPerm"] or self.rows["DocPerm"])
        return SimpleNamespace(permissions=copy.deepcopy(perms))

    def get_doc(self, row):
        def insert():
            if row["doctype"] == "Role":
                self.calls.append("role insert")
                self.rows["Role"].append({"name": row["role_name"], **row})
            else:
                self.calls.append("permission insert")
                self.rows["Custom DocPerm"].append({"read": 1, **row})
        return SimpleNamespace(insert=insert)

    def clear_cache(self, **kwargs):
        self.cache_events.append(("clear", kwargs))

    def add_after_commit(self, callback):
        self.cache_events.append("register")
        self.after_commit_callbacks.append(callback)

    def commit(self):
        self.cache_events.append("commit")
        while self.after_commit_callbacks:
            self.after_commit_callbacks.pop(0)()

    def get_attr(self, path):
        return lambda meta: None

    def setup_custom_perms(self, doctype):
        self.calls.append("setup overlay")
        if not self.rows["Custom DocPerm"]:
            self.rows["Custom DocPerm"] = copy.deepcopy(self.rows["DocPerm"])

    def rollback(self):
        self.calls.append("rollback")
        self.after_commit_callbacks.clear()

    def get_roles(self, user):
        return [row["role"] for row in self.rows["Has Role"] if row.get("parent") == user]

    def get_site_path(self, name):
        return "/sites/clinic.example/private"

    def get_value(self, doctype, target, fields, **kwargs):
        return self.user if target == TARGET else None

    def has_permission(self, doctype, ptype, *, user, ignore_share_permissions):
        assert ignore_share_permissions
        return self.native.get(ptype, False)


class ProvisionTests(unittest.TestCase):
    def test_status_is_dry_run_by_default(self):
        fake = FakeFrappe()
        before = copy.deepcopy(fake.rows)
        self.assertEqual(provision.reconcile(fake)["status"], "pending")
        self.assertEqual(fake.calls, [])
        self.assertEqual(fake.cache_events, [])
        self.assertEqual(fake.rows, before)

    def test_changed_native_overlay_invalidates_batch_cache_after_commit_only(self):
        fake = FakeFrappe()
        self.assertEqual(provision.reconcile(fake, apply=True)["status"], "ready")
        self.assertEqual(fake.cache_events, ["register"])
        fake.db.commit()
        self.assertEqual(fake.cache_events, ["register", "commit", ("clear", {"doctype": "Batch"})])

        fake.cache_events.clear()
        self.assertEqual(provision.reconcile(fake)["status"], "ready")
        self.assertEqual(provision.reconcile(fake, apply=True)["status"], "ready")
        self.assertEqual(fake.cache_events, [])

    def test_first_overlay_preserves_all_existing_effective_permissions_and_is_idempotent(self):
        fake = FakeFrappe()
        before = copy.deepcopy(fake.rows["DocPerm"])
        self.assertEqual(provision.reconcile(fake, apply=True)["status"], "ready")
        self.assertEqual(fake.rows["Custom DocPerm"][:-1], before)
        row = fake.rows["Custom DocPerm"][-1]
        self.assertTrue(all(row[key] == value for key, value in CREATE.items()))
        self.assertNotIn("parenttype", row)
        self.assertNotIn("parentfield", row)
        self.assertEqual({key for key in (*RIGHTS, "mask") if row[key]}, {"create"})
        self.assertEqual(fake.rows["DocPerm"], before)
        role = fake.rows["Role"][0]
        self.assertEqual((role["desk_access"], role["disabled"]), (0, 0))
        self.assertEqual(provision.reconcile(fake, apply=True)["status"], "ready")
        self.assertEqual(fake.calls, ["role insert", "setup overlay", "permission insert"])

    def test_existing_overlay_is_not_replaced_or_merged_with_shadowed_standard_rows(self):
        fake = FakeFrappe()
        prior = {**CREATE, "role": "Stock Manager", "create": 0, "read": 1}
        fake.rows["Custom DocPerm"] = [prior]
        provision.reconcile(fake, apply=True)
        self.assertEqual(fake.rows["Custom DocPerm"][:-1], [prior])
        self.assertEqual(fake.rows["Custom DocPerm"][-1]["read"], 0)

    def test_refuses_existing_role_with_unexpected_permissions_or_metadata(self):
        for doctype, row, replace in (
            ("Custom DocPerm", {**CREATE, "write": 1}, True),
            ("Custom DocPerm", {**CREATE, "read": 1}, True),
            ("Custom DocPerm", {**CREATE, "delete": 1}, True),
            ("Custom DocPerm", {"local_privilege": 1}, True),
            ("Custom DocPerm", {**CREATE, "parent": "Item"}, False),
            ("DocPerm", CREATE, False),
            ("Has Role", {"role": ROLE, "parenttype": "Workspace"}, False),
            ("Workflow Transition", {"allowed": ROLE}, False),
            ("Role", {"desk_access": 1}, True),
            ("Role", {"disabled": 1}, True),
            ("Role", {"local_metadata": "unexpected"}, True),
        ):
            with self.subTest(doctype=doctype, row=row):
                fake = FakeFrappe()
                provision.reconcile(fake, apply=True)
                fake.calls.clear()
                if replace:
                    fake.rows[doctype][-1].update(row)
                else:
                    fake.rows[doctype].append(row)
                with self.assertRaises(ValueError):
                    provision.reconcile(fake, apply=True)
                self.assertEqual(fake.calls, [])

    def test_refuses_to_activate_dangling_assignments(self):
        for doctype, row in (
            ("DocPerm", CREATE),
            ("Has Role", {"role": ROLE, "parenttype": "User", "parentfield": "roles"}),
        ):
            with self.subTest(doctype=doctype, row=row):
                fake = FakeFrappe()
                fake.rows[doctype].append(row)
                with self.assertRaises(ValueError):
                    provision.reconcile(fake, apply=True)
                self.assertEqual(fake.calls, [])

    def test_readback_refuses_any_other_effective_batch_change(self):
        fake = FakeFrappe()
        original_setup = fake.setup_custom_perms

        def drift(*args):
            original_setup(*args)
            fake.rows["Custom DocPerm"][0]["mask"] = 0

        fake.permissions.setup_custom_perms = drift
        with self.assertRaises(ValueError):
            provision.reconcile(fake, apply=True)
        self.assertEqual(fake.calls[-1], "rollback")
        self.assertEqual(fake.cache_events, [("clear", {"doctype": "Batch"})])
        self.assertEqual(fake.after_commit_callbacks, [])

    def test_reader_is_read_only_batch_metadata_and_independent_of_creator(self):
        for creator_first in (False, True):
            with self.subTest(creator_first=creator_first):
                fake = FakeFrappe()
                if creator_first:
                    provision.reconcile(fake, apply=True)
                before = copy.deepcopy(fake.rows)
                pending = {"site": "clinic.example", "status": "pending", "role": READER,
                           "doctype": "Batch", "permission": "read"}
                ready = {**pending, "status": "ready"}
                self.assertEqual(provision.reconcile_reader(fake), pending)
                self.assertEqual(fake.rows, before)
                self.assertEqual(provision.reconcile_reader(fake, apply=True), ready)
                row = fake.rows["Custom DocPerm"][-1]
                self.assertEqual((row["parent"], row["role"], row["permlevel"], row["if_owner"]),
                                 ("Batch", READER, 0, 0))
                self.assertEqual({key for key in (*RIGHTS, "mask", "local_privilege") if row[key]},
                                 {"read"})
                self.assertNotIn("parenttype", row)
                self.assertNotIn("parentfield", row)
                self.assertEqual(fake.rows["Role"][-1]["desk_access"], 0)
                self.assertEqual(fake.rows["Has Role"], before["Has Role"])
                prior = before["Custom DocPerm"] or before["DocPerm"]
                self.assertEqual(fake.rows["Custom DocPerm"][:-1], prior)
                self.assertEqual(provision.reconcile_reader(fake), ready)
                self.assertEqual(provision.reconcile_reader(fake, apply=True), ready)
                if not creator_first:
                    self.assertEqual(provision.reconcile(fake)["status"], "pending")
                    self.assertEqual(provision.reconcile(fake, apply=True)["status"], "ready")
                    self.assertEqual(provision.reconcile_reader(fake), ready)
                fake.db.commit()
                self.assertEqual(fake.cache_events.count(("clear", {"doctype": "Batch"})), 2)

    def test_reader_refuses_foreign_references_and_dangling_assignments(self):
        for table, row in (
            ("Workflow Transition", {"allowed": READER}),
            ("Has Role", {"role": READER, "parenttype": "Role Profile", "parentfield": "roles"}),
            ("Has Role", {"role": READER, "parenttype": "User", "parentfield": "roles"}),
        ):
            with self.subTest(table=table, row=row):
                fake = FakeFrappe()
                fake.rows[table].append(row)
                with self.assertRaises(ValueError):
                    provision.reconcile_reader(fake, apply=True)
                self.assertEqual(fake.calls, [])

    def test_reader_refuses_conflicting_stored_and_effective_rights(self):
        for field, value in (("create", 1), ("mask", 1), ("if_owner", 1), ("read", 0)):
            for effective_only in (False, True):
                with self.subTest(field=field, effective_only=effective_only):
                    fake = FakeFrappe()
                    provision.reconcile_reader(fake, apply=True)
                    if effective_only:
                        get_meta = fake.get_meta

                        def drift(doctype, cached=False):
                            meta = get_meta(doctype, cached=cached)
                            if doctype == "Batch":
                                meta.permissions[-1][field] = value
                            return meta

                        fake.get_meta = drift
                    else:
                        fake.rows["Custom DocPerm"][-1][field] = value
                    with self.assertRaises(ValueError):
                        provision.reconcile_reader(fake)

    def test_reader_cli_rejects_creator_only_options_before_site_access(self):
        for options in (("--target", TARGET), ("--before", "proposal.json"),
                        ("--target", TARGET, "--before", "proposal.json")):
            with self.subTest(options=options), patch.object(
                sys, "argv", ["provision", "--site", "clinic.example", "--reader", *options]
            ), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                provision.main()
            self.assertEqual(exc.exception.code, 2)

    def test_reader_cli_reports_metadata_and_commits_only_on_apply(self):
        fake = FakeFrappe()
        fake.__version__ = "16.54.0"
        fake.init = fake.connect = fake.destroy = lambda **kwargs: None
        modules = {"frappe": fake, "frappe.permissions": fake.permissions,
                   "erpnext": SimpleNamespace(__version__="16.52.1")}
        args = ["provision", "--site", "clinic.example", "--sites-path", str(Path(__file__).parent),
                "--reader"]
        with patch.dict(sys.modules, modules):
            for options, expected in (([], "pending"), (["--apply"], "ready"), ([], "ready")):
                with patch.object(sys, "argv", [*args, *options]), redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(provision.main(), 0)
                self.assertEqual(json.loads(out.getvalue()),
                                 {"site": "clinic.example", "status": expected, "role": READER,
                                  "doctype": "Batch", "permission": "read"})
        self.assertEqual(fake.cache_events, ["register", "commit", ("clear", {"doctype": "Batch"})])

    def test_exact_enrolled_target_read_only_proposal_and_verified_readback(self):
        fake = FakeFrappe()
        fake.db.get_value = fake.get_value
        with patch.object(provision.production_enrollment, "verify_production_enrollment", return_value=True):
            before = provision.reconcile(fake, target=TARGET)
            self.assertEqual(before["target"], TARGET)
            self.assertFalse(before["before"]["batch"]["create"])
            self.assertTrue(before["after"]["batch"]["create"])
            self.assertEqual(fake.calls, [])
            provision.reconcile(fake, apply=True)
            fake.rows["Has Role"].append({"parent": TARGET, "parenttype": "User",
                                          "parentfield": "roles", "role": ROLE})
            fake.native["create"] = True
            self.assertEqual(provision.reconcile(fake, target=TARGET, before=before)["status"], "verified")
            fake.native["delete"] = True
            with self.assertRaises(ValueError):
                provision.reconcile(fake, target=TARGET, before=before)

    def test_target_refuses_without_enrollment_exact_identity_or_batch_read(self):
        fake = FakeFrappe()
        fake.db.get_value = fake.get_value
        with patch.object(provision.production_enrollment, "verify_production_enrollment", return_value=False):
            with self.assertRaises(ValueError):
                provision.reconcile(fake, target=TARGET)
        with patch.object(provision.production_enrollment, "verify_production_enrollment", return_value=True):
            with self.assertRaises(ValueError):
                provision.reconcile(fake, target=TARGET.upper())
            fake.native["read"] = False
            with self.assertRaises(ValueError):
                provision.reconcile(fake, target=TARGET)
        self.assertEqual(fake.calls, [])

    def test_target_refuses_a_role_profile_that_could_replace_direct_roles(self):
        fake = FakeFrappe()
        fake.db.get_value = fake.get_value
        fake.rows["User Role Profile"] = [{"parent": TARGET, "parenttype": "User",
                                           "parentfield": "role_profiles", "name": "existing"}]
        with patch.object(provision.production_enrollment, "verify_production_enrollment", return_value=True):
            with self.assertRaises(ValueError):
                provision.reconcile(fake, target=TARGET)
        self.assertEqual(fake.calls, [])

import copy
import importlib.util
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch


APP = Path(__file__).resolve().parents[2] / "frappe-apps/clinic_ui"
SCRIPT = Path(__file__).with_name("provision_physician_file_share.py")
SITE = "clinic.example"
RIGHTS = ("select", "read", "write", "create", "delete", "submit", "cancel",
          "amend", "print", "email", "report", "import", "export", "share")
ALL = dict(parent="File", role="All", create=1, delete=1, read=1, write=1)
MANAGER = dict(ALL, role="System Manager", email=1, export=1, **{"import": 1},
               print=1, report=1, share=1)
PHYSICIAN = dict(parent="File", role="Physician", permlevel=0, if_owner=1,
                 **{right: int(right in ("read", "share")) for right in (*RIGHTS, "mask")})
APPLY = {"apply": True, "confirm_single_clinic": True}


class FakeFrappe:
    """Pinned whole-DocType overlay and metadata cache at the database boundary."""

    def __init__(self):
        self.local = SimpleNamespace(site=SITE)
        self.conf = {
            "clinic_ui_production_read_enabled": True,
            "clinic_ui_production_site": SITE,
        }
        self.stock = copy.deepcopy([ALL, MANAGER])
        self.overlay = []
        self.persisted_overlay = []
        self.roles = [{"name": "Physician", "role_name": "Physician", "disabled": 0}]
        self.cached = None
        self.stale = False
        self.break_insert = False
        self.can_create = True
        self.events = []
        self.after_commit = []
        self.permissions = SimpleNamespace(get_rights=lambda doctype: RIGHTS)
        self.db = SimpleNamespace(
            after_commit=SimpleNamespace(add=self.after_commit.append),
            rollback=self.rollback,
        )

    def get_site_path(self, name):
        return "/sites/clinic.example/private"

    def get_all(self, doctype, filters, fields):
        source = {"DocPerm": self.stock, "Custom DocPerm": self.overlay, "Role": self.roles}
        return copy.deepcopy([
            row for row in source[doctype]
            if all(row.get(key) == value for key, value in filters.items())
        ])

    def fresh(self, doctype):
        assert doctype == "File"
        return SimpleNamespace(permissions=copy.deepcopy(self.overlay or self.stock))

    def get_meta(self, doctype, cached=True):
        if doctype in ("DocPerm", "Custom DocPerm"):
            return SimpleNamespace(fields=[dict(fieldname=name, fieldtype="Check")
                                           for name in (*RIGHTS, "mask", "if_owner")])
        assert cached, "File fresh reads must not publish uncommitted metadata"
        if self.cached is None:
            self.cached = self.fresh(doctype)
        return self.cached

    def get_attr(self, name):
        return {
            "frappe.model.meta.Meta": self.fresh,
            "frappe.core.doctype.doctype.doctype.validate_permissions": self.validate,
        }[name]

    def validate(self, meta):
        self.events.append("validate")
        self.assert_unpublished(meta)

    def assert_unpublished(self, meta):
        assert all(row["role"] != "Physician" for row in self.cached.permissions)
        assert any(row["role"] == "Physician" for row in meta.permissions)

    def has_permission(self, doctype, ptype):
        assert (doctype, ptype) == ("Custom DocPerm", "create")
        return self.can_create

    def get_doc(self, payload):
        def insert():
            row = {"read": 1, "export": 1, **payload}
            assert row.pop("doctype") == "Custom DocPerm"
            if self.break_insert and row["role"] == "Physician":
                row["write"] = 1
            self.overlay.append(row)
            self.events.append(f"insert:{row['role']}")
        return SimpleNamespace(insert=insert)

    def clear_cache(self, *, doctype):
        assert doctype == "File"
        self.events.append("clear")
        if not self.stale:
            self.cached = None

    def rollback(self):
        self.events.append("rollback")
        self.overlay = copy.deepcopy(self.persisted_overlay)
        self.after_commit.clear()

    def commit(self):
        self.events.append("commit")
        self.persisted_overlay = copy.deepcopy(self.overlay)
        while self.after_commit:
            self.after_commit.pop(0)()


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), "File Share provisioner missing")
        spec = importlib.util.spec_from_file_location("provision_physician_file_share", SCRIPT)
        self.provision = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", [str(APP), *sys.path]):
            spec.loader.exec_module(self.provision)
        self.frappe = FakeFrappe()
        self.enrolled = self.enterContext(patch.object(
            self.provision.production_enrollment, "verify_production_enrollment", return_value=True,
        ))

    def test_default_reports_pending_without_mutating(self):
        self.assertEqual(self.provision.reconcile(self.frappe), {
            "site": SITE, "status": "pending", "doctype": "File", "role": "Physician",
            "permlevel": 0, "if_owner": 1, "permissions": ["read", "share"],
        })
        self.assertEqual(self.frappe.events, [])
        self.enrolled.assert_not_called()

    def test_first_overlay_preserves_stock_and_adds_only_exact_grant(self):
        stock = copy.deepcopy(self.frappe.stock)
        self.assertEqual(self.provision.reconcile(self.frappe, **APPLY)["status"], "ready")
        self.assertEqual(self.frappe.stock, stock)
        all_flags = {right: 0 for right in (*RIGHTS, "mask")}
        self.assertEqual(self.frappe.overlay, [
            {**all_flags, "permlevel": 0, "if_owner": 0, **row} for row in stock
        ] + [PHYSICIAN])
        self.assertEqual(self.frappe.events, [
            "insert:All", "insert:System Manager", "insert:Physician", "validate",
        ])
        self.frappe.commit()
        self.assertEqual(self.frappe.events[-2:], ["commit", "clear"])
        self.assertEqual(self.frappe.get_meta("File").permissions, self.frappe.overlay)

    def test_matching_overlay_is_not_rewritten_and_repeat_apply_is_noop(self):
        original = [dict(ALL, name="all-existing"), dict(MANAGER, name="manager-existing")]
        self.frappe.overlay = copy.deepcopy(original)
        self.provision.reconcile(self.frappe, **APPLY)
        self.frappe.commit()
        self.assertEqual(self.frappe.overlay, [*original, PHYSICIAN])
        self.frappe.events.clear()
        self.assertEqual(self.provision.reconcile(self.frappe, **APPLY)["status"], "ready")
        self.assertEqual(self.frappe.events, [])

    def test_apply_requires_confirmation_enrollment_and_native_create(self):
        for kwargs in ({"apply": True}, {"confirm_single_clinic": True},
                       {"apply": "yes", "confirm_single_clinic": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.provision.reconcile(self.frappe, **kwargs)
        self.enrolled.return_value = False
        with self.assertRaises(ValueError):
            self.provision.reconcile(self.frappe, **APPLY)
        self.enrolled.assert_called_once()
        self.assertEqual(self.enrolled.call_args.args[:2], (SITE, "/sites/clinic.example/private"))
        self.enrolled.return_value = True
        self.frappe.can_create = False
        with self.assertRaises(ValueError):
            self.provision.reconcile(self.frappe, **APPLY)
        self.assertEqual(self.frappe.events, [])

    def test_refuses_stock_overlay_and_role_drift(self):
        for source, rows in (
            ("stock", [dict(ALL, share=1), MANAGER]),
            ("stock", [ALL, MANAGER, ALL]),
            ("overlay", [ALL, MANAGER, dict(PHYSICIAN, if_owner=0)]),
            ("overlay", [ALL, MANAGER, dict(PHYSICIAN, permlevel=1)]),
            ("overlay", [ALL, MANAGER, dict(PHYSICIAN, export=1)]),
            ("overlay", [ALL, MANAGER, dict(PHYSICIAN, share="1")]),
            ("overlay", [ALL, MANAGER, PHYSICIAN, PHYSICIAN]),
            ("overlay", [ALL, PHYSICIAN]),
            ("overlay", [ALL, MANAGER, dict(ALL, role="Unreviewed")]),
            ("roles", []),
            ("roles", [{"name": "Physician", "role_name": "Physician", "disabled": 1}]),
        ):
            with self.subTest(source=source, rows=rows):
                fake = FakeFrappe()
                setattr(fake, source, copy.deepcopy(rows))
                with self.assertRaises(ValueError):
                    self.provision.reconcile(fake, **APPLY)
                self.assertEqual(fake.events, [])

    def test_refuses_cached_drift_before_write(self):
        self.frappe.cached = SimpleNamespace(permissions=[ALL, MANAGER, PHYSICIAN])
        with self.assertRaisesRegex(ValueError, "Cached"):
            self.provision.reconcile(self.frappe, **APPLY)
        self.assertEqual(self.frappe.events, [])

    def test_rolls_back_when_fresh_grants_do_not_match(self):
        self.frappe.break_insert = True
        with self.assertRaises(ValueError):
            self.provision.reconcile(self.frappe, **APPLY)
        self.assertEqual(self.frappe.overlay, [])
        self.assertEqual(self.frappe.events[-2:], ["rollback", "clear"])
        self.assertEqual(self.frappe.after_commit, [])

    def test_post_commit_rejects_still_stale_cache(self):
        self.provision.reconcile(self.frappe, **APPLY)
        self.frappe.stale = True
        with self.assertRaises(self.provision.CommittedVerificationError):
            self.frappe.commit()
        self.assertIn(PHYSICIAN, self.frappe.persisted_overlay)


if __name__ == "__main__":
    unittest.main()

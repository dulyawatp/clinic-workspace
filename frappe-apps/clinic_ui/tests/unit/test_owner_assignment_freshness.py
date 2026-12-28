import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.runtime import owner_assignment_freshness as freshness


RUNTIME = Path(__file__).parents[2] / "clinic_ui" / "runtime"


class OwnerAssignmentFreshnessModuleTests(unittest.TestCase):
    def test_fresh_database_locking_helper_exists_in_private_runtime(self):
        path = RUNTIME / "owner_assignment_freshness.py"
        self.assertTrue(path.is_file(), "fresh DB locking helper is not implemented")
        spec = importlib.util.spec_from_file_location(
            "owner_assignment_freshness_under_test", path,
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(
            getattr(module, "lock_assignment_database_facts", None)
        ))

    def test_locked_facts_corroborate_custom_staff_without_manager_roles(self):
        self._assert_locked_release()

    def test_locked_opted_in_release_requires_current_creator_and_exact_target_roles(self):
        for target_roles, drift, expected in (
            (("Healthcare Administrator",), None, True),
            (("Healthcare Administrator", "Clinic Reception Patient Reader"), None, True),
            (("Healthcare Administrator", "Reception"), None, False),
            (("healthcare administrator",), None, False),
            (("Healthcare Administrator",), "disabled", False),
            (("Healthcare Administrator",), "right", False),
        ):
            with self.subTest(target_roles=target_roles, drift=drift):
                self._assert_locked_release(
                    include_creator=True, target_roles=target_roles, drift=drift, expected=expected,
                )

    def test_locked_pharmacy_release_checks_exact_direct_target_roles(self):
        for target_roles, expected in (
            (("Stock Manager",), True),
            (("Stock Manager", "Clinic Pharmacy Batch Creator", "Clinic Pharmacy Purchasing"), True),
            (("stock manager",), False),
            (("Stock Manager", "Reception"), False),
            (("Clinic Pharmacy Purchasing",), False),
            (("Reception", "clinic pharmacy batch creator"), False),
            (("Reception",), True),
        ):
            with self.subTest(target_roles=target_roles):
                self._assert_locked_release(
                    include_creator=True, include_pharmacy=True,
                    target_roles=target_roles, expected=expected,
                )

    def test_pharmacy_reader_release_requires_exact_direct_target_roles(self):
        for target_roles, expected in (
            (("Stock Manager",), True),
            (("Stock Manager", "Clinic Pharmacy Batch Reader"), True),
            (("Stock Manager", "clinic pharmacy batch reader"), False),
            (("Stock Manager", "Reception"), False),
            (("Clinic Pharmacy Batch Reader",), False),
            (("Reception", "Clinic Pharmacy Batch Reader"), False),
            (("Reception",), True),
        ):
            with self.subTest(target_roles=target_roles):
                self._assert_locked_release(
                    include_creator=True, include_pharmacy=True, include_batch_reader=True,
                    target_roles=target_roles, expected=expected,
                )

    def test_payment_method_selector_release_checks_locked_direct_roles(self):
        selector = "Clinic Pharmacy Payment Method Selector"
        for target_roles, expected in (
            (("Stock Manager",), True),
            (("Stock Manager", selector), True),
            (("Stock Manager", selector.lower()), False),
            ((selector,), False),
        ):
            with self.subTest(target_roles=target_roles):
                self._assert_locked_release(
                    include_creator=True, include_pharmacy=True, include_batch_reader=True,
                    include_payment_method_selector=True, target_roles=target_roles, expected=expected,
                )

    def test_account_reader_release_checks_locked_direct_roles(self):
        reader = "Clinic Pharmacy Account Reader"
        for roles, expected in (
            (("Stock Manager", reader), True),
            (("Stock Manager", reader.lower()), False),
            (("Reception",), True),
            ((reader,), False),
        ):
            with self.subTest(roles=roles):
                self._assert_locked_release(
                    include_creator=True, include_pharmacy=True, include_batch_reader=True,
                    include_payment_method_selector=True, include_account_reader=True,
                    target_roles=roles, expected=expected,
                )

    def test_locked_catalog_accepts_132_custom_permissions(self):
        self._assert_locked_release(include_creator=True, custom_count=132)

    def test_locked_full_editor_catalog_and_prior_pin(self):
        path = Path(__file__).parents[4] / "deploy/clinic-site-template/manifest.json"
        full = json.loads(path.read_text())["owner_assignment_catalog"]
        editor_key = "REC_PATIENT_EDITOR"
        editor = full[editor_key]["role"]
        prior = {key: value for key, value in full.items() if key != editor_key}
        self.assertEqual((len(prior), len(full)), (28, 29))
        rec = "Healthcare Administrator"
        for catalog, roles, drift, expected, catalog_matches in (
            (full, (rec,), None, True, True),
            (full, (rec, editor), None, True, True),
            (prior, (rec, editor), None, False, True),
            (prior, (rec,), None, True, True),
            (full, (editor,), None, False, True),
            (full, ("Stock Manager", editor), None, False, True),
            (full, (rec,), "editor_read", False, False),
        ):
            with self.subTest(size=len(catalog), roles=roles, drift=drift):
                facts = self._assert_locked_release(
                    include_creator=True, catalog=catalog, target_roles=roles, drift=drift, expected=expected,
                )
                self.assertIs(facts["catalog_matches"], catalog_matches)
                if catalog_matches:
                    self.assertEqual(facts["catalog"], {key: (row["role"],) for key, row in catalog.items()})
                if expected:
                    self.assertEqual(editor_key in assignment.assignment_allowed_keys(roles, facts["catalog"]),
                                     catalog is full)
        for roles in (("Stock Manager",), ("Clinic Cashier",), ("Physician",)):
            with self.subTest(roles=roles):
                before = self._assert_locked_release(include_creator=True, catalog=prior, target_roles=roles)
                after = self._assert_locked_release(include_creator=True, catalog=full, target_roles=roles)
                prior_choices = assignment.assignment_allowed_keys(roles, before["catalog"])
                self.assertTrue(prior_choices)
                self.assertEqual(assignment.assignment_allowed_keys(roles, after["catalog"]), prior_choices)

    def test_pharmacy_target_match_rejects_mixed_direct_roles(self):
        catalog = assignment.release_catalog_definition(include_creator=True)
        reviewed = assignment.site_catalog_definition()
        catalog.update({key: reviewed[key] for key in ("PHA_BATCH_CREATOR", "PHA_PURCHASING")})
        self.assertFalse(freshness.assignment_target_matches(
            "owner@example.test", "worker@example.test", ("Stock Manager", "Reception"), catalog,
        ))

    def _assert_locked_release(self, *, include_creator=False, include_pharmacy=False,
                                include_batch_reader=False, include_payment_method_selector=False,
                                include_account_reader=False,
                                target_roles=("Reception",),
                                drift=None, expected=True, custom_count=1, catalog=None):
        actor, target = "custom@example.test", "peer@example.test"
        if catalog is None:
            catalog = assignment.release_catalog_definition(include_creator=include_creator)
        if include_pharmacy:
            reviewed = assignment.site_catalog_definition()
            catalog.update({key: reviewed[key] for key in ("PHA_BATCH_CREATOR", "PHA_PURCHASING")})
        if include_batch_reader:
            catalog["PHA_BATCH_READER"] = {
                "role": "Clinic Pharmacy Batch Reader", "desk_access": 0, "permlevel": 0,
                "permissions": {"Batch": {"read": True}},
            }
        if include_payment_method_selector:
            catalog["PHA_PAYMENT_METHOD_SELECTOR"] = {
                "role": "Clinic Pharmacy Payment Method Selector", "desk_access": 0, "permlevel": 0,
                "permissions": {"Mode of Payment": {"select": True}},
            }
        if include_account_reader:
            catalog["PHA_ACCOUNT_READER"] = {
                "role": "Clinic Pharmacy Account Reader", "desk_access": 0, "permlevel": 0,
                "permissions": {"Account": {"read": True}},
            }
        creator = "Clinic Reception Patient Creator"
        requested_roles = []

        class Cursor:
            def execute(self, sql, args=None):
                if "information_schema.tables" in sql:
                    return
                if "FROM `tabUser`" in sql:
                    self.rows = [dict(name=name, modified="v1", enabled=1, user_type="System User")
                                 for name in (actor, target)]
                elif "FROM `tabHas Role`" in sql:
                    self.rows = [dict(parent=actor, parentfield="roles", role="Custom Staff Editor")]
                    self.rows.extend(dict(parent=target, parentfield="roles", role=role)
                                     for role in target_roles)
                elif "FROM `tabRole`" in sql:
                    requested_roles.extend(args)
                    self.rows = [dict(name=role, disabled=int(role == creator and drift == "disabled"),
                                      desk_access=0, is_custom=1,
                                      restrict_to_domain=None, owner="Administrator") for role in args]
                elif "FROM `tabDocPerm`" in sql or "FROM `tabCustom DocPerm`" in sql:
                    rows = custom if "FROM `tabCustom DocPerm`" in sql else standard
                    limit = int(sql.split(" LIMIT ")[1].split()[0])
                    self.rows = rows[:limit]
                else:
                    raise AssertionError(sql)

            def fetchone(self):
                return ("InnoDB",)

            def close(self):
                pass

        class Connection:
            cursor = Cursor

        standard = [{"parent": "User", "role": "Custom Staff Editor"}]
        standard.extend(
            {"parent": parent, "role": definition["role"], "permlevel": definition["permlevel"],
             "if_owner": int(definition.get("if_owner", False)), **rights}
            for definition in catalog.values() for parent, rights in definition["permissions"].items()
        )
        standard.extend(
            {"parent": row["doctype"], "role": definition["role"],
             **{key: value for key, value in row.items() if key != "doctype"}}
            for definition in catalog.values() for row in definition.get("additional_permissions", ())
        )
        if drift == "right":
            next(row for row in standard if row["role"] == creator)["read"] = 1
        if not include_creator:
            standard.append({"parent": "User", "role": creator, "impersonate": 1})
        custom = [{"parent": "Workspace", "role": "Reception", "name": f"custom-{idx:04d}"}
                  for idx in range(custom_count)]
        editor = assignment.REVIEWED_CATALOG["REC_PATIENT_EDITOR"]["role"]
        if "ACCOUNTING_SETUP" in catalog:
            custom.extend(row for row in standard if row["parent"] == "Patient")
            standard = [row for row in standard if row["parent"] != "Patient"]
            if "REC_PATIENT_EDITOR" not in catalog:
                custom.append({"parent": "Patient", "role": editor, "permlevel": 0,
                               "if_owner": 0, "write": 1})
            if drift == "editor_read":
                next(row for row in custom if row["role"] == editor)["read"] = 1
        with (
            patch.object(freshness, "_require_repeatable_read_transaction"),
            patch.object(freshness, "_require_index"),
            patch.object(freshness, "_require_primary"),
            patch.object(freshness, "_fetch_dicts", side_effect=lambda cursor: cursor.rows),
        ):
            facts = freshness.lock_assignment_database_facts(
                Connection(), actor=actor, target=target, target_version="v1",
                site_catalog=catalog,
            )
        self.assertIs(creator in requested_roles, include_creator)
        self.assertIs(facts["database_facts_match"], expected)
        self.assertEqual(facts["actor_roles"], ("Custom Staff Editor",))
        self.assertEqual(facts["role_rows"]["Custom Staff Editor"]["owner"], "Administrator")
        self.assertEqual(facts["permission_rows"], (standard, custom))
        self.assertIs(facts["native_policy_attested"], False)
        return facts

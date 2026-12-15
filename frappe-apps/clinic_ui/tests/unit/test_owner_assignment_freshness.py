import importlib.util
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
        actor, target = "custom@example.test", "peer@example.test"
        catalog = {key: (assignment.REVIEWED_CATALOG[key]["role"],)
                   for key in assignment.OWNER_ASSIGNMENT_VERIFIED_KEYS}

        class Cursor:
            def execute(self, sql, args):
                if "information_schema.tables" in sql:
                    return
                if "FROM `tabUser`" in sql:
                    self.rows = [dict(name=name, modified="v1", enabled=1, user_type="System User")
                                 for name in (actor, target)]
                elif "FROM `tabHas Role`" in sql:
                    self.rows = [dict(parent=name, parentfield="roles", role=role)
                                 for name, role in ((actor, "Custom Staff Editor"),
                                                    (target, "Reception"))]
                elif "FROM `tabRole`" in sql:
                    self.rows = [dict(name=role, disabled=0, desk_access=0, is_custom=1,
                                      restrict_to_domain=None, owner="Administrator") for role in args]
                else:
                    raise AssertionError(sql)

            def fetchone(self):
                return ("InnoDB",)

            def close(self):
                pass

        class Connection:
            cursor = Cursor

        standard = [{"parent": "User", "role": "Custom Staff Editor"}]
        custom = [{"parent": "Workspace", "role": "Reception"}]
        with (
            patch.object(freshness, "_require_repeatable_read_transaction"),
            patch.object(freshness, "_require_index"),
            patch.object(freshness, "_require_primary"),
            patch.object(freshness, "_fetch_dicts", side_effect=lambda cursor: cursor.rows),
            patch.object(freshness, "lock_bounded_primary_rows", side_effect=(standard, custom)),
            patch.object(freshness, "_resolved_verified_catalog", return_value=catalog),
        ):
            facts = freshness.lock_assignment_database_facts(
                Connection(), actor=actor, target=target, target_version="v1",
                site_catalog=assignment.release_catalog_definition(),
            )
        self.assertIs(facts["database_facts_match"], True)
        self.assertEqual(facts["actor_roles"], ("Custom Staff Editor",))
        self.assertEqual(facts["role_rows"]["Custom Staff Editor"]["owner"], "Administrator")
        self.assertEqual(facts["permission_rows"], (standard, custom))
        self.assertIs(facts["native_policy_attested"], False)

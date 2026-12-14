import importlib.util
from pathlib import Path
import unittest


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

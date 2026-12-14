import importlib
import unittest


PATCH_MODULE = "clinic_ui.patches.v0_0_1_patient_contact_indexes"


class PatientContactIndexesRendererTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.patch = importlib.import_module(PATCH_MODULE)

    def test_only_add_and_drop_renderers_are_public(self):
        self.assertEqual(
            {
                name for name in vars(self.patch)
                if not name.startswith("_")
            },
            {"add_indexes_sql", "drop_indexes_sql"},
        )

    def test_renderers_are_two_separate_full_nonunique_native_indexes(self):
        self.assertEqual(
            self.patch.add_indexes_sql(),
            "ALTER TABLE `tabPatient` NOWAIT "
            "ADD INDEX `clinic_patient_mobile_idx` (`mobile`), "
            "ADD INDEX `clinic_patient_email_idx` (`email`), "
            "ALGORITHM=NOCOPY, LOCK=NONE",
        )
        self.assertEqual(
            self.patch.drop_indexes_sql(),
            "ALTER TABLE `tabPatient` NOWAIT "
            "DROP INDEX `clinic_patient_mobile_idx`, "
            "DROP INDEX `clinic_patient_email_idx`, "
            "ALGORITHM=NOCOPY, LOCK=NONE",
        )

    def test_renderers_have_no_schema_change_or_fallback(self):
        for sql in (self.patch.add_indexes_sql(), self.patch.drop_indexes_sql()):
            upper = sql.upper()
            for forbidden in (
                "UNIQUE", "IF EXISTS", "IF NOT EXISTS", "GENERATED",
                "VIRTUAL", "EXECUTE", "BACKFILL", "CREATE COLUMN",
            ):
                with self.subTest(forbidden=forbidden):
                    self.assertNotIn(forbidden, upper)


if __name__ == "__main__":
    unittest.main()

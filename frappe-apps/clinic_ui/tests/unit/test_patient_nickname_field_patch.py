import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch


PATCH_MODULE = "clinic_ui.patches.v0_0_1_patient_nickname_field"


class PatientNicknameFieldPatchTests(unittest.TestCase):
    def setUp(self):
        self.custom_field = None
        self.effective_field = None
        self.native_docfield = False
        self.meta_calls = []
        self.inserted = []
        self.frappe = SimpleNamespace(
            db=SimpleNamespace(exists=self.exists),
            get_doc=self.get_doc,
            get_meta=self.get_meta,
        )
        self.frappe.db.exists = Mock(side_effect=self.exists)
        self.frappe.get_doc = Mock(side_effect=self.get_doc)
        self.frappe.get_meta = Mock(side_effect=self.get_meta)
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            self.patch = importlib.import_module(PATCH_MODULE)
            self.addCleanup(lambda: sys.modules.pop(PATCH_MODULE, None))

    def exists(self, doctype, filters):
        if doctype == "Custom Field":
            return "Patient-custom_nickname" if self.custom_field is not None else None
        if doctype == "DocField":
            return "Patient-custom_nickname" if self.native_docfield else None
        raise AssertionError("unexpected doctype: %s" % doctype)

    def get_meta(self, doctype, cached=True):
        self.assertEqual(doctype, "Patient")
        self.meta_calls.append((doctype, cached))
        return SimpleNamespace(get_field=lambda name: self.effective_field if name == "custom_nickname" else None)

    def get_doc(self, *args):
        if len(args) == 2:
            self.assertEqual(args, ("Custom Field", "Patient-custom_nickname"))
            return self.custom_field
        fields = args[0]
        doc = SimpleNamespace(**fields, insert=Mock())
        def insert():
            self.inserted.append(fields.copy())
            self.custom_field = SimpleNamespace(**fields)
            self.effective_field = SimpleNamespace(
                fieldname=fields["fieldname"], label=fields["label"],
                fieldtype=fields["fieldtype"], options=fields["options"],
                reqd=fields["reqd"], permlevel=fields["permlevel"],
            )
        doc.insert.side_effect = insert
        return doc

    def run_patch(self):
        with patch.dict(sys.modules, {"frappe": self.frappe}):
            self.patch.execute()

    def test_absent_field_inserts_one_optional_patient_nickname_custom_field(self):
        self.run_patch()

        self.assertEqual(len(self.inserted), 1)
        self.assertEqual(self.meta_calls, [("Patient", False)])
        self.assertEqual(self.inserted[0], {
            "doctype": "Custom Field",
            "dt": "Patient",
            "fieldname": "custom_nickname",
            "label": "Nickname",
            "fieldtype": "Data",
            "options": "",
            "reqd": 0,
            "permlevel": 0,
        })

    def test_compatible_field_with_none_options_and_translated_label_is_noop(self):
        self.custom_field = SimpleNamespace(
            doctype="Custom Field", dt="Patient", fieldname="custom_nickname",
            label="ชื่อเล่น", fieldtype="Data", options=None, reqd=0, permlevel=0,
        )
        self.effective_field = SimpleNamespace(
            fieldname="custom_nickname", label="ชื่อเล่น", fieldtype="Data",
            options=None, reqd=0, permlevel=0,
        )

        self.run_patch()

        self.assertEqual(self.inserted, [])

    def test_running_again_after_creation_is_a_noop(self):
        self.run_patch()
        self.run_patch()

        self.assertEqual(len(self.inserted), 1)

    def test_incompatible_custom_field_fails_closed_without_repair(self):
        for attr, value in (
            ("fieldtype", "Link"), ("reqd", 1), ("options", "Patient"),
            ("permlevel", 1),
        ):
            with self.subTest(attr=attr):
                self.custom_field = SimpleNamespace(
                    doctype="Custom Field", dt="Patient", fieldname="custom_nickname",
                    label="Nickname", fieldtype="Data", options="", reqd=0, permlevel=0,
                )
                setattr(self.custom_field, attr, value)
                self.effective_field = self.custom_field
                self.inserted.clear()
                with self.assertRaises(RuntimeError):
                    self.run_patch()
                self.assertEqual(self.inserted, [])

    def test_non_custom_field_collision_fails_closed(self):
        self.effective_field = SimpleNamespace(
            fieldname="custom_nickname", fieldtype="Data", options="", reqd=0, permlevel=0
        )

        with self.assertRaises(RuntimeError):
            self.run_patch()

        self.assertEqual(self.inserted, [])

    def test_native_docfield_collision_fails_even_with_custom_field_record(self):
        self.custom_field = SimpleNamespace(
            doctype="Custom Field", dt="Patient", fieldname="custom_nickname",
            label="Nickname", fieldtype="Data", options="", reqd=0, permlevel=0,
        )
        self.effective_field = SimpleNamespace(
            fieldname="custom_nickname", label="Nickname", fieldtype="Data",
            options="", reqd=0, permlevel=0,
        )
        self.native_docfield = True

        with self.assertRaises(RuntimeError):
            self.run_patch()

        self.assertEqual(self.inserted, [])


if __name__ == "__main__":
    unittest.main()

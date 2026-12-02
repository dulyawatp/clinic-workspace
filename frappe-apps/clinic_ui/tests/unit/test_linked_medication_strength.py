import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime.frappe_gateway import Gateway, LinkedFieldAccessError


class MedicationStrengthTests(unittest.TestCase):
    def setUp(self):
        self.frappe = Mock()
        self.frappe.PermissionError = PermissionError
        self.frappe.DoesNotExistError = LookupError
        self.gateway = Gateway(self.frappe)
        self.row = {"medication": "MED", "strength": 10, "strength_uom": "MG"}
        self.medication = SimpleNamespace(
            strength=10, strength_uom="MG", disabled=0, is_orderable=1,
            default_interval_uom="Day",
            check_permission=Mock(),
        )
        self.uom = SimpleNamespace(check_permission=Mock())
        self.frappe.get_doc.side_effect = lambda doctype, name, **kw: {
            "Medication": self.medication, "UOM": self.uom,
        }[doctype]
        self.meta = SimpleNamespace(get_field=lambda name: SimpleNamespace(
            fieldtype={"strength": "Float", "interval": "Int", "drug_name": "Data",
                       "interval_uom": "Select", "default_interval_uom": "Select"}.get(name, "Link"),
            options="UOM",
        ))
        self.gateway._linked_fields = Mock(return_value=self.meta)
        self.gateway._linked_medication_pair = Mock(return_value=(
            SimpleNamespace(item_name="Serum"), self.meta,
        ))

    def test_matching_pair_locks_master(self):
        self.assertEqual(self.gateway._linked_medication_strength(self.row, lock=True), (10, "MG"))
        self.frappe.get_doc.assert_any_call("Medication", "MED", for_update=True)
        self.uom.check_permission.assert_called_once_with("read")

    def test_denied_uom_and_masked_fields_fail_closed(self):
        self.uom.check_permission.side_effect = PermissionError()
        with self.assertRaises(PermissionError):
            self.gateway._linked_medication_strength(self.row)
        self.uom.check_permission.side_effect = None
        self.gateway._linked_fields.side_effect = LinkedFieldAccessError("masked")
        with self.assertRaises(LinkedFieldAccessError):
            self.gateway._linked_medication_strength(self.row)

    def test_partial_invalid_or_mismatched_pair_fails(self):
        for strength, uom in ((None, "MG"), (10, None), (-1, "MG"), (float("nan"), "MG"), (11, "MG"), (10, "ML")):
            with self.subTest(strength=strength, uom=uom):
                with self.assertRaises(LinkedEncounterError):
                    self.gateway._linked_medication_strength({**self.row, "strength": strength, "strength_uom": uom})

    def test_source_and_child_field_masks_deny_strength(self):
        self.gateway._linked_fields = Gateway._linked_fields.__get__(self.gateway)
        self.frappe.session.user = "doctor"
        for masked_doctype in ("Medication", "Drug Prescription"):
            for masked_field in ("strength", "strength_uom"):
                def meta(doctype):
                    return SimpleNamespace(
                        get_permlevel_access=lambda *args, **kwargs: [0],
                        get_masked_fields=lambda: (
                            [SimpleNamespace(fieldname=masked_field)]
                            if doctype == masked_doctype else []
                        ),
                        get_field=lambda field: SimpleNamespace(
                            permlevel=0, fieldtype="Float" if field == "strength" else "Link",
                            options="UOM",
                        ),
                    )
                self.frappe.get_meta.side_effect = meta
                with self.subTest(doctype=masked_doctype, field=masked_field):
                    with self.assertRaises(LinkedFieldAccessError):
                        self.gateway._linked_medication_strength(self.row)

    def test_absent_pair_stays_supported(self):
        self.assertIsNone(self.gateway._linked_medication_strength({"medication": "MED"}))

    def test_eligibility_requires_same_authorized_pair(self):
        row = {**self.row, "drug_code": "ITEM", "dosage": "DOSE",
               "period": "PERIOD", "dosage_form": "FORM", "update_schedule": 1}
        self.assertTrue(self.gateway._linked_medication_supported(row, row.keys()))
        self.medication.strength = 11
        self.assertFalse(self.gateway._linked_medication_supported(row, row.keys()))
        self.medication.strength = 10
        self.uom.check_permission.side_effect = PermissionError()
        self.assertFalse(self.gateway._linked_medication_supported(row, row.keys()))

    def test_native_derived_fields_match_and_overrides_rejected(self):
        row = {**self.row, "drug_code": "ITEM", "dosage": "DOSE",
               "period": "PERIOD", "dosage_form": "FORM", "update_schedule": 1,
               "drug_name": "Serum", "interval_uom": "Day"}
        self.assertTrue(self.gateway._linked_medication_supported(row, row.keys()))
        for overrides in ({"drug_name": "Wrong"}, {"interval_uom": "Hour"}, {"interval": 1}):
            changed = {**row, **overrides}
            self.assertFalse(self.gateway._linked_medication_supported(changed, changed.keys()))

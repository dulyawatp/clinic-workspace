"""Unit coverage for unwired native Patient registration primitives."""

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from clinic_ui.core import patient_write
from clinic_ui.runtime.frappe_gateway import Gateway


class PatientRegistrationPrepareTests(unittest.TestCase):
    def setUp(self):
        self.nickname_field = SimpleNamespace(
            fieldtype="Data", reqd=0, permlevel=0, options=""
        )
        self.doc = SimpleNamespace(insert=Mock())
        self.doc.before_insert = Mock()
        self.meta = SimpleNamespace(get_field=Mock(return_value=self.nickname_field))
        self.frappe = SimpleNamespace(
            new_doc=Mock(return_value=self.doc),
            get_meta=Mock(return_value=self.meta),
            db=SimpleNamespace(commit=Mock(), get_value=Mock()),
        )
        self.gateway = Gateway(self.frappe)
        self.addCleanup(self.doc.insert.assert_not_called)
        self.addCleanup(self.frappe.db.commit.assert_not_called)

    def fields(self, **overrides):
        return patient_write.validate_registration_create(
            {
                "operation_key": "op-0123456789abcdef",
                "first_name": "มะลิ",
                "sex": "Female",
                "mobile": "(081) 234-5678",
                **overrides,
            }
        )["fields"]

    def prepare(self, fields):
        prepare = getattr(self.gateway, "prepare_native_patient_registration", None)
        self.assertTrue(callable(prepare), "registration mapper is missing")
        return prepare(fields)

    def fresh_doc(self, *, expect_insert=False):
        doc = SimpleNamespace(insert=Mock(), before_insert=Mock())
        self.frappe.new_doc.return_value = doc
        if not expect_insert:
            self.addCleanup(doc.insert.assert_not_called)
        return doc

    def insert_registration(self, doc):
        insert = getattr(self.gateway, "insert_native_patient_registration", None)
        self.assertTrue(callable(insert), "ordinary registration insert is missing")
        return insert(doc)

    def test_maps_validated_contacts_without_deriving_a_surname(self):
        fields = self.fields(
            email="mali@example.test", nickname="ลิ", dob="1990-01-02"
        )
        fields.update(
            customer="Customer 1", address_line1="Address 1", user_id="User 1",
            invite_user=1, phone="999999999",
        )

        doc = self.prepare(fields)

        self.assertIs(doc, self.doc)
        self.frappe.new_doc.assert_called_once_with("Patient")
        self.doc.before_insert.assert_not_called()
        self.frappe.get_meta.assert_called_once_with("Patient", cached=False)
        self.meta.get_field.assert_called_once_with("custom_nickname")
        self.assertEqual(doc.first_name, "มะลิ")
        self.assertEqual(doc.sex, "Female")
        self.assertEqual(doc.dob, "1990-01-02")
        self.assertEqual(doc.mobile, "0812345678")
        self.assertEqual(doc.email, "mali@example.test")
        self.assertEqual(doc.custom_nickname, "ลิ")
        self.assertEqual(doc.invite_user, 0)
        for field in ("last_name", "customer", "address_line1", "user_id", "phone"):
            self.assertFalse(hasattr(doc, field), field)

    def test_preserves_surname_and_omits_absent_optional_values(self):
        self.nickname_field.options = None

        doc = self.prepare(self.fields(last_name="ใจดี", mobile="212345678"))

        self.assertEqual(doc.last_name, "ใจดี")
        self.assertEqual(doc.mobile, "212345678")
        for field in ("dob", "email", "phone", "custom_nickname"):
            self.assertFalse(hasattr(doc, field), field)

    def test_ordinary_maps_distinct_and_identical_phone_without_applying_mobile_rules(self):
        for phone in ("+66 2 123 4567", "0812345678"):
            with self.subTest(phone=phone):
                self.fresh_doc()
                doc = self.gateway.prepare_native_patient_registration(
                    {**self.fields(), "phone": phone}, ordinary=True,
                )
                self.assertEqual(doc.phone, phone)
                self.assertEqual(doc.mobile, "0812345678")

    def test_rejects_unusable_nickname_schema_even_without_nickname(self):
        for field in (
            None,
            SimpleNamespace(fieldtype="Link", reqd=0, permlevel=0, options=""),
            SimpleNamespace(fieldtype="Data", reqd=1, permlevel=0, options=""),
            SimpleNamespace(fieldtype="Data", reqd=0, permlevel=1, options=""),
            SimpleNamespace(fieldtype="Data", reqd=0, permlevel=0, options="Email"),
        ):
            with self.subTest(field=field):
                self.meta.get_field.return_value = field
                with self.assertRaises(patient_write.UnsafeSideEffect):
                    self.prepare(self.fields())
                self.assertFalse(hasattr(self.doc, "mobile"))

    def test_rejects_nonblank_document_nickname_before_mapping(self):
        for nickname in (None, "ลิ"):
            with self.subTest(nickname=nickname):
                doc = self.fresh_doc()
                doc.custom_nickname = "injected"
                with self.assertRaises(patient_write.UnsafeSideEffect):
                    self.prepare(self.fields(nickname=nickname))
                self.assertEqual(doc.custom_nickname, "injected")
                self.assertFalse(hasattr(doc, "mobile"))
                doc.before_insert.assert_not_called()

    def test_rejects_nonblank_metadata_default_even_on_blank_document(self):
        for nickname in (None, "ลิ"):
            with self.subTest(nickname=nickname):
                self.nickname_field.default = "injected"
                doc = self.fresh_doc()
                doc.custom_nickname = ""
                with self.assertRaises(patient_write.UnsafeSideEffect):
                    self.prepare(self.fields(nickname=nickname))
                self.assertEqual(doc.custom_nickname, "")
                self.assertFalse(hasattr(doc, "mobile"))

    def test_accepts_blank_nickname_defaults(self):
        for blank in (None, ""):
            with self.subTest(blank=blank):
                self.nickname_field.default = blank
                self.fresh_doc().custom_nickname = blank
                doc = self.prepare(self.fields())
                self.assertEqual(doc.custom_nickname, blank)
                self.assertEqual(doc.mobile, "0812345678")

    def test_rejects_missing_or_noncanonical_adapter_mobile(self):
        for bad_mobile in (
            None, 812345678, "081-2345678", "๐๘๑๒๓๔๕๖๗๘",
            "12345678", "12345678901", "0812345678\n",
        ):
            with self.subTest(mobile=bad_mobile):
                fields = self.fields(email="mali@example.test")
                if bad_mobile is None:
                    del fields["mobile"]
                else:
                    fields["mobile"] = bad_mobile
                with self.assertRaises(patient_write.WriteInputError):
                    self.prepare(fields)
                self.assertFalse(hasattr(self.doc, "mobile"))
                self.assertFalse(hasattr(self.doc, "email"))

    def test_rejects_construction_defaults_before_mapping_contacts(self):
        for field, value in (
            ("email", "default@example.test"),
            ("mobile", "111222333"),
            ("customer", "Default Customer"),
            ("address_line1", "Default Address"),
        ):
            with self.subTest(field=field):
                doc = self.fresh_doc()
                setattr(doc, field, value)
                with self.assertRaises(patient_write.UnsafeSideEffect) as raised:
                    self.prepare(self.fields(email="mali@example.test", nickname="ลิ"))
                self.assertEqual(raised.exception.args, (field,))
                self.assertEqual(getattr(doc, field), value)
                self.assertFalse(hasattr(doc, "custom_nickname"))
                self.frappe.get_meta.assert_not_called()
                doc.before_insert.assert_not_called()

    def test_ordinary_registration_clears_only_native_country_default(self):
        doc = self.fresh_doc()
        doc.country = "Thailand"

        prepared = self.gateway.prepare_native_patient_registration(
            self.fields(), ordinary=True
        )

        self.assertIs(prepared, doc)
        self.assertEqual(doc.country, "")
        self.assertFalse(hasattr(doc, "address_line1"))

    def test_ordinary_registration_still_refuses_other_trigger_defaults(self):
        doc = self.fresh_doc()
        doc.country = "Thailand"
        doc.address_line1 = "Injected address"

        with self.assertRaises(patient_write.UnsafeSideEffect) as raised:
            self.gateway.prepare_native_patient_registration(
                self.fields(), ordinary=True
            )

        self.assertEqual(raised.exception.args, ("address_line1",))

    def test_injected_country_default_remains_refused_outside_ordinary_mode(self):
        doc = self.fresh_doc()
        doc.country = "Thailand"

        with self.assertRaises(patient_write.UnsafeSideEffect) as raised:
            self.gateway.prepare_native_patient_registration(self.fields())

        self.assertEqual(raised.exception.args, ("country",))

    def test_disables_pinned_native_invitation_default_before_mapping(self):
        doc = self.fresh_doc()
        doc.invite_user = 1
        self.assertIs(self.prepare(self.fields(email="mali@example.test")), doc)
        self.assertEqual(doc.invite_user, 0)
        doc.before_insert.assert_not_called()

    def test_ordinary_insert_runs_hook_once_with_validated_contacts(self):
        doc = self.fresh_doc(expect_insert=True)
        creation = datetime(2026, 12, 4, 1, 2, 3, 123456)

        def observed_contacts():
            self.assertEqual(doc.mobile, "0812345678")
            self.assertEqual(doc.email, "mali@example.test")
            self.assertEqual(doc.invite_user, 0)

        def ordinary_insert():
            self.frappe.db.get_value.assert_not_called()
            doc.before_insert()
            doc.name = "PAT-native-1"
            doc.creation = "2026-12-04 01:02:03.123456"

        doc.before_insert.side_effect = observed_contacts
        doc.insert.side_effect = ordinary_insert
        self.frappe.db.get_value.return_value = {"name": "PAT-native-1", "creation": creation}
        prepared = self.prepare(self.fields(email="mali@example.test"))
        doc.before_insert.assert_not_called()

        self.assertEqual(self.insert_registration(prepared), ("PAT-native-1", creation))
        doc.insert.assert_called_once_with()
        doc.before_insert.assert_called_once_with()
        self.assert_identity_query()

    def assert_identity_query(self):
        self.frappe.db.get_value.assert_called_once_with(
            "Patient", "PAT-native-1", ("name", "creation"), as_dict=True, cache=False
        )

    def test_ordinary_insert_refuses_unusable_name_without_identity_query(self):
        creation = datetime(2026, 12, 4, 1, 2, 3, 123456)
        for name in (None, "", "PAT\nnative", " PAT-native-1 "):
            with self.subTest(name=name):
                doc = self.fresh_doc(expect_insert=True)

                def ordinary_insert():
                    doc.name = name
                    doc.creation = creation

                doc.insert.side_effect = ordinary_insert
                prepared = self.prepare(self.fields())
                with self.assertRaises(patient_write.WriteUncertain):
                    self.insert_registration(prepared)
                doc.insert.assert_called_once_with()
                self.frappe.db.get_value.assert_not_called()

    def test_ordinary_insert_refuses_uncertain_readback_after_one_insert(self):
        creation = datetime(2026, 12, 4, 1, 2, 3, 123456)
        for result in (
            None,
            ("PAT-native-1", creation),
            {"name": "PAT-renamed", "creation": creation},
            {"name": "PAT-native-1"},
            {"name": "PAT-native-1", "creation": creation.isoformat()},
            {"name": "PAT-native-1", "creation": creation.replace(tzinfo=timezone.utc)},
            RuntimeError("private readback error"),
        ):
            with self.subTest(result=result):
                doc = self.fresh_doc(expect_insert=True)
                self.frappe.db.get_value.reset_mock(side_effect=True)
                if isinstance(result, Exception):
                    self.frappe.db.get_value.side_effect = result
                else:
                    self.frappe.db.get_value.return_value = result

                def ordinary_insert():
                    doc.name = "PAT-native-1"
                    doc.creation = creation

                doc.insert.side_effect = ordinary_insert
                prepared = self.prepare(self.fields())
                with self.assertRaises(patient_write.WriteUncertain) as denied:
                    self.insert_registration(prepared)
                self.assertEqual(str(denied.exception), "")
                self.assertTrue(denied.exception.__suppress_context__)
                doc.insert.assert_called_once_with()
                self.assert_identity_query()

    def test_legacy_insert_still_refuses_prepared_registration_contacts(self):
        doc = self.prepare(self.fields())

        with self.assertRaises(patient_write.UnsafeSideEffect):
            self.gateway.insert_native_patient(doc)

    def test_ordinary_effect_stage_insert_uses_native_permissions_and_exact_name_read(self):
        doc = self.fresh_doc(expect_insert=True)
        doc.insert.side_effect = lambda: setattr(doc, "name", "PAT-native-1")
        creation = datetime(2026, 12, 4, 1, 2, 3, 123456)
        self.frappe.db.get_value.return_value = {"name": "PAT-native-1", "creation": creation}

        self.assertEqual(
            self.gateway.insert_native_patient_registration(self.prepare(self.fields()), ordinary=True),
            ("PAT-native-1", creation),
        )
        doc.insert.assert_called_once_with()
        self.frappe.db.get_value.assert_called_once_with(
            "Patient", {"name": "PAT-native-1"}, ("name", "creation"),
            as_dict=True, cache=False, order_by=None,
        )

    def test_ordinary_effect_stage_insert_refuses_case_changed_name_after_native_insert(self):
        doc = self.fresh_doc(expect_insert=True)
        doc.insert.side_effect = lambda: setattr(doc, "name", "PAT-native-1")
        self.frappe.db.get_value.return_value = {
            "name": "pat-native-1", "creation": datetime(2026, 12, 4, 1, 2, 3, 123456),
        }
        with self.assertRaises(patient_write.WriteUncertain):
            self.gateway.insert_native_patient_registration(self.prepare(self.fields()), ordinary=True)
        doc.insert.assert_called_once_with()

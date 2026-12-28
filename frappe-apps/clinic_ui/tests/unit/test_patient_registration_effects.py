"""Focused same-transaction Patient registration readback proof."""

import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from clinic_ui.runtime.patient_registration_store import RegistrationReceipt


class RegistrationEffectsTests(unittest.TestCase):
    def setUp(self):
        self.actor = "rec@example.test"
        self.patient_id, self.contact_id, self.customer_id = "PAT-1", "CON-1", "CUS-1"
        self.before = datetime(2026, 12, 4, 1, 2, 3, 111111)
        self.creation = self.before.replace(microsecond=222222)
        self.modified = self.before.replace(microsecond=555555)
        self.checked = self.before.replace(microsecond=666666)
        self.fields = {
            "first_name": "Mali", "last_name": None, "sex": "Female", "dob": "1990-01-02",
            "mobile": "0812345678", "email": "mali@example.test", "nickname": "Li",
        }
        self.patient = dict(
            name=self.patient_id, owner=self.actor, creation=self.creation, modified=self.modified,
            first_name="Mali", middle_name=None, last_name="", patient_name="Mali",
            sex="Female", dob=date(1990, 1, 2), mobile="0812345678", email="mali@example.test",
            custom_nickname="Li", invite_user=0, phone="", user_id=None, uid=None, customer=None,
        )
        self.contact = dict(
            name=self.contact_id, owner=self.actor, creation=self.creation, modified=self.modified,
            mobile_no=self.fields["mobile"], email_id=self.fields["email"], is_primary_contact=1,
            address=None, user=None, phone=None,
        )
        self.customer = dict(
            name=self.customer_id, owner=self.actor, creation=self.creation, modified=self.modified,
            customer_name="Mali", customer_type="Individual", lead_name=None,
            customer_primary_contact=None, customer_primary_address=None, primary_address=None,
            email_id=None, mobile_no=None,
        )
        self.doc_rows = {"Patient": self.patient, "Contact": self.contact, "Customer": self.customer}
        self.links = [dict(link_doctype="Patient", link_name=self.patient_id)]
        self.reverse = {"Patient": [dict(parent=self.contact_id, parenttype="Contact", parentfield="links")]}
        self.phone_rows = [dict(phone=self.fields["mobile"], is_primary_phone=0, is_primary_mobile_no=1)]
        self.email_rows = [dict(email_id=self.fields["email"], is_primary=1)]
        self.other_patients = [{"name": self.patient_id}]
        self.portal_users = []
        db = SimpleNamespace(
            get_value=Mock(side_effect=self.get_value),
            sql=Mock(return_value=((self.checked + timedelta(hours=5),),)),
        )
        self.frappe = SimpleNamespace(
            db=db, session=SimpleNamespace(user=self.actor),
            flags=SimpleNamespace(current_date=None),
            utils=SimpleNamespace(now_datetime=Mock(return_value=self.checked)),
            get_list=Mock(return_value=[{"name": self.patient_id}]),
            get_all=Mock(side_effect=self.get_all),
        )
        self.gateway = SimpleNamespace(frappe=self.frappe, native_patient_can_read=Mock(return_value=True))

    def get_value(self, doctype, name, fields, *, as_dict, cache):
        self.assertIs(as_dict, True)
        self.assertIs(cache, False)
        self.assertIsInstance(fields, tuple)
        row = self.doc_rows[doctype]
        self.assertEqual(name, self.patient_id if doctype == "Patient" else
                         self.contact_id if doctype == "Contact" else self.customer_id)
        if row is not None:
            self.assertEqual(set(fields), set(row))
        return row

    def get_all(self, doctype, *, filters, fields, limit_page_length):
        self.assertIn(limit_page_length, (1, 2, 3))
        if doctype == "Patient":
            self.assertEqual(filters, {"customer": self.customer_id})
            rows = self.other_patients
        elif doctype == "Dynamic Link" and "link_doctype" in filters:
            target = filters["link_doctype"]
            self.assertEqual(filters, {"link_doctype": target, "link_name": (
                self.patient_id if target == "Patient" else self.customer_id
            )})
            rows = self.reverse[target]
        else:
            expected = {
                "Dynamic Link": ("links", self.links),
                "Contact Phone": ("phone_nos", self.phone_rows),
                "Contact Email": ("email_ids", self.email_rows),
                "Portal User": ("portal_users", self.portal_users),
            }
            field, rows = expected[doctype]
            self.assertEqual(filters, {
                "parent": self.customer_id if doctype == "Portal User" else self.contact_id,
                "parenttype": "Customer" if doctype == "Portal User" else "Contact",
                "parentfield": field,
            })
        self.assertTrue(all(set(row) == set(fields) for row in rows))
        return rows[:limit_page_length]

    def verify(self, **overrides):
        from clinic_ui.runtime import patient_registration_effects

        return patient_registration_effects.verify_registration_effects(self.gateway, **({
            "actor": self.actor, "native_patient_id": self.patient_id,
            "inserted_creation": self.creation, "fields": self.fields, "tx_started_at": self.before,
        } | overrides))

    def uat(self):
        self.patient["customer"] = self.customer_id
        self.links.append(dict(link_doctype="Customer", link_name=self.customer_id))
        self.reverse["Customer"] = list(self.reverse["Patient"])

    def test_contact_only_returns_precise_private_receipt_with_no_customer_read(self):
        self.assertEqual(self.verify(), RegistrationReceipt(self.patient_id, self.creation, self.modified))
        self.assertEqual([c.args[0] for c in self.frappe.db.get_value.call_args_list], ["Patient", "Contact"])

    def test_customer_mode_requires_same_single_contact_for_both_fresh_records(self):
        self.uat()
        self.assertEqual(
            self.verify(allow_uat_customer=True),
            RegistrationReceipt(self.patient_id, self.creation, self.modified),
        )
        self.assertIsNone(self.verify())

    def test_permission_refusal_does_not_use_internal_reads(self):
        self.gateway.native_patient_can_read.return_value = 1
        self.assertIsNone(self.verify())
        self.frappe.get_list.return_value = [{"name": "PAT-other"}]
        self.gateway.native_patient_can_read.reset_mock()
        self.assertIsNone(self.verify())
        self.gateway.native_patient_can_read.assert_not_called()
        self.frappe.db.get_value.assert_not_called()
        self.frappe.db.sql.assert_not_called()
        self.frappe.utils.now_datetime.assert_not_called()
        self.frappe.get_all.assert_not_called()

    def test_patient_identity_fields_and_dates_fail_closed_before_linked_reads(self):
        for key, bad in (
            ("name", "PAT-renamed"), ("owner", "wrong@example.test"), ("creation", self.before),
            ("modified", self.modified.replace(tzinfo=timezone.utc)), ("dob", "1990-01-02"),
            ("patient_name", "wrong"), ("mobile", "0911111111"), ("email", ""),
            ("custom_nickname", "wrong"), ("invite_user", 1), ("user_id", self.actor),
        ):
            with self.subTest(key=key):
                saved = self.patient[key]
                self.patient[key] = bad
                self.assertIsNone(self.verify())
                self.patient[key] = saved
        self.frappe.get_all.assert_not_called()

    def test_extra_links_secondary_contact_or_address_are_refused(self):
        self.uat()
        for unexpected in (
            dict(parent="CON-other", parenttype="Contact", parentfield="links"),
            dict(parent="ADR-extra", parenttype="Address", parentfield="links"),
        ):
            with self.subTest(unexpected=unexpected):
                self.reverse["Customer"].append(unexpected)
                self.assertIsNone(self.verify(allow_uat_customer=True))
                self.reverse["Customer"].pop()
        self.links.append(dict(link_doctype="User", link_name=self.actor))
        self.assertIsNone(self.verify(allow_uat_customer=True))

    def test_reused_parties_wrong_rows_and_extra_children_are_refused(self):
        self.uat()
        for row, field, value in (
            (self.contact, "creation", self.before), (self.contact, "user", self.actor),
            (self.customer, "creation", self.before),
            (self.customer, "customer_primary_address", "ADR-native"),
            (self.phone_rows[0], "phone", "0912345678"),
            (self.email_rows[0], "is_primary", 0),
        ):
            with self.subTest(field=field):
                saved = row[field]
                row[field] = value
                self.assertIsNone(self.verify(allow_uat_customer=True))
                row[field] = saved
        self.other_patients.append({"name": "PAT-other"})
        self.assertIsNone(self.verify(allow_uat_customer=True))
        self.other_patients.pop()
        self.portal_users.append({"name": "PORTAL-extra"})
        self.assertIsNone(self.verify(allow_uat_customer=True))

    def test_missing_optional_email_requires_no_email_children(self):
        self.fields["email"] = None
        self.patient["email"] = ""
        self.contact["email_id"] = None
        self.assertIsNone(self.verify())
        self.email_rows.clear()
        self.assertEqual(self.verify(), RegistrationReceipt(self.patient_id, self.creation, self.modified))

    def test_read_errors_are_generic_refusals(self):
        self.frappe.db.get_value.side_effect = RuntimeError("native private identity")
        self.assertIsNone(self.verify())

    def test_future_party_timestamp_is_refused_even_if_database_clock_is_later(self):
        self.uat()
        future = self.checked.replace(microsecond=777777)
        self.customer.update(creation=future, modified=future)
        self.assertIsNone(self.verify(allow_uat_customer=True))
        self.frappe.db.sql.assert_not_called()

    def test_verifier_uses_native_clock_when_database_clock_is_unreachable(self):
        self.frappe.db.sql.side_effect = RuntimeError("database clock unavailable")
        self.assertEqual(self.verify(), RegistrationReceipt(self.patient_id, self.creation, self.modified))
        self.frappe.utils.now_datetime.assert_called_once_with()
        self.frappe.db.sql.assert_not_called()

    def test_shared_clock_preserves_precision_and_refuses_bad_native_time(self):
        from clinic_ui.runtime.patient_registration_effects import registration_clock

        self.assertEqual(registration_clock(self.frappe), self.checked)
        for invalid in (None, self.checked.isoformat(), self.checked.replace(tzinfo=timezone.utc)):
            with self.subTest(invalid=invalid):
                self.frappe.utils.now_datetime.return_value = invalid
                with self.assertRaises(ValueError):
                    registration_clock(self.frappe)
                self.assertIsNone(self.verify())

    def test_override_refuses_before_clock_or_private_read(self):
        self.frappe.flags.current_date = "2025-01-01"
        self.assertIsNone(self.verify())
        self.frappe.utils.now_datetime.assert_not_called()
        self.frappe.db.get_value.assert_not_called()

    def ordinary_effect_stage_exact_reads(self):
        self.uat()
        self.patient["country"] = None

        def read(doctype, filters, fields, *, as_dict, cache, order_by):
            name = self.doc_rows[doctype]["name"]
            self.assertEqual(filters, {"name": name})
            self.assertIsNone(order_by)
            return self.get_value(doctype, name, fields, as_dict=as_dict, cache=cache)

        self.frappe.db.get_value.side_effect = read
        return read

    def test_ordinary_effect_stage_verifies_email_and_two_exact_linked_records(self):
        self.ordinary_effect_stage_exact_reads()
        self.assertEqual(self.verify(ordinary=True), RegistrationReceipt(
            self.patient_id, self.creation, self.modified,
        ))
        self.assertEqual([call.args[0] for call in self.frappe.db.get_value.call_args_list],
                         ["Patient", "Customer", "Contact"])
        self.frappe.db.sql.assert_not_called()

    def test_ordinary_phone_readback_requires_two_exact_rows_and_parent_values(self):
        self.ordinary_effect_stage_exact_reads()
        phone = "+66 2 123 4567"
        self.fields["phone"] = self.patient["phone"] = self.contact["phone"] = phone
        phone_row = dict(phone=phone, is_primary_phone=1, is_primary_mobile_no=0)
        self.phone_rows.insert(0, phone_row)
        self.assertEqual(
            self.verify(ordinary=True), RegistrationReceipt(self.patient_id, self.creation, self.modified),
        )
        self.phone_rows.append(dict(phone=phone, is_primary_phone=0, is_primary_mobile_no=0))
        self.assertIsNone(self.verify(ordinary=True))
        self.phone_rows.pop()
        for row, key, value in (
            (self.patient, "phone", None), (self.contact, "phone", None),
            (phone_row, "phone", self.fields["mobile"]),
            (phone_row, "is_primary_phone", 0),
            (phone_row, "is_primary_mobile_no", 1),
            (self.phone_rows[1], "is_primary_phone", 1),
        ):
            with self.subTest(key=key, value=value):
                saved = row[key]
                row[key] = value
                self.assertIsNone(self.verify(ordinary=True))
                row[key] = saved

    def test_ordinary_identical_phone_does_not_match_a_fabricated_native_success(self):
        self.ordinary_effect_stage_exact_reads()
        phone = self.fields["mobile"]
        self.fields["phone"] = self.patient["phone"] = self.contact["phone"] = phone
        self.phone_rows.append(dict(phone=phone, is_primary_phone=1, is_primary_mobile_no=0))
        self.assertIsNone(self.verify(ordinary=True))
        self.phone_rows[0]["is_primary_phone"] = 1
        self.assertIsNone(self.verify(ordinary=True))
        self.phone_rows.pop()
        self.assertIsNone(self.verify(ordinary=True))

    def test_ordinary_effect_stage_refuses_persisted_country_but_accepts_blank(self):
        self.ordinary_effect_stage_exact_reads()
        self.patient["country"] = "Thailand"
        self.assertIsNone(self.verify(ordinary=True))
        self.patient["country"] = ""
        self.assertEqual(self.verify(ordinary=True), RegistrationReceipt(
            self.patient_id, self.creation, self.modified,
        ))
        self.patient["country"] = None
        self.assertEqual(self.verify(ordinary=True), RegistrationReceipt(
            self.patient_id, self.creation, self.modified,
        ))

    def test_ordinary_effect_stage_refuses_wrong_readback_name_or_preexisting_customer(self):
        read = self.ordinary_effect_stage_exact_reads()

        def wrong_name(*args, **kwargs):
            row = read(*args, **kwargs)
            return {**row, "name": self.customer_id.lower()} if args[0] == "Customer" else row

        self.frappe.db.get_value.side_effect = wrong_name
        self.assertIsNone(self.verify(ordinary=True))
        self.frappe.db.get_value.side_effect = read
        self.customer["creation"] = self.before
        self.assertIsNone(self.verify(ordinary=True))

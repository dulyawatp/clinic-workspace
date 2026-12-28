"""Strict, framework-free tests for the local Patient write contract."""

import unittest
from datetime import date, datetime, timedelta

from clinic_ui.core import patient_write

SECRET = b"0123456789abcdef0123456789abcdef"
KEY = "op-0123456789abcdef"
ALIAS = "wpa1_0123456789abcdef_op-0123456789abcdef"


def create_body(**overrides):
    values = {
        "operation_key": KEY,
        "first_name": "  Patient ",
        "last_name": " One ",
        "sex": "Female",
        "dob": "1990-01-02",
    }
    values.update(overrides)
    return values


def update_body(**overrides):
    values = {
        "operation_key": KEY,
        "workspace_patient_id": ALIAS,
        "base_modified": "2026-11-14T09:30:00.123456",
        "first_name": "Patient",
    }
    values.update(overrides)
    return values


class CreateValidationTests(unittest.TestCase):
    def test_normalizes_strict_fields(self):
        payload = patient_write.validate_create(create_body())
        self.assertEqual(
            payload,
            {
                "kind": "create",
                "operation_key": KEY,
                "fields": {
                    "first_name": "Patient",
                    "last_name": "One",
                    "sex": "Female",
                    "dob": "1990-01-02",
                },
            },
        )

    def test_optional_values_may_be_cleared(self):
        for value in (None, "", "   "):
            with self.subTest(value=value):
                payload = patient_write.validate_create(
                    create_body(last_name=value, dob=value)
                )
                self.assertIsNone(payload["fields"]["last_name"])
                self.assertIsNone(payload["fields"]["dob"])

    def test_unknown_and_privileged_fields_are_refused(self):
        for field in (
            "status",
            "patient_name",
            "customer",
            "user_id",
            "invite_user",
            "email",
            "mobile",
            "phone",
            "naming_series",
            "native_patient_id",
            "workspace_patient_id",
            "base_modified",
            "extra",
        ):
            with self.subTest(field=field):
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_create(create_body(**{field: "x"}))

    def test_missing_required_fields_are_refused(self):
        for field in ("first_name", "sex"):
            with self.subTest(field=field):
                body = create_body()
                body.pop(field)
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_create(body)

    def test_operation_key_is_optional_for_the_converted_lane(self):
        body = create_body()
        body.pop("operation_key")
        payload = patient_write.validate_create(body)
        self.assertEqual(payload["kind"], "create")
        self.assertNotIn("operation_key", payload)
        self.assertEqual(payload["fields"]["first_name"], "Patient")

    def test_optional_fields_may_be_absent(self):
        body = create_body()
        body.pop("last_name")
        body.pop("dob")
        payload = patient_write.validate_create(body)
        self.assertIsNone(payload["fields"]["last_name"])
        self.assertIsNone(payload["fields"]["dob"])

    def test_name_and_sex_shape(self):
        for field in ("first_name", "sex"):
            for value in (None, "", "  ", "bad\x00name", "x" * 141, 5):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(patient_write.WriteInputError):
                        patient_write.validate_create(
                            create_body(**{field: value})
                        )

    def test_dob_must_be_a_real_non_future_date(self):
        for value in (
            "2023-02-29",
            "1990-2-3",
            "1990-01-02T00:00:00",
            " 1990-01-02",
            (date.today() + timedelta(days=1)).isoformat(),
        ):
            with self.subTest(value=value):
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_create(create_body(dob=value))

    def test_supplied_operation_key_is_still_strict(self):
        for value in (
            None,
            "",
            "short",
            "x" * 129,
            "has space 1234567890",
            "has/slash1234567890",
            "has\x0012345678901234",
            "clinic-ui-manual-investigation-latch",
        ):
            with self.subTest(value=value):
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_create(
                        create_body(operation_key=value)
                    )


class UpdateValidationTests(unittest.TestCase):
    def test_partial_update_keeps_only_supplied_fields(self):
        payload = patient_write.validate_update(
            update_body(last_name=None, dob=None)
        )
        self.assertEqual(
            payload["fields"],
            {"first_name": "Patient", "last_name": None, "dob": None},
        )

    def test_update_requires_at_least_one_editable_field(self):
        body = update_body()
        for field in ("first_name", "last_name", "sex", "dob"):
            body.pop(field, None)
        with self.assertRaises(patient_write.WriteInputError):
            patient_write.validate_update(body)

    def test_missing_identity_or_base_is_refused(self):
        for field in ("workspace_patient_id", "base_modified"):
            with self.subTest(field=field):
                body = update_body()
                body.pop(field)
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_update(body)

    def test_operation_key_is_optional_for_the_converted_lane(self):
        body = update_body()
        body.pop("operation_key")
        payload = patient_write.validate_update(body)
        self.assertEqual(payload["kind"], "update")
        self.assertNotIn("operation_key", payload)

    def test_unknown_fields_are_refused(self):
        for field in ("status", "patient_name", "invite_user", "native_patient_id"):
            with self.subTest(field=field):
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_update(update_body(**{field: "x"}))

    def test_required_fields_cannot_be_cleared(self):
        for field in ("first_name", "sex"):
            for value in (None, "", "  "):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(patient_write.WriteInputError):
                        patient_write.validate_update(
                            update_body(**{field: value})
                        )

    def test_invalid_base_modified_is_refused(self):
        for value in (None, "", "not a datetime", "x" * 65, 5):
            with self.subTest(value=value):
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_update(
                        update_body(base_modified=value)
                    )


class DigestAndReceiptTests(unittest.TestCase):
    def test_digest_is_stable_keyed_and_hex(self):
        payload = patient_write.validate_create(create_body())
        first = patient_write.operation_digest(SECRET, payload)
        second = patient_write.operation_digest(SECRET, payload)
        other = patient_write.operation_digest(SECRET + b"x", payload)
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)
        self.assertEqual(len(first), 64)
        self.assertTrue(all(character in "0123456789abcdef" for character in first))

    def test_receipt_round_trip_is_strict(self):
        receipt = patient_write.encode_receipt(
            kind="create", alias=ALIAS, native_patient_id="PAT-1"
        )
        self.assertEqual(
            patient_write.decode_create_receipt(receipt), (ALIAS, "PAT-1")
        )
        for bad in (
            "",
            "{}",
            '{"version":1,"kind":"update","alias":"%s","native_patient_id":"PAT-1"}'
            % ALIAS,
            '{"version":1,"kind":"create","alias":"%s"}' % ALIAS,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.decode_create_receipt(bad)

    def test_modified_values_compare_across_supported_forms(self):
        values = (
            "2026-11-14T09:30:00.123456",
            "2026-11-14 09:30:00.123456",
            "2026-11-14T09:30:00.123456Z",
        )
        self.assertTrue(
            patient_write.modified_matches(values[0], values[1])
        )
        self.assertTrue(
            patient_write.modified_matches(values[0], values[2])
        )
        self.assertFalse(
            patient_write.modified_matches(values[0], "2026-11-14T09:30:01")
        )
        self.assertFalse(patient_write.modified_matches(None, values[0]))
        self.assertTrue(
            patient_write.modified_matches(
                datetime(2026, 11, 14, 9, 30, 0, 123456), values[0]
            )
        )


def registration_body(**overrides):
    values = {
        "operation_key": KEY,
        "first_name": "  Patient ",
        "sex": "Female",
        "mobile": "081-234-5678",
    }
    values.update(overrides)
    return values


class RegistrationCreateValidationTests(unittest.TestCase):
    def test_enrolled_phone_is_optional_without_changing_legacy_payload_or_digest(self):
        old = patient_write.validate_registration_create(registration_body())
        self.assertNotIn("phone", old["fields"])
        digest = patient_write.operation_digest(b"k" * 32, old)
        for contact in ({}, {"phone": ""}, {"phone": "   "}):
            with self.subTest(contact=contact):
                payload = patient_write.validate_registration_create(
                    registration_body(**contact), ordinary=True,
                )
                self.assertEqual(payload, old)
                self.assertEqual(patient_write.operation_digest(b"k" * 32, payload), digest)

    def test_enrolled_phone_preserves_native_format_and_allows_same_mobile(self):
        for phone in ("+66 (2) 123-4567", "0812345678"):
            with self.subTest(phone=phone):
                payload = patient_write.validate_registration_create(
                    registration_body(phone=f" {phone} "), ordinary=True,
                )
                self.assertEqual(payload["fields"]["phone"], phone)
                self.assertEqual(payload["fields"]["mobile"], "0812345678")

    def test_phone_is_not_a_legacy_registration_field_or_numeric_json_value(self):
        for phone in ("", "+66 2 123 4567"):
            with self.assertRaises(patient_write.WriteInputError):
                patient_write.validate_registration_create(registration_body(phone=phone))
        with self.assertRaises(patient_write.WriteInputError):
            patient_write.validate_registration_create(registration_body(phone=123), ordinary=True)

    def test_mobile_accepts_formatted_thai_equivalents(self):
        for value in (
            "081-234-5678",
            "081 234 5678",
            "(081) 234-5678",
            "0812345678",
            " 081-234-5678 ",
        ):
            with self.subTest(value=value):
                payload = patient_write.validate_registration_create(
                    registration_body(mobile=value)
                )
                self.assertEqual(payload["fields"]["mobile"], "0812345678")

    def test_mobile_accepts_nine_and_ten_digits_only(self):
        self.assertEqual(
            patient_write.validate_registration_create(
                registration_body(mobile="812345678")
            )["fields"]["mobile"],
            "812345678",
        )
        with self.assertRaises(patient_write.WriteInputError):
            patient_write.validate_registration_create(
                registration_body(mobile="12345678")
            )

    def test_mobile_refuses_unsupported_formats(self):
        for value in (
            "+66812345678",
            "+66 81 234 5678",
            "12345",
            "08123456789012",
            "081.234.5678",
            "081 234 567a",
            "081/234/5678",
            "０８１２３４５６７８",
            "0812345\x00678",
            "",
            "   ",
            None,
            5812345678,
        ):
            with self.subTest(value=value):
                with self.assertRaises(patient_write.WriteInputError) as ctx:
                    patient_write.validate_registration_create(
                        registration_body(mobile=value)
                    )
                if isinstance(value, str) and value.strip():
                    self.assertNotIn(value, str(ctx.exception))

    def test_mobile_is_required(self):
        body = registration_body()
        body.pop("mobile")
        with self.assertRaises(patient_write.WriteInputError):
            patient_write.validate_registration_create(body)

    def test_mobile_is_required_even_with_email_and_nickname(self):
        with self.assertRaises(patient_write.WriteInputError):
            patient_write.validate_registration_create(
                {
                    "first_name": "Patient",
                    "sex": "Female",
                    "email": "patient@example.com",
                    "nickname": "Pat",
                }
            )

    def test_email_and_nickname_are_optional_on_top_of_mobile(self):
        payload = patient_write.validate_registration_create(
            registration_body()
        )
        self.assertIsNone(payload["fields"]["email"])
        self.assertIsNone(payload["fields"]["nickname"])
        self.assertIsNone(payload["fields"]["last_name"])
        self.assertIsNone(payload["fields"]["dob"])

    def test_blank_optional_fields_have_no_fabricated_values(self):
        for value in (None, "", "   "):
            with self.subTest(value=value):
                payload = patient_write.validate_registration_create(
                    registration_body(
                        last_name=value,
                        dob=value,
                        email=value,
                        nickname=value,
                    )
                )
                for field in ("last_name", "dob", "email", "nickname"):
                    self.assertIsNone(payload["fields"][field])

    def test_explicit_email_and_nickname_are_kept(self):
        payload = patient_write.validate_registration_create(
            registration_body(
                email=" patient@example.com ",
                nickname=" Pat ",
            )
        )
        self.assertEqual(payload["kind"], "create")
        self.assertEqual(payload["fields"]["email"], "patient@example.com")
        self.assertEqual(payload["fields"]["nickname"], "Pat")
        self.assertEqual(payload["fields"]["mobile"], "0812345678")
        self.assertEqual(payload["fields"]["first_name"], "Patient")

    def test_email_registration_limit_is_140_characters(self):
        accepted = patient_write.validate_registration_create(
            registration_body(email="x" * 140)
        )
        self.assertEqual(accepted["fields"]["email"], "x" * 140)

        with self.assertRaises(patient_write.WriteInputError):
            patient_write.validate_registration_create(
                registration_body(email="x" * 141)
            )

    def test_malformed_email_and_bad_nickname_are_refused(self):
        for field, value in (
            ("email", "x" * 255 + "@example.com"),
            ("email", "bad\x00@example.com"),
            ("email", 5),
            ("nickname", "bad\x00nick"),
            ("nickname", "x" * 141),
            ("nickname", 5),
        ):
            with self.subTest(field=field, value=value):
                with self.assertRaises(patient_write.WriteInputError) as ctx:
                    patient_write.validate_registration_create(
                        registration_body(**{field: value})
                    )
                if isinstance(value, str) and value.strip():
                    self.assertNotIn(value, str(ctx.exception))

    def test_unknown_and_privileged_fields_are_refused(self):
        for field in (
            "status",
            "patient_name",
            "customer",
            "user_id",
            "invite_user",
            "phone",
            "naming_series",
            "native_patient_id",
            "workspace_patient_id",
            "base_modified",
            "extra",
        ):
            with self.subTest(field=field):
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_registration_create(
                        registration_body(**{field: "x"})
                    )

    def test_first_name_and_sex_remain_required(self):
        for field in ("first_name", "sex"):
            with self.subTest(field=field):
                body = registration_body()
                body.pop(field)
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_registration_create(body)

    def test_digest_binds_all_mutable_fields_and_ignores_formatting(self):
        plain = patient_write.validate_registration_create(
            registration_body(email="p@example.com", nickname="Pat")
        )
        formatted = patient_write.validate_registration_create(
            registration_body(
                mobile="(081) 234-5678",
                email="p@example.com",
                nickname="Pat",
            )
        )
        self.assertEqual(
            patient_write.operation_digest(SECRET, plain),
            patient_write.operation_digest(SECRET, formatted),
        )
        for changed in (
            registration_body(mobile="0812345679", email="p@example.com", nickname="Pat"),
            registration_body(email="q@example.com", nickname="Pat"),
            registration_body(email="p@example.com", nickname="Pet"),
            registration_body(email=None, nickname="Pat"),
        ):
            with self.subTest(changed=changed):
                other = patient_write.validate_registration_create(changed)
                self.assertNotEqual(
                    patient_write.operation_digest(SECRET, plain),
                    patient_write.operation_digest(SECRET, other),
                )

    def test_operation_key_is_required(self):
        body = registration_body()
        body.pop("operation_key")
        with self.assertRaises(patient_write.WriteInputError):
            patient_write.validate_registration_create(body)

    def test_operation_key_is_strictly_validated(self):
        for value in (
            None,
            "",
            "short",
            "has space 1234567890",
            "clinic-ui-manual-investigation-latch",
        ):
            with self.subTest(value=value):
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_registration_create(
                        registration_body(operation_key=value)
                    )

    def test_operation_key_is_transport_only(self):
        payload = patient_write.validate_registration_create(
            registration_body()
        )
        self.assertEqual(payload["operation_key"], KEY)
        self.assertNotIn("operation_key", payload["fields"])

    def test_base_fields_come_from_the_existing_create_validator(self):
        body = registration_body(last_name=" One ", dob="1990-01-02")
        payload = patient_write.validate_registration_create(body)
        existing = patient_write.validate_create(
            {
                "operation_key": KEY,
                "first_name": body["first_name"],
                "last_name": body["last_name"],
                "sex": body["sex"],
                "dob": body["dob"],
            }
        )
        for field in ("first_name", "last_name", "sex", "dob"):
            with self.subTest(field=field):
                self.assertEqual(
                    payload["fields"][field], existing["fields"][field]
                )

    def test_existing_create_contract_is_isolated(self):
        self.assertEqual(
            patient_write.CREATE_KEYS,
            frozenset({"operation_key", "first_name", "last_name", "sex", "dob"}),
        )
        for field in ("mobile", "email", "nickname"):
            with self.subTest(field=field):
                with self.assertRaises(patient_write.WriteInputError):
                    patient_write.validate_create(create_body(**{field: "x"}))
        body = create_body()
        body.pop("operation_key")
        payload = patient_write.validate_create(body)
        self.assertEqual(
            payload["fields"],
            {
                "first_name": "Patient",
                "last_name": "One",
                "sex": "Female",
                "dob": "1990-01-02",
            },
        )


if __name__ == "__main__":
    unittest.main()

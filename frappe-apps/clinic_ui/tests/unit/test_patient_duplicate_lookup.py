import unittest

from clinic_ui.core.patient_duplicate_lookup import (
    contact_criteria,
    email_matches,
    mobile_spellings,
)
from clinic_ui.core.patient_write import WriteInputError


class PatientDuplicateLookupTests(unittest.TestCase):
    def test_nine_digit_mobile_spelling_order(self):
        self.assertEqual(
            mobile_spellings("021234567"),
            ("021234567", "02-123-4567", "02 123 4567", "(02) 123-4567"),
        )

    def test_ten_digit_mobile_spelling_order_preserves_leading_zero(self):
        self.assertEqual(
            mobile_spellings("0812345678"),
            (
                "0812345678", "081-234-5678",
                "081 234 5678", "(081) 234-5678",
            ),
        )

    def test_rejects_noncanonical_types_and_digits(self):
        for value in (
            None, 812345678, True, "", "081-234-5678", "+66812345678",
            "12345678", "01234567890", "０812345678", "٠٨١٢٣٤٥٦٧",
        ):
            with self.subTest(value=value):
                with self.assertRaises(WriteInputError):
                    mobile_spellings(value)

    def test_contact_criteria_returns_separate_mobile_and_email_or_arms(self):
        self.assertEqual(
            contact_criteria({"mobile": "0812345678", "email": "patient@example.com"}),
            (
                (
                    "mobile",
                    "in",
                    ("0812345678", "081-234-5678", "081 234 5678", "(081) 234-5678"),
                ),
                ("email", "=", "patient@example.com"),
            ),
        )

    def test_contact_criteria_always_keeps_mobile_and_skips_blank_email(self):
        expected_mobile = (
            "mobile",
            "in",
            ("021234567", "02-123-4567", "02 123 4567", "(02) 123-4567"),
        )
        for email in (None, "", "  \t"):
            with self.subTest(email=email):
                self.assertEqual(
                    contact_criteria({"mobile": "021234567", "email": email}),
                    (expected_mobile,),
                )

    def test_email_recheck_is_trimmed_case_insensitive_exact_text(self):
        self.assertTrue(email_matches(" Patient@Example.com ", "patient@example.COM"))
        self.assertFalse(email_matches("josé@example.com", "jose@example.com"))
        self.assertFalse(email_matches(None, "patient@example.com"))
        self.assertFalse(email_matches("patient@example.com", " \t "))
        self.assertFalse(email_matches(5, "patient@example.com"))
        self.assertFalse(email_matches("patient@example.com", 5))


if __name__ == "__main__":
    unittest.main()

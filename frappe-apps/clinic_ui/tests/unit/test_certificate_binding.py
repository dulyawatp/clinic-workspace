import re
import unittest
from clinic_ui.core import certificate_binding
from clinic_ui.core.certificate_binding import signed_filename, verify_filename


SETTINGS = {"active": "key-1", "keys": {"key-1": "12" * 32}}
BINDING = {
    "site": "site.example",
    "company": "Clinic Ω",
    "owner": "doctor@example.com",
    "note": "a" * 32,
    "file_id": "b" * 32,
    "pdf": b"%PDF-1.7\n\x00\xff",
}


class CertificateBindingTest(unittest.TestCase):
    def test_identifies_key_only_from_exact_filename_structure_and_file_id(self):
        get_key_id = getattr(certificate_binding, "filename_key_id", None)
        self.assertIsNotNone(get_key_id, "filename key ID parser unavailable")
        filename = signed_filename(SETTINGS, **BINDING)
        self.assertEqual(get_key_id(filename, file_id=BINDING["file_id"]), "key-1")
        self.assertIsNone(get_key_id(filename, file_id="f" * 32))
        self.assertIsNone(get_key_id(filename + ".bak", file_id=BINDING["file_id"]))
        self.assertIs(verify_filename({"active": "other", "keys": {"other": "ab" * 32}}, filename, **BINDING), False)

    def test_validates_active_and_all_retained_signing_keys(self):
        verify = getattr(certificate_binding, "validate_signing_settings", None)
        self.assertIsNotNone(verify, "signing settings validation unavailable")
        verify({"active": "current", "keys": {"current": "ab" * 32, "retired": "12" * 32}})
        for settings in (None, {"keys": SETTINGS["keys"]},
                         {"active": "absent", "keys": SETTINGS["keys"]},
                         {"active": "key-1", "keys": {**SETTINGS["keys"], "old": "secret-not-a-key"}}):
            with self.subTest(settings=settings), self.assertRaises(ValueError) as caught:
                verify(settings)
            self.assertNotIn("secret-not-a-key", str(caught.exception))

    def test_signed_filename_is_safe_opaque_and_verifies(self):
        filename = signed_filename(SETTINGS, **BINDING)
        self.assertRegex(filename, re.compile(r"^[A-Za-z0-9_.-]+\.pdf\Z"))
        self.assertLess(len(filename), 160)
        self.assertIn(BINDING["file_id"], filename)
        self.assertIn(SETTINGS["active"], filename)
        for field in ("site", "company", "owner", "note"):
            with self.subTest(field=field):
                self.assertNotIn(BINDING[field], filename)
        self.assertTrue(verify_filename(SETTINGS, filename, **BINDING))

    def test_each_changed_binding_field_is_rejected(self):
        filename = signed_filename(SETTINGS, **BINDING)
        for field, value in {
            "site": "other.example",
            "company": "Other Clinic",
            "owner": "other@example.com",
            "note": "c" * 32,
            "file_id": "d" * 32,
            "pdf": b"%PDF-1.7\n\x00\xfe",
        }.items():
            with self.subTest(field=field):
                self.assertFalse(verify_filename(SETTINGS, filename, **(BINDING | {field: value})))

    def test_scope_field_boundaries_are_unambiguous(self):
        original = BINDING | {"company": "foo|bar", "owner": "baz"}
        changed = BINDING | {"company": "foo", "owner": "bar|baz"}
        self.assertFalse(verify_filename(SETTINGS, signed_filename(SETTINGS, **original), **changed))

    def test_different_file_ids_give_distinct_filenames(self):
        self.assertNotEqual(
            signed_filename(SETTINGS, **BINDING),
            signed_filename(SETTINGS, **(BINDING | {"file_id": "c" * 32})),
        )

    def test_filename_tampering_is_rejected(self):
        filename = signed_filename(SETTINGS, **BINDING)
        flipped_mac = filename[:-5] + ("0" if filename[-5] != "0" else "1") + ".pdf"
        for changed in (flipped_mac, "../" + filename, filename + "\n", "unbound.pdf", None):
            with self.subTest(filename=changed):
                self.assertFalse(verify_filename(SETTINGS, changed, **BINDING))
        changed_id = "c" * 32
        renamed = filename.replace(BINDING["file_id"], changed_id)
        self.assertFalse(verify_filename(SETTINGS, renamed, **(BINDING | {"file_id": changed_id})))

    def test_rotation_signs_with_active_and_verifies_retained_key(self):
        old = signed_filename(SETTINGS, **BINDING)
        current = {"active": "key-2", "keys": {"key-2": "34" * 32}}
        rotated = current | {"keys": SETTINGS["keys"] | current["keys"]}
        new = signed_filename(rotated, **BINDING)
        self.assertIn(current["active"], new)
        self.assertTrue(verify_filename(rotated, new, **BINDING))
        self.assertTrue(verify_filename(rotated, old, **BINDING))
        self.assertFalse(verify_filename(current, old, **BINDING))

    def test_key_id_is_bound_even_when_two_ids_have_same_secret(self):
        filename = signed_filename(SETTINGS, **BINDING)
        aliased = SETTINGS | {"keys": SETTINGS["keys"] | {"key-2": SETTINGS["keys"]["key-1"]}}
        self.assertFalse(verify_filename(aliased, filename.replace("key-1", "key-2"), **BINDING))

    def test_signing_rejects_invalid_settings_without_echoing_secret(self):
        secret = "AB" * 32
        for settings in (
            None,
            {},
            {"active": "missing", "keys": SETTINGS["keys"]},
            {"active": "key-1", "keys": {"key-1": secret}},
            {"active": "../unsafe", "keys": {"../unsafe": "12" * 32}},
        ):
            with self.subTest(settings=settings):
                with self.assertRaises(ValueError) as error:
                    signed_filename(settings, **BINDING)
                self.assertNotIn(secret, str(error.exception))

    def test_verification_rejects_invalid_selected_key(self):
        filename = signed_filename(SETTINGS, **BINDING)
        for settings in (None, {}, {"active": "key-1", "keys": {"key-1": "short"}}):
            with self.subTest(settings=settings):
                self.assertFalse(verify_filename(settings, filename, **BINDING))

    def test_opaque_ids_must_be_32_lowercase_hex(self):
        filename = signed_filename(SETTINGS, **BINDING)
        for field in ("note", "file_id"):
            for invalid in ("a" * 31, "a" * 33, "A" * 32, "x" * 32, None):
                with self.subTest(field=field, value=invalid):
                    changed = BINDING | {field: invalid}
                    with self.assertRaises(ValueError):
                        signed_filename(SETTINGS, **changed)
                    self.assertFalse(verify_filename(SETTINGS, filename, **changed))

import sys
import unittest
from datetime import date, datetime
from html import unescape
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.endpoints import doctor_certificates

from . import test_doctor_certificates as options_tests


class CertificateIssueTests(unittest.TestCase):
    def setUp(self):
        self.fixture = options_tests.DoctorCertificateOptionsTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.gateway, self.f = self.fixture.gateway, self.fixture.f
        self.actor, self.encounter = self.fixture.actor, self.fixture.encounter
        self.encounter.creation = datetime(2026, 12, 20, 8, 1, 2, 123456)
        self.encounter.patient_name = "Patient Example"
        self.encounter.practitioner_name = "Doctor Example"
        self.encounter.encounter_date = date(2026, 12, 20)
        self.encounter.company = "Clinic Co"
        self.posted = datetime(2026, 12, 23, 9, 41, 3, 564321)
        self.f.utils = SimpleNamespace(
            now_datetime=lambda: self.posted, sanitize_html=lambda value, *, linkify: value,
        )
        self.f.ValidationError = type("NativeValidation", (Exception,), {})
        self.f.DuplicateEntryError = type("NativeDuplicate", (Exception,), {})
        self.f.UniqueValidationError = type("NativeUnique", (Exception,), {})
        self.f.get_list.side_effect = self.read_rows
        self.f.get_doc.side_effect = self.get_document
        self.gateway.rollback = Mock(side_effect=self.rollback)
        self.notes = {}
        self.pending = {}
        self.hide_notes = False
        self.denied = set()
        self.permission_checks = []
        self.insert_calls = []
        self.release_pdf = Mock()
        self.release_pdf.return_value = None
        self.patch(
            "clinic_ui.runtime.staff_access.single_company", return_value="Clinic Co",
        )
        modules = patch.dict(sys.modules, {
            "clinic_ui.runtime.certificate_release": SimpleNamespace(release_pdf=self.release_pdf),
        })
        modules.start()
        self.addCleanup(modules.stop)
        self.payload = self.use_format()

    def patch(self, target, **kwargs):
        override = patch(target, **kwargs)
        self.addCleanup(override.stop)
        return override.start()

    def rollback(self):
        self.pending.clear()

    def use_format(self, kind="visit"):
        item = self.fixture.add_format(f"Format {kind}")
        if kind != "visit":
            from clinic_ui.core.certificate_format import render_format
            item["config"]["kind"] = kind
            self.fixture.docs["Print Format", item["name"]]["html"] = render_format(item["config"])
        return {
            "appointment": "APT-1", "encounter": "ENC-1",
            "format": item["name"], "config": item["config"], "license": "",
            "opinion": "", "leaveFrom": "", "leaveTo": "",
        }

    def read_rows(self, doctype, **kwargs):
        if doctype == "Clinical Note":
            return [
                {"name": name} for name, data in self.notes.items()
                if not self.hide_notes
                and all(data.get(field) == value for field, value in kwargs["filters"].items())
            ]
        return self.fixture.read_rows(doctype, **kwargs)

    def get_document(self, doctype, name=None):
        if isinstance(doctype, dict):
            self.assertIsNone(name)
            values = doctype
            doc = SimpleNamespace(**values)
            doc.check_permission = lambda permission: self.check_permission(permission, saved=False)
            doc.insert = lambda *, set_name: self.insert_note(doc, set_name)
            return doc
        if doctype == "Clinical Note":
            if name not in self.pending and name not in self.notes:
                raise self.f.DoesNotExistError
            values = (self.notes | self.pending)[name]
            doc = SimpleNamespace(**values)
            doc.check_permission = lambda permission: self.check_permission(permission, saved=True)
            return doc
        return self.fixture.get_document(doctype, name)

    def check_permission(self, permission, *, saved):
        self.permission_checks.append((permission, saved))
        if permission in self.denied:
            raise self.f.PermissionError("private message")

    def insert_note(self, doc, name):
        self.insert_calls.append(name)
        if name in self.notes:
            raise self.f.DuplicateEntryError
        doc.name, doc.owner, doc.docstatus = name, self.actor, 0
        self.pending[name] = {
            key: val for key, val in vars(doc).items() if key not in ("insert", "check_permission")
        }
        # Frappe returns a native datetime for the Datetime column even when a date string was passed.
        self.pending[name]["posting_date"] = datetime.fromisoformat(str(doc.posting_date))
        return doc

    def issue(self, payload=None, csrf="csrf", **extra):
        return doctor_certificates.issue(
            self.gateway, {**(self.payload if payload is None else payload), **extra}, csrf,
        )

    def test_inserts_exact_named_note_and_releases_only_certificate_values(self):
        payload = self.use_format("leave")
        result = self.issue(
            payload, license="Doctor #12", opinion="Rest <today>",
            leaveFrom="2026-12-23", leaveTo="2026-12-24",
        )
        number = result["certificate"]
        self.assertRegex(number, r"\A[0-9a-f]{32}\Z")
        self.assertEqual(result, {
            "appointment": "APT-1", "encounter": "ENC-1", "format": payload["format"],
            "certificate": number, "issued": True,
        })
        self.assertEqual(self.insert_calls, [number])
        saved = self.pending[number]
        for key, value in {
            "doctype": "Clinical Note", "name": number, "owner": self.actor,
            "reference_doc": "Patient Encounter", "reference_name": "ENC-1",
            "patient": "PAT-1", "practitioner": "HP-1",
            "clinical_note_type": "Medical Certificate",
        }.items():
            self.assertEqual(saved[key], value)
        self.assertNotIn("<today>", saved["note"])
        self.assertIn("Rest &lt;today&gt;", saved["note"])
        call = self.release_pdf.call_args
        self.assertEqual(call.args, (self.gateway,))
        self.assertEqual(call.kwargs | {"note": None}, {
            "note": None, "company": "Clinic Co", "format_name": payload["format"],
            "config": payload["config"], "values": {
                "number": number, "issuedDate": "2026-12-23", "visitDate": "2026-12-20",
                "patientName": "Patient Example", "doctorName": "Doctor Example",
                "license": "Doctor #12", "opinion": "Rest <today>",
                "leaveFrom": "2026-12-23", "leaveTo": "2026-12-24",
            },
        })
        self.assertEqual(call.kwargs["note"].name, number)
        self.assertIn(("create", False), self.permission_checks)
        self.assertIn(("read", True), self.permission_checks)
        self.assertIn(("write", True), self.permission_checks)
        self.gateway.rollback.assert_not_called()
        self.f.db.commit.assert_not_called()
        self.f.db.sql.assert_not_called()

    def test_native_text_editor_normalization_does_not_change_pdf_inputs(self):
        self.f.utils.sanitize_html = lambda value, *, linkify: value.replace("&amp;", "&#38;")
        opinion = 'Patient\'s reported "pain" & soreness'
        result = self.issue(opinion=opinion)
        saved = self.pending[result["certificate"]]["note"]
        self.assertIn("&#38; soreness", saved)
        self.assertIn(f"<p>Medical opinion: {opinion}</p>", unescape(saved))
        self.assertEqual(self.release_pdf.call_args.kwargs["values"]["opinion"], opinion)

    def test_native_posting_datetime_and_nonempty_note_when_optional_fields_blank(self):
        result = self.issue()
        self.assertIsInstance(result, dict)
        saved = self.pending[result["certificate"]]
        self.assertEqual(saved["posting_date"], self.posted)
        self.assertIn(result["certificate"], saved["note"])
        self.assertIn(self.payload["format"], saved["note"])
        self.assertEqual(self.release_pdf.call_args.kwargs["values"]["issuedDate"], "2026-12-23")

    def test_escaped_input_cannot_roundtrip_as_raw_markup(self):
        native_insert = self.insert_note

        def tamper(doc, number):
            inserted = native_insert(doc, number)
            self.pending[number]["note"] = self.pending[number]["note"].replace("&lt;b&gt;", "<b>")
            return inserted

        self.insert_note = tamper
        self.assertEqual(self.issue(opinion="Text <b> literal"), (409, {"code": "OPERATION_CONFLICT"}))
        self.release_pdf.assert_not_called()
        self.assertEqual(self.pending, {})

    def test_validation_requires_exact_keys_and_string_values_and_ordered_iso_leave_dates(self):
        required = self.use_format("leave")
        for payload in (
            self.payload | {"unknown": "value"}, self.payload | {"license": None},
            self.payload | {"license": "x" * 81}, self.payload | {"opinion": "x" * 501},
            self.payload | {"opinion": "one\n two"}, self.payload | {"leaveFrom": "2026-12-23"},
            {key: value for key, value in self.payload.items() if key != "opinion"},
            required, required | {"leaveFrom": "20261223", "leaveTo": "2026-12-24"},
            required | {"leaveFrom": "2026-02-30", "leaveTo": "2026-12-24"},
            required | {"leaveFrom": "2026-12-24", "leaveTo": "2026-12-23"},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.issue(payload), (422, {"code": "VALIDATION"}))
        self.assertEqual(self.insert_calls, [])
        self.release_pdf.assert_not_called()

    def test_current_scope_and_named_read_grants_are_mandatory(self):
        with self.assertRaises(self.f.PermissionError):
            self.issue(csrf="stale")
        with self.assertRaises(self.f.PermissionError):
            self.issue(encounter="ENC-other")
        self.fixture.gateway.fresh_user_roles.return_value = ("Item Manager",)
        with self.assertRaises(self.f.PermissionError):
            self.issue()
        self.fixture.gateway.fresh_user_roles.return_value = ("Doctor Role",)
        saved = self.fixture.shares[:]
        for missing in (0, 1):
            self.fixture.shares = [row for i, row in enumerate(saved) if i != missing]
            with self.subTest(missing=missing), self.assertRaises(self.f.PermissionError):
                self.issue()
        self.fixture.shares = saved
        for permission in ("create", "read", "write"):
            self.denied = {permission}
            with self.subTest(permission=permission), self.assertRaises(self.f.PermissionError):
                self.issue()
            self.assertEqual(self.pending, {})
        self.release_pdf.assert_not_called()

    def test_company_and_readable_display_are_required(self):
        self.encounter.company = "Other Clinic"
        with self.assertRaises(self.f.PermissionError):
            self.issue()
        self.encounter.company = "Clinic Co"
        self.encounter.patient_name = ""
        with self.assertRaises(self.f.PermissionError):
            self.issue()
        self.encounter.patient_name = "Patient Example"
        from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
        self.gateway._linked_fields.side_effect = LinkedEncounterError("masked")
        with self.assertRaises(self.f.PermissionError):
            self.issue()
        self.assertEqual(self.insert_calls, [])

    def test_stale_canonical_config_and_different_named_legacy_certificate_conflict(self):
        config = self.payload["config"] | {"heading": "Different heading"}
        self.assertEqual(self.issue(config=config), (409, {"code": "OPERATION_CONFLICT"}))
        self.notes["legacy-certificate"] = {
            "reference_doc": "Patient Encounter", "reference_name": "ENC-1",
            "clinical_note_type": "Medical Certificate",
        }
        self.assertEqual(self.issue(), (409, {"code": "OPERATION_CONFLICT"}))
        self.assertEqual(self.insert_calls, [])
        self.release_pdf.assert_not_called()

    def test_identifier_is_stable_until_encounter_creation_changes_and_duplicate_rolls_back(self):
        first = self.issue()["certificate"]
        self.notes.update(self.pending)
        self.pending.clear()
        self.hide_notes = True
        self.assertEqual(self.issue(), (409, {"code": "OPERATION_CONFLICT"}))
        self.assertEqual(self.insert_calls, [first, first])
        self.assertEqual(self.release_pdf.call_count, 1)
        self.notes.clear()
        self.encounter.creation = "2026-12-20 08:01:02.123456"
        self.assertEqual(self.issue()["certificate"], first)
        self.pending.clear()
        self.encounter.creation = "2026-12-20 08:01:02.123457"
        self.assertNotEqual(self.issue()["certificate"], first)

    def test_release_failure_rolls_back_native_note_and_sanitizes_error(self):
        for exception in (RuntimeError, self.f.DoesNotExistError):
            with self.subTest(exception=exception):
                self.release_pdf.side_effect = exception("private renderer detail")
                self.assertEqual(self.issue(), (503, {"code": "UNAVAILABLE"}))
                self.assertEqual(self.pending, {})
        self.assertEqual(len(self.insert_calls), 2)
        self.assertEqual(self.gateway.rollback.call_count, 2)
        self.gateway.strip_message_channels.assert_called()

    def test_release_permission_error_rolls_back_and_denies(self):
        self.release_pdf.side_effect = self.f.PermissionError("private native detail")
        with self.assertRaises(self.f.PermissionError):
            self.issue()
        self.assertEqual(len(self.insert_calls), 1)
        self.assertEqual(self.pending, {})
        self.gateway.rollback.assert_called_once_with()

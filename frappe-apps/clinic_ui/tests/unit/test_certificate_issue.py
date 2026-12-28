import importlib
import sys
import unittest
from datetime import date, datetime
from html import unescape
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core import production_patient_ref
from clinic_ui.endpoints import doctor_certificates
from clinic_ui.core.certificate_fields import CERTIFICATE_FIELDS
from clinic_ui.runtime import certificate_layout_render, certificate_release
from clinic_ui.runtime.frappe_gateway import Gateway

from . import test_certificate_formats as format_tests
from . import test_certificate_release as release_tests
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
        self.appointment = SimpleNamespace(
            doctype="Patient Appointment", name="APT-1", patient="PAT-1",
            practitioner="HP-1", company="Clinic Co", check_permission=Mock(),
            status="Checked In", procedure_template=None, therapy_type=None, template_dt=None,
        )
        self.appointment_missing = False
        self.company_fields = {
            doctype: SimpleNamespace(fieldtype="Link", options="Company", permlevel=0)
            for doctype in ("Patient Encounter", "Patient Appointment")
        }
        self.masked_company = set()
        self.note_masks = set()
        self.note_levels = {}
        self.current_docs = {}
        self.practitioner_master = SimpleNamespace(
            name="HP-1", user_id=self.actor, status="Active", check_permission=Mock(),
        )
        self.patient_master = SimpleNamespace(
            name="PAT-1", creation=self.encounter.creation, check_permission=Mock(),
        )
        self.gateway._linked_context_from_doc = lambda doc: Gateway._linked_context_from_doc(self.gateway, doc)
        self.gateway._production_encounter_patient_ref.return_value = production_patient_ref.encode(
            doctor_certificates.production_read.patient_ref_key(self.gateway), self.gateway.site,
            self.patient_master.name, self.patient_master.creation,
        )
        self.note_fields = {
            field: SimpleNamespace(fieldtype=kind, options=options, permlevel=0)
            for field, kind, options in (
                ("reference_doc", "Link", "DocType"), ("reference_name", "Dynamic Link", "reference_doc"),
                ("clinical_note_type", "Link", "Clinical Note Type"), ("patient", "Link", "Patient"),
                ("practitioner", "Link", "Healthcare Practitioner"), ("user", "Link", "User"),
                ("posting_date", "Datetime", None), ("note", "Text Editor", None),
                *((field["fieldname"], field["fieldtype"], None) for field in CERTIFICATE_FIELDS),
            )
        }
        get_meta = self.f.get_meta
        self.f.get_meta = Mock(side_effect=lambda doctype, *, cached=True: (
            self.visit_meta(doctype) if doctype in self.company_fields
            else self.note_meta() if doctype == "Clinical Note"
            else get_meta(doctype, cached=cached)
        ))
        self.gateway._linked_fields.side_effect = lambda doctype, fields, *args: (
            Gateway._linked_fields(self.gateway, doctype, fields, *args)
            if doctype in (*self.company_fields, "Clinical Note") else None
        )
        self.f.db.count = Mock(return_value=1)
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
        self.native_release = certificate_release.release_pdf
        release = patch.object(certificate_release, "release_pdf", self.release_pdf)
        release.start()
        self.addCleanup(release.stop)
        self.fixture.settings["clinic_ui_certificate_signing"] = {
            "active": "key-1", "keys": {"key-1": "12" * 32},
        }
        self.certificate_ready = patch(
            "clinic_ui.runtime.certificate_fields.certificate_fields_ready", return_value=True,
        )
        self.certificate_ready.start()
        self.addCleanup(self.certificate_ready.stop)
        self.payload = self.use_format()

    def rollback(self):
        self.pending.clear()
        self.f.db.transaction_writes = 0

    def note_meta(self):
        return SimpleNamespace(
            get_field=self.note_fields.get,
            get_permlevel_access=lambda ptype, *, user: self.note_levels.get(ptype, [0]),
            get_masked_fields=lambda: [SimpleNamespace(fieldname=name) for name in self.note_masks],
        )

    def visit_meta(self, doctype):
        return SimpleNamespace(
            get_permlevel_access=lambda ptype, *, user: [0],
            get_masked_fields=lambda: (
                [SimpleNamespace(fieldname="company")] if doctype in self.masked_company else []
            ),
            get_field=lambda name: (
                self.company_fields[doctype] if name == "company" else SimpleNamespace(permlevel=0)
            ),
        )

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
        if doctype == "Company":
            raise self.f.PermissionError
        if doctype == "Clinical Note":
            return [
                {"name": name} for name, data in self.notes.items()
                if not self.hide_notes
                and all(data.get(field) == value for field, value in kwargs["filters"].items())
            ]
        return self.fixture.read_rows(doctype, **kwargs)

    def get_document(self, doctype, name=None, *, for_update=False):
        if doctype == "Company":
            raise self.f.PermissionError
        if isinstance(doctype, dict):
            self.assertIsNone(name)
            values = doctype
            doc = SimpleNamespace(**values)
            doc.get = lambda key: getattr(doc, key, None)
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
        if doctype == "Patient Appointment":
            self.assertEqual(name, "APT-1")
            if self.appointment_missing:
                raise self.f.DoesNotExistError
            return self.current_docs.get((doctype, name), self.appointment) if for_update else self.appointment
        if for_update and (doctype, name) in self.current_docs:
            return self.current_docs[doctype, name]
        if (doctype, name) == ("Healthcare Practitioner", "HP-1"):
            return self.practitioner_master
        if (doctype, name) == ("Patient", "PAT-1"):
            return self.patient_master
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
            key: val for key, val in vars(doc).items() if key not in ("get", "insert", "check_permission")
        }
        # Frappe returns a native datetime for the Datetime column even when a date string was passed.
        self.pending[name]["posting_date"] = datetime.fromisoformat(str(doc.posting_date))
        for field, definition in self.note_fields.items():
            if definition.fieldtype == "Date" and self.pending[name].get(field):
                self.pending[name][field] = date.fromisoformat(self.pending[name][field])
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
            self.payload | {"company": "Clinic Co"},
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
        native_values = self.f.db.get_values.side_effect
        for roles in ([], [("Item Manager",)], [("Doctor Role",), ("Extra Role",)]):
            def get_values(doctype, *args, **kwargs):
                return roles if doctype == "Has Role" else native_values(doctype, *args, **kwargs)

            with patch.object(self.f.db, "get_values", Mock(side_effect=get_values)), self.assertRaises(self.f.PermissionError):
                self.issue()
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

    def test_matching_native_company_links_issue_without_company_master_read(self):
        self.encounter.company = self.appointment.company = "Native Clinic"
        result = self.issue()
        self.assertTrue(result["issued"])
        self.appointment.check_permission.assert_called_with("read")
        self.assertEqual(self.release_pdf.call_args.kwargs["company"], "Native Clinic")
        for reader in (self.f.get_meta, self.f.get_list, self.f.get_doc):
            self.assertFalse(any(call.args[0] == "Company" for call in reader.call_args_list))

    def test_reloaded_appointment_identity_must_match_exactly(self):
        for field, wrong in (
            ("doctype", "Patient Encounter"), ("name", "apt-1"), ("patient", "PAT-other"),
            ("practitioner", "HP-other"), ("company", "clinic co"),
        ):
            with self.subTest(field=field), patch.object(self.appointment, field, wrong):
                with self.assertRaises(self.f.PermissionError):
                    self.issue()
        self.assertEqual(self.insert_calls, [])

    def test_missing_or_unreadable_appointment_denies(self):
        self.appointment_missing = True
        with self.assertRaises(self.f.PermissionError):
            self.issue()
        self.appointment_missing = False
        self.appointment.check_permission.side_effect = self.f.PermissionError
        with self.assertRaises(self.f.PermissionError):
            self.issue()
        self.assertEqual(self.insert_calls, [])

    def test_both_company_fields_must_be_readable_unmasked_company_links(self):
        for doctype, definition in self.company_fields.items():
            for attribute, wrong in (("fieldtype", "Data"), ("options", "Patient"), ("permlevel", 1)):
                with self.subTest(doctype=doctype, attribute=attribute):
                    with patch.object(definition, attribute, wrong), self.assertRaises(self.f.PermissionError):
                        self.issue()
            with self.subTest(doctype=doctype, masked=True):
                self.masked_company = {doctype}
                with self.assertRaises(self.f.PermissionError):
                    self.issue()
                self.masked_company = set()
        self.assertEqual(self.insert_calls, [])

    def test_multiple_operating_companies_deny_even_when_links_match(self):
        self.f.db.count.return_value = 2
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

    def test_second_cashier_share_failure_rolls_back_note_file_and_first_share(self):
        options_share = sys.modules["frappe"].share
        release = release_tests.CertificateReleaseTests()
        self.addCleanup(release.doCleanups)
        release.setUp()
        share = release.frappe.share
        share.get_shared = options_share.get_shared
        share.get_share_name = options_share.get_share_name
        share.get_users = lambda doctype, name: (
            release.get_users(doctype, name) if doctype == "File"
            else options_share.get_users(doctype, name)
        )
        format_name = self.payload["format"]
        self.fixture.docs["Print Format", format_name].update(doctype="Print Format", name=format_name)
        self.fixture.settings["clinic_ui_certificate_signing"] = release.settings
        self.f._dict, self.f.flags = release.frappe._dict, release.frappe.flags
        self.f.local.form_dict = release.request
        self.f.get_print = Mock(return_value=release.pdf)
        self.f.get_cached_doc = self.f.get_doc
        get_meta = self.f.get_meta
        self.f.get_meta = lambda doctype: (
            release.get_meta(doctype) if doctype == "DocShare" else get_meta(doctype)
        )
        self.f.db.count.side_effect = lambda doctype, filters: (
            release.file_count(doctype, filters) if doctype == "File" else 1
        )

        def get_document(doctype, name=None, *, for_update=False):
            if doctype == "File" or isinstance(doctype, dict) and doctype["doctype"] == "File":
                return release.get_doc(doctype, name)
            doc = self.get_document(doctype, name, for_update=for_update)
            if doctype == "Clinical Note":
                return release_tests.Doc(vars(doc), flags=release.note_flags)
            return doc

        self.f.get_doc.side_effect = get_document
        pending_at_failure = []

        def add_docshare(doctype, name, *, user, **rights):
            if user == release.roster[1]:
                pending_at_failure.append((
                    tuple(self.pending), release.file.name, release.file.attached_to_name,
                    [(row.user, row.share_name) for row in release.share_rows],
                ))
                raise RuntimeError("private cashier share detail")
            return release.add_docshare(doctype, name, user=user, **rights)

        def rollback():
            self.rollback()
            release.file = None
            release.share_rows.clear()

        share.add_docshare = Mock(side_effect=add_docshare)
        self.f.db.rollback.side_effect = rollback
        self.gateway.rollback.side_effect = lambda: Gateway.rollback(self.gateway)
        with patch.object(certificate_release, "release_pdf", self.native_release):
            self.assertEqual(self.issue(), (503, {"code": "UNAVAILABLE"}))

        self.assertEqual([call.kwargs["user"] for call in share.add_docshare.call_args_list],
                         list(release.roster))
        self.assertEqual(len(pending_at_failure), 1)
        number, = self.insert_calls
        file_id = share.add_docshare.call_args.args[1]
        self.assertEqual(pending_at_failure[0], ((number,), file_id, number, [(release.roster[0], file_id)]))
        self.assertEqual(
            (len(self.pending), int(release.file is not None), len(release.share_rows)),
            (0, 0, 0), "pending Clinical Note, File, DocShare counts after outer rollback",
        )
        self.gateway.rollback.assert_called_once_with()
        self.f.db.rollback.assert_called_once_with()
        self.f.db.commit.assert_not_called()

    def test_release_permission_error_rolls_back_and_denies(self):
        self.release_pdf.side_effect = self.f.PermissionError("private native detail")
        with self.assertRaises(self.f.PermissionError):
            self.issue()
        self.assertEqual(len(self.insert_calls), 1)
        self.assertEqual(self.pending, {})
        self.gateway.rollback.assert_called_once_with()

    def use_visual(self, *, leave=("2026-12-23", "2026-12-24")):
        modified = str(format_tests.LAYOUT_REVISION)
        self.layout_name = self.fixture.add_layout("Visit", modified)
        self.layout_modified = modified
        self.visual_leave = leave
        self.linked_names = ["Patient Example", "Doctor Example"]
        self.linked_notes = []
        self.layout_render = Mock(return_value=b"%PDF-preview")
        self.linked_names_fn = Mock(side_effect=self.capture_linked_names)
        layout_module = patch.multiple(
            certificate_layout_render, linked_names=self.linked_names_fn, render_layout=self.layout_render,
        )
        layout_module.start()
        self.addCleanup(layout_module.stop)
        return self.visual_payload()

    def capture_linked_names(self, gateway, note):
        self.linked_notes.append(note)
        return tuple(self.linked_names)

    def visual_payload(self, *, issue=False, encounterModified=None, reviewToken=None, **extra):
        payload = {
            "appointment": "APT-1", "encounter": "ENC-1", "format": self.layout_name,
            "kind": "layout", "modified": self.layout_modified,
            "license": "Doctor #12", "opinion": "Rest <today>",
            "leaveFrom": self.visual_leave[0], "leaveTo": self.visual_leave[1],
        }
        payload.update(extra)
        if issue:
            payload["encounterModified"] = (
                self.encounter.modified if encounterModified is None else encounterModified
            )
            payload["reviewToken"] = reviewToken
        return payload

    def preview(self, payload):
        return doctor_certificates.preview(self.gateway, payload, "csrf")

    def preview_for_issue(self, payload=None):
        payload = self.visual_payload() if payload is None else payload
        result = self.preview(payload)
        self.assertIsInstance(result, dict, result)
        return self.visual_payload(
            issue=True, encounterModified=result["encounterModified"],
            reviewToken=result["review"],
        )

    def test_preview_no_writes_returns_review_headers_and_exact_mapped_preview(self):
        from clinic_ui.core.certificate_publication import parse_snapshot

        payload = self.use_visual()
        result = self.preview(payload)
        self.assertEqual(result["pdf"], b"%PDF-preview")
        self.assertEqual(result["encounterModified"], self.encounter.modified)
        self.assertRegex(result["review"], r"\A[0-9a-f]{64}\Z")
        self.assertEqual(self.insert_calls, [])
        self.assertEqual(self.pending, {})
        self.assertEqual(self.notes, {})
        self.release_pdf.assert_not_called()
        self.f.db.sql.assert_not_called()
        self.f.db.commit.assert_not_called()
        self.assertEqual(self.gateway.rollback.call_count, 3)
        self.layout_render.assert_called_once()
        args, kwargs = self.layout_render.call_args
        self.assertEqual(args[0], self.gateway)
        self.assertIs(args[1], self.linked_notes[0])
        self.assertEqual(
            args[2], parse_snapshot(self.fixture.docs["Print Format", self.layout_name]["html"]),
        )
        self.assertEqual(args[3], ("Patient Example", "Doctor Example"))
        self.assertIs(kwargs.get("preview"), True)
        note = args[1]
        self.assertEqual(note.doctype, "Clinical Note")
        self.assertEqual(note.reference_doc, "Patient Encounter")
        self.assertEqual(note.reference_name, "ENC-1")
        self.assertEqual(note.patient, "PAT-1")
        self.assertEqual(note.practitioner, "HP-1")
        self.assertEqual(note.clinical_note_type, "Medical Certificate")
        for field, value in {
            "custom_clinic_certificate_license": "Doctor #12",
            "custom_clinic_certificate_opinion": "Rest <today>",
            "custom_clinic_certificate_issued_on": "2026-12-23",
            "custom_clinic_certificate_visit_on": "2026-12-20",
            "custom_clinic_certificate_leave_from": "2026-12-23",
            "custom_clinic_certificate_leave_to": "2026-12-24",
        }.items():
            self.assertEqual(getattr(note, field), value)
        self.assertRegex(note.custom_clinic_certificate_number, r"\A[0-9a-f]{32}\Z")
        self.assertEqual(self.linked_names_fn.call_count, 2)
        self.assertEqual(self.linked_names_fn.call_args_list[0].args, (self.gateway, note))

    def test_preview_refuses_already_issued_case_without_hidden_data_or_render(self):
        self.use_visual()
        self.notes["hidden-existing"] = {
            "reference_doc": "Patient Encounter", "reference_name": "ENC-1",
            "clinical_note_type": "Medical Certificate",
        }
        result = self.preview(self.visual_payload())
        self.assertEqual(result, (409, {"code": "OPERATION_CONFLICT"}))
        self.assertNotIn("hidden-existing", repr(result))
        self.layout_render.assert_not_called()
        self.linked_names_fn.assert_not_called()
        self.assertEqual(self.insert_calls, [])
        self.assertEqual(self.pending, {})

    def test_issue_native_readback_maps_values_and_calls_visual_release_contract(self):
        from clinic_ui.core.certificate_publication import parse_snapshot

        self.use_visual()
        issue_payload = self.preview_for_issue()
        result = self.issue(issue_payload)
        number = result["certificate"]
        self.assertRegex(number, r"\A[0-9a-f]{32}\Z")
        self.assertEqual(result, {
            "appointment": "APT-1", "encounter": "ENC-1", "format": self.layout_name,
            "certificate": number, "issued": True,
        })
        saved = self.pending[number]
        expected_custom = {
            "custom_clinic_certificate_number": number,
            "custom_clinic_certificate_license": "Doctor #12",
            "custom_clinic_certificate_opinion": "Rest <today>",
            "custom_clinic_certificate_issued_on": date(2026, 12, 23),
            "custom_clinic_certificate_visit_on": date(2026, 12, 20),
            "custom_clinic_certificate_leave_from": date(2026, 12, 23),
            "custom_clinic_certificate_leave_to": date(2026, 12, 24),
        }
        for field, value in expected_custom.items():
            self.assertEqual(saved[field], value)
        self.release_pdf.assert_called_once()
        args, kwargs = self.release_pdf.call_args
        self.assertEqual(args, (self.gateway,))
        self.assertIsNone(kwargs["config"])
        self.assertEqual(kwargs["company"], "Clinic Co")
        self.assertEqual(kwargs["format_name"], self.layout_name)
        self.assertEqual(
            kwargs["layout"],
            parse_snapshot(self.fixture.docs["Print Format", self.layout_name]["html"]),
        )
        self.assertEqual(kwargs["names"], ("Patient Example", "Doctor Example"))
        self.assertEqual(kwargs["values"], {
            "number": number, "issuedDate": "2026-12-23", "visitDate": "2026-12-20",
            "patientName": "Patient Example", "doctorName": "Doctor Example",
            "license": "Doctor #12", "opinion": "Rest <today>",
            "leaveFrom": "2026-12-23", "leaveTo": "2026-12-24",
        })
        self.assertIn(("create", False), self.permission_checks)
        self.assertIn(("read", True), self.permission_checks)
        self.assertIn(("write", True), self.permission_checks)
        self.f.db.commit.assert_not_called()
        self.f.db.sql.assert_not_called()

    def test_visual_blank_leave_dates_stay_blank_without_invented_dates(self):
        self.use_visual(leave=("", ""))
        issue_payload = self.preview_for_issue()
        result = self.issue(issue_payload)
        saved = self.pending[result["certificate"]]
        self.assertIsNone(saved["custom_clinic_certificate_leave_from"])
        self.assertIsNone(saved["custom_clinic_certificate_leave_to"])
        self.assertEqual(self.release_pdf.call_args.kwargs["values"]["leaveFrom"], "")
        self.assertEqual(self.release_pdf.call_args.kwargs["values"]["leaveTo"], "")

    def test_visual_issue_readback_date_or_custom_drift_conflicts_with_rollback(self):
        self.use_visual()
        issue_payload = self.preview_for_issue()
        native_insert = self.insert_note
        for field, drift in (
            ("custom_clinic_certificate_issued_on", "2026-12-24"),
            ("custom_clinic_certificate_license", "changed"),
        ):
            with self.subTest(field=field):
                def tamper(doc, number, field=field, drift=drift):
                    inserted = native_insert(doc, number)
                    self.pending[number][field] = drift
                    return inserted
                self.insert_note = tamper
                self.assertEqual(self.issue(issue_payload), (409, {"code": "OPERATION_CONFLICT"}))
                self.assertEqual(self.pending, {})
                self.release_pdf.assert_not_called()
                self.gateway.rollback.assert_called()
                self.insert_note = native_insert

    def test_changed_selection_encounter_input_or_names_conflicts_without_writes(self):
        preview_payload = self.use_visual()
        preview = self.preview(preview_payload)
        issue_payload = self.visual_payload(
            issue=True, encounterModified=preview["encounterModified"],
            reviewToken=preview["review"],
        )
        cases = [
            (issue_payload | {"modified": "changed"}, None),
            (issue_payload | {"license": "Changed license"}, None),
            (issue_payload | {"encounterModified": "changed"}, None),
            (issue_payload, lambda: setattr(self.encounter, "modified", "changed")),
            (issue_payload, lambda: self.fixture.docs["Print Format", self.layout_name].update(
                modified="changed",
            )),
            (issue_payload, lambda: setattr(self.encounter, "encounter_date", date(2026, 12, 21))),
        ]
        for payload, mutate in cases:
            saved_docs = dict(self.fixture.docs["Print Format", self.layout_name])
            saved_shares = self.fixture.shares[:]
            saved_encounter = (
                self.encounter.modified, self.encounter.encounter_date,
            )
            if mutate is not None:
                mutate()
            try:
                with self.subTest(payload=payload):
                    self.assertEqual(self.issue(payload), (409, {"code": "OPERATION_CONFLICT"}))
                    self.assertEqual(self.insert_calls, [])
                    self.assertEqual(self.pending, {})
                    self.release_pdf.assert_not_called()
            finally:
                self.fixture.docs["Print Format", self.layout_name].clear()
                self.fixture.docs["Print Format", self.layout_name].update(saved_docs)
                self.fixture.shares = saved_shares
                self.encounter.modified, self.encounter.encounter_date = saved_encounter

    def test_revoked_share_denies_preview_and_issue_without_writes(self):
        self.use_visual()
        preview = self.preview(self.visual_payload())
        issue_payload = self.visual_payload(
            issue=True, encounterModified=preview["encounterModified"],
            reviewToken=preview["review"],
        )
        saved_shares = self.fixture.shares[:]
        self.fixture.shares = [
            row for row in saved_shares
            if not (row[0] == "Print Format" and row[1] == self.layout_name)
        ]
        with self.assertRaises(self.f.PermissionError):
            self.issue(issue_payload)
        self.assertEqual(self.insert_calls, [])
        self.assertEqual(self.pending, {})
        self.release_pdf.assert_not_called()
        with self.assertRaises(self.f.PermissionError):
            self.preview(self.visual_payload())
        self.layout_render.assert_called_once()  # only the initial authorized preview
        self.fixture.shares = [
            row for row in saved_shares
            if not (row[0] == "Clinical Note Type" and row[1] == "Medical Certificate")
        ]
        with self.assertRaises(self.f.PermissionError):
            self.preview(self.visual_payload())
        self.assertEqual(self.insert_calls, [])
        self.assertEqual(self.pending, {})

    def test_visual_conflict_only_after_confirmed_rollback_and_uncertain_stays_frozen(self):
        self.use_visual()
        issue_payload = self.preview_for_issue()
        native_insert = self.insert_note

        def tamper(doc, number):
            inserted = native_insert(doc, number)
            self.pending[number]["custom_clinic_certificate_issued_on"] = "2026-12-24"
            return inserted

        self.insert_note = tamper
        self.assertEqual(self.issue(issue_payload), (409, {"code": "OPERATION_CONFLICT"}))
        self.assertEqual(self.pending, {})
        self.gateway.rollback.side_effect = RuntimeError("rollback unavailable")
        with self.assertRaisesRegex(doctor_certificates.RollbackFailed, "^native doctor certificate rollback failed$"):
            self.issue(issue_payload)
        self.assertEqual(len(self.insert_calls), 2)
        self.f.db.commit.assert_not_called()
        self.release_pdf.assert_not_called()

    def test_visual_release_failure_is_uncertain_not_conflict_and_rolls_back(self):
        self.use_visual()
        issue_payload = self.preview_for_issue()
        self.release_pdf.side_effect = RuntimeError("private renderer detail")
        self.assertEqual(self.issue(issue_payload), (503, {"code": "UNAVAILABLE"}))
        self.assertEqual(self.pending, {})
        self.assertEqual(len(self.insert_calls), 1)
        self.gateway.rollback.assert_called()
        self.f.db.commit.assert_not_called()

    def test_visual_issue_compares_snapshot_with_current_encounter_publication_and_names(self):
        self.use_visual()
        payload = self.preview_for_issue()
        changed_encounter = SimpleNamespace(**(vars(self.encounter) | {"modified": "current"}))
        publication = self.fixture.get_document("Print Format", self.layout_name)
        row = self.fixture.docs["Print Format", self.layout_name] | {"disabled": 1}
        publication.get = lambda field, *, default=None: row.get(field, default)
        for overrides in (
            {("Patient Encounter", "ENC-1"): changed_encounter},
            {("Print Format", self.layout_name): publication},
        ):
            with self.subTest(overrides=overrides.keys()), patch.dict(self.current_docs, overrides):
                self.assertEqual(self.issue(payload), (409, {"code": "OPERATION_CONFLICT"}))
        with patch.dict(self.fixture.current_names["Patient"], {"PAT-1": "Current Patient"}):
            self.assertEqual(self.issue(payload), (409, {"code": "OPERATION_CONFLICT"}))
        self.assertEqual(self.insert_calls, [])
        self.release_pdf.assert_not_called()

    def test_visual_issue_denies_current_practitioner_reassignment(self):
        self.use_visual()
        payload = self.preview_for_issue()
        with patch.object(self.practitioner_master, "user_id", "another@example.test"):
            with self.assertRaises(self.f.PermissionError):
                self.issue(payload)
        self.assertEqual(self.insert_calls, [])
        self.release_pdf.assert_not_called()

    def test_visual_issue_denies_current_appointment_no_longer_checked_in(self):
        self.use_visual()
        payload = self.preview_for_issue()
        appointment = SimpleNamespace(**(vars(self.appointment) | {"status": "Cancelled"}))
        with patch.dict(self.current_docs, {("Patient Appointment", "APT-1"): appointment}):
            with self.assertRaises(self.f.PermissionError):
                self.issue(payload)
        self.assertEqual(self.insert_calls, [])
        self.release_pdf.assert_not_called()

    def test_visual_checks_current_share_before_issue_and_after_preview_render(self):
        self.use_visual()
        payload = self.preview_for_issue()
        native_values = self.f.db.get_values.side_effect
        revoked = False

        def get_values(doctype, filters, *args, **kwargs):
            if doctype == "DocShare" and filters["share_name"] == self.layout_name and revoked:
                self.assertTrue(kwargs["for_update"])
                self.assertFalse(kwargs["cache"])
                return []
            return native_values(doctype, filters, *args, **kwargs)

        def revoke(*args, **kwargs):
            nonlocal revoked
            revoked = True
            return b"%PDF-preview"

        self.layout_render.side_effect = revoke
        with patch.object(self.f.db, "get_values", Mock(side_effect=get_values)):
            with self.assertRaises(self.f.PermissionError):
                self.preview(self.visual_payload())
            with self.assertRaises(self.f.PermissionError):
                self.issue(payload)
        self.assertEqual(self.insert_calls, [])
        self.release_pdf.assert_not_called()

    def test_current_shares_lock_only_actor_and_public_evidence(self):
        payload = self.use_visual()
        native_values = self.f.db.get_values.side_effect
        targets = []

        def get_values(doctype, filters, *args, **kwargs):
            if doctype == "DocShare":
                if filters.get("user") != self.actor and filters.get("everyone") != 1:
                    raise RuntimeError("unrelated holder")
                self.assertTrue(kwargs["for_update"])
                self.assertFalse(kwargs["wait"])
                targets.append(filters)
            return native_values(doctype, filters, *args, **kwargs)

        with patch.object(self.f.db, "get_values", Mock(side_effect=get_values)):
            self.assertEqual(self.preview(payload)["pdf"], b"%PDF-preview")
        self.assertEqual({row["share_name"] for row in targets if row.get("user") == self.actor}, {
            self.layout_name, "Medical Certificate",
        })
        self.assertEqual({row["share_name"] for row in targets if row.get("everyone") == 1}, {
            self.layout_name, "Medical Certificate",
        })

    def test_current_share_lock_contention_is_unavailable_not_denied(self):
        self.use_visual()
        payload = self.preview_for_issue()
        native_values = self.f.db.get_values.side_effect

        def get_values(doctype, filters, *args, **kwargs):
            if doctype == "DocShare" and kwargs.get("for_update"):
                raise RuntimeError("private NOWAIT diagnostic")
            return native_values(doctype, filters, *args, **kwargs)

        self.gateway.rollback.reset_mock()
        with patch.object(self.f.db, "get_values", Mock(side_effect=get_values)):
            self.assertEqual(self.issue(payload), (503, {"code": "UNAVAILABLE"}))
        self.gateway.rollback.assert_called_once_with()
        self.assertEqual(self.insert_calls, [])
        self.release_pdf.assert_not_called()

    def test_visual_denies_masked_and_nonpermitted_clinical_note_fields(self):
        self.use_visual()
        issue_payload = self.preview_for_issue()
        self.layout_render.reset_mock()
        for masks, levels in (
            ({"custom_clinic_certificate_opinion"}, {}),
            (set(), {"read": []}), (set(), {"create": []}), (set(), {"write": []}),
        ):
            with self.subTest(masks=masks, levels=levels):
                with patch.object(self, "note_masks", masks), patch.dict(self.note_levels, levels):
                    with self.assertRaises(self.f.PermissionError):
                        self.preview(self.visual_payload())
                    with self.assertRaises(self.f.PermissionError):
                        self.issue(issue_payload)
        self.layout_render.assert_not_called()
        self.release_pdf.assert_not_called()
        self.assertEqual(self.insert_calls, [])

    def test_preview_rejects_writes_in_each_phase(self):
        self.use_visual()
        for phase in ("prepare", "render", "confirm"):
            with self.subTest(phase=phase):
                link_calls = 0

                def linked_names(*args):
                    nonlocal link_calls
                    link_calls += 1
                    if (phase, link_calls) in (("prepare", 1), ("confirm", 2)):
                        self.f.db.transaction_writes += 1
                    return self.capture_linked_names(*args)

                def render(*args, **kwargs):
                    if phase == "render":
                        self.f.db.transaction_writes += 1
                    return b"%PDF-preview"

                self.linked_names_fn.side_effect = linked_names
                self.layout_render.reset_mock(side_effect=True)
                self.layout_render.side_effect = render
                self.gateway.rollback.reset_mock()
                self.assertEqual(self.preview(self.visual_payload()), (503, {"code": "UNAVAILABLE"}))
                self.assertEqual(self.f.db.transaction_writes, 0)
                self.assertEqual(self.gateway.rollback.call_count, ("prepare", "render", "confirm").index(phase) + 1)
                self.assertEqual(self.layout_render.call_count, int(phase != "prepare"))
        self.assertEqual(self.insert_calls, [])
        self.release_pdf.assert_not_called()

    def test_preview_final_rollback_failure_raises_at_boundary(self):
        self.use_visual()

        def rollback():
            if self.gateway.rollback.call_count == 3:
                raise RuntimeError("private rollback detail")
            self.rollback()

        self.gateway.rollback.side_effect = rollback
        with self.assertRaisesRegex(doctor_certificates.RollbackFailed, "^native doctor certificate rollback failed$"):
            self.preview(self.visual_payload())
        self.assertEqual(self.gateway.rollback.call_count, 3)

    def test_preview_fails_closed_without_native_write_counter(self):
        payload = self.use_visual()
        del self.f.db.transaction_writes
        self.assertEqual(self.preview(payload), (503, {"code": "UNAVAILABLE"}))
        self.layout_render.assert_not_called()

    def test_visual_zwj_option_can_be_previewed_and_issued(self):
        self.use_visual()
        self.layout_name = self.fixture.add_layout("Vis\u200dit", self.layout_modified)
        payload = self.preview_for_issue()
        self.assertTrue(self.issue(payload)["issued"])

    def test_visual_duplicate_at_insert_rolls_back_without_release(self):
        self.use_visual()
        payload = self.preview_for_issue()
        number = self.linked_notes[0].custom_clinic_certificate_number
        self.notes[number] = {"reference_name": "ENC-1"}
        self.hide_notes = True
        self.gateway.rollback.reset_mock()
        self.assertEqual(self.issue(payload), (409, {"code": "OPERATION_CONFLICT"}))
        self.assertEqual(self.insert_calls, [number])
        self.assertEqual(self.pending, {})
        self.gateway.rollback.assert_called_once_with()
        self.release_pdf.assert_not_called()

    def test_preview_api_returns_private_pdf_headers_and_passthrough_errors(self):
        payload = self.use_visual()
        self.gateway.mark_no_store.side_effect = lambda: Gateway.mark_no_store(self.gateway)
        try:
            from werkzeug.wrappers import Response
        except ImportError:
            # Frappe's Werkzeug dependency is optional in standalone unit runs.
            def Response(body, *, content_type, headers):
                return SimpleNamespace(headers=dict(headers))

        fake_response = Mock(wraps=Response)
        modules = {
            "frappe": SimpleNamespace(
                whitelist=lambda **options: lambda fn: fn,
                share=sys.modules["frappe"].share,
            ),
            "werkzeug.wrappers": SimpleNamespace(Response=fake_response),
            "clinic_ui.api.patients": SimpleNamespace(
                _body=lambda form: form, _csrf_token=lambda _: "csrf",
            ),
        }
        sys.modules.pop("clinic_ui.api.doctor_certificates", None)
        try:
            with patch.dict(sys.modules, modules):
                api = importlib.import_module("clinic_ui.api.doctor_certificates")
                with patch.object(api, "Gateway", return_value=self.gateway):
                    response = api.preview(**payload)
                    pdf, = fake_response.call_args.args
                    self.assertEqual(pdf, b"%PDF-preview")
                    self.assertEqual(
                        fake_response.call_args.kwargs["content_type"], "application/pdf",
                    )
                    # Installed Frappe app.process_response uses this exact merge.
                    response.headers.update(self.f.local.response_headers)
                    headers = response.headers
                    self.assertEqual(headers["Cache-Control"], "no-store, private")
                    self.assertEqual(headers["Pragma"], "no-cache")
                    self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                    self.assertIn("inline", headers["Content-Disposition"])
                    self.assertEqual(
                        headers["X-Clinic-Encounter-Modified"], self.encounter.modified,
                    )
                    self.assertRegex(
                        headers["X-Clinic-Certificate-Review"], r"\A[0-9a-f]{64}\Z",
                    )
                    self.assertNotIn("Patient Example", repr(headers))
                    fake_response.reset_mock()
                    self.f.local.response_headers = {}
                    self.assertEqual(
                        api.preview(**self.visual_payload(extra="x")),
                        (422, {"code": "VALIDATION"}),
                    )
                    self.assertEqual(self.f.local.response_headers, {"Cache-Control": "no-store"})
                    fake_response.assert_not_called()
        finally:
            sys.modules.pop("clinic_ui.api.doctor_certificates", None)

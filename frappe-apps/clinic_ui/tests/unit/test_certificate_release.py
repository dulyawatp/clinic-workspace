import base64
import sys
import unittest
from copy import deepcopy
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core.certificate_binding import verify_filename
from clinic_ui.core.certificate_format import render_format
from clinic_ui.core.certificate_publication import INERT_HTML, render_snapshot
from clinic_ui.runtime import (
    certificate_formats as formats,
    certificate_publication as publications,
    certificate_recipients,
    certificate_release,
)
from clinic_ui.runtime.certificate_access import UnverifiedAccess
from clinic_ui.runtime.certificate_release import release_pdf


class Doc(dict):
    __getattr__ = dict.__getitem__
    __setattr__ = dict.__setitem__

    def as_dict(self):
        return {key: value for key, value in self.items() if key != "flags"}


class PublicationDoc(Doc):
    def as_dict(self):
        return {**super().as_dict(), "custom_format": int(bool(self["custom_format"]))}


class CertificateReleaseTests(unittest.TestCase):
    owner = "doctor@example.test"
    note_id = "a" * 32
    company = "Clinic"
    filename = "Clinic MC - Visit"
    roster = ("cashier-a@example.test", "cashier-b@example.test")
    pdf = b"%PDF-1.4\nsynthetic binary \xff\x00\n%%EOF"
    settings = {"active": "test-key", "keys": {"test-key": "ab" * 32}}
    config = {"title": "Visit", "language": "en", "kind": "visit", "clinicName": "Clinic",
              "heading": "Medical Certificate", "statement": "Patient attended the clinic."}
    values = {"number": "MC-1", "issuedDate": "2026-12-23", "patientName": "Patient Name",
              "doctorName": "Doctor Name", "license": "1234", "visitDate": "2026-12-22",
              "opinion": "Rest", "leaveFrom": "", "leaveTo": ""}

    def setUp(self):
        self.note_flags = Doc(unrelated=True, clinic_certificate_render={"number": "untrusted"})
        self.note = Doc(name=self.note_id, owner=self.owner, doctype="Clinical Note",
                        clinical_note_type="Medical Certificate", reference_doc="Patient Encounter",
                        flags=self.note_flags)
        self.format = Doc(doctype="Print Format", name=self.filename, **formats._NATIVE,
                          html=render_format(self.config))
        self.cached = Doc(self.format)
        self.request = Doc(pdf_generator="Typst", settings={"print_font": "Other"}, key="client",
                           doc={"flags": {"clinic_certificate_render": {"number": "client"}}})
        self.denied = set()
        self.share_rows = []
        self.events = []
        self.file = None
        self.change_file = {}
        self.rewrite_bytes = self.pdf
        self.count = 1
        self.print_result = self.pdf
        self.frappe = ModuleType("frappe")
        self.frappe.session = SimpleNamespace(user=self.owner)
        self.frappe.local = SimpleNamespace(form_dict=self.request)
        self.frappe.flags = Doc(ignore_print_permissions=False)
        self.frappe._dict = Doc
        self.frappe.DoesNotExistError = KeyError
        self.frappe.PermissionError = PermissionError
        self.frappe.get_doc = self.get_doc
        self.frappe.get_cached_doc = lambda doctype, name: self.cached
        self.frappe.get_print = self.get_print
        self.frappe.get_meta = self.get_meta
        self.frappe.db = SimpleNamespace(count=self.file_count)
        self.frappe.share = SimpleNamespace(get_users=self.get_users, add_docshare=self.add_docshare)
        modules = patch.dict(sys.modules, {"frappe": self.frappe})
        self.addCleanup(modules.stop)
        modules.start()
        self.gateway = Mock(frappe=self.frappe, site="test.clinic")
        self.gateway.setting.return_value = self.settings
        self.gateway._clinical_master_permission.side_effect = self.permission
        recipients = patch.object(certificate_recipients, "resolve_recipients", return_value=self.roster)
        self.addCleanup(recipients.stop)
        self.recipients = recipients.start()

    def get_meta(self, doctype):
        if doctype == "Print Format":
            return SimpleNamespace(get_masked_fields=lambda: [])
        self.assertEqual(doctype, "DocShare")
        return SimpleNamespace(fields=[
            SimpleNamespace(fieldtype="Check", fieldname=field)
            for field in ("read", "write", "submit", "share", "everyone", "notify_by_email", "approve")
        ])

    def get_print(self, doctype, name, *, print_format, doc, as_pdf, no_letterhead, pdf_generator):
        self.events.append("print")
        self.assertEqual((doctype, name, print_format), ("Clinical Note", self.note_id, self.filename))
        self.assertEqual((as_pdf, no_letterhead, pdf_generator), (True, 1, "wkhtmltopdf"))
        self.assertIs(doc, self.note)
        self.assertEqual(self.frappe.local.form_dict, {})
        self.assertEqual(doc.flags.clinic_certificate_render, self.values)
        self.assertTrue(base64.b64decode(doc.flags.clinic_certificate_font_base64).startswith(b"\x00\x01\x00\x00"))
        if isinstance(self.print_result, Exception):
            raise self.print_result
        return self.print_result

    def permission(self, doctype, permission, doc=None):
        if (doctype, permission) in self.denied:
            raise PermissionError

    def get_doc(self, doctype, name=None):
        if isinstance(doctype, dict):
            doc = Doc(doctype)
            doc.check_permission = lambda right: self.permission("File", right, doc)
            doc.insert = lambda *, set_name: self.insert(doc, set_name)
            return doc
        if doctype == "Print Format" and name == self.filename:
            return self.format
        if doctype == "File" and self.file and name == self.file.name:
            self.events.append("reload file")
            doc = Doc({**self.file, **self.change_file})
            doc.check_permission = lambda right: self.permission("File", right, doc)
            doc.get_content = self.get_content
            return doc
        raise KeyError

    def insert(self, doc, name):
        self.events.append("insert file")
        self.assertRegex(name, "^[0-9a-f]{32}$")
        self.assertEqual(doc.content, self.pdf)
        self.file = Doc({**doc, "name": name, "is_folder": 0, "file_size": len(doc.content),
                         "file_url": "/private/files/" + doc.file_name})
        del self.file["content"]
        doc.name = name

    def get_content(self, *, encodings):
        self.assertEqual(encodings, ())
        return self.rewrite_bytes

    def file_count(self, doctype, filters):
        self.assertEqual((doctype, filters), ("File", {"file_url": self.file.file_url}))
        return self.count

    def get_users(self, doctype, name):
        self.assertEqual((doctype, name), ("File", self.file.name))
        return list(self.share_rows)

    def add_docshare(self, doctype, name, *, user, read, write, submit, share, everyone, notify):
        self.events.append("share")
        self.assertEqual((doctype, name), ("File", self.file.name))
        self.assertEqual((read, write, submit, share, everyone, notify), (1, 0, 0, 0, 0, 0))
        row = Doc(doctype="DocShare", name=f"share-{len(self.share_rows)}", share_doctype=doctype,
                  share_name=name, user=user, read=read, write=write, submit=submit, share=share,
                  everyone=everyone, approve=0, notify_by_email=1)
        self.share_rows.append(row)
        return row

    def release(self):
        return release_pdf(self.gateway, note=self.note, company=self.company, format_name=self.filename,
                           config=self.config, values=self.values)

    def test_renders_and_releases_only_exact_signed_private_file_to_current_roster(self):
        self.assertIsNone(self.release())
        self.assertEqual(self.events, ["print", "insert file", "reload file", "share", "share"])
        self.assertEqual(self.recipients.call_count, 2)
        self.assertEqual((self.file.owner, self.file.attached_to_doctype, self.file.attached_to_name,
                          self.file.is_private), (self.owner, "Clinical Note", self.note_id, 1))
        self.assertTrue(verify_filename(
            self.settings, self.file.file_name, site="test.clinic", company=self.company,
            owner=self.owner, note=self.note_id, file_id=self.file.name, pdf=self.pdf,
        ))
        self.assertEqual(tuple(row.user for row in self.share_rows), self.roster)
        self.assertIs(self.frappe.local.form_dict, self.request)
        self.assertIs(self.note.flags, self.note_flags)

    def test_rejects_noncanonical_or_stale_format_before_print(self):
        self.cached["font"] = "stale"
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.cached = Doc(self.format)
        self.format["html"] += "drift"
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.assertEqual(self.events, [])

    def test_rejects_invalid_note_identity_and_print_bypass(self):
        self.note.name = "wrong"
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.note.name = self.note_id
        self.frappe.flags.ignore_print_permissions = True
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.assertEqual(self.events, [])

    def test_restores_server_context_when_print_raises_and_rejects_non_pdf(self):
        self.print_result = RuntimeError("renderer failed")
        with self.assertRaises(RuntimeError):
            self.release()
        self.assertIs(self.frappe.local.form_dict, self.request)
        self.assertIs(self.note.flags, self.note_flags)
        self.print_result = b"<html>client data</html>"
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.assertEqual(self.events, ["print", "print"])

    def test_rejects_alias_url_or_duplicate_even_without_file_share(self):
        self.change_file = {"file_url": "/private/files/old.pdf"}
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.change_file = {}
        self.count = 2
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.assertEqual(self.share_rows, [])

    def test_requires_fresh_bytes_owner_attachment_and_privacy(self):
        for field, drift in (("owner", "stranger"), ("attached_to_name", "wrong"),
                             ("attached_to_field", "notes"), ("is_private", 0)):
            with self.subTest(field=field):
                self.change_file = {field: drift}
                with self.assertRaises(UnverifiedAccess):
                    self.release()
        self.change_file = {}
        self.rewrite_bytes = self.pdf[:-1] + b"?"
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.assertEqual(self.share_rows, [])

    def test_rejects_nonbyte_storage_readback_even_if_it_compares_equal(self):
        self.rewrite_bytes = bytearray(self.pdf)
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.assertEqual(self.share_rows, [])

    def test_denied_native_file_create_read_or_share_never_grants_access(self):
        for right in ("create", "read", "share"):
            with self.subTest(right=right):
                self.denied = {("File", right)}
                with self.assertRaises(PermissionError):
                    self.release()
        self.assertEqual(self.share_rows, [])

    def test_refuses_changed_roster_and_preexisting_grants(self):
        self.recipients.side_effect = [self.roster, (self.roster[0],)]
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.assertEqual(self.share_rows, [])
        self.recipients.side_effect = None
        self.share_rows = [Doc(everyone=1)]
        with self.assertRaises(UnverifiedAccess):
            self.release()
        self.assertNotIn("share", self.events)

    def test_final_readback_rejects_extra_missing_duplicate_or_stronger_shares(self):
        base = self.get_users
        for mutate in (lambda rows: rows[:1], lambda rows: rows + rows[:1],
                       lambda rows: rows + [Doc(rows[0], everyone=1, user=None)],
                       lambda rows: [Doc(rows[0], approve=1), rows[1]]):
            with self.subTest(mutate=mutate):
                self.share_rows = []
                self.frappe.share.get_users = lambda *args: mutate(base(*args)) if self.share_rows else []
                with self.assertRaises(UnverifiedAccess):
                    self.release()

    visual_layout = {
        "header": {"columns": []},
        "footer": {"columns": []},
        "sections": [{
            "label": "Certificate",
            "columns": [{"label": "", "fields": [{
                "label": "Patient", "fieldtype": "Link", "fieldname": "patient",
                "options": "Patient",
            }]}],
        }],
    }
    visual_name = "Clinic MC Layout - Visit"
    visual_names = ("Patient Example", "Doctor Example")

    def configure_visual(self):
        layout = deepcopy(self.visual_layout)
        publication = PublicationDoc({
            **publications.NATIVE,
            "doctype": "Print Format", "name": self.visual_name,
            "html": render_snapshot(layout), "modified": "2026-12-23 10:00:00.000001",
            "modified_by": self.owner,
        })
        cached = PublicationDoc(publication)
        original_get_doc = self.get_doc

        def get_doc(doctype, name=None):
            if doctype == "Print Format" and name == self.visual_name:
                return publication
            return original_get_doc(doctype, name)

        self.frappe.get_doc = get_doc
        self.frappe.get_cached_doc = lambda doctype, name: cached
        render = Mock(return_value=self.pdf)
        module = SimpleNamespace(render_layout=render)
        import clinic_ui.runtime as runtime_package

        modules = patch.dict(sys.modules, {
            "clinic_ui.runtime.certificate_layout_render": module,
        })
        modules.start()
        self.addCleanup(modules.stop)
        attribute = patch.object(runtime_package, "certificate_layout_render", module, create=True)
        attribute.start()
        self.addCleanup(attribute.stop)
        return layout, publication, cached, render

    def release_visual(self, layout, *, names=None, format_name=None, config=None):
        return release_pdf(
            self.gateway, note=self.note, company=self.company,
            format_name=format_name or self.visual_name, config=config, values=self.values,
            layout=layout, names=self.visual_names if names is None else names,
        )

    def test_visual_release_renders_published_layout_into_same_signed_private_file_and_shares(self):
        layout, publication, cached, render = self.configure_visual()
        self.assertIsNone(self.release_visual(layout))
        render.assert_called_once_with(
            self.gateway, self.note, layout, self.visual_names, preview=False,
        )
        self.assertEqual(self.events, ["insert file", "reload file", "share", "share"])
        self.assertEqual(self.recipients.call_count, 2)
        self.assertEqual((self.file.owner, self.file.attached_to_doctype, self.file.attached_to_name,
                          self.file.is_private), (self.owner, "Clinical Note", self.note_id, 1))
        self.assertTrue(verify_filename(
            self.settings, self.file.file_name, site="test.clinic", company=self.company,
            owner=self.owner, note=self.note_id, file_id=self.file.name, pdf=self.pdf,
        ))
        self.assertEqual(tuple(row.user for row in self.share_rows), self.roster)
        self.assertIs(self.frappe.local.form_dict, self.request)
        self.assertEqual(len(cached), len(publication))

    def test_visual_release_rejects_stale_disabled_or_uncanonical_publication_before_render(self):
        layout, publication, cached, render = self.configure_visual()
        for mutate in (
            lambda: publication.__setitem__("disabled", 1),
            lambda: publication.__setitem__("html", INERT_HTML),
            lambda: publication.__setitem__("format_data", "{}"),
            lambda: cached.__setitem__("modified", "changed"),
            lambda: cached.__setitem__("html", INERT_HTML),
        ):
            saved_publication = Doc(publication)
            saved_cached = Doc(cached)
            mutate()
            if publication["disabled"] == 1:
                cached["disabled"] = 1
            with self.subTest(publication=dict(publication)):
                with self.assertRaises(UnverifiedAccess):
                    self.release_visual(layout)
            publication.clear()
            publication.update(saved_publication)
            cached.clear()
            cached.update(saved_cached)
        # Wrong layout, wrong format name, bypass flag and malformed input.
        for kwargs in (
            {"layout": {**layout, "sections": []}},
            {"layout": layout, "format_name": "Clinic MC - Visit"},
            {"layout": layout, "names": ("Only",)},
            {"layout": layout, "names": ["Patient Example", "Doctor Example"]},
            {"layout": None},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(UnverifiedAccess):
                    if "layout" in kwargs and "format_name" in kwargs:
                        self.release_visual(kwargs["layout"], format_name=kwargs["format_name"])
                    elif "names" in kwargs:
                        self.release_visual(kwargs["layout"], names=kwargs["names"])
                    else:
                        self.release_visual(kwargs["layout"])
        self.frappe.flags.ignore_print_permissions = True
        with self.assertRaises(UnverifiedAccess):
            self.release_visual(layout)
        self.frappe.flags.ignore_print_permissions = False
        render.assert_not_called()
        self.assertEqual(self.share_rows, [])
        self.assertEqual(self.events, [])

    def test_visual_release_keeps_legacy_and_visual_calls_unambiguous(self):
        layout, publication, cached, render = self.configure_visual()
        with self.assertRaises(UnverifiedAccess):
            self.release_visual(layout, config=self.config)
        with self.assertRaises(UnverifiedAccess):
            release_pdf(
                self.gateway, note=self.note, company=self.company, format_name=self.filename,
                config=None, values=self.values, layout=None, names=None,
            )
        with self.assertRaises(UnverifiedAccess):
            release_pdf(
                self.gateway, note=self.note, company=self.company, format_name=self.filename,
                config=self.config, values=self.values, layout=layout, names=self.visual_names,
            )
        render.assert_not_called()
        self.assertEqual(self.events, [])

    def test_visual_release_rejects_raw_check_values_hidden_by_as_dict(self):
        layout, publication, cached, render = self.configure_visual()
        for side, doc in (("fresh", publication), ("cached", cached)):
            with self.subTest(side=side), patch.dict(doc, custom_format=2):
                self.assertEqual(publication.as_dict(), cached.as_dict())
                self.assertIsNone(publications.publication_state(doc))
                self.assertIsNotNone(publications.publication_state(doc.as_dict()))
                with self.assertRaises(UnverifiedAccess):
                    self.release_visual(layout)
        render.assert_not_called()
        self.assertIsNone(self.file)
        self.assertEqual(self.events, [])

    def test_visual_release_refuses_changed_recipients_and_second_share_failure(self):
        layout, publication, cached, render = self.configure_visual()
        self.recipients.side_effect = [self.roster, (self.roster[0],)]
        with self.assertRaises(UnverifiedAccess):
            self.release_visual(layout)
        self.assertEqual(self.share_rows, [])
        self.assertNotIn("share", self.events)
        # Second recipient failure propagates after the first share is attempted.
        self.recipients.side_effect = None
        original = self.frappe.share.add_docshare

        def failing(doctype, name, *, user, **rights):
            if user == self.roster[1]:
                raise RuntimeError("second recipient failed")
            return original(doctype, name, user=user, **rights)

        self.frappe.share.add_docshare = failing
        with self.assertRaises(RuntimeError):
            self.release_visual(layout)
        self.assertEqual([row.user for row in self.share_rows], [self.roster[0]])

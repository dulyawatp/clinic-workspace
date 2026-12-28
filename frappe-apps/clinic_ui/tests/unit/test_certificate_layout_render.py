import base64
import json
import sys
import unittest
from copy import deepcopy
from html import escape
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from clinic_ui.core.certificate_fields import CERTIFICATE_FIELDS, PREFIX
from clinic_ui.runtime import certificate_layout_render
from clinic_ui.runtime.certificate_access import UnverifiedAccess
from clinic_ui.runtime.frappe_gateway import LinkedFieldAccessError

import clinic_ui.runtime as _runtime_package

# Keep focused mock-module tests isolated: only bind the submodule for this module.
if getattr(_runtime_package, "certificate_layout_render", None) is certificate_layout_render:
    del _runtime_package.certificate_layout_render


class Doc(dict):
    __getattr__ = dict.__getitem__
    __setattr__ = dict.__setitem__

    def update(self, *args, **kwargs):
        dict.update(self, *args, **kwargs)
        return self


def layout(label="Patient & label", opinion_label="Opinion 'label'", static="Static & text"):
    return {
        "header": {"columns": []},
        "footer": {"columns": []},
        "sections": [{
            "label": "Section & label",
            "columns": [{"label": "", "fields": [
                {"label": label, "fieldtype": "Link", "fieldname": "patient", "options": "Patient"},
                {"label": "Doctor", "fieldtype": "Link", "fieldname": "practitioner",
                 "options": "Healthcare Practitioner"},
                {"label": "Number", "fieldtype": "Data",
                 "fieldname": PREFIX + "number"},
                {"label": "License", "fieldtype": "Data",
                 "fieldname": PREFIX + "license"},
                {"label": opinion_label, "fieldtype": "Small Text",
                 "fieldname": PREFIX + "opinion"},
                {"label": "Issued", "fieldtype": "Date",
                 "fieldname": PREFIX + "issued_on"},
                {"label": "Visit", "fieldtype": "Date",
                 "fieldname": PREFIX + "visit_on"},
                {"label": "Leave from", "fieldtype": "Date",
                 "fieldname": PREFIX + "leave_from"},
                {"label": "Leave to", "fieldtype": "Date",
                 "fieldname": PREFIX + "leave_to"},
                {"label": "", "fieldtype": "Static Text", "fieldname": "static_text_note",
                 "custom": 1, "text": static},
            ]}],
        }],
    }


class FakeMeta:
    def __init__(self, fields, *, levels=None, masked=None):
        self._fields = fields
        self._levels = levels or {}
        self._masked = set(masked or ())

    def get_field(self, name):
        return self._fields.get(name)

    def get_permlevel_access(self, permission="read", parenttype=None, *, user=None):
        return list(self._levels.get(permission, [0]))

    def get_masked_fields(self):
        return [SimpleNamespace(fieldname=name) for name in sorted(self._masked)]


class CertificateLayoutRenderTests(unittest.TestCase):
    actor = "doctor@example.test"

    def setUp(self):
        self.layout = layout()
        self.original_layout = deepcopy(self.layout)
        self.names = {"Patient": "Patient & <One>", "Healthcare Practitioner": "Doctor 'Two' & Co"}
        self.denied_docs = set()
        self.masked = {}
        self.levels = {}
        self.meta_overrides = {}
        self.value_overrides = {}
        self.events = []
        self.print_formats = []
        self.instances = []
        self.validated = []
        self.generator_on_render = None
        self.generator_after_prepare = None
        self.render_result = None
        self.request = Doc(sid="secret")
        self.form_dict = Doc(key="client-key", generator="Typst")
        self.frappe = self.make_frappe()
        self.gateway = SimpleNamespace(
            frappe=self.frappe, site="test.clinic",
            _linked_fields=self.linked_fields,
        )
        modules = patch.dict(sys.modules, self.modules())
        self.addCleanup(modules.stop)
        modules.start()
        modules = patch.dict(sys.modules, {"frappe": self.frappe})
        self.addCleanup(modules.stop)
        modules.start()

    def cert_meta_fields(self):
        return {
            field["fieldname"]: SimpleNamespace(
                fieldname=field["fieldname"], fieldtype=field["fieldtype"],
                options=None, permlevel=0,
            )
            for field in CERTIFICATE_FIELDS
        }

    def base_meta(self, doctype):
        if doctype == "Clinical Note":
            fields = {
                "patient": SimpleNamespace(
                    fieldname="patient", fieldtype="Link", options="Patient", permlevel=0,
                ),
                "practitioner": SimpleNamespace(
                    fieldname="practitioner", fieldtype="Link",
                    options="Healthcare Practitioner", permlevel=0,
                ),
                **self.cert_meta_fields(),
            }
        elif doctype == "Patient":
            fields = {"patient_name": SimpleNamespace(
                fieldname="patient_name", fieldtype="Data", options=None, permlevel=0,
            )}
        elif doctype == "Healthcare Practitioner":
            fields = {"practitioner_name": SimpleNamespace(
                fieldname="practitioner_name", fieldtype="Data", options=None, permlevel=0,
            )}
        else:
            fields = {}
        fields.update(self.meta_overrides.get(doctype, {}))
        return fields

    def get_meta(self, doctype, *, cached=True):
        return FakeMeta(
            self.base_meta(doctype),
            levels=self.levels.get(doctype),
            masked=self.masked.get(doctype),
        )

    def linked_fields(self, doctype, fields, ptype="read", parent_meta=None):
        meta = self.get_meta(doctype)
        levels = set(meta.get_permlevel_access(ptype, user=self.actor))
        masks = meta.get_masked_fields()
        if masks is None:
            raise LinkedFieldAccessError("field access unavailable")
        masked = {item.fieldname for item in masks}
        for field in fields:
            definition = meta.get_field(field)
            if definition is None or definition.permlevel not in levels or field in masked:
                raise LinkedFieldAccessError("field access denied")
        return meta

    def raw_target(self, doctype, field):
        if doctype == "Patient":
            return "patient_name"
        self.assertEqual(doctype, "Healthcare Practitioner")
        return "practitioner_name"

    def target_doc(self, doctype):
        return {
            "Patient": "PAT-1",
            "Healthcare Practitioner": "HP-1",
        }[doctype]

    def get_value(self, doctype, name, field):
        self.assertIn(doctype, ("Patient", "Healthcare Practitioner"))
        self.assertEqual(name, self.target_doc(doctype))
        self.assertEqual(field, self.raw_target(doctype, field))
        key = (doctype, name, field)
        override = self.value_overrides.get(key, self.names[doctype])
        if isinstance(override, Exception):
            raise override
        return override

    def has_permission(self, doctype, ptype="read", doc=None, **kwargs):
        if ptype != "read":
            return False
        return (doctype, doc) not in self.denied_docs

    def get_doc(self, doctype, name=None):
        if doctype == "Patient":
            self.assertEqual(name, "PAT-1")
            return SimpleNamespace(
                name=name, doctype=doctype,
                has_permlevel_access_to=lambda field, df: True,
            )
        if doctype == "Healthcare Practitioner":
            self.assertEqual(name, "HP-1")
            return SimpleNamespace(
                name=name, doctype=doctype,
                has_permlevel_access_to=lambda field, df: True,
            )
        raise AssertionError((doctype, name))

    def get_formatted(self, fieldname):
        value = self.note.get(fieldname)
        if fieldname in (PREFIX + "issued_on", PREFIX + "visit_on",
                         PREFIX + "leave_from", PREFIX + "leave_to"):
            if value in (None, ""):
                return ""
            if fieldname.endswith("issued_on"):
                return "23-12-2026"
            if fieldname.endswith("visit_on"):
                return "20-12-2026"
            if fieldname.endswith("leave_from"):
                return "23-12-2026"
            return "24-12-2026"
        if fieldname == PREFIX + "opinion":
            return str(value or "").replace("\n", "<br>")
        return value

    def new_doc(self, doctype):
        self.assertEqual(doctype, "Print Format")
        doc = Doc(doctype=doctype)
        doc.get = lambda key, default=None: dict.get(doc, key, default)
        self.print_formats.append(doc)
        return doc

    def validate_print_permission(self, doc):
        self.validated.append(doc)
        self.events.append("validate")
        self.assertFalse(hasattr(self.frappe.local, "request"))
        self.assertEqual(self.frappe.local.form_dict, {})
        if self.frappe.flags.get("ignore_print_permissions"):
            return
        if self.deny_validation:
            raise self.frappe.PermissionError("denied")

    def make_frappe(self):
        f = ModuleType("frappe")
        f.__path__ = []
        f.session = SimpleNamespace(user=self.actor)
        f.local = SimpleNamespace(request=self.request, form_dict=self.form_dict)
        f.flags = Doc(ignore_print_permissions=False)
        f._dict = Doc
        f.PermissionError = PermissionError
        f.DoesNotExistError = KeyError
        f.get_meta = self.get_meta
        f.has_permission = self.has_permission
        f.get_doc = self.get_doc
        f.new_doc = self.new_doc
        f.db = SimpleNamespace(get_value=self.get_value, transaction_writes=0)
        self.note = Doc(
            doctype="Clinical Note",
            name="a" * 32,
            owner=self.actor,
            reference_doc="Patient Encounter",
            reference_name="ENC-1",
            clinical_note_type="Medical Certificate",
            patient="PAT-1",
            practitioner="HP-1",
            **{
                PREFIX + "number": "MC-123",
                PREFIX + "license": "Lic <7> & \"q\"",
                PREFIX + "opinion": "Rest <b> & 'quote'\nline two",
                PREFIX + "issued_on": "2026-12-23",
                PREFIX + "visit_on": "2026-12-20",
                PREFIX + "leave_from": "2026-12-23",
                PREFIX + "leave_to": "2026-12-24",
            },
        )
        self.note.get_formatted = self.get_formatted
        self.note.meta = self.get_meta("Clinical Note")
        self.note.flags = Doc(unrelated=True)
        self.deny_validation = False
        return f

    def modules(self):
        utils = ModuleType("frappe.utils")
        utils.__path__ = []
        pfg = ModuleType("frappe.utils.print_format_generator")
        pfg.PrintFormatGenerator = self.generator_class()
        utils.print_format_generator = pfg
        self.frappe.utils = utils
        www = ModuleType("frappe.www")
        www.__path__ = []
        pv = ModuleType("frappe.www.printview")
        pv.validate_print_permission = self.validate_print_permission
        www.printview = pv
        self.frappe.www = www
        return {
            "frappe": self.frappe,
            "frappe.utils": utils,
            "frappe.utils.print_format_generator": pfg,
            "frappe.www": www,
            "frappe.www.printview": pv,
        }

    def generator_class(self):
        test = self

        class FakeGenerator:
            def __init__(self, print_format, doc, letterhead=None, style=None,
                         settings=None, no_letterhead=None):
                self.print_format = print_format
                self.doc = doc
                self.no_letterhead = no_letterhead
                self.print_settings = SimpleNamespace(repeat_header_footer=0)
                self.context = SimpleNamespace(
                    print_style=SimpleNamespace(css="site style"),
                )
                test.events.append("generator")
                self.build_context()
                self.layout = self.get_layout(print_format)
                self.context.layout = self.layout
                self.context.letterhead = None
                self.print_style_used = "unset"
                test.instances.append(self)

            def build_context(self):
                self.context.doc = self.doc

            def get_layout(self, print_format):
                raw = json.loads(print_format.format_data)
                for section in raw["sections"]:
                    for column in section["columns"]:
                        for df in column["fields"]:
                            self._prepare_field(df, section, {})
                for zone in ("header", "footer"):
                    for column in (raw.get(zone) or {}).get("columns", []):
                        for df in column.get("fields", []):
                            self._prepare_field(df, zone, {})
                return raw

            def has_field_access(self, doc, meta, fieldname, source_fieldname=None):
                return True

            def prepare_linked_field(self, df):
                if df.get("fieldtype") != "Linked Field" or not df.get("link_path"):
                    return
                path = df["link_path"]
                if "." not in path:
                    return
                link_fieldname, target_fieldname = path.split(".", 1)
                link_df = self.doc.meta.get_field(link_fieldname)
                if not link_df or link_df.fieldtype != "Link" or not link_df.options:
                    return
                name = self.doc.get(link_fieldname)
                if not name or not test.frappe.has_permission(
                    link_df.options, ptype="read", doc=name,
                ):
                    return
                target_meta = test.frappe.get_meta(link_df.options)
                target_df = target_meta.get_field(target_fieldname)
                if not target_df:
                    return
                if target_df.permlevel:
                    target_doc = test.frappe.get_doc(link_df.options, name)
                    if not target_doc.has_permlevel_access_to(target_fieldname, target_df):
                        return
                value = test.frappe.db.get_value(link_df.options, name, target_fieldname)
                if value is None:
                    return
                df["_value"] = value

            def _prepare_field(self, df, section, eval_locals):
                df["renderer"] = df.get("fieldtype", "Data").replace(" ", "")
                self.prepare_linked_field(df)
                if test.generator_after_prepare:
                    test.generator_after_prepare(df)

            def get_main_html(self):
                self.print_style_used = self.context.print_style
                parts = ["<html><head><style>",
                         str(self.print_format.get("css") or ""), "</style></head><body>"]

                def zone(value):
                    for column in value.get("columns", []):
                        for df in column.get("fields", []):
                            if df.get("fieldtype") == "Static Text":
                                parts.append("<p class=\"static\">" + escape(df.get("text") or "") + "</p>")
                            else:
                                label = escape(df.get("label") or "")
                                value = df.get("_value")
                                if value is None:
                                    value = self.doc.get_formatted(df.get("fieldname"))
                                parts.append(
                                    "<div><span class=\"label\">" + label
                                    + "</span><span class=\"value\">" + str(value) + "</span></div>"
                                )

                if self.print_settings.repeat_header_footer:
                    zone(self.layout.get("footer") or {"columns": []})
                for section in self.layout.get("sections", []):
                    if section.get("label"):
                        parts.append("<h1>" + escape(section["label"]) + "</h1>")
                    zone({"columns": section.get("columns", [])})
                parts.append("</body></html>")
                return "".join(parts)

            def render_pdf(self):
                self.rendered = True
                test.events.append("render")
                self.assert_sanitized()
                if test.generator_on_render:
                    test.generator_on_render(self)
                if test.render_result is not None:
                    return test.render_result
                return b"%PDF-" + self.get_main_html().encode("utf-8")

            def assert_sanitized(self):
                test.assertFalse(hasattr(test.frappe.local, "request"))
                test.assertEqual(test.frappe.local.form_dict, {})

        return FakeGenerator

    def call_linked_names(self):
        return certificate_layout_render.linked_names(self.gateway, self.note)

    def call_render(self, *, preview=False, names="default", layout_data=None):
        if names == "default":
            names = (self.names["Patient"], self.names["Healthcare Practitioner"])
        return certificate_layout_render.render_layout(
            self.gateway, self.note,
            self.layout if layout_data is None else layout_data,
            names, preview=preview,
        )

    def test_linked_names_resolves_only_permitted_native_target_names(self):
        self.assertEqual(
            self.call_linked_names(),
            (self.names["Patient"], self.names["Healthcare Practitioner"]),
        )
        self.assertEqual(self.frappe.db.transaction_writes, 0)

    def test_linked_names_fails_closed_on_missing_or_denied_names_without_id_fallback(self):
        self.value_overrides[("Patient", "PAT-1", "patient_name")] = None
        with self.assertRaises(self.frappe.PermissionError):
            self.call_linked_names()
        self.value_overrides[("Patient", "PAT-1", "patient_name")] = "   "
        with self.assertRaises(self.frappe.PermissionError):
            self.call_linked_names()
        self.value_overrides[("Patient", "PAT-1", "patient_name")] = 123
        with self.assertRaises(self.frappe.PermissionError):
            self.call_linked_names()
        self.value_overrides.clear()
        self.denied_docs.add(("Patient", "PAT-1"))
        with self.assertRaises(self.frappe.PermissionError):
            self.call_linked_names()
        self.denied_docs.clear()
        self.masked["Healthcare Practitioner"] = {"practitioner_name"}
        with self.assertRaises(self.frappe.PermissionError):
            self.call_linked_names()
        self.masked.clear()
        self.masked["Clinical Note"] = {"patient"}
        with self.assertRaises(self.frappe.PermissionError):
            self.call_linked_names()
        self.masked.clear()
        self.levels["Patient"] = {"read": []}
        with self.assertRaises(self.frappe.PermissionError):
            self.call_linked_names()
        self.levels.clear()
        self.meta_overrides["Clinical Note"] = {"patient": SimpleNamespace(
            fieldname="patient", fieldtype="Data", options=None, permlevel=0,
        )}
        with self.assertRaises(self.frappe.PermissionError):
            self.call_linked_names()
        self.meta_overrides.clear()
        self.meta_overrides["Patient"] = {"patient_name": SimpleNamespace(
            fieldname="patient_name", fieldtype="Link", options="Patient", permlevel=0,
        )}
        with self.assertRaises(self.frappe.PermissionError):
            self.call_linked_names()
        self.meta_overrides.clear()
        for field in ("patient", "practitioner"):
            original = self.note[field]
            self.note[field] = ""
            with self.subTest(field=field), self.assertRaises(self.frappe.PermissionError):
                self.call_linked_names()
            self.note[field] = original

    def test_render_uses_transient_native_linked_fields_and_escapes_once(self):
        note_flags = self.note.flags
        result = self.call_render()
        self.assertTrue(result.startswith(b"%PDF-"))
        self.assertEqual(len(self.instances), 1)
        renderer = self.instances[0]
        self.assertIsNone(renderer.print_style_used)
        self.assertTrue(renderer.rendered)
        self.assertEqual(len(self.print_formats), 1)
        format_doc = self.print_formats[0]
        self.assertEqual(format_doc.get("doctype"), "Print Format")
        self.assertTrue(format_doc.get("name"))
        self.assertEqual(format_doc.get("pdf_generator"), "chrome")
        self.assertIsNone(format_doc.get("font"))
        self.assertEqual(format_doc.get("disabled"), 0)
        self.assertEqual(format_doc.get("raw_printing"), 0)
        self.assertIn("@font-face", format_doc.get("css"))
        self.assertIn("Sarabun", format_doc.get("css"))
        self.assertNotIn("fonts.googleapis.com", format_doc.get("css"))
        font = (Path(certificate_layout_render.__file__).resolve().parents[1]
                / "core" / "fonts" / "Sarabun-Regular.ttf").read_bytes()
        self.assertIn(base64.b64encode(font).decode("ascii"), format_doc.get("css"))
        stored = json.loads(format_doc.get("format_data"))
        by_name = {
            field["fieldname"]: field
            for section in stored["sections"] for column in section["columns"]
            for field in column["fields"]
        }
        self.assertEqual(by_name["patient"]["fieldtype"], "Linked Field")
        self.assertEqual(by_name["patient"]["link_path"], "patient.patient_name")
        self.assertEqual(by_name["practitioner"]["fieldtype"], "Linked Field")
        self.assertEqual(
            by_name["practitioner"]["link_path"], "practitioner.practitioner_name",
        )
        # The caller layout is untouched.
        self.assertEqual(self.layout, self.original_layout)
        self.assertEqual(self.validated, [self.note])
        body = result.decode("utf-8")
        self.assertNotIn("<One>", body)
        self.assertIn("Patient &amp; &lt;One&gt;", body)
        self.assertIn("Doctor &#x27;Two&#x27; &amp; Co", body)
        self.assertIn("Lic &lt;7&gt; &amp; &quot;q&quot;", body)
        self.assertIn("Rest &lt;b&gt; &amp; &#x27;quote&#x27;<br>line two", body)
        self.assertIn("23-12-2026", body)
        self.assertIn("20-12-2026", body)
        self.assertIn("24-12-2026", body)
        self.assertIn("Patient &amp; label", body)
        self.assertNotIn("Patient &amp;amp; label", body)
        self.assertIn("Section &amp; label", body)
        self.assertIn("Static &amp; text", body)
        # Raw persisted values and request context are preserved.
        self.assertEqual(self.note[PREFIX + "opinion"], "Rest <b> & 'quote'\nline two")
        self.assertEqual(self.note[PREFIX + "license"], "Lic <7> & \"q\"")
        self.assertIs(self.note.flags, note_flags)
        self.assertEqual(self.note.flags, {"unrelated": True})
        self.assertIs(self.frappe.local.request, self.request)
        self.assertIs(self.frappe.local.form_dict, self.form_dict)
        self.assertEqual(self.frappe.db.transaction_writes, 0)
        self.assertNotIn("PREVIEW ONLY", body)
        self.assertEqual(renderer.print_settings.repeat_header_footer, 0)
        # Transient format is never persisted.
        self.assertEqual(self.events, ["validate", "generator", "render"])
        self.assertNotIn("insert", format_doc)

    def test_render_passes_nonzero_existing_writes_only_when_delta_is_zero(self):
        self.frappe.db.transaction_writes = 4
        result = self.call_render()
        self.assertTrue(result.startswith(b"%PDF-"))
        self.assertEqual(self.frappe.db.transaction_writes, 4)

    def test_preview_marks_visible_repeated_watermark_and_issue_does_not(self):
        preview = self.call_render(preview=True)
        self.assertIn("ตัวอย่างเท่านั้น — PREVIEW ONLY".encode("utf-8"), preview)
        self.assertEqual(self.instances[0].print_settings.repeat_header_footer, 1)
        footer = json.loads(self.print_formats[0].get("format_data"))["footer"]
        fields = [field for column in footer["columns"] for field in column["fields"]]
        self.assertEqual(len(fields), 1)
        self.assertEqual(fields[0]["fieldtype"], "Static Text")
        self.assertEqual(fields[0]["custom"], 1)
        self.assertEqual(fields[0]["text"], "ตัวอย่างเท่านั้น — PREVIEW ONLY")
        self.assertEqual(
            self.instances[0].layout["footer"]["columns"][0]["fields"][0]["text"],
            "ตัวอย่างเท่านั้น — PREVIEW ONLY",
        )
        self.instances.clear()
        self.print_formats.clear()
        issued = self.call_render(preview=False)
        self.assertNotIn("PREVIEW ONLY".encode("utf-8"), issued)
        self.assertEqual(self.instances[0].print_settings.repeat_header_footer, 0)
        self.assertEqual(
            json.loads(self.print_formats[0].get("format_data"))["footer"],
            {"columns": []},
        )

    def test_render_rechecks_names_and_refuses_drift_before_and_during_native_resolution(self):
        wrong = ("Changed", self.names["Healthcare Practitioner"])
        with self.assertRaises(UnverifiedAccess):
            self.call_render(names=wrong)
        self.assertEqual(self.instances, [])
        self.assertEqual(self.print_formats, [])
        for bad in (["Patient", "Doctor"], ("Patient",), ("Patient", None), None):
            with self.subTest(bad=bad), self.assertRaises(UnverifiedAccess):
                self.call_render(names=bad)
        self.assertEqual(self.instances, [])
        # Name changes between the precheck and native prepare_linked_field.
        calls = {"count": 0}
        original = self.get_value

        def changing(doctype, name, field):
            if doctype == "Patient":
                calls["count"] += 1
                if calls["count"] == 2:
                    return "Changed Patient"
            return original(doctype, name, field)

        self.frappe.db.get_value = changing
        with self.assertRaises(UnverifiedAccess):
            self.call_render()
        self.assertEqual(calls["count"], 2)
        # Native resolution returns nothing after the precheck captured a name.
        calls["count"] = 0

        def disappearing(doctype, name, field):
            if doctype == "Patient":
                calls["count"] += 1
                if calls["count"] == 2:
                    return None
            return original(doctype, name, field)

        self.frappe.db.get_value = disappearing
        with self.assertRaises(UnverifiedAccess):
            self.call_render()
        self.assertEqual(calls["count"], 2)
        self.assertNotIn("render", self.events)

    def test_render_enforces_print_permission_under_sanitized_request_and_restores_context(self):
        note_flags = self.note.flags
        self.deny_validation = True
        with self.assertRaises(self.frappe.PermissionError):
            self.call_render()
        self.assertEqual(self.validated, [self.note])
        self.assertNotIn("render", self.events)
        self.assertEqual(self.instances, [])
        self.assertIs(self.frappe.local.request, self.request)
        self.assertIs(self.frappe.local.form_dict, self.form_dict)
        self.assertIs(self.note.flags, note_flags)
        # ignore_print_permissions bypass is refused and native validator not called.
        self.deny_validation = False
        self.validated.clear()
        self.frappe.flags.ignore_print_permissions = True
        with self.assertRaises(UnverifiedAccess):
            self.call_render()
        self.assertEqual(self.validated, [])
        self.assertEqual(self.instances, [])
        self.assertIs(self.frappe.local.request, self.request)
        self.assertIs(self.frappe.local.form_dict, self.form_dict)
        self.frappe.flags.ignore_print_permissions = False

    def test_render_restores_context_and_note_on_renderer_failure(self):
        def boom(_renderer):
            raise RuntimeError("renderer failed")

        self.generator_on_render = boom
        with self.assertRaises(RuntimeError):
            self.call_render()
        self.assertIs(self.frappe.local.request, self.request)
        self.assertIs(self.frappe.local.form_dict, self.form_dict)
        self.assertEqual(self.note.get("flags"), {"unrelated": True})

    def test_render_rejects_non_pdf_or_write_delta(self):
        for result, writes in (
            (b"<html>not pdf</html>", 0),
            (bytearray(b"%PDF-1.4"), 0),
            (b"%PDF-1.4", 1),
        ):
            with self.subTest(result=type(result).__name__, writes=writes):
                self.frappe.db.transaction_writes = 0
                self.render_result = result
                self.generator_on_render = (
                    (lambda _renderer, writes=writes: (
                        setattr(self.frappe.db, "transaction_writes", writes)
                    )) if writes else None
                )
                with self.assertRaises(UnverifiedAccess):
                    self.call_render()
        self.frappe.db.transaction_writes = 0
        self.render_result = None
        self.generator_on_render = None

    def test_render_rejects_invalid_layout_or_note_identity_before_generator(self):
        for bad_layout in (
            {"header": {"columns": []}, "footer": {"columns": []}, "sections": "bad"},
            layout(static="<b>markup</b>"),
            layout(label="{{ 1 }}"),
        ):
            with self.subTest(layout=bad_layout), self.assertRaises(UnverifiedAccess):
                self.call_render(layout_data=bad_layout)
        self.assertEqual(self.instances, [])
        for field, value in (
            ("doctype", "Patient Encounter"),
            ("clinical_note_type", "Other"),
            ("reference_doc", "Patient Appointment"),
        ):
            original = self.note[field]
            self.note[field] = value
            with self.subTest(field=field), self.assertRaises(UnverifiedAccess):
                self.call_render()
            self.note[field] = original
        self.assertEqual(self.instances, [])


if __name__ == "__main__":
    unittest.main()

import json
import sys
import unittest
from contextlib import contextmanager
from dataclasses import replace
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from clinic_ui.core.certificate_publication import (
    INERT_HTML,
    PREFIX as PUBLICATION_PREFIX,
    parse_snapshot,
    render_snapshot,
    source_has_certificate_fields,
)
from clinic_ui.runtime import certificate_fields
from clinic_ui.runtime import certificate_publication as publications
from clinic_ui.runtime.frappe_gateway import Gateway

from . import test_clinical_master_forms as master_tests


def layout(label="Patient label", fieldname="patient"):
    return json.dumps({
        "header": {"columns": []}, "footer": {"columns": []},
        "sections": [{"label": "", "columns": [{"label": "", "fields": [
            {"label": label, "fieldtype": "Link", "fieldname": fieldname, "options": "Patient"}
        ]}]}],
    })


def static_layout(label="Section", text="Static text"):
    return json.dumps({"header": {"columns": []}, "footer": {"columns": []},
                       "sections": [{"label": label, "columns": [{"label": "", "fields": [
                           {"label": "", "fieldtype": "Static Text", "fieldname": "static_text",
                            "custom": 1, "text": text},
                       ]}]}]})


class PreviewRenderer:
    """Model native rendering with no implicit escaping at the browser boundary."""

    def __init__(self, print_format, doc, no_letterhead):
        self.print_format = print_format
        self.doc = doc
        self.no_letterhead = no_letterhead
        self.build_context()
        self.layout = self.get_layout()

    def build_context(self):
        # Installed Frappe resolves document links in build_context, even if
        # none of those links are present in the requested layout.
        self.before_print_links = {field: self.doc.get(field) for field in ("patient", "practitioner")}
        for field, value in self.before_print_links.items():
            if value:
                self.lookup_link_title(field, value)
        self.context = SimpleNamespace(print_style=SimpleNamespace(css="site style"))
        self.print_settings = SimpleNamespace(repeat_header_footer=0)

    def lookup_link_title(self, field, value):
        pass

    def get_layout(self):
        self.layout_links = {field: self.doc.get(field) for field in ("patient", "practitioner")}
        return json.loads(self.print_format.format_data)

    def get_main_html(self):
        chunks = ["<!DOCTYPE html><html><head><style>"
                  f".print-format-doc .field .value {{color:{self.print_format.get('value_color')};"
                  f"font-size:{self.print_format.get('font_size')}px}}"
                  "</style></head><body>"]
        if self.print_settings.repeat_header_footer:
            for column in self.layout["footer"]["columns"]:
                for field in column["fields"]:
                    chunks.append(f'<footer>{field["text"]}</footer>')
        for section in self.layout["sections"]:
            chunks.append(f'<h1>{section["label"]}</h1>')
            for column in section["columns"]:
                for field in column["fields"]:
                    text = (field.get("text", self.doc.get(field["fieldname"])) or "").replace("\n", "<br>")
                    chunks.append(f'<p>{field["label"]}{text}</p>')
        return "".join(chunks) + "</body></html>"

    def render_pdf(self):
        return b"%PDF-" + self.get_main_html().encode()


class PrintLayoutsTests(unittest.TestCase):
    name = "Clinic Layout - Visits"
    original = "2026-12-23 10:00:00.000001"
    csrf = "csrf"

    def setUp(self):
        auth, self.settings = master_tests.ClinicalMasterProductionAuthorizationTests._gateway(self)
        self.settings.update({
            "clinic_ui_production_clinical_master_write_enabled": True,
            "clinic_ui_production_clinical_master_write_site": auth.site,
        })
        self.f = auth.frappe
        roles = (*auth.current_session.roles, "System Manager")
        self.f.db.get_values.return_value = [(role,) for role in roles]
        self.f.db.get_value.side_effect = lambda doctype, user, *args, **kwargs: {
            "name": user, "enabled": 1, "user_type": "System User",
        }
        self.active_session = replace(auth.current_session, roles=roles)
        self.f.session = SimpleNamespace(user=auth.current_session.user)
        self.f.local.flags = SimpleNamespace()
        self.f.local.response = {}
        self.f.local.message_log = []
        self.f.local.role_permissions = {}
        self.f.cache = Mock()
        self.f.PermissionError = master_tests.Denied
        for error in (
            "ValidationError", "DuplicateEntryError", "UniqueValidationError",
            "DoesNotExistError", "TimestampMismatchError",
        ):
            setattr(self.f, error, type(error, (Exception,), {}))
        self.defaults = {
            "standard": "No", "custom_format": 0, "print_format_type": "Jinja",
            "print_format_for": "DocType", "doc_type": "Clinical Note", "disabled": 1,
            "pdf_generator": "chrome", "raw_printing": 0, "print_format_builder": 0,
            "print_format_builder_beta": 1, "raw_commands": None, "classic_format_data": None,
            "report": None, "css": None, "html": None, "draft_data": None, "module": "Healthcare",
            "format_data": layout(),
        }
        self.rows = {self.name: {
            **self.defaults, "name": self.name, "modified": self.original,
            "modified_by": self.f.session.user, "font": "Sans", "margin_left": 15,
        }}
        self.hidden = set()
        self.allowed = {"read", "create", "write"}
        self.blocked = {}
        self.masked = set()
        self.options = "Patient"
        self.certificate_ready = False
        self.certificate_readiness = Mock(side_effect=lambda frappe: self.certificate_ready)
        self.events = []
        self.preview_scope = None
        self.preview_kind = None
        self.preview_protect_source = False
        self.scope_history = []
        self.rollbacks = Mock()
        self.f.db.rollback = self.rollbacks
        self.f.db.transaction_writes = 0
        self.f.get_doc = Mock(side_effect=self.get_doc)
        self.f.get_list = Mock(side_effect=self.get_list)
        self.f.get_meta = self.get_meta
        self.f.has_permission = lambda doctype, *, ptype, doc, user: (
            doctype in ("Print Format", "Clinical Note") and ptype in self.allowed
        )
        self.gateway = Gateway(self.f)
        self.native = SimpleNamespace(save_draft=self.native_save, apply_draft=self.native_apply)
        modules = {
            "frappe.printing.doctype.print_format.print_format": self.native,
            "clinic_ui.runtime.print_layout_preview": SimpleNamespace(
                without_sample_preview=self.without_sample_preview,
                sample_preview_suppression_available=self.preview_available,
                without_publication_preview=self.without_publication_preview,
                publication_preview_suppression_available=self.publication_preview_available,
            ),
            "frappe.utils.print_format_generator": SimpleNamespace(PrintFormatGenerator=PreviewRenderer),
        }
        self.f.new_doc = Mock(side_effect=self.new_doc)
        for override in (
            patch.object(Gateway, "current_session", new_callable=PropertyMock,
                         side_effect=lambda: self.active_session),
            patch.object(Gateway, "setting", side_effect=self.settings.get),
            patch.object(Gateway, "csrf_token_valid", side_effect=auth.csrf_token_valid),
            patch.object(certificate_fields, "certificate_fields_ready", self.certificate_readiness),
            patch.dict(sys.modules, modules),
        ):
            override.start()
            self.addCleanup(override.stop)

    def get_meta(self, doctype, *, cached=True):
        fields = {"patient", "practitioner"} if doctype == "Clinical Note" else set(self.defaults) | {
            "font_size", "margin_top", "margin_bottom", "margin_left", "margin_right",
            "label_color", "value_color", "align_labels_right", "show_section_headings",
            "line_breaks", "absolute_value", "show_label_colon", "page_number", "paper_size",
        }
        if doctype == "Clinical Note" and self.certificate_ready:
            fields.update(certificate_fields.FIELD_NAMES)
        return SimpleNamespace(
            has_field=lambda field: field in fields,
            get_permitted_fieldnames=lambda *, user, permission_type: (
                fields - self.blocked.get((doctype, permission_type), set())
            ),
            get_masked_fields=lambda: [SimpleNamespace(fieldname=field) for field in self.masked],
            get_field=lambda field: (
                SimpleNamespace(fieldtype="Link", options={
                    "patient": self.options, "practitioner": "Healthcare Practitioner",
                }[field]) if field in ("patient", "practitioner") else None
            ),
        )

    def get_doc(self, doctype, name=None, *, for_update=False):
        if isinstance(doctype, dict):
            if doctype["doctype"] == "Clinical Note":
                return doctype
            self.assertEqual(doctype["doctype"], "Print Format")
            row = doctype
        else:
            self.assertEqual(doctype, "Print Format")  # No persisted sample lookup.
            if name not in self.rows:
                raise self.f.DoesNotExistError
            row = self.rows[name].copy()
        doc = SimpleNamespace(**row)
        doc.get = lambda field, filters=None, limit=None, default=None: row.get(field, default)
        doc.as_dict = lambda: {
            **row, "custom_format": int(bool(row["custom_format"])), "disabled": int(bool(row["disabled"])),
        }

        def check_permission(permission):
            if permission not in self.allowed or doc.name in self.hidden:
                raise self.f.PermissionError

        def insert():
            self.assertEqual(self.preview_scope, doc.name)
            if doc.name in self.rows:
                raise self.f.DuplicateEntryError
            self.events.append(("insert", doc.name))
            self.rows[doc.name] = {**self.defaults, **row, "modified": self.original,
                                   "modified_by": self.f.session.user}

        def save():
            self.assertEqual(self.preview_scope, doc.name)
            self.events.append(("publication_save", doc.name))
            current = self.rows[doc.name]
            updates = {key: getattr(doc, key, current[key]) for key in current}
            if (updates["name"].startswith("Clinic Layout - ")
                    and source_has_certificate_fields(updates.get("format_data"))):
                updates["custom_format"] = 1
                updates["html"] = INERT_HTML
            updates["modified"] = f"2026-12-23 11:00:{len(self.events):02}"
            updates["modified_by"] = self.f.session.user
            self.rows[doc.name] = updates

        doc.check_permission = check_permission
        doc.insert = insert
        doc.save = save
        return doc

    def new_doc(self, doctype):
        self.assertEqual(doctype, "Print Format")
        doc = SimpleNamespace(margin_left=15)
        doc.get = vars(doc).get
        doc.update = vars(doc).update
        return doc

    def get_list(self, doctype, *, fields, filters, order_by, limit_start, limit_page_length):
        self.assertEqual(doctype, "Print Format")  # No persisted sample search.
        self.assertEqual(order_by, "name asc")
        rows = [row for name, row in sorted(self.rows.items()) if name not in self.hidden]
        return [{key: row[key] for key in fields}
                for row in rows[limit_start:limit_start + limit_page_length]]

    @contextmanager
    def without_sample_preview(self, frappe, name, *, protect_source=False):
        self.assertIs(frappe, self.f)
        self.assertIsNone(self.preview_scope)
        self.preview_scope = name
        self.preview_kind = "source"
        self.preview_protect_source = protect_source
        self.scope_history.append(("source", name))
        try:
            yield
        finally:
            self.preview_scope = None
            self.preview_kind = None
            self.preview_protect_source = False

    @contextmanager
    def without_publication_preview(self, frappe, name):
        self.assertIs(frappe, self.f)
        self.assertIsNone(self.preview_scope)
        self.preview_scope = name
        self.preview_kind = "publication"
        self.scope_history.append(("publication", name))
        try:
            yield
        finally:
            self.preview_scope = None
            self.preview_kind = None

    def preview_available(self, frappe):
        self.assertIs(frappe, self.f)
        return True

    def publication_preview_available(self, frappe):
        self.assertIs(frappe, self.f)
        return True

    def native_save(self, name, data, modified):
        self.assertIsNone(self.preview_scope)
        self.assertEqual(self.rows[name]["modified"], modified)
        self.events.append(("save", name, data))
        self.rows[name].update(draft_data=json.dumps(data), modified=f"2026-12-23 10:01:{len(self.events):02}",
                               modified_by=self.f.session.user)

    def native_apply(self, name, modified):
        self.assertEqual(self.preview_scope, name)
        self.assertEqual(self.rows[name]["modified"], modified)
        self.events.append(("apply", name))
        self.rows[name].update(**json.loads(self.rows[name]["draft_data"]), draft_data=None,
                               modified="2026-12-23 10:00:02", modified_by=self.f.session.user)
        if self.preview_protect_source:
            self.rows[name].update(custom_format=1, html=INERT_HTML)

    def call(self, operation, **payload):
        from clinic_ui.endpoints import print_layouts

        return getattr(print_layouts, operation)(self.gateway, payload, self.csrf)

    def assert_error(self, result, status, code):
        self.assertEqual(result, {"code": code})
        self.assertEqual(self.f.local.response["http_status_code"], status)

    def certificate_format_data(self, label="Certificate"):
        raw = json.loads(static_layout(label))
        raw["sections"][0]["columns"][0]["fields"].extend(certificate_fields.CERTIFICATE_FIELDS)
        return json.dumps(raw)

    @staticmethod
    def protect_source(row, format_data=None):
        if format_data is not None:
            row["format_data"] = format_data
        if source_has_certificate_fields(row.get("format_data")):
            row.update(custom_format=1, html=INERT_HTML)
        return row

    def publication_row(self, name=None, layout_data=None, **changes):
        layout_data = layout_data or self.certificate_format_data("Published")
        name = name or f"{PUBLICATION_PREFIX}Visit"
        row = {
            **self.defaults, **publications.NATIVE, "name": name,
            "modified": self.original, "modified_by": self.f.session.user,
            "html": render_snapshot(json.loads(layout_data)),
        }
        row.update(changes)
        return row

    def test_preview_requires_an_exact_revision_pair(self):
        for pair in ({"name": self.name}, {"modified": self.original},
                     {"name": None, "modified": None}, {"name": self.name, "modified": ""}):
            with self.subTest(pair=pair):
                self.assert_error(self.call("preview_pdf", format_data=layout(), **pair), 422, "VALIDATION")
        self.f.new_doc.assert_not_called()

    def test_named_preview_rejects_stale_revision_before_render(self):
        self.assert_error(self.call("preview_pdf", name=self.name, modified="stale", format_data=layout()),
                          409, "OPERATION_CONFLICT")
        self.f.new_doc.assert_not_called()

    def test_preview_requires_csrf_and_current_adm_role(self):
        for roles, token in ((self.f.db.get_values.return_value, "wrong"), ([], "csrf")):
            self.f.db.get_values.return_value = roles
            self.csrf = token
            with self.assertRaises(self.f.PermissionError):
                self.call("preview_pdf", format_data=layout())
        self.f.new_doc.assert_not_called()

    def test_unnamed_preview_requires_native_create(self):
        self.allowed.remove("create")
        with self.assertRaises(self.f.PermissionError):
            self.call("preview_pdf", format_data=static_layout())
        self.f.new_doc.assert_not_called()

    def test_named_preview_requires_record_read(self):
        self.hidden.add(self.name)
        with self.assertRaises(self.f.PermissionError):
            self.call("preview_pdf", name=self.name, modified=self.original, format_data=layout())
        self.f.new_doc.assert_not_called()

    def test_named_preview_requires_unmasked_read_access_to_native_render_settings(self):
        self.masked.add("margin_left")
        with self.assertRaises(self.f.PermissionError):
            self.call("preview_pdf", name=self.name, modified=self.original, format_data=layout())
        self.masked.clear()
        self.blocked[("Print Format", "read")] = {"label_color"}
        with self.assertRaises(self.f.PermissionError):
            self.call("preview_pdf", name=self.name, modified=self.original, format_data=layout())
        self.f.new_doc.assert_not_called()

    def test_named_preview_withholds_pdf_if_setting_becomes_masked(self):
        cache = {}
        key = f"masked_fields::Print Format::::{self.f.session.user}"
        self.f.cache.delete_value.side_effect = lambda key: cache.pop(key, None)

        def get_meta(doctype, *, cached=True):
            meta = self.get_meta(doctype, cached=cached)
            if doctype == "Print Format":
                native_masks = meta.get_masked_fields
                meta.get_masked_fields = lambda: cache.setdefault(key, native_masks())
            return meta

        def render(_renderer):
            self.masked.add("margin_left")
            return b"%PDF-not-for-delivery"

        with (
            patch.object(self.f, "get_meta", get_meta),
            patch.object(PreviewRenderer, "render_pdf", render),
            self.assertRaises(self.f.PermissionError),
        ):
            self.call("preview_pdf", name=self.name, modified=self.original, format_data=layout())

    def test_preview_refreshes_cached_native_read_without_role_change(self):
        for target in ("Print Format", "Clinical Note"):
            with self.subTest(doctype=target):
                grant = {"current": True, "meta": True}
                actor = self.f.session.user
                role_rows = self.f.db.get_values.return_value[:]
                self.f.local.role_permissions.clear()
                unrelated = ("Patient", actor, False)
                self.f.local.role_permissions[unrelated] = True

                def get_meta(doctype, *, cached=True):
                    if not cached and doctype == target:
                        grant["meta"] = grant["current"]
                    return self.get_meta(doctype, cached=cached)

                def has_permission(doctype, *, ptype, doc, user):
                    if doctype != target or ptype != "read":
                        return True
                    return self.f.local.role_permissions.setdefault((doctype, user, False), grant["meta"])

                def render(_renderer):
                    self.assertTrue(self.f.local.role_permissions[(target, actor, False)])
                    self.f.local.role_permissions[(target, actor, True)] = True
                    grant["current"] = False
                    return b"%PDF-not-for-delivery"

                with (
                    patch.object(self.f, "get_meta", get_meta),
                    patch.object(self.f, "has_permission", has_permission),
                    patch.object(PreviewRenderer, "render_pdf", render),
                    self.assertRaises(self.f.PermissionError),
                ):
                    self.call("preview_pdf", name=self.name, modified=self.original, format_data=layout())
                self.assertNotIn((target, actor, True), self.f.local.role_permissions)
                self.assertTrue(self.f.local.role_permissions[unrelated])
                self.assertEqual(self.f.db.get_values.return_value, role_rows)

    def test_preview_releases_authorization_transaction_before_chromium(self):
        def render(_renderer):
            self.assertEqual(self.rollbacks.call_count, 1)
            return b"%PDF-sample"

        with patch.object(PreviewRenderer, "render_pdf", render):
            self.assertEqual(self.call("preview_pdf", format_data=layout()), b"%PDF-sample")
        self.assertEqual(self.rollbacks.call_count, 2)

    def test_named_preview_rejects_unsupported_shared_draft(self):
        self.rows[self.name]["draft_data"] = json.dumps({"format_data": layout(fieldname="unapproved")})
        self.assert_error(self.call("preview_pdf", name=self.name, modified=self.original, format_data=layout()),
                          422, "VALIDATION")
        self.f.new_doc.assert_not_called()

    def test_preview_rejects_unsafe_fields_and_template_text(self):
        for raw in (layout(fieldname="unapproved"), layout(label="{{ 1 }}"),
                    static_layout(text="<b>not plain</b>"), static_layout(label="{% raw %}"),
                    static_layout(text="{# comment #}"), static_layout()[:-1] + ', "background": {}}'):
            with self.subTest(raw=raw):
                self.assert_error(self.call("preview_pdf", format_data=raw), 422, "VALIDATION")
        self.f.new_doc.assert_not_called()

    def test_unnamed_static_preview_includes_sample_notice_without_loading_a_record(self):
        result = self.call("preview_pdf", format_data=static_layout())
        self.assertIn("ตัวอย่างเท่านั้น — SAMPLE ONLY</footer>".encode(), result)
        self.assertIn(b"Static text", result)
        self.assertEqual(self.f.get_doc.call_count, 1)
        self.assertEqual(self.f.get_doc.call_args.args[0]["doctype"], "Clinical Note")
        self.f.get_list.assert_not_called()
        self.assertEqual(self.events, [])

    def test_preview_links_are_empty_during_title_resolution_and_ready_for_layout(self):
        native_render = PreviewRenderer.render_pdf
        at_render = []

        def render(renderer):
            at_render.append((renderer.before_print_links, renderer.layout_links))
            return native_render(renderer)

        patient = b"SAMPLE-PATIENT"
        doctor = b"SAMPLE-DOCTOR"
        for requested in ({}, {"patient": patient}, {"practitioner": doctor},
                          {"patient": patient, "practitioner": doctor}):
            with self.subTest(requested=tuple(requested)):
                raw = json.loads(static_layout())
                fields = raw["sections"][0]["columns"][0]["fields"]
                for field in requested:
                    fields.append({
                        "label": field, "fieldtype": "Link", "fieldname": field,
                        "options": "Patient" if field == "patient" else "Healthcare Practitioner",
                    })
                with (
                    patch.object(PreviewRenderer, "lookup_link_title") as lookup,
                    patch.object(PreviewRenderer, "render_pdf", render),
                ):
                    result = self.call("preview_pdf", format_data=json.dumps(raw))
                lookup.assert_not_called()
                expected_links = {
                    field: requested[field].decode() if field in requested else None
                    for field in ("patient", "practitioner")
                }
                self.assertEqual(at_render[-1], ({"patient": None, "practitioner": None}, expected_links))
                for value in (patient, doctor):
                    self.assertEqual(value in result, value in requested.values())

    def test_named_preview_keeps_sample_footer_readable_with_white_tiny_body_settings(self):
        self.rows[self.name].update(value_color="#ffffff", font_size=1)
        result = self.call(
            "preview_pdf", name=self.name, modified=self.original, format_data=static_layout(),
        )
        head, separator, _ = result.partition(b"</head>")
        self.assertTrue(separator)
        self.assertIn(b".print-format-doc .field .value {color:#ffffff;font-size:1px}", head)
        self.assertRegex(
            head,
            rb'\.document-footer-content \[data-fieldname="static_text_preview_sample"\] > \.value\s*\{'
            rb'\s*color:\s*#111\s*!important;\s*background:\s*#fff\s*!important;'
            rb'\s*font-size:\s*12px\s*!important;',
        )

    def test_named_preview_accepts_read_only_and_does_not_mutate_draft_or_request(self):
        from clinic_ui.endpoints import print_layouts

        self.allowed = {"read"}
        self.rows[self.name]["draft_data"] = json.dumps({"format_data": layout(label="Shared draft")})
        stored = self.rows[self.name].copy()
        payload = {"name": self.name, "modified": self.original, "format_data": layout(label="Dirty label")}
        original = payload.copy()
        result = print_layouts.preview_pdf(self.gateway, payload, self.csrf)
        self.assertIn(b"Dirty label", result)
        self.assertIn(b"SAMPLE-PATIENT", result)
        self.assertNotIn(b"Shared draft", result)
        self.assertEqual(payload, original)
        self.assertEqual(self.rows[self.name], stored)
        self.assertEqual(self.events, [])

    def test_preview_escapes_text_and_labels_before_browser(self):
        result = self.call("preview_pdf", format_data=static_layout(
            'Section "A" & B', "Literal &lt; & 'quotes'\nSecond line",
        ))
        self.assertIn(b"Section &quot;A&quot; &amp; B", result)
        self.assertIn(b"Literal &amp;lt; &amp; &#x27;quotes&#x27;<br>Second line", result)
        self.assertIn(b"Label &amp; label", self.call("preview_pdf", format_data=layout("Label & label")))

    def test_render_preserves_parsed_layout_and_settings(self):
        from clinic_ui.runtime import print_layouts

        raw = static_layout('A & B', '"literal" &lt;\nSecond line')
        layout_data, settings = print_layouts.prepare_preview(
            self.gateway, raw, name=self.name, modified=self.original,
        )
        original_settings = settings.copy()
        print_layouts.render_preview(self.gateway, layout_data, settings, self.name)
        self.assertEqual(layout_data, json.loads(raw))
        self.assertEqual(settings, original_settings)

    def test_renderer_omits_request_credentials_and_restores_request_even_on_failure(self):
        request = self.f.local.request
        session = self.f.session
        seen = []

        def render(_renderer):
            seen.append((hasattr(self.f.local, "request"), self.f.session is session))
            raise RuntimeError

        with patch.object(PreviewRenderer, "render_pdf", render):
            self.assert_error(self.call("preview_pdf", format_data=layout()), 503, "UNAVAILABLE")
        self.assertEqual(seen, [(False, True)])
        self.assertIs(self.f.local.request, request)
        self.assertIs(self.f.session, session)

    def test_preview_uses_ephemeral_names_and_disables_native_styling_sources(self):
        seen = []
        native_render = PreviewRenderer.render_pdf

        def capture(renderer):
            original = native_render(renderer)
            seen.append((renderer.print_format.name, renderer.print_format.get("font"),
                         renderer.print_format.get("label_color"), renderer.no_letterhead,
                         renderer.context.print_style))
            return original

        self.rows[self.name]["label_color"] = "unsupported-css-value"
        with patch.object(PreviewRenderer, "render_pdf", capture):
            self.call("preview_pdf", format_data=static_layout())
            self.call("preview_pdf", format_data=static_layout())
            self.call("preview_pdf", name=self.name, modified=self.original, format_data=layout())
        self.assertNotEqual(seen[0][0], seen[1][0])
        self.assertNotIn(seen[0][0], self.rows)
        self.assertEqual(seen[2][0], self.name)
        for _, *settings in seen:
            self.assertEqual(settings, [None, None, 1, None])

    def test_preview_withholds_pdf_if_revision_changes_during_render(self):
        def render(_renderer):
            self.rows[self.name]["modified"] = "changed"
            return b"%PDF-not-for-delivery"

        with patch.object(PreviewRenderer, "render_pdf", render):
            self.assert_error(
                self.call("preview_pdf", name=self.name, modified=self.original, format_data=layout()),
                409, "OPERATION_CONFLICT",
            )

    def test_preview_withholds_pdf_if_authority_is_revoked_during_render(self):
        def render(_renderer):
            self.f.db.get_values.return_value = []
            return b"%PDF-not-for-delivery"

        with patch.object(PreviewRenderer, "render_pdf", render), self.assertRaises(self.f.PermissionError):
            self.call("preview_pdf", format_data=layout())

    def test_preview_renderer_failure_has_safe_error_envelope(self):
        with patch.object(PreviewRenderer, "render_pdf", side_effect=RuntimeError("native renderer details")):
            self.assert_error(self.call("preview_pdf", format_data=layout()), 503, "UNAVAILABLE")
        self.assertEqual(self.rollbacks.call_count, 2)

    def test_preview_discards_non_pdf_or_unexpected_transaction_write(self):
        for pdf, writes in ((b"not a PDF", 0), (b"%PDF-not-for-delivery", 1)):
            self.rollbacks.reset_mock()

            def render(_renderer):
                self.f.db.transaction_writes = writes
                return pdf

            with patch.object(PreviewRenderer, "render_pdf", render):
                self.assert_error(self.call("preview_pdf", format_data=layout()), 503, "UNAVAILABLE")
            self.assertEqual(self.rollbacks.call_count, 2)

    def test_preview_api_returns_pdf_bytes_and_does_not_wrap_errors(self):
        fake_framework = SimpleNamespace(whitelist=lambda **options: lambda fn: fn)
        fake_response = Mock()
        modules = {
            "frappe": fake_framework,
            "werkzeug.wrappers": SimpleNamespace(Response=fake_response),
            "clinic_ui.api.patients": SimpleNamespace(_body=lambda form: form, _csrf_token=lambda _: self.csrf),
        }
        with patch.dict(sys.modules, modules):
            api = import_module("clinic_ui.api.print_layouts")
            with patch.object(api, "Gateway", return_value=self.gateway):
                self.assertIs(api.preview_pdf(format_data=layout()), fake_response.return_value)
                pdf, = fake_response.call_args.args
                self.assertTrue(pdf.startswith(b"%PDF-"))
                self.assertEqual(fake_response.call_args.kwargs["content_type"], "application/pdf")
                self.assertIn("no-store", fake_response.call_args.kwargs["headers"]["Cache-Control"])
                fake_response.reset_mock()
                self.assert_error(api.preview_pdf(format_data="bad"), 422, "VALIDATION")
                fake_response.assert_not_called()

    def test_list_search_paginates_and_excludes_foreign_native_formats(self):
        for index in range(21):
            name = f"Clinic Layout - {index:02}"
            self.rows[name] = {**self.rows[self.name], "name": name}
        name = "Clinic Layout - Not mine"
        self.rows[name] = {**self.rows[self.name], "name": name, "custom_format": 1}
        first = self.call("list_layouts", page=1, query="patient label")
        self.assertEqual(len(first["items"]), 20)
        self.assertTrue(first["hasNext"])
        self.assertTrue(first["canCreate"])
        self.assertEqual(self.call("list_layouts", page=2, query="patient label"), {
            "items": [{"name": "Clinic Layout - 20", "hasDraft": False},
                      {"name": self.name, "hasDraft": False}],
            "hasNext": False, "canCreate": True, "certificateFields": False,
        })
        self.assertEqual(self.certificate_readiness.call_count, 2)

    def test_list_certificate_fields_requires_fresh_native_read_and_ready_schema(self):
        self.certificate_ready = True
        with patch.object(self.f, "get_meta", wraps=self.f.get_meta) as meta:
            self.assertIs(self.call("list_layouts", page=1).get("certificateFields"), True)
            meta.assert_any_call("Clinical Note", cached=False)
        for field in ("custom_clinic_certificate_opinion", "custom_clinic_certificate_leave_to"):
            self.blocked[("Clinical Note", "read")] = {field}
            self.assertIs(self.call("list_layouts", page=1).get("certificateFields"), False)
        self.blocked.clear()
        self.masked.add("custom_clinic_certificate_number")
        self.assertIs(self.call("list_layouts", page=1).get("certificateFields"), False)

    def test_certificate_layout_rechecks_schema_and_read_at_use(self):
        self.certificate_ready = True
        raw = json.loads(static_layout())
        raw["sections"][0]["columns"][0]["fields"].extend(certificate_fields.CERTIFICATE_FIELDS)
        format_data = json.dumps(raw)
        for index in range(3):
            name = f"Clinic Layout - Certificate {index}"
            self.rows[name] = {
                **self.rows[self.name], "name": name, "format_data": format_data,
                "custom_format": 1, "html": INERT_HTML,
            }
        page = self.call("list_layouts", page=1)
        self.assertIs(page.get("certificateFields"), True)
        self.assertEqual(len(page["items"]), 4)
        self.certificate_readiness.assert_called_once_with(self.f)
        self.blocked[("Clinical Note", "read")] = {"custom_clinic_certificate_opinion"}
        with self.assertRaises(master_tests.Denied):
            self.call("load_layout", name=name)
        self.blocked.clear()
        self.certificate_ready = False
        with self.assertRaises(master_tests.Denied):
            self.call("preview_pdf", format_data=format_data)

    def test_load_does_not_expose_other_fields_and_respects_native_write_permission(self):
        self.allowed.remove("write")
        self.assertEqual(self.call("load_layout", name=self.name), {
            "name": self.name, "modified": self.original, "format_data": layout(),
            "hasDraft": False, "canWrite": False, "canApply": False,
        })

    def test_load_applied_layout_returns_only_applied_data_without_writes(self):
        applied = layout("Applied")
        draft = layout("Shared draft")
        row = self.rows[self.name]
        row["format_data"] = applied
        self.allowed.remove("write")
        for draft_data in (None, json.dumps({"format_data": draft}), "not valid draft JSON"):
            row["draft_data"] = draft_data
            before = {self.name: row.copy()}
            with self.subTest(draft_data=draft_data):
                self.assertEqual(self.call("load_applied_layout", name=self.name), {
                    "name": self.name, "format_data": applied,
                })
                self.f.get_doc.assert_called_with("Print Format", self.name, for_update=False)
                self.assertEqual(self.rows, before)
        self.f.new_doc.assert_not_called()
        self.assertEqual(self.events, [])
        self.assertEqual(self.f.db.transaction_writes, 0)

        row["draft_data"] = json.dumps({"format_data": draft})
        self.assertEqual(self.call("load_layout", name=self.name), {
            "name": self.name, "modified": self.original, "format_data": draft,
            "hasDraft": True, "canWrite": False, "canApply": False,
        })

    def test_load_applied_layout_rejects_missing_or_invalid_applied_data(self):
        row = self.rows[self.name]
        row["draft_data"] = json.dumps({"format_data": layout("Valid draft")})
        for applied in (None, "", "not valid JSON", layout(fieldname="note")):
            with self.subTest(applied=applied):
                row["format_data"] = applied
                self.assert_error(self.call("load_applied_layout", name=self.name), 422, "VALIDATION")
        row.update(format_data=layout(), disabled=0)
        self.assert_error(self.call("load_applied_layout", name=self.name), 422, "VALIDATION")

    def test_load_applied_layout_requires_exact_name_body(self):
        for payload in ({}, {"name": None}, {"name": []}, {"name": self.name + " "},
                        {"name": "Other format"}, {"name": self.name, "format_data": layout()}):
            with self.subTest(payload=payload):
                self.assert_error(self.call("load_applied_layout", **payload), 422, "VALIDATION")
        self.f.get_doc.assert_not_called()

    def test_load_applied_layout_denies_revoked_or_missing_source(self):
        self.hidden.add(self.name)
        with self.assertRaises(self.f.PermissionError):
            self.call("load_applied_layout", name=self.name)
        with self.assertRaises(self.f.PermissionError):
            self.call("load_applied_layout", name="Clinic Layout - Missing")

    def test_load_applied_layout_requires_read_and_create_field_permissions(self):
        for permission in ("read", "create"):
            with self.subTest(permission=permission):
                self.allowed.remove(permission)
                with self.assertRaises(self.f.PermissionError):
                    self.call("load_applied_layout", name=self.name)
                self.allowed.add(permission)
                self.blocked[("Print Format", permission)] = {"format_data"}
                with self.assertRaises(self.f.PermissionError):
                    self.call("load_applied_layout", name=self.name)
                self.blocked.clear()
        self.masked.add("format_data")
        with self.assertRaises(self.f.PermissionError):
            self.call("load_applied_layout", name=self.name)

    def test_load_applied_layout_requires_current_adm_csrf_and_write_availability(self):
        roles = self.f.db.get_values.return_value
        for fresh_roles, token, enabled in (([], self.csrf, True), (roles, "wrong", True),
                                             (roles, self.csrf, False)):
            with self.subTest(fresh_roles=fresh_roles, token=token, enabled=enabled):
                self.f.db.get_values.return_value = fresh_roles
                self.csrf = token
                self.settings["clinic_ui_production_clinical_master_write_enabled"] = enabled
                with self.assertRaises(self.f.PermissionError):
                    self.call("load_applied_layout", name=self.name)
        self.f.get_doc.assert_not_called()

    def test_load_applied_layout_does_not_offer_copy_when_native_guard_unavailable(self):
        with patch.dict(sys.modules, {"clinic_ui.runtime.print_layout_preview": None}):
            self.assert_error(self.call("load_applied_layout", name=self.name), 503, "UNAVAILABLE")
        self.f.get_doc.assert_not_called()

    def test_load_applied_layout_api_is_post_only_and_forwards_body_and_csrf(self):
        whitelist = Mock(side_effect=lambda **options: lambda fn: fn)
        body = {"name": self.name}
        form = {**body, "csrf_token": self.csrf}
        modules = {
            "frappe": SimpleNamespace(whitelist=whitelist),
            "werkzeug.wrappers": SimpleNamespace(Response=Mock()),
            "clinic_ui.api.patients": SimpleNamespace(
                _body=Mock(return_value=body), _csrf_token=Mock(return_value=self.csrf),
            ),
        }
        with patch.dict(sys.modules, modules):
            api = import_module("clinic_ui.api.print_layouts")
            with patch.object(api, "Gateway", return_value=self.gateway):
                self.assertEqual(api.load_applied_layout(**form), {
                    **body, "format_data": self.defaults["format_data"],
                })
            self.assertTrue(all(call.kwargs == {"methods": ["POST"]} for call in whitelist.call_args_list))
        modules["clinic_ui.api.patients"]._body.assert_called_once_with(form)
        modules["clinic_ui.api.patients"]._csrf_token.assert_called_once_with(form)

    def test_missing_authority_cannot_reach_storage(self):
        self.csrf = "wrong"
        with self.assertRaises(self.f.PermissionError):
            self.call("load_layout", name=self.name)
        self.f.get_doc.assert_not_called()

    def test_native_masked_link_metadata_blocks_load(self):
        self.masked.add("patient")
        with self.assertRaises(self.f.PermissionError):
            self.call("load_layout", name=self.name)

    def test_native_drift_and_unsupported_layout_do_not_load(self):
        for changes in (
            {"disabled": 0}, {"html": "<p>Legacy</p>"}, {"doc_type": "Patient"},
            {"print_format_builder_beta": 0}, {"print_format_type": "JS"},
            {"format_data": layout(fieldname="note")},
            {"draft_data": json.dumps({"format_data": layout(), "css": "body{}"})},
            {"draft_data": '{"format_data":"old","format_data":' + json.dumps(layout()) + "}"},
        ):
            with self.subTest(changes=changes):
                self.rows[self.name].update(self.defaults)
                self.rows[self.name].update(changes)
                self.assert_error(self.call("load_layout", name=self.name), 422, "VALIDATION")

    def test_create_inserts_disabled_native_layout_with_no_draft(self):
        submitted = layout("ชื่อผู้ป่วย")
        result = self.call("create_layout", title="  Example (ไทย)  ", format_data=submitted)
        name = "Clinic Layout - Example (ไทย)"
        self.assertEqual(self.events, [("insert", name)])
        self.assertEqual(result, {"name": name, "modified": self.original, "format_data": submitted,
                                  "hasDraft": False, "canWrite": True, "canApply": False})
        row = self.rows[name]
        for key, expected in (("disabled", 1), ("standard", "No"), ("print_format_builder_beta", 1),
                              ("draft_data", None), ("doc_type", "Clinical Note")):
            self.assertEqual(row[key], expected)

    def test_create_without_explicit_valid_layout_never_inserts(self):
        for payload in (
            {}, {"title": "X"}, {"title": "X", "format_data": None},
            {"title": "{{ X }}", "format_data": layout()},
            {"title": "X", "format_data": layout(), "disabled": 0},
            {"title": "X", "format_data": layout(fieldname="note")},
        ):
            self.assert_error(self.call("create_layout", **payload), 422, "VALIDATION")
        self.assertEqual(self.events, [])

    def test_guard_missing_fails_closed_for_create_and_apply(self):
        self.rows[self.name]["draft_data"] = json.dumps({"format_data": layout("Draft")})
        # Block the import even if the production module exists on disk.
        with patch.dict(sys.modules, {"clinic_ui.runtime.print_layout_preview": None}):
            self.assertFalse(self.call("list_layouts", page=1)["canCreate"])
            record = self.call("load_layout", name=self.name)
            self.assertTrue(record["canWrite"])
            self.assertFalse(record["canApply"])
            self.assert_error(self.call("create_layout", title="Example", format_data=layout()),
                              503, "UNAVAILABLE")
            self.assert_error(self.call("apply_draft", name=self.name, modified=self.original),
                              503, "UNAVAILABLE")
        self.assertEqual(self.events, [])

    def test_guard_installed_but_unavailable_does_not_offer_or_allow_create_and_apply(self):
        self.rows[self.name]["draft_data"] = json.dumps({"format_data": layout("Draft")})
        preview = sys.modules["clinic_ui.runtime.print_layout_preview"]
        preview.sample_preview_suppression_available = lambda frappe: False
        self.assertFalse(self.call("list_layouts", page=1)["canCreate"])
        self.assertFalse(self.call("load_layout", name=self.name)["canApply"])
        self.assert_error(self.call("create_layout", title="Example", format_data=layout()),
                          503, "UNAVAILABLE")
        self.assert_error(self.call("apply_draft", name=self.name, modified=self.original),
                          503, "UNAVAILABLE")
        self.assertEqual(self.events, [])

    def test_missing_guard_does_not_block_draft_save(self):
        with patch.dict(sys.modules, {"clinic_ui.runtime.print_layout_preview": None}):
            saved = self.call("save_draft", name=self.name, modified=self.original, format_data=layout())
        self.assertTrue(saved["hasDraft"])
        self.assertTrue(saved["canWrite"])
        self.assertFalse(saved["canApply"])

    def test_apply_requires_write_permission_even_when_guard_available(self):
        self.rows[self.name]["draft_data"] = json.dumps({"format_data": layout("Draft")})
        self.allowed.remove("write")
        self.assertFalse(self.call("load_layout", name=self.name)["canApply"])
        with self.assertRaises(self.f.PermissionError):
            self.call("apply_draft", name=self.name, modified=self.original)
        self.assertEqual(self.events, [])

    def test_save_then_apply_preserves_published_layout_until_apply(self):
        submitted = layout("Draft")
        saved = self.call("save_draft", name=self.name, modified=self.original, format_data=submitted)
        self.assertEqual(self.events, [("save", self.name, {"format_data": submitted})])
        self.assertEqual(self.rows[self.name]["format_data"], layout())
        self.assertTrue(saved["hasDraft"])
        self.assertTrue(saved["canApply"])
        self.assertNotEqual(saved["modified"], self.original)
        self.assertEqual(self.call("load_layout", name=self.name), saved)
        applied = self.call("apply_draft", name=self.name, modified=saved["modified"])
        self.assertFalse(applied["hasDraft"])
        self.assertFalse(applied["canApply"])
        self.assertNotEqual(applied["modified"], saved["modified"])
        self.assertEqual(applied["format_data"], submitted)
        self.assertEqual(self.events[-1], ("apply", self.name))
        self.assertEqual(self.rows[self.name]["disabled"], 1)

    def test_revision_must_match_exactly(self):
        self.assert_error(self.call("save_draft", name=self.name, modified=self.original + " ",
                                    format_data=layout()), 409, "OPERATION_CONFLICT")
        self.assertEqual(self.events, [])

    def test_second_adm_can_edit_shared_draft_but_first_adm_cannot_use_stale_revision(self):
        first = self.call("save_draft", name=self.name, modified=self.original,
                          format_data=layout("Shared draft A"))
        first_actor = self.active_session
        self.active_session = replace(first_actor, user="other@example.test")
        self.f.session.user = self.active_session.user
        self.assertEqual(self.call("load_layout", name=self.name), first)
        self.assertEqual(
            self.call("list_layouts", page=1, query="Shared draft A")["items"],
            [{"name": self.name, "hasDraft": True}],
        )
        second = self.call("save_draft", name=self.name, modified=first["modified"],
                           format_data=layout("Shared draft B"))
        self.assertTrue(second["canApply"])
        self.assertEqual(self.rows[self.name]["modified_by"], "other@example.test")

        self.active_session = first_actor
        self.f.session.user = first_actor.user
        self.assert_error(self.call("save_draft", name=self.name, modified=first["modified"],
                                    format_data=layout()), 409, "OPERATION_CONFLICT")
        self.assert_error(self.call("apply_draft", name=self.name, modified=first["modified"]),
                          409, "OPERATION_CONFLICT")
        self.assertEqual([event[0] for event in self.events], ["save", "save"])
        self.assertEqual(self.call("load_layout", name=self.name), second)
        applied = self.call("apply_draft", name=self.name, modified=second["modified"])
        self.assertEqual(applied["format_data"], layout("Shared draft B"))
        self.assertFalse(applied["hasDraft"])

    def test_native_field_authority_blocks_save(self):
        self.blocked[("Print Format", "write")] = {"format_data"}
        with self.assertRaises(self.f.PermissionError):
            self.call("save_draft", name=self.name, modified=self.original, format_data=layout())
        self.assertEqual(self.events, [])

    def test_apply_requires_write_for_source_protection_transition_only(self):
        self.certificate_ready = True
        cert = self.certificate_format_data()
        row = self.rows[self.name]
        row["draft_data"] = json.dumps({"format_data": cert})
        for field in ("custom_format", "html"):
            with self.subTest(field=field):
                self.blocked[("Print Format", "write")] = {field}
                with self.assertRaises(self.f.PermissionError):
                    self.call("apply_draft", name=self.name, modified=self.original)
                self.assertEqual(self.events, [])
        self.protect_source(row, cert)
        self.blocked[("Print Format", "write")] = {"custom_format", "html"}
        applied = self.call("apply_draft", name=self.name, modified=self.original)
        self.assertEqual(applied["format_data"], cert)

    def test_certificate_draft_save_rejects_applied_protection_drift(self):
        self.certificate_ready = True

        def unexpected_save(*args):
            self.native_save(*args)
            self.rows[self.name].update(custom_format=1, html=INERT_HTML)

        self.native.save_draft = unexpected_save
        self.assert_error(self.call("save_draft", name=self.name, modified=self.original,
                                    format_data=self.certificate_format_data()),
                          409, "WRITE_UNCERTAIN")
        self.rollbacks.assert_called_once()

    def test_dispatched_unverifiable_write_rolls_back_without_retry(self):
        self.native.save_draft = Mock()  # Native call returns without advancing storage revision.
        self.assert_error(self.call("save_draft", name=self.name, modified=self.original,
                                    format_data=layout()), 409, "WRITE_UNCERTAIN")
        self.native.save_draft.assert_called_once()
        self.rollbacks.assert_called_once()

    def test_save_never_accepts_a_native_change_to_published_bytes(self):
        def unexpected_save(*args):
            self.native_save(*args)
            self.rows[self.name]["format_data"] = "\n" + layout()

        self.native.save_draft = unexpected_save
        self.assert_error(self.call("save_draft", name=self.name, modified=self.original,
                                    format_data=layout("Draft")), 409, "WRITE_UNCERTAIN")
        self.rollbacks.assert_called_once()

    def test_divergent_lock_snapshot_never_applies_draft(self):
        self.rows[self.name]["draft_data"] = json.dumps({"format_data": layout("Draft")})

        def divergent_doc(doctype, name, *, for_update):
            doc = self.get_doc(doctype, name, for_update=for_update)
            row = {**self.rows[name], "draft_data": json.dumps({"format_data": layout("Changed")})}
            if for_update:
                doc.get = row.get
            return doc

        self.f.get_doc.side_effect = divergent_doc
        self.assert_error(self.call("apply_draft", name=self.name, modified=self.original),
                          409, "OPERATION_CONFLICT")
        self.assertEqual(self.events, [])

    def test_divergent_native_settings_between_snapshots_roll_back_without_dispatch(self):
        def divergent_doc(doctype, name, *, for_update):
            doc = self.get_doc(doctype, name, for_update=for_update)
            row = {**self.rows[name], "font": "Serif"}
            if for_update:
                doc.get = row.get
            return doc

        self.f.get_doc.side_effect = divergent_doc
        self.assert_error(self.call("save_draft", name=self.name, modified=self.original,
                                    format_data=layout()), 409, "WRITE_UNCERTAIN")
        self.rollbacks.assert_called_once()
        self.assertEqual(self.events, [])

    def test_draft_save_that_changes_native_font_rolls_back(self):
        def unexpected_save(*args):
            self.native_save(*args)
            self.rows[self.name]["font"] = "Serif"

        self.native.save_draft = unexpected_save
        self.assert_error(self.call("save_draft", name=self.name, modified=self.original,
                                    format_data=layout("Draft")), 409, "WRITE_UNCERTAIN")
        self.rollbacks.assert_called_once()

    def test_draft_apply_that_changes_native_margin_rolls_back(self):
        self.rows[self.name]["draft_data"] = json.dumps({"format_data": layout("Draft")})

        def unexpected_apply(*args):
            self.native_apply(*args)
            self.rows[self.name]["margin_left"] = 20

        self.native.apply_draft = unexpected_apply
        self.assert_error(self.call("apply_draft", name=self.name, modified=self.original),
                          409, "WRITE_UNCERTAIN")
        self.rollbacks.assert_called_once()

    def test_apply_propagates_native_validation_without_preview_scope_leak(self):
        self.rows[self.name]["draft_data"] = json.dumps({"format_data": layout("Draft")})

        def native_validation(name, modified):
            self.assertEqual(self.preview_scope, name)
            raise self.f.ValidationError("Private native detail")

        self.native.apply_draft = native_validation
        self.assert_error(self.call("apply_draft", name=self.name, modified=self.original),
                          422, "VALIDATION")
        self.rollbacks.assert_called_once()
        self.assertIsNone(self.preview_scope)

    def test_publish_applied_not_draft(self):
        self.certificate_ready = True
        applied = self.certificate_format_data("Applied")
        draft = self.certificate_format_data("Shared draft B")
        row = self.rows[self.name]
        self.protect_source(row, applied)
        row["draft_data"] = json.dumps({"format_data": draft})
        source_before = row.copy()
        files = {"FILE-1": b"%PDF-issued"}
        shares = [{"share_doctype": "Print Format", "share_name": self.name}]

        result = self.call("publish_layout", name=self.name, modified=self.original, title="  Visit (ไทย)  ")

        published_name = PUBLICATION_PREFIX + "Visit (ไทย)"
        self.assertEqual(result, {
            "name": published_name, "modified": self.original, "disabled": False,
        })
        self.assertEqual(self.events, [("insert", published_name)])
        self.assertEqual(self.scope_history, [("publication", published_name)])
        published = self.rows[published_name]
        self.assertEqual(published["custom_format"], 1)
        self.assertEqual(published["standard"], "No")
        self.assertEqual(published["print_format_builder"], 0)
        self.assertEqual(published["print_format_builder_beta"], 0)
        self.assertEqual(published["disabled"], 0)
        self.assertEqual(published["pdf_generator"], "chrome")
        for field in ("format_data", "draft_data", "classic_format_data", "css", "report"):
            self.assertIn(published[field], (None, ""))
        self.assertEqual(published["html"], render_snapshot(json.loads(applied)))
        self.assertEqual(parse_snapshot(published["html"]), json.loads(applied))
        self.assertNotEqual(parse_snapshot(published["html"]), json.loads(draft))
        self.assertIn(INERT_HTML, published["html"])
        self.assertEqual(self.rows[self.name], source_before)
        self.assertEqual(row["draft_data"], json.dumps({"format_data": draft}))
        self.assertEqual(self.certificate_readiness.call_count, 1)
        self.assertEqual(files, {"FILE-1": b"%PDF-issued"})
        self.assertEqual(shares, [{"share_doctype": "Print Format", "share_name": self.name}])
        self.assertEqual(self.preview_scope, None)
        self.assertEqual(self.f.db.transaction_writes, 0)

    def test_publish_missing_metadata_and_native_authority_are_denied(self):
        self.certificate_ready = True
        applied = self.certificate_format_data("Applied")
        self.protect_source(self.rows[self.name], applied)
        self.certificate_ready = False
        with self.assertRaises(self.f.PermissionError):
            self.call("publish_layout", name=self.name, modified=self.original, title="Visit")
        self.assertEqual(self.events, [])
        self.certificate_ready = True
        for blocked in (
            ("Clinical Note", "read", "custom_clinic_certificate_opinion"),
            ("Print Format", "read", "format_data"),
            ("Print Format", "create", "html"),
            ("Print Format", "create", "draft_data"),
        ):
            with self.subTest(blocked=blocked):
                doctype, permission, field = blocked
                self.blocked[(doctype, permission)] = {field}
                with self.assertRaises(self.f.PermissionError):
                    self.call("publish_layout", name=self.name, modified=self.original, title="Visit")
                self.blocked.clear()
        self.allowed.remove("create")
        with self.assertRaises(self.f.PermissionError):
            self.call("publish_layout", name=self.name, modified=self.original, title="Visit")
        self.assertEqual(self.events, [])

    def test_publish_stale_revision_invalid_payload_and_title(self):
        self.certificate_ready = True
        self.protect_source(self.rows[self.name], self.certificate_format_data("Applied"))
        self.assert_error(self.call("publish_layout", name=self.name, modified="stale", title="Visit"),
                          409, "OPERATION_CONFLICT")
        for payload in (
            {"name": self.name, "modified": self.original},
            {"name": self.name, "modified": self.original, "title": "Visit", "extra": 1},
            {"name": self.name, "modified": "", "title": "Visit"},
            {"name": self.name, "modified": self.original, "title": ""},
            {"name": self.name, "modified": self.original, "title": "{{ Visit }}"},
            {"name": self.name, "modified": self.original, "title": "x" * 91},
            {"name": "Other format", "modified": self.original, "title": "Visit"},
        ):
            with self.subTest(payload=payload):
                self.assert_error(self.call("publish_layout", **payload), 422, "VALIDATION")
        self.assertEqual(self.events, [])

    def test_publish_duplicate_title_conflict_keeps_existing_publication(self):
        self.certificate_ready = True
        self.protect_source(self.rows[self.name], self.certificate_format_data("Applied"))
        published_name = PUBLICATION_PREFIX + "Visit"
        existing = self.publication_row(published_name, self.certificate_format_data("Existing"))
        self.rows[published_name] = existing
        before = {name: row.copy() for name, row in self.rows.items()}
        self.assert_error(self.call("publish_layout", name=self.name, modified=self.original, title="Visit"),
                          409, "OPERATION_CONFLICT")
        self.assertEqual(self.rows, before)
        self.assertEqual(self.events, [])
        self.assertTrue(self.rollbacks.called)

    def test_publish_locks_reviewed_source_with_read_only(self):
        self.certificate_ready = True
        self.allowed.remove("write")
        self.protect_source(self.rows[self.name], self.certificate_format_data())
        result = self.call("publish_layout", name=self.name, modified=self.original, title="Visit")
        self.assertEqual(result["name"], PUBLICATION_PREFIX + "Visit")
        self.f.get_doc.assert_any_call("Print Format", self.name, for_update=True)

    def test_publish_rejects_superseded_revision_when_lock_acquired(self):
        self.certificate_ready = True
        self.protect_source(self.rows[self.name], self.certificate_format_data())

        def superseded(doctype, name=None, *, for_update=False):
            if name == self.name and for_update:
                self.rows[name]["modified"] = "2026-12-23 11:00:01"
                self.rows[name]["format_data"] = self.certificate_format_data("Concurrent apply")
            return self.get_doc(doctype, name, for_update=for_update)

        self.f.get_doc.side_effect = superseded
        self.assert_error(self.call("publish_layout", name=self.name, modified=self.original, title="Visit"),
                          409, "OPERATION_CONFLICT")
        self.assertEqual(self.events, [])

    def test_publish_readback_rejects_raw_check_drift(self):
        self.certificate_ready = True
        self.protect_source(self.rows[self.name], self.certificate_format_data())
        published_name = PUBLICATION_PREFIX + "Visit"

        def drifted(doctype, name=None, *, for_update=False):
            if name == published_name and for_update:
                self.rows[name]["custom_format"] = 2
            return self.get_doc(doctype, name, for_update=for_update)

        self.f.get_doc.side_effect = drifted
        self.assert_error(self.call("publish_layout", name=self.name, modified=self.original, title="Visit"),
                          409, "WRITE_UNCERTAIN")
        self.rollbacks.assert_called_once()

    def test_publish_uncertain_readback_rolls_back(self):
        self.certificate_ready = True
        self.protect_source(self.rows[self.name], self.certificate_format_data("Applied"))
        published_name = PUBLICATION_PREFIX + "Visit"

        def hide_after_insert(doctype, name=None, *, for_update=False):
            doc = self.get_doc(doctype, name, for_update=for_update)
            if isinstance(doctype, dict) and doctype.get("name") == published_name:
                original_insert = doc.insert

                def insert():
                    original_insert()
                    self.hidden.add(published_name)

                doc.insert = insert
            return doc

        self.f.get_doc.side_effect = hide_after_insert
        self.assert_error(self.call("publish_layout", name=self.name, modified=self.original, title="Visit"),
                          409, "WRITE_UNCERTAIN")
        self.assertEqual(self.events, [("insert", published_name)])
        self.assertTrue(self.rollbacks.called)
        self.assertTrue(self.rows[published_name]["draft_data"] in (None, ""))
        self.assertEqual(self.preview_scope, None)

    def test_publish_and_disable_guard_missing_fails_closed_before_mutation(self):
        self.certificate_ready = True
        self.protect_source(self.rows[self.name], self.certificate_format_data("Applied"))
        published_name = PUBLICATION_PREFIX + "Visit"
        self.rows[published_name] = self.publication_row(published_name)
        before = {name: row.copy() for name, row in self.rows.items()}
        with patch.dict(sys.modules, {"clinic_ui.runtime.print_layout_preview": None}):
            self.assert_error(self.call("publish_layout", name=self.name, modified=self.original, title="Visit"),
                              503, "UNAVAILABLE")
            self.assert_error(self.call("disable_layout", name=published_name, modified=self.original),
                              503, "UNAVAILABLE")
        self.assertEqual(self.rows, before)
        self.assertEqual(self.events, [])

    def test_publish_and_disable_guard_unavailable_fails_closed_before_mutation(self):
        self.certificate_ready = True
        self.protect_source(self.rows[self.name], self.certificate_format_data("Applied"))
        published_name = PUBLICATION_PREFIX + "Visit"
        self.rows[published_name] = self.publication_row(published_name)
        before = {name: row.copy() for name, row in self.rows.items()}
        preview = sys.modules["clinic_ui.runtime.print_layout_preview"]
        preview.publication_preview_suppression_available = lambda frappe: False
        self.assert_error(self.call("publish_layout", name=self.name, modified=self.original, title="Visit"),
                          503, "UNAVAILABLE")
        self.assert_error(self.call("disable_layout", name=published_name, modified=self.original),
                          503, "UNAVAILABLE")
        self.assertEqual(self.rows, before)
        self.assertEqual(self.events, [])

    def test_disable_preserves_files(self):
        published_name = PUBLICATION_PREFIX + "Visit"
        layout_data = self.certificate_format_data("Published")
        self.rows[published_name] = self.publication_row(published_name, layout_data)
        source_before = self.rows[self.name].copy()
        publication_before = self.rows[published_name].copy()
        files = {"FILE-1": b"%PDF-issued", "FILE-2": b"%PDF-other"}
        shares = [{"share_doctype": "Print Format", "share_name": published_name, "user": "doc@test"}]
        formats = dict(self.rows)

        result = self.call("disable_layout", name=published_name, modified=self.original)

        self.assertEqual(result, {
            "name": published_name, "modified": "2026-12-23 11:00:01", "disabled": True,
        })
        self.assertEqual(self.events, [("publication_save", published_name)])
        self.assertEqual(self.scope_history, [("publication", published_name)])
        disabled = self.rows[published_name]
        self.assertEqual(disabled["disabled"], 1)
        self.assertEqual(disabled["html"], publication_before["html"])
        self.assertEqual(disabled["modified_by"], self.f.session.user)
        for field in ("format_data", "draft_data", "classic_format_data", "css", "report"):
            self.assertIn(disabled[field], (None, ""))
        self.assertEqual(publications.publication_item(disabled), None)
        self.assertEqual(publications.publication_state(disabled, disabled=1)["layout"],
                         json.loads(layout_data))
        self.assertEqual(self.rows[self.name], source_before)
        self.assertEqual(files, {"FILE-1": b"%PDF-issued", "FILE-2": b"%PDF-other"})
        self.assertEqual(shares, [{"share_doctype": "Print Format", "share_name": published_name,
                                   "user": "doc@test"}])
        self.assertEqual({k: v for k, v in formats.items() if k != published_name},
                         {k: v for k, v in self.rows.items() if k != published_name})
        self.assertEqual(self.preview_scope, None)

    def test_disable_requires_recognized_publication_write_and_exact_revision(self):
        published_name = PUBLICATION_PREFIX + "Visit"
        self.rows[published_name] = self.publication_row(published_name)
        self.assert_error(self.call("disable_layout", name=published_name, modified="stale"),
                          409, "OPERATION_CONFLICT")
        for payload in (
            {"name": self.name, "modified": self.original},
            {"name": "Clinic Layout - Visit", "modified": self.original},
            {"name": "Clinic MC Layout - Visit ", "modified": self.original},
            {"name": published_name, "modified": ""},
            {"name": published_name, "modified": self.original, "title": "Visit"},
        ):
            with self.subTest(payload=payload):
                self.assert_error(self.call("disable_layout", **payload), 422, "VALIDATION")
        self.assertEqual(self.events, [])
        self.rows[published_name]["css"] = "body { display: none }"
        self.assert_error(self.call("disable_layout", name=published_name, modified=self.original),
                          422, "VALIDATION")
        self.rows[published_name] = self.publication_row(published_name, disabled=1)
        self.assert_error(self.call("disable_layout", name=published_name, modified=self.original),
                          422, "VALIDATION")
        self.assertEqual(self.events, [])

    def test_disable_denied_without_native_write_or_with_stale_state(self):
        published_name = PUBLICATION_PREFIX + "Visit"
        self.rows[published_name] = self.publication_row(published_name)
        original = self.rows[published_name].copy()
        self.allowed.remove("write")
        with self.assertRaises(self.f.PermissionError):
            self.call("disable_layout", name=published_name, modified=self.original)
        self.allowed.add("write")
        self.blocked[("Print Format", "write")] = {"disabled"}
        with self.assertRaises(self.f.PermissionError):
            self.call("disable_layout", name=published_name, modified=self.original)
        self.blocked.clear()
        self.hidden.add(published_name)
        with self.assertRaises(self.f.PermissionError):
            self.call("disable_layout", name=published_name, modified=self.original)
        self.hidden.clear()
        self.assertEqual(self.rows[published_name], original)
        self.assertEqual(self.events, [])

    def test_disable_uncertain_save_or_readback_rolls_back(self):
        published_name = PUBLICATION_PREFIX + "Visit"
        self.rows[published_name] = self.publication_row(published_name)

        def corrupt_readback(doctype, name=None, *, for_update=False):
            doc = self.get_doc(doctype, name, for_update=for_update)
            if name == published_name and for_update:
                original_save = doc.save

                def save():
                    original_save()
                    self.rows[published_name]["draft_data"] = json.dumps({"format_data": layout()})

                doc.save = save
            return doc

        self.f.get_doc.side_effect = corrupt_readback
        self.assert_error(self.call("disable_layout", name=published_name, modified=self.original),
                          409, "WRITE_UNCERTAIN")
        self.assertTrue(self.rollbacks.called)
        self.assertEqual(self.preview_scope, None)

    def test_disable_readback_rejects_raw_disabled_drift(self):
        name = PUBLICATION_PREFIX + "Visit"
        self.rows[name] = self.publication_row(name)

        def drifted(doctype, target=None, *, for_update=False):
            if target == name and self.events:
                self.rows[name]["disabled"] = 2
            return self.get_doc(doctype, target, for_update=for_update)

        self.f.get_doc.side_effect = drifted
        self.assert_error(self.call("disable_layout", name=name, modified=self.original),
                          409, "WRITE_UNCERTAIN")
        self.rollbacks.assert_called_once()

    def test_create_and_apply_protect_sources_with_certificate_fields(self):
        self.certificate_ready = True
        cert = self.certificate_format_data("Certificate")
        created = self.call("create_layout", title="Cert", format_data=cert)
        created_name = "Clinic Layout - Cert"
        self.assertEqual(created["name"], created_name)
        self.assertEqual(self.rows[created_name]["custom_format"], 1)
        self.assertEqual(self.rows[created_name]["html"], INERT_HTML)
        self.assertEqual(self.rows[created_name]["format_data"], cert)
        plain = self.call("create_layout", title="Plain", format_data=layout())
        self.assertEqual(self.rows[plain["name"]]["custom_format"], 0)
        self.assertIn(self.rows[plain["name"]]["html"], (None, ""))
        self.assertEqual(self.rows[created_name]["print_format_builder_beta"], 1)

        plain_name = plain["name"]
        saved = self.call("save_draft", name=plain_name, modified=plain["modified"], format_data=cert)
        self.assertEqual(self.rows[plain_name]["custom_format"], 0)
        applied = self.call("apply_draft", name=plain_name, modified=saved["modified"])
        self.assertEqual(applied["format_data"], cert)
        self.assertEqual(self.rows[plain_name]["custom_format"], 1)
        self.assertEqual(self.rows[plain_name]["html"], INERT_HTML)
        preview = self.call("preview_pdf", name=created_name, modified=created["modified"],
                            format_data=cert)
        self.assertTrue(preview.startswith(b"%PDF-"))

        plain_draft = self.call("save_draft", name=created_name, modified=created["modified"],
                                format_data=layout())
        self.assertEqual(self.rows[created_name]["custom_format"], 1)
        reverted = self.call("apply_draft", name=created_name, modified=plain_draft["modified"])
        self.assertEqual(reverted["format_data"], layout())
        self.assertEqual(self.rows[created_name]["custom_format"], 1)
        self.assertEqual(self.rows[created_name]["html"], INERT_HTML)

    def test_unprotected_certificate_source_is_rejected(self):
        self.certificate_ready = True
        cert = self.certificate_format_data("Certificate")
        self.rows[self.name]["format_data"] = cert
        self.assert_error(self.call("load_layout", name=self.name), 422, "VALIDATION")
        self.assert_error(self.call("load_applied_layout", name=self.name), 422, "VALIDATION")
        self.assertEqual(self.call("list_layouts", page=1)["items"], [])
        self.rows[self.name].update(custom_format=1, html=INERT_HTML)
        loaded = self.call("load_layout", name=self.name)
        self.assertEqual(loaded["format_data"], cert)
        self.assertEqual(self.call("list_layouts", page=1)["items"],
                         [{"name": self.name, "hasDraft": False}])

    def test_publish_and_disable_api_are_post_only_and_forward_body_and_csrf(self):
        whitelist = Mock(side_effect=lambda **options: lambda fn: fn)
        body = {"name": self.name, "modified": self.original, "title": "Visit"}
        form = {**body, "csrf_token": self.csrf}
        modules = {
            "frappe": SimpleNamespace(whitelist=whitelist),
            "werkzeug.wrappers": SimpleNamespace(Response=Mock()),
            "clinic_ui.api.patients": SimpleNamespace(
                _body=Mock(side_effect=lambda form: {k: v for k, v in form.items() if k != "csrf_token"}),
                _csrf_token=Mock(return_value=self.csrf),
            ),
        }
        self.certificate_ready = True
        self.protect_source(self.rows[self.name], self.certificate_format_data("Applied"))
        with patch.dict(sys.modules, modules):
            api = import_module("clinic_ui.api.print_layouts")
            with patch.object(api, "Gateway", return_value=self.gateway):
                self.assertEqual(api.publish_layout(**form)["disabled"], False)
                published_name = PUBLICATION_PREFIX + "Visit"
                self.assertEqual(api.disable_layout(name=published_name, modified=self.original,
                                                    csrf_token=self.csrf)["disabled"], True)
            self.assertTrue(all(call.kwargs == {"methods": ["POST"]} for call in whitelist.call_args_list))
        self.assertEqual(modules["clinic_ui.api.patients"]._body.call_count, 2)
        self.assertEqual(modules["clinic_ui.api.patients"]._csrf_token.call_count, 2)

    def test_publication_native_datetime_revisions_and_stale_wire_values(self):
        from datetime import datetime

        native_modified = datetime(2026, 12, 23, 10, 0, 0, 1)
        wire_modified = "2026-12-23 10:00:00.000001"
        self.certificate_ready = True
        self.rows[self.name]["modified"] = native_modified
        self.protect_source(self.rows[self.name], self.certificate_format_data("Applied"))
        self.assert_error(self.call("publish_layout", name=self.name, modified="2026-12-23 10:00:00.000000",
                                    title="Visit"), 409, "OPERATION_CONFLICT")
        result = self.call("publish_layout", name=self.name, modified=wire_modified, title="Visit")
        self.assertEqual(result["name"], PUBLICATION_PREFIX + "Visit")
        self.assertFalse(result["disabled"])
        self.assertEqual(result["modified"], self.original)

        published_name = result["name"]
        self.rows[published_name]["modified"] = native_modified
        self.assert_error(self.call("disable_layout", name=published_name, modified=wire_modified + "0"),
                          409, "OPERATION_CONFLICT")
        disabled = self.call("disable_layout", name=published_name, modified=wire_modified)
        self.assertEqual(disabled["name"], published_name)
        self.assertTrue(disabled["disabled"])
        self.assertEqual(disabled["modified"], "2026-12-23 11:00:02")

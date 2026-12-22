import re
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from clinic_ui.runtime.frappe_gateway import Gateway

from . import test_clinical_master_forms as master_tests


class CertificateFormatsTests(unittest.TestCase):
    _gateway = master_tests.ClinicalMasterProductionAuthorizationTests._gateway
    config = {
        "title": "Visit", "language": "en", "kind": "visit", "clinicName": "Clinic",
        "heading": "Medical Certificate", "statement": "Patient attended the clinic.",
    }
    native = {
        "standard": "No", "custom_format": 1, "print_format_type": "Jinja",
        "print_format_for": "DocType", "doc_type": "Clinical Note", "disabled": 0,
        "pdf_generator": "wkhtmltopdf", "raw_printing": 0, "print_format_builder": 0,
        "print_format_builder_beta": 0, "raw_commands": None, "format_data": None,
        "classic_format_data": None, "draft_data": None, "report": None, "css": None,
    }

    def setUp(self):
        from clinic_ui.core.certificate_format import render_format
        from clinic_ui.endpoints import certificate_formats

        self.render_format = render_format
        self.endpoint = certificate_formats
        auth, self.settings = self._gateway()
        self.settings.update({
            "clinic_ui_production_clinical_master_write_enabled": True,
            "clinic_ui_production_clinical_master_write_site": auth.site,
        })
        self.f = auth.frappe
        roles = (*auth.current_session.roles, "System Manager")
        self.f.db.get_values.return_value = [(role,) for role in roles]
        self.f.session = SimpleNamespace(user=auth.current_session.user)
        self.f.local.flags = SimpleNamespace()
        self.f.local.response = {}
        self.f.local.message_log = []
        self.f.PermissionError = master_tests.Denied
        self.f.ValidationError = type("NativeValidation", (Exception,), {})
        self.f.DuplicateEntryError = type("NativeDuplicate", (Exception,), {})
        self.f.UniqueValidationError = type("NativeUnique", (Exception,), {})
        self.rows, self.pending, self.hidden = {}, {}, set()
        self.note_type = [{"name": "Medical Certificate", "clinical_note_type": "Medical Certificate"}]
        self.doc_grants = {"read", "create"}
        self.blocked_fields = {"read": set(), "create": set()}
        self.masked_fields = []
        self.f.has_permission = Mock(side_effect=lambda doctype, *, ptype, doc, user: (
            user == self.f.session.user and ptype in self.doc_grants
        ))
        self.f.get_meta = lambda doctype: SimpleNamespace(
            has_field=lambda field: field in (*self.native, "html", "clinical_note_type"),
            get_permitted_fieldnames=lambda *, user, permission_type: (
                {*self.native, "html", "clinical_note_type"} - self.blocked_fields[permission_type]
            ),
            get_masked_fields=lambda: self.masked_fields,
        )
        self.f.get_list = Mock(side_effect=self.get_list)
        self.f.get_doc = Mock(side_effect=self.get_doc)
        self.f.db.rollback = Mock(side_effect=self.pending.clear)
        self.inserted = []
        self.check_create = Mock()
        self.gateway = Gateway(self.f)
        for override in (
            patch.object(Gateway, "current_session", new_callable=PropertyMock,
                         return_value=replace(auth.current_session, roles=roles)),
            patch.object(Gateway, "setting", side_effect=self.settings.get),
            patch.object(Gateway, "csrf_token_valid", side_effect=auth.csrf_token_valid),
        ):
            override.start()
            self.addCleanup(override.stop)

    def print_row(self, title, **changes):
        name = f"Clinic MC - {title}"
        return {"name": name, **self.native,
                "html": self.render_format({**self.config, "title": title}), **changes}

    def get_list(self, doctype, *, fields, filters, order_by=None, limit_start=0,
                 limit_page_length):
        if doctype == "Clinical Note Type":
            rows = self.note_type
        else:
            self.assertEqual(doctype, "Print Format")
            rows = [v for k, v in (self.rows | self.pending).items() if k not in self.hidden]
        if isinstance(filters, dict):
            filters = [(key, "=", value) for key, value in filters.items()]
        for key, operator, value in filters:
            if operator == "like":
                pattern = "".join(
                    ".*" if part == "%" else "." if part == "_" else re.escape(part[-1])
                    for part in re.findall(r"\\.|.", value)
                )
                rows = [row for row in rows if re.fullmatch(pattern, row[key])]
            else:
                self.assertEqual(operator, "=")
                rows = [row for row in rows if row[key] == value]
        if order_by == "name asc":
            rows.sort(key=lambda row: row["name"])
        return [{key: row[key] for key in fields}
                for row in rows[limit_start:limit_start + limit_page_length]]

    def get_doc(self, values):
        self.assertEqual(values["doctype"], "Print Format")
        doc = SimpleNamespace(name=values["name"], check_permission=self.check_create)

        def insert():
            self.inserted.append(values)
            self.f.local.message_log.append("private native detail")
            if doc.name in self.rows:
                raise self.f.DuplicateEntryError("private native detail")
            self.pending[doc.name] = {**self.native, **values}
            return doc

        doc.insert = insert
        return doc

    def list_formats(self, page=1, **extra):
        return self.endpoint.list_formats(self.gateway, {"page": page, **extra}, "csrf")

    def create(self, **extra):
        return self.endpoint.create_format(self.gateway, {"config": self.config, **extra}, "csrf")

    def test_list_pages_only_valid_permissioned_formats_in_native_name_order(self):
        for number in reversed(range(22)):
            row = self.print_row(f"Format {number:02d}")
            self.rows[row["name"]] = row
        for row in (
            self.print_row("Drift flag", raw_printing=1),
            self.print_row("Drift HTML", html="native template"),
            self.print_row("Drift name", html=self.rows["Clinic MC - Format 00"]["html"]),
            self.print_row("Drift CSS", css="body { display: none }"),
            self.print_row("Hidden"),
        ):
            self.rows[row["name"]] = row
        self.hidden.add("Clinic MC - Hidden")
        first = self.list_formats()
        self.assertEqual([item["name"] for item in first["items"]],
                         [f"Clinic MC - Format {n:02d}" for n in range(20)])
        self.assertIs(first["hasNext"], True)
        self.assertIs(first["canCreate"], True)
        self.assertEqual(self.list_formats(2), {
            "items": [
                {"name": f"Clinic MC - Format {n}", "config": {**self.config, "title": f"Format {n}"}}
                for n in (20, 21)
            ], "hasNext": False, "canCreate": True,
        })

    def test_search_escapes_wildcards_and_matches_name_not_config(self):
        for title in ("Visit_%", "VisitNA", "Other"):
            row = self.print_row(title)
            self.rows[row["name"]] = row
        self.assertEqual([item["name"] for item in self.list_formats(query="_%")["items"]],
                         ["Clinic MC - Visit_%"])
        self.assertEqual(self.list_formats(query="Patient attended")["items"], [])

    def test_canonical_insert_round_trips_exactly(self):
        self.assertEqual(self.create(), {"name": "Clinic MC - Visit", "config": self.config})
        self.assertEqual(len(self.inserted), 1)
        self.assertEqual(self.inserted[0], {
            "doctype": "Print Format", "name": "Clinic MC - Visit", **self.native,
            "html": self.render_format(self.config),
        })
        self.check_create.assert_called_once_with("create")
        self.f.db.rollback.assert_not_called()
        self.assertEqual(self.f.local.message_log, [])

    def test_permissioned_readback_failure_rolls_back_insert(self):
        self.hidden.add("Clinic MC - Visit")
        self.assertEqual(self.create(), {"code": "WRITE_UNCERTAIN"})
        self.f.db.rollback.assert_called_once_with()
        self.assertEqual(self.pending, {})
        self.assertEqual(self.f.local.message_log, [])

    def test_permission_error_after_insert_is_uncertain_and_sanitized(self):
        def read(doctype, **kwargs):
            if doctype == "Print Format":
                raise self.f.PermissionError("private readback detail")
            return self.get_list(doctype, **kwargs)

        self.f.get_list.side_effect = read
        self.assertEqual(self.create(), {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(len(self.inserted), 1)
        self.f.db.rollback.assert_called_once_with()
        self.assertEqual(self.pending, {})
        self.assertEqual(self.f.local.message_log, [])

    def test_existing_format_is_never_updated_even_if_drifted(self):
        row = self.print_row("Visit", html="Existing native template")
        self.rows[row["name"]] = row
        self.assertEqual(self.create(), {"code": "OPERATION_CONFLICT"})
        self.assertEqual(self.rows, {row["name"]: row})
        self.assertEqual(self.pending, {})
        self.assertEqual(self.f.local.message_log, [])

    def test_missing_exact_certificate_type_disables_create(self):
        self.note_type[0]["clinical_note_type"] = "Other"
        self.assertIs(self.list_formats()["canCreate"], False)
        self.assertEqual(self.create(), {"code": "VALIDATION"})
        self.assertEqual(self.inserted, [])

    def test_native_create_field_denial_disables_create_and_blocks_insert(self):
        self.blocked_fields["create"].add("html")
        self.assertIs(self.list_formats()["canCreate"], False)
        with self.assertRaises(master_tests.Denied):
            self.create()
        self.assertEqual(self.inserted, [])

    def test_native_masked_read_is_denied(self):
        self.masked_fields.append(SimpleNamespace(fieldname="html"))
        with self.assertRaises(master_tests.Denied):
            self.list_formats()
        self.f.get_list.assert_not_called()

    def test_rejects_bypass_payload_and_invalid_config(self):
        self.assertEqual(self.list_formats(page=True), {"code": "VALIDATION"})
        self.assertEqual(self.create(html="native template"), {"code": "VALIDATION"})
        self.assertEqual(self.create(config={**self.config, "html": "native template"}),
                         {"code": "VALIDATION"})
        self.f.get_list.assert_not_called()
        self.assertEqual(self.inserted, [])

    def test_csrf_and_fresh_actor_required_before_native_queries(self):
        with self.assertRaises(master_tests.Denied):
            self.endpoint.list_formats(self.gateway, {"page": 1}, "bad")
        self.f.db.get_values.return_value.pop()
        with self.assertRaises(master_tests.Denied):
            self.list_formats()
        self.f.get_list.assert_not_called()

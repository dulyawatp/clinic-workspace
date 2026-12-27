import re
import unittest
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from clinic_ui.core.certificate_publication import INERT_HTML, PREFIX as LAYOUT_PREFIX, render_snapshot
from clinic_ui.runtime.certificate_publication import NATIVE as PUBLICATION_NATIVE
from clinic_ui.runtime.frappe_gateway import Gateway

from . import test_clinical_master_forms as master_tests

LAYOUT_REVISION = datetime(2026, 12, 27, 12, 0, 0, 1)


def layout_row(title, **changes):
    return {
        "doctype": "Print Format", "name": f"{LAYOUT_PREFIX}{title}",
        **PUBLICATION_NATIVE,
        "modified": LAYOUT_REVISION,
        "html": render_snapshot({
            "header": {"columns": []}, "footer": {"columns": []},
            "sections": [{"label": "", "columns": [{"label": "", "fields": [
                {"label": "SECRET", "fieldtype": "Link", "fieldname": "patient", "options": "Patient"},
            ]}]}],
        }),
        **changes,
    }


def permission_cache(frappe):
    frappe.local.role_permissions = {}
    masks = {}
    frappe.cache = SimpleNamespace(delete_value=lambda key: masks.pop(key, None))
    return masks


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
        self.blocked_fields = {"read": set(), "create": set(), "write": set()}
        self.masked_fields = []
        self.cached_masks = permission_cache(self.f)
        self.cached_blocked = {}
        self.f.has_permission = Mock(side_effect=lambda doctype, *, ptype, doc, user: (
            user == self.f.session.user and ptype in self.f.local.role_permissions.setdefault(
                (doctype, user, False), self.doc_grants.copy(),
            )
        ))
        self.f.get_meta = self.get_meta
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

    def get_meta(self, doctype, *, cached=True):
        if not cached or doctype not in self.cached_blocked:
            self.cached_blocked[doctype] = {
                grant: fields.copy() for grant, fields in self.blocked_fields.items()
            }
        return SimpleNamespace(
            has_field=lambda field: field in (*self.native, "html", "clinical_note_type"),
            get_permitted_fieldnames=lambda *, user, permission_type: (
                {*self.native, "html", "clinical_note_type"} - self.cached_blocked[doctype][permission_type]
            ),
            get_masked_fields=lambda: self.cached_masks.setdefault(
                f"masked_fields::{doctype}::::{self.f.session.user}", self.masked_fields.copy(),
            ),
        )

    def print_row(self, title, **changes):
        name = f"Clinic MC - {title}"
        return {"name": name, "modified": "2026-12-27 09:00:00.000000",
                **self.native, "html": self.render_format({**self.config, "title": title}), **changes}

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
        return [{key: row.get(key) for key in fields}
                for row in rows[limit_start:limit_start + limit_page_length]]

    def get_doc(self, values, name=None):
        if name is not None:
            self.assertEqual(values, "Print Format")
            row = (self.rows | self.pending).get(name)
            if row is None:
                raise self.f.DoesNotExistError
            return SimpleNamespace(
                doctype="Print Format", name=name, modified=row.get("modified"),
                get=row.get, as_dict=lambda: dict(row, name=name),
                check_permission=Mock(),
            )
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

    def add_layout_doc(self, title, **changes):
        row = layout_row(title, **changes)
        self.rows[row["name"]] = row
        return row

    def test_mixed_legacy_and_layout_pages_in_native_name_order_without_snapshots(self):
        self.doc_grants.add("write")
        legacy = []
        for number in range(12):
            row = self.print_row(f"Legacy {number:02d}")
            self.rows[row["name"]] = row
            legacy.append({
                "name": row["name"],
                "config": {**self.config, "title": f"Legacy {number:02d}"},
            })
        layouts = []
        for number in range(11):
            row = self.add_layout_doc(f"Layout {number:02d}")
            layouts.append({
                "name": row["name"], "kind": "layout",
                "modified": str(row["modified"]), "canDisable": True,
            })
        for title, changes in (
            ("Layout 03 Disabled", {"disabled": 1}),
            ("Layout 04 Draft", {"draft_data": '{"format_data":"draft"}'}),
            ("Layout 05 Inert", {"html": INERT_HTML}),
            ("Layout 06 Builder Data", {"format_data": '{"sections":[]}'}),
            ("Layout 07 Drifted Check", {"disabled": 2}),
        ):
            self.add_layout_doc(title, **changes)
        first = self.list_formats()
        self.assertEqual(first["items"], [*legacy, *layouts[:8]])
        self.assertIs(first["hasNext"], True)
        self.assertIs(first["canCreate"], True)
        self.assertEqual(self.checked_layouts("write"), [item["name"] for item in layouts[:8]])
        self.f.has_permission.reset_mock()
        second = self.list_formats(page=2)
        self.assertEqual(second["items"], layouts[8:])
        self.assertIs(second["hasNext"], False)
        self.assertIs(second["canCreate"], True)
        self.assertEqual(self.checked_layouts("write"), [item["name"] for item in layouts[8:]])
        for item in first["items"] + second["items"]:
            self.assertNotIn("SECRET", repr(item))
            self.assertNotIn("format_data", item)
            self.assertNotIn("draft_data", item)
            self.assertNotIn("html", item)
            if item["name"].startswith(LAYOUT_PREFIX):
                self.assertEqual(set(item), {"name", "kind", "modified", "canDisable"})
            else:
                self.assertEqual(set(item), {"name", "config"})

    def checked_layouts(self, permission):
        return [
            call.kwargs["doc"].name for call in self.f.has_permission.call_args_list
            if call.kwargs["ptype"] == permission and call.kwargs["doc"] is not None
        ]

    def test_search_escapes_wildcards_and_matches_only_names_for_both_kinds(self):
        self.doc_grants.add("write")
        legacy = self.print_row("Visit_%")
        self.rows[legacy["name"]] = legacy
        self.rows[self.print_row("VisitNA")["name"]] = self.print_row("VisitNA")
        self.rows[self.print_row("Other")["name"]] = self.print_row("Other")
        layout = self.add_layout_doc("Visit_%")
        other = self.add_layout_doc("Other Layout")
        self.assertEqual(
            [item["name"] for item in self.list_formats(query="_%")["items"]],
            [legacy["name"], layout["name"]],
        )
        self.assertEqual(self.list_formats(query="SECRET")["items"], [])
        self.assertEqual(self.list_formats(query="Patient attended")["items"], [])
        self.assertEqual(
            [item["name"] for item in self.list_formats(query="Other")["items"]],
            ["Clinic MC - Other", other["name"]],
        )

    def test_can_disable_is_rechecked_on_fresh_native_permissions_and_document_write(self):
        row = self.add_layout_doc("Visit")
        layout = {"name": row["name"], "kind": "layout", "modified": str(row["modified"])}
        self.assertEqual(self.list_formats()["items"], [{**layout, "canDisable": False}])
        self.doc_grants.add("write")
        self.assertEqual(self.list_formats()["items"], [{**layout, "canDisable": True}])
        self.doc_grants.remove("write")
        self.assertEqual(self.list_formats()["items"], [{**layout, "canDisable": False}])
        self.doc_grants.add("write")
        self.blocked_fields["write"].add("disabled")
        self.assertEqual(self.list_formats()["items"], [{**layout, "canDisable": False}])
        self.blocked_fields["write"].discard("disabled")
        self.assertEqual(self.list_formats()["items"], [{**layout, "canDisable": True}])

    def test_unreadable_layout_is_omitted_by_fresh_native_read_check(self):
        hidden = self.add_layout_doc("Hidden")
        visible = self.add_layout_doc("Visible")
        self.doc_grants.add("write")
        original = self.f.has_permission.side_effect

        def permission(doctype, *, ptype, doc, user):
            if doc is not None and ptype == "read" and doc.name == hidden["name"]:
                return False
            return original(doctype, ptype=ptype, doc=doc, user=user)

        self.f.has_permission.side_effect = permission
        self.assertEqual(self.list_formats()["items"], [{
            "name": visible["name"], "kind": "layout",
            "modified": str(visible["modified"]), "canDisable": True,
        }])

    def test_layout_listing_requires_publication_field_read_permission(self):
        self.add_layout_doc("Visit")
        self.blocked_fields["read"].add("format_data")
        with self.assertRaises(master_tests.Denied):
            self.list_formats()
        self.f.get_list.assert_not_called()

    def test_layout_can_disable_also_respects_production_write_gate(self):
        row = self.add_layout_doc("Visit")
        self.doc_grants.add("write")
        self.settings["clinic_ui_production_clinical_master_write_enabled"] = False
        result = self.list_formats()
        self.assertEqual(result["items"], [{
            "name": row["name"], "kind": "layout",
            "modified": str(row["modified"]), "canDisable": False,
        }])
        self.assertIs(result["canCreate"], False)

    def test_layout_keeps_approved_title_and_refreshes_cached_read_mask(self):
        title = "Vis\u200dit"
        row = self.add_layout_doc(title)
        expected = [{
            "name": row["name"], "kind": "layout", "modified": str(row["modified"]),
            "canDisable": False,
        }]
        self.assertEqual(self.list_formats()["items"], expected)
        self.assertEqual(self.list_formats(query=title)["items"], expected)
        self.assertEqual(self.list_formats(query=row["name"])["items"], expected)
        self.masked_fields.append(SimpleNamespace(fieldname="html"))
        with self.assertRaises(master_tests.Denied):
            self.list_formats()
        self.masked_fields.clear()
        self.assertEqual(self.list_formats()["items"], expected)

    def test_title_search_fallback_preserves_existing_validation(self):
        self.assertEqual(self.list_formats(query="x" * 140)["items"], [])
        for query in (" ", "\tVis\u200dit", "Vis\u200dit\x00", "x" * 141):
            with self.subTest(query=query):
                self.assertEqual(self.list_formats(query=query), {"code": "VALIDATION"})

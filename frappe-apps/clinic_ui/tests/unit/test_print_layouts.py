import json
import sys
import unittest
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from clinic_ui.runtime.frappe_gateway import Gateway

from . import test_clinical_master_forms as master_tests


def layout(label="Patient label", fieldname="patient"):
    return json.dumps({
        "header": {"columns": []}, "footer": {"columns": []},
        "sections": [{"label": "", "columns": [{"label": "", "fields": [
            {"label": label, "fieldtype": "Link", "fieldname": fieldname, "options": "Patient"}
        ]}]}],
    })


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
        self.events = []
        self.preview_scope = None
        self.rollbacks = Mock()
        self.f.db.rollback = self.rollbacks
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
            ),
        }
        for override in (
            patch.object(Gateway, "current_session", new_callable=PropertyMock,
                         side_effect=lambda: self.active_session),
            patch.object(Gateway, "setting", side_effect=self.settings.get),
            patch.object(Gateway, "csrf_token_valid", side_effect=auth.csrf_token_valid),
            patch.dict(sys.modules, modules),
        ):
            override.start()
            self.addCleanup(override.stop)

    def get_meta(self, doctype):
        fields = {"patient", "practitioner"} if doctype == "Clinical Note" else set(self.defaults)
        return SimpleNamespace(
            has_field=lambda field: field in fields,
            get_permitted_fieldnames=lambda *, user, permission_type: (
                fields - self.blocked.get((doctype, permission_type), set())
            ),
            get_masked_fields=lambda: [SimpleNamespace(fieldname=field) for field in self.masked],
            get_field=lambda field: (
                SimpleNamespace(fieldtype="Link", options=self.options) if field == "patient" else None
            ),
        )

    def get_doc(self, doctype, name=None, *, for_update=False):
        if isinstance(doctype, dict):
            self.assertEqual(doctype["doctype"], "Print Format")
            row = doctype
        else:
            self.assertEqual(doctype, "Print Format")  # No persisted sample lookup.
            if name not in self.rows:
                raise self.f.DoesNotExistError
            row = self.rows[name].copy()
        doc = SimpleNamespace(**row)
        doc.get = row.get

        def check_permission(permission):
            if permission not in self.allowed or doc.name in self.hidden:
                raise self.f.PermissionError

        def insert():
            self.assertEqual(self.preview_scope, doc.name)
            self.events.append(("insert", doc.name))
            if doc.name in self.rows:
                raise self.f.DuplicateEntryError
            self.rows[doc.name] = {**self.defaults, **row, "modified": self.original,
                                   "modified_by": self.f.session.user}

        doc.check_permission = check_permission
        doc.insert = insert
        return doc

    def get_list(self, doctype, *, fields, filters, order_by, limit_start, limit_page_length):
        self.assertEqual(doctype, "Print Format")  # No persisted sample search.
        self.assertEqual(order_by, "name asc")
        rows = [row for name, row in sorted(self.rows.items()) if name not in self.hidden]
        return [{key: row[key] for key in fields}
                for row in rows[limit_start:limit_start + limit_page_length]]

    @contextmanager
    def without_sample_preview(self, frappe, name):
        self.assertIs(frappe, self.f)
        self.assertIsNone(self.preview_scope)
        self.preview_scope = name
        try:
            yield
        finally:
            self.preview_scope = None

    def preview_available(self, frappe):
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

    def call(self, operation, **payload):
        from clinic_ui.endpoints import print_layouts

        return getattr(print_layouts, operation)(self.gateway, payload, self.csrf)

    def assert_error(self, result, status, code):
        self.assertEqual(result, {"code": code})
        self.assertEqual(self.f.local.response["http_status_code"], status)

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
            "hasNext": False, "canCreate": True,
        })

    def test_load_does_not_expose_other_fields_and_respects_native_write_permission(self):
        self.allowed.remove("write")
        self.assertEqual(self.call("load_layout", name=self.name), {
            "name": self.name, "modified": self.original, "format_data": layout(),
            "hasDraft": False, "canWrite": False, "canApply": False,
        })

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

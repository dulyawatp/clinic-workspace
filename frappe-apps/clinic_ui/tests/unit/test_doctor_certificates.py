import importlib
import os
import sys
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core.certificate_format import render_format
from clinic_ui.runtime.frappe_gateway import Gateway

from . import test_certificate_formats as format_tests
from . import test_clinical_master_forms as master_tests


class DoctorCertificateOptionsTests(unittest.TestCase):
    _gateway = master_tests.ClinicalMasterProductionAuthorizationTests._gateway
    actor = "doctor@example.test"
    note_type = "Clinical Note Type"
    certificate = "Medical Certificate"
    print_format = "Print Format"

    def setUp(self):
        self.gateway, self.settings = self._gateway()
        self.f = self.gateway.frappe
        self.gateway.current_session = replace(
            self.gateway.current_session, user=self.actor, roles=("Doctor Role",)
        )
        self.settings["clinic_ui_production_role_map"] = {
            "DOC": ["Doctor Role"], "ADM": ["Item Manager"],
        }
        self.f.local.request.headers["X-Clinic-Workspace"] = "DOC"
        self.gateway.fresh_user_roles.return_value = ("Doctor Role",)
        self.gateway.strip_message_channels = Mock()
        self.gateway.respond_write = lambda status, body: (status, body)
        self.gateway._clinical_master_permission = Mock(side_effect=self.require_native_permission)
        self.gateway._clinical_master_fields = Mock()
        self.gateway._clinical_master_readable = lambda doctype, name: (
            Gateway._clinical_master_readable(self.gateway, doctype, name)
        )
        self.gateway._fields_readable = Mock(return_value=True)
        self.gateway._linked_fields = Mock()
        self.gateway._linked_doc = lambda context, name: Gateway._linked_doc(self.gateway, context, name)
        self.gateway._linked_validate_doc = lambda context, doc: (
            Gateway._linked_validate_doc(self.gateway, context, doc)
        )
        self.gateway.linked_find = Mock(
            side_effect=lambda context: Gateway.linked_find(self.gateway, context)
        )
        self.gateway._linked_map = Mock()
        self.gateway.linked_context = Mock(return_value={
            "appointment": "APT-1", "patient": "PAT-1", "practitioner": "HP-1",
            "status": "Checked In", "_alternative": False,
        })
        self.gateway._production_encounter_patient_ref = Mock(return_value="opaque")
        self.encounter = SimpleNamespace(
            name="ENC-1", appointment="APT-1", patient="PAT-1", practitioner="HP-1",
            docstatus=0, modified="saved", creation="created", check_permission=Mock(),
        )
        self.encounters = [{"name": "ENC-1"}]
        self.practitioner = {"name": "HP-1", "user_id": self.actor, "status": "Active"}
        self.f.session = SimpleNamespace(user=self.actor)
        self.f.PermissionError = master_tests.Denied
        self.f.DoesNotExistError = type("NativeMissing", (Exception,), {})
        self.masked = set()
        self.cached_masks = format_tests.permission_cache(self.f)
        docshare_fields = (
            "everyone", "impersonate", "notify_by_email", "read", "share", "submit", "write",
        )
        self.f.get_meta = lambda doctype, *, cached=True: SimpleNamespace(
            fields=(
                [SimpleNamespace(fieldtype="Check", fieldname=field) for field in docshare_fields]
                if doctype == "DocShare" else []
            ),
            get_masked_fields=lambda: self.cached_masks.setdefault(
                f"masked_fields::{doctype}::::{self.actor}",
                [SimpleNamespace(fieldname=field) for kind, field in self.masked if kind == doctype],
            ),
        )
        self.f.get_list = Mock(side_effect=self.read_rows)
        self.f.get_all = Mock(side_effect=self.find_encounter)
        self.f.get_doc = Mock(side_effect=self.get_document)
        self.f.db.sql = Mock(side_effect=AssertionError("unexpected SQL"))
        self.f.db.commit = Mock(side_effect=AssertionError("unexpected commit"))
        self.f.db.rollback = Mock(side_effect=AssertionError("unexpected rollback"))
        self.f.db.get_value = Mock(side_effect=self.get_value)
        self.f.db.get_values = Mock(side_effect=self.get_values)
        self.f.db.transaction_writes = 0
        self.docs = {(self.note_type, self.certificate): {"clinical_note_type": self.certificate}}
        self.unreadable = set()
        self.current_names = {
            "Patient": {"PAT-1": "Patient Example"},
            "Healthcare Practitioner": {"HP-1": "Doctor Example"},
        }
        self.shares = [(self.note_type, self.certificate, self.actor, 1, 0)]
        self.share_overrides = {}
        self.share = Mock(side_effect=self.get_shared)
        frappe = SimpleNamespace(share=SimpleNamespace(
            get_shared=self.share, get_users=self.get_share_users,
            get_share_name=self.get_share_name,
        ))
        witness = SimpleNamespace(has_checkin_witness=Mock(return_value=True))
        modules = patch.dict(sys.modules, {"frappe": frappe, "clinic_photos.visit.state": witness})
        modules.start()
        self.addCleanup(modules.stop)

    def read_rows(self, doctype, **kwargs):
        if doctype == "Patient Appointment":
            return [{"name": "APT-1"}]
        self.assertEqual(doctype, "Healthcare Practitioner")
        return [self.practitioner]

    def find_encounter(self, doctype, **kwargs):
        self.assertEqual(doctype, "Patient Encounter")
        return self.encounters

    def get_value(self, doctype, name, field=None, **kwargs):
        if doctype == "User":
            return {"name": name, "enabled": 1, "user_type": "System User"}
        return self.current_names.get(doctype, {}).get(name)

    def get_values(self, doctype, filters, field=None, **kwargs):
        if doctype == "Has Role":
            return [(role,) for role in self.gateway.current_session.roles]
        if doctype == "DocShare":
            rows = [
                row for row in self.share_rows(filters["share_doctype"], filters["share_name"])
                if all(
                    row[key].casefold() == value.casefold() if isinstance(value, str)
                    else row[key] == value
                    for key, value in filters.items()
                )
            ][:kwargs.get("limit")]
            if kwargs.get("as_dict"):
                fields = field if isinstance(field, (list, tuple)) else (field,)
                return [{key: row.get(key) for key in fields if key is not None} for row in rows]
            return [[row.get(field)] for row in rows]
        raise AssertionError(f"unexpected get_values for {doctype}")

    def get_document(self, doctype, name=None, **kwargs):
        if doctype == "Patient Encounter":
            return self.encounter
        if (doctype, name) not in self.docs:
            raise self.f.DoesNotExistError("private detail")
        row = self.docs[doctype, name]
        return SimpleNamespace(
            name=name, get=lambda key, *, default=None: row.get(key, default),
            as_dict=lambda: {
                "name": name, **row, "custom_format": int(bool(row.get("custom_format"))),
                "disabled": int(bool(row.get("disabled"))), "css": row.get("css"),
            },
        )

    def require_native_permission(self, doctype, permission, doc=None):
        self.assertEqual(permission, "read")
        if doc is not None and (doctype, doc.name) in self.unreadable:
            raise self.f.PermissionError

    def get_shared(self, doctype, user=None, rights=None, *, filters=None):
        # Match Frappe's (user OR everyone) behavior before extra filters.
        matches = []
        for kind, name, recipient, read, everyone in self.shares:
            row = {"user": recipient, "everyone": everyone, "share_name": name}
            if kind != doctype or (recipient.casefold() != user.casefold() and not everyone) or not read:
                continue
            if all(
                operator == "=" and (
                    row[key].casefold() == value.casefold() if isinstance(value, str) else row[key] == value
                )
                for key, operator, value in filters or ()
            ):
                matches.append(name)
        return matches

    def share_rows(self, doctype, name):
        return [
            {"name": f"share-{index}", "share_doctype": kind, "share_name": target,
             "user": recipient, "read": read, "write": 0, "submit": 0, "share": 0,
             "everyone": everyone, "notify_by_email": 0, "impersonate": 0,
             **self.share_overrides.get((kind, target, recipient), {})}
            for index, (kind, target, recipient, read, everyone) in enumerate(self.shares)
            if kind == doctype and isinstance(target, str)
            and isinstance(name, str) and target.casefold() == name.casefold()
        ]

    def get_share_users(self, doctype, name):
        return self.share_rows(doctype, name)

    def get_share_name(self, doctype, name, user, everyone):
        for row in self.share_rows(doctype, name):
            if row["user"].casefold() == user.casefold() and row["everyone"] == everyone:
                return row["name"]
        return None

    def add_format(self, title, *, recipient=None, read=1, everyone=0, **drift):
        name = f"Clinic MC - {title}"
        config = {**format_tests.CertificateFormatsTests.config, "title": title}
        self.docs[self.print_format, name] = {
            **format_tests.CertificateFormatsTests.native, "html": render_format(config), **drift,
        }
        self.shares.append((self.print_format, name, recipient or self.actor, read, everyone))
        return {"name": name, "config": config}

    def add_layout(self, title, modified=format_tests.LAYOUT_REVISION, *,
                   recipient=None, read=1, everyone=0, **drift):
        row = format_tests.layout_row(title, modified=modified, **drift)
        name = row["name"]
        self.docs[self.print_format, name] = row
        self.shares.append((self.print_format, name, recipient or self.actor, read, everyone))
        return name

    def read_format(self, name):
        from clinic_ui.runtime import doctor_certificates

        return doctor_certificates.read_format(self.gateway, self.actor, name)

    def options(self, csrf="csrf", **extra):
        module = importlib.import_module("clinic_ui.endpoints.doctor_certificates")
        return module.options(self.gateway, {
            "appointment": "APT-1", "encounter": "ENC-1", "page": 1, **extra,
        }, csrf)

    def test_saved_draft_and_submitted_encounter_return_only_exact_format_projection(self):
        item = self.add_format("Visit")
        for status in (0, 1):
            with self.subTest(status=status):
                self.encounter.docstatus = status
                self.assertEqual(self.options(), {
                    "appointment": "APT-1", "encounter": "ENC-1", "page": 1,
                    "items": [item], "hasNext": False,
                })
        self.f.db.get_value.assert_not_called()
        self.assertTrue(all(not call.kwargs.get("for_update") for call in self.f.db.get_values.call_args_list))
        self.f.db.sql.assert_not_called()
        self.f.db.commit.assert_not_called()
        self.f.db.rollback.assert_not_called()

    def test_filters_named_readable_canonical_matches_before_paging(self):
        expected = [self.add_format(f"Visit {number:02d}") for number in range(22)]
        self.add_format("Clinic only")
        self.add_format("Visit 00 Everyone", recipient="other", everyone=1)
        self.add_format("Visit 00 Wrong doctor", recipient="other")
        self.add_format("Visit 00 Casefolded doctor", recipient=self.actor.upper())
        self.add_format("Visit 00 No read", read=0)
        self.add_format("Visit 00 Drift HTML", html="<p>unapproved</p>")
        self.add_format("Visit 00 Drift Flags", disabled=1)
        hidden = self.add_format("Visit 00 Unreadable")
        self.unreadable.add((self.print_format, hidden["name"]))
        first, second, third = (self.options(page=page, query="visit") for page in range(1, 4))
        self.assertEqual((first["items"], first["hasNext"]), (expected[:20], True))
        self.assertEqual((second["items"], second["hasNext"]), (expected[20:], False))
        self.assertEqual((third["items"], third["hasNext"]), ([], False))
        self.assertEqual(self.options(query="%")["items"], [])
        original = self.share.side_effect
        self.share.side_effect = lambda *args, **kwargs: [
            *original(*args, **kwargs), expected[0]["name"],
        ]
        try:
            self.assertEqual(self.options(query="visit")["items"], expected[:20])
        finally:
            self.share.side_effect = original

    def test_no_named_readable_medical_certificate_denies_without_format_lookup(self):
        self.add_format("Visit")
        named = self.shares[0]
        for shares in (
            [], [(self.note_type, self.certificate, "another", 1, 0)],
            [(self.note_type, self.certificate, self.actor.upper(), 1, 0)],
            [(self.note_type, self.certificate, self.actor, 1, 1)],
            [(self.note_type, self.certificate, self.actor, 0, 0)],
        ):
            self.shares = shares
            with self.subTest(shares=shares), self.assertRaises(self.f.PermissionError):
                self.options()
        self.shares = [named]
        self.unreadable.add((self.note_type, self.certificate))
        with self.assertRaises(self.f.PermissionError):
            self.options()
        self.share.assert_not_called()

    def test_no_named_format_grant_returns_empty_even_if_role_can_read_formats(self):
        self.add_format("Public", recipient="other", everyone=1)
        self.add_format("Other doctor", recipient="other")
        self.assertEqual(self.options(), {
            "appointment": "APT-1", "encounter": "ENC-1", "page": 1,
            "items": [], "hasNext": False,
        })
        self.assertFalse(any(call.args[0] == self.print_format for call in self.f.get_doc.call_args_list))

    def test_denies_stale_role_epoch_csrf_and_absent_production(self):
        request = self.f.local.request
        for action in (
            lambda: patch.object(self.gateway, "fresh_user_roles", return_value=("Item Manager",)),
            lambda: patch.dict(request.headers, {"X-Clinic-Session-Epoch": "stale"}),
            lambda: patch.dict(request.headers, {}, clear=True),
            lambda: patch.dict(request.headers, {"Authorization": "token example"}),
        ):
            with action(), self.assertRaises(self.f.PermissionError):
                self.options()
        with self.assertRaises(self.f.PermissionError):
            self.options(csrf="stale")
        with patch.dict(os.environ):
            os.environ.pop("CLINIC_UI_PRODUCTION_MARKER_PATH", None)
            self.settings["clinic_ui_production_read_enabled"] = False
            with self.assertRaises(self.f.PermissionError):
                self.options()
        self.gateway.linked_context.assert_not_called()
        self.share.assert_not_called()

    def test_unrelated_missing_cancelled_ambiguous_or_unreadable_encounter_denies(self):
        with self.assertRaises(self.f.PermissionError):
            self.options(encounter="ENC-other")
        for field, value in (
            ("patient", "PAT-other"), ("appointment", "APT-other"),
            ("practitioner", "HP-other"), ("docstatus", 2),
        ):
            with self.subTest(field=field), patch.object(self.encounter, field, value):
                with self.assertRaises(self.f.PermissionError):
                    self.options()
        for rows in ([], self.encounters * 2):
            with patch.object(self, "encounters", rows), self.assertRaises(self.f.PermissionError):
                self.options()
        self.encounter.check_permission.side_effect = self.f.PermissionError
        with self.assertRaises(self.f.PermissionError):
            self.options()
        self.share.assert_not_called()

    def test_different_or_inactive_practitioner_denies(self):
        for field, value in (("name", "HP-other"), ("status", "Inactive")):
            with patch.dict(self.practitioner, {field: value}), self.assertRaises(self.f.PermissionError):
                self.options()
        self.share.assert_not_called()

    def test_bad_body_is_rejected_before_native_lookups(self):
        for fields in (
            {"appointment": " APT-1"}, {"encounter": None}, {"page": True},
            {"page": 0}, {"query": None}, {"unexpected": "field"},
        ):
            with self.subTest(fields=fields):
                self.assertEqual(self.options(**fields), (422, {"code": "VALIDATION"}))
        self.gateway.linked_context.assert_not_called()
        self.share.assert_not_called()

    def test_read_format_keeps_legacy_and_returns_only_layout_revision(self):
        legacy = self.add_format("Visit")
        self.assertEqual(self.read_format(legacy["name"]), legacy)
        modified = format_tests.LAYOUT_REVISION
        layout = self.add_layout("Vis\u200dit", modified)
        self.assertEqual(
            self.read_format(layout),
            {"name": layout, "kind": "layout", "modified": str(modified)},
        )
        result = self.read_format(layout)
        self.assertEqual(set(result), {"name", "kind", "modified"})
        self.assertNotIn("SECRET", repr(result))
        self.assertNotIn("config", result)
        self.f.db.sql.assert_not_called()
        self.f.db.commit.assert_not_called()

    def test_read_format_layout_requires_exact_named_shares_on_note_and_publication(self):
        note = (self.note_type, self.certificate, self.actor, 1, 0)
        layout = self.add_layout("Visit")
        self.shares = [note, (self.print_format, layout, self.actor, 1, 0)]
        self.assertEqual(
            self.read_format(layout),
            {"name": layout, "kind": "layout", "modified": str(format_tests.LAYOUT_REVISION)},
        )
        for shares in (
            [],
            [note],
            [(self.print_format, layout, self.actor, 1, 0)],
            [note, (self.print_format, layout, self.actor, 1, 1)],
            [note, (self.print_format, layout, self.actor, 0, 0)],
            [note, (self.print_format, layout, "other@example.test", 1, 0)],
            [note, (self.print_format, layout, self.actor.upper(), 1, 0)],
        ):
            self.shares = shares
            with self.subTest(shares=shares), self.assertRaises(self.f.PermissionError):
                self.read_format(layout)
        self.shares = [note, (self.print_format, layout, self.actor, 1, 0)]
        self.unreadable.add((self.note_type, self.certificate))
        with self.assertRaises(self.f.PermissionError):
            self.read_format(layout)
        self.unreadable.clear()
        self.unreadable.add((self.print_format, layout))
        with self.assertRaises(self.f.PermissionError):
            self.read_format(layout)

    def test_read_format_layout_returns_none_for_noncanonical_and_never_source(self):
        note = (self.note_type, self.certificate, self.actor, 1, 0)
        for changes in (
            {"disabled": 1},
            {"disabled": 2},
            {"custom_format": 2},
            {"draft_data": '{"format_data":"draft"}'},
            {"format_data": '{"sections":[]}'},
            {"html": format_tests.INERT_HTML},
            {"modified": None},
        ):
            with self.subTest(changes=changes):
                self.shares = [note]
                layout = self.add_layout("Visit", **changes)
                self.assertIsNone(self.read_format(layout))
        layout = self.add_layout("Missing nullable")
        del self.docs[self.print_format, layout]["css"]
        self.assertIsNone(self.read_format(layout))
        self.shares = [
            note, (self.print_format, "Clinic Layout - Visit", self.actor, 1, 0),
        ]
        self.docs[self.print_format, "Clinic Layout - Visit"] = {
            "doctype": "Print Format", **format_tests.CertificateFormatsTests.native,
            "html": render_format({
                **format_tests.CertificateFormatsTests.config, "title": "Visit",
            }),
            "modified": "2026-12-27 12:00:00.000000",
        }
        self.assertIsNone(self.read_format("Clinic Layout - Visit"))

    def test_read_format_layout_tracks_exact_current_revision_and_native_read_fields(self):
        layout = self.add_layout("Visit", "rev-1")
        self.assertEqual(
            self.read_format(layout),
            {"name": layout, "kind": "layout", "modified": "rev-1"},
        )
        self.docs[self.print_format, layout]["modified"] = "rev-2"
        self.assertEqual(
            self.read_format(layout),
            {"name": layout, "kind": "layout", "modified": "rev-2"},
        )
        for mask in ((self.print_format, "html"), (self.note_type, "clinical_note_type")):
            with self.subTest(mask=mask):
                self.masked.add(mask)
                with self.assertRaises(self.f.PermissionError):
                    self.read_format(layout)
                self.masked.remove(mask)
                self.assertEqual(
                    self.read_format(layout), {"name": layout, "kind": "layout", "modified": "rev-2"},
                )

    def test_doctor_list_returns_mixed_legacy_and_canonical_layout_options_without_snapshot(self):
        legacy = self.add_format("Visit")
        modified = str(format_tests.LAYOUT_REVISION)
        layout = self.add_layout("Visit", modified)
        old_name = "Clinic Layout - Visit"
        self.docs[self.print_format, old_name] = {
            **format_tests.layout_row("Visit", modified=modified), "name": old_name,
        }
        self.shares.append((self.print_format, old_name, self.actor, 1, 0))
        result = self.options()
        self.assertEqual(result["items"], [
            legacy, {"name": layout, "kind": "layout", "modified": modified},
        ])
        self.assertEqual(set(result["items"][1]), {"name", "kind", "modified"})
        self.assertNotIn("SECRET", repr(result))
        self.assertNotIn("format_data", repr(result))
        self.assertNotIn("html", repr(result))
        self.assertIs(result["hasNext"], False)

    def test_doctor_list_layout_requires_publication_share_canonical_enabled_and_readonly(self):
        legacy = self.add_format("Visit")
        modified = str(format_tests.LAYOUT_REVISION)
        layout = self.add_layout("Layout Visit", modified)
        expected = {"name": layout, "kind": "layout", "modified": modified}
        self.assertEqual(self.options()["items"], [legacy, expected])
        original = self.docs[self.print_format, layout].copy()
        for drift in ({"disabled": 1}, {"html": format_tests.INERT_HTML}):
            with self.subTest(drift=drift):
                self.docs[self.print_format, layout].update(drift)
                self.assertEqual(self.options()["items"], [legacy])
                self.docs[self.print_format, layout].clear()
                self.docs[self.print_format, layout].update(original)
        self.docs[self.print_format, layout]["disabled"] = 1
        self.assertEqual(self.options(query="visit")["items"], [legacy])
        self.docs[self.print_format, layout].clear()
        self.docs[self.print_format, layout].update(original)
        saved = self.shares[:]
        self.shares = [row for row in saved if row[0] != "Clinical Note Type"]
        with self.assertRaises(self.f.PermissionError):
            self.options()
        self.shares = [
            row for row in saved
            if not (row[0] == self.print_format and row[1] == layout)
        ]
        self.assertEqual(self.options()["items"], [legacy])
        self.shares = saved
        with patch.dict(self.share_overrides, {(self.print_format, layout, self.actor): {"write": 1}}):
            self.assertEqual(self.options()["items"], [legacy])

    def test_native_equivalent_actor_rows_are_ambiguous_in_both_orders(self):
        from clinic_ui.runtime import doctor_certificates

        name = self.add_layout("Visit")
        modified = str(format_tests.LAYOUT_REVISION)
        for doctype, target in ((self.note_type, self.certificate), (self.print_format, name)):
            duplicate = (doctype, target, self.actor.upper(), 0, 0)
            self.share_overrides[doctype, target, self.actor.upper()] = {"write": 1}
            original = self.shares[:]
            try:
                for rows in ([*original, duplicate], [duplicate, *original]):
                    with self.subTest(doctype=doctype, rows=rows):
                        self.shares = rows
                        if doctype == self.note_type:
                            with self.assertRaises(self.f.PermissionError):
                                self.options()
                        else:
                            self.assertEqual(self.options()["items"], [])
                        for current in (False, True):
                            with self.assertRaises(self.f.PermissionError):
                                doctor_certificates.read_format(self.gateway, self.actor, name, current=current)
                            with self.assertRaises(self.f.PermissionError):
                                doctor_certificates.read_layout(
                                    self.gateway, self.actor, name, modified, current=current,
                                )
            finally:
                self.shares = original

    def test_options_refreshes_warmed_note_type_mask_before_authorization(self):
        self.add_layout("Visit")
        note_mask = (self.note_type, "clinical_note_type")
        self.assertEqual(len(self.options()["items"]), 1)
        self.f.get_meta(self.note_type).get_masked_fields()
        self.masked.add(note_mask)
        with self.assertRaises(self.f.PermissionError):
            self.options()

    def test_actor_row_does_not_authorize_when_another_recipient_has_public_share(self):
        from clinic_ui.runtime import doctor_certificates

        name = self.add_layout("Visit")
        self.assertEqual(len(self.options()["items"]), 1)
        self.shares.append((self.print_format, name, "another@example.test", 1, 1))
        self.assertEqual(self.options()["items"], [])
        for current in (False, True):
            with self.assertRaises(self.f.PermissionError):
                doctor_certificates.read_format(self.gateway, self.actor, name, current=current)

    def test_doctor_list_and_read_layout_fail_closed_without_docshare_metadata(self):
        modified = str(format_tests.LAYOUT_REVISION)
        layout = self.add_layout("Layout Visit", modified)
        original = self.f.get_meta

        def missing_docshare(meta):
            def get_meta(doctype, *, cached=True):
                if doctype == "DocShare":
                    return meta(doctype)
                return original(doctype, cached=cached)
            return get_meta

        def raise_docshare(doctype):
            raise RuntimeError("metadata hidden")

        def no_fields(doctype):
            return SimpleNamespace(fields=None)

        for replacement in (missing_docshare(raise_docshare), missing_docshare(no_fields)):
            self.f.get_meta = replacement
            try:
                with self.assertRaises(self.f.PermissionError):
                    self.options()
                with self.assertRaises(self.f.PermissionError):
                    self.read_layout(layout, modified)
            finally:
                self.f.get_meta = original
        self.f.db.commit.assert_not_called()

    def test_doctor_list_mixed_search_paging_same_title_and_zwj_title(self):
        modified = str(format_tests.LAYOUT_REVISION)
        legacy = [self.add_format(f"Visit {number:02}") for number in range(12)]
        layouts = [self.add_layout(f"Visit {number:02}", modified) for number in range(12)]
        expected = [
            *legacy,
            *({"name": name, "kind": "layout", "modified": modified} for name in layouts),
        ]
        first = self.options(page=1, query="visit")
        self.assertTrue(first["hasNext"])
        self.assertEqual(first["items"], expected[:20])
        second = self.options(page=2, query="visit")
        self.assertEqual(second["items"], expected[20:])
        self.assertIs(second["hasNext"], False)
        third = self.options(page=3, query="visit")
        self.assertEqual((third["items"], third["hasNext"]), ([], False))
        zwj_layout = self.add_layout("Vis\u200dit", modified)
        self.assertEqual(self.options(query="Vis\u200dit")["items"], [
            {"name": zwj_layout, "kind": "layout", "modified": modified},
        ])
        self.assertEqual(self.options(query="Visit")["items"], expected[:20])
        self.assertEqual(self.options(page=2, query="Visit")["items"], expected[20:])
        for query in (" ", "\tVis\u200dit", "Vis\u200dit\x00", "x" * 141):
            with self.subTest(query=query):
                self.assertEqual(
                    self.options(query=query), (422, {"code": "VALIDATION"}),
                )

    def read_layout(self, name, modified=str(format_tests.LAYOUT_REVISION)):
        from clinic_ui.runtime import doctor_certificates

        return doctor_certificates.read_layout(self.gateway, self.actor, name, modified)

    def test_read_layout_returns_only_parsed_canonical_layout_for_current_revision(self):
        from clinic_ui.core.certificate_publication import parse_snapshot
        from clinic_ui.runtime import doctor_certificates

        note = (self.note_type, self.certificate, self.actor, 1, 0)
        modified = str(format_tests.LAYOUT_REVISION)
        layout = self.add_layout("Visit", modified)
        parsed = self.read_layout(layout, modified)
        self.assertEqual(parsed, parse_snapshot(
            self.docs[self.print_format, layout]["html"],
        ))
        self.assertIsInstance(parsed, dict)
        self.assertEqual(self.read_layout(layout, modified), parsed)
        for wrong in ("rev-2", modified + "x"):
            with self.subTest(wrong=wrong), self.assertRaises(doctor_certificates.LayoutConflict):
                self.read_layout(layout, wrong)
        self.docs[self.print_format, layout]["modified"] = "rev-2"
        with self.assertRaises(doctor_certificates.LayoutConflict):
            self.read_layout(layout, modified)
        self.docs[self.print_format, layout]["modified"] = format_tests.LAYOUT_REVISION
        self.docs[self.print_format, layout]["disabled"] = 1
        with self.assertRaises(doctor_certificates.LayoutConflict):
            self.read_layout(layout, modified)
        self.docs[self.print_format, layout]["disabled"] = 0
        self.docs[self.print_format, layout]["html"] = format_tests.INERT_HTML
        with self.assertRaises(doctor_certificates.LayoutConflict):
            self.read_layout(layout, modified)
        self.f.db.sql.assert_not_called()
        self.f.db.commit.assert_not_called()

    def test_read_layout_requires_exact_readonly_named_shares_on_both_targets(self):
        note = (self.note_type, self.certificate, self.actor, 1, 0)
        modified = str(format_tests.LAYOUT_REVISION)
        layout = self.add_layout("Visit", modified)
        exact_format = (self.print_format, layout, self.actor, 1, 0)
        for shares in (
            [],
            [note],
            [exact_format],
            [note, (self.print_format, layout, self.actor, 1, 1)],
            [note, (self.print_format, layout, self.actor, 0, 0)],
            [note, (self.print_format, layout, "other@example.test", 1, 0)],
            [note, (self.print_format, layout, self.actor.upper(), 1, 0)],
            [(self.note_type, self.certificate, self.actor, 1, 1), exact_format],
            [(self.note_type, self.certificate, self.actor, 0, 0), exact_format],
        ):
            self.shares = shares
            with self.subTest(shares=shares), self.assertRaises(self.f.PermissionError):
                self.read_layout(layout, modified)
        self.shares = [note, exact_format]
        with patch.dict(self.share_overrides, {(self.print_format, layout, self.actor): {"write": 1}}):
            with self.assertRaises(self.f.PermissionError):
                self.read_layout(layout, modified)
        self.shares = [note, exact_format]
        self.unreadable.add((self.note_type, self.certificate))
        with self.assertRaises(self.f.PermissionError):
            self.read_layout(layout, modified)
        self.unreadable.clear()
        self.unreadable.add((self.print_format, layout))
        with self.assertRaises(self.f.PermissionError):
            self.read_layout(layout, modified)

    def test_read_layout_rechecks_fresh_permissions_and_field_masks(self):
        layout = self.add_layout("Visit")
        modified = str(format_tests.LAYOUT_REVISION)
        for mask in ((self.print_format, "html"), (self.note_type, "clinical_note_type")):
            with self.subTest(mask=mask):
                self.masked.add(mask)
                with self.assertRaises(self.f.PermissionError):
                    self.read_layout(layout, modified)
                self.masked.remove(mask)
        for bad in ("Clinic Layout - Visit", "Clinic MC Layout - <Visit>", "", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.read_layout(bad, modified)
        with self.assertRaises(ValueError):
            self.read_layout(layout, None)
        with self.assertRaises(ValueError):
            self.read_layout(layout, "")
        with self.assertRaises(ValueError):
            self.read_layout(layout, "x" * 81)

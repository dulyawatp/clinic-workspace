import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

from clinic_ui.runtime.frappe_gateway import Gateway


class Denied(Exception):
    pass


class Missing(Exception):
    pass


class Meta:
    def __init__(self, fields, masked=()):
        self.fields = fields
        self.masked = masked
        self.levels = {}
        self.accessible = [0]

    def get_field(self, name):
        return SimpleNamespace(permlevel=self.levels.get(name, 0), options=self.fields[name]) if name in self.fields else None

    def get_permlevel_access(self, ptype, user=None):
        return self.accessible

    def get_masked_fields(self):
        return None if self.masked is None else [SimpleNamespace(fieldname=name) for name in self.masked]


class Frappe:
    PermissionError = Denied
    DoesNotExistError = Missing

    def __init__(self):
        self.session = SimpleNamespace(user="doctor")
        self.local = SimpleNamespace(site="any-site")
        self.allowed = True
        self.patient_allowed = True
        self.denied_docs = set()
        self.query_denied_docs = set()
        self.note_rows = []
        self.note_read = True
        self.stripped_note_fields = ()
        self.rows = [
            {"name": f"ENC-{n:02}", "patient": "PAT-1", "practitioner": "DR-1",
             "encounter_date": "2026-01-01", "docstatus": 0}
            for n in range(25)
        ]
        self.meta = {
            "Patient Encounter": Meta({"patient": None, "practitioner": None, "encounter_date": None,
                                       "symptoms": "Patient Encounter Symptom",
                                       "diagnosis": "Patient Encounter Diagnosis"}),
            "Patient Encounter Symptom": Meta({"complaint": None}),
            "Patient Encounter Diagnosis": Meta({"diagnosis": None}),
            "Patient": Meta({"patient_name": None}),
            "Clinical Note": Meta({"patient": None, "reference_doc": None, "reference_name": None,
                                   "note": None, "clinical_note_type": "Clinical Note Type"}),
        }
        self.db = SimpleNamespace(get_value=lambda doctype, name, field: "Patient One",
                                  set_value=Mock(), sql=Mock(), commit=Mock(), rollback=Mock())
        self.insert = Mock()
        self.save = Mock()
        self.delete_doc = Mock()
        self.document_writes = []
        self.queries = []

    def get_meta(self, doctype):
        return self.meta[doctype]

    def has_permission(self, doctype, ptype="read", doc=None, user=None):
        if doctype == "Patient":
            return self.patient_allowed
        if doctype == "Clinical Note" and not self.note_read:
            return False
        name = getattr(doc, "name", doc)
        return self.allowed and name not in self.denied_docs

    def get_list(self, doctype, **kwargs):
        self.queries.append((doctype, kwargs))
        if not self.allowed:
            raise Denied()
        if "name" in kwargs["filters"]:
            name = kwargs["filters"]["name"]
            return [] if name in self.query_denied_docs else [{"name": name}]
        if doctype == "Clinical Note":
            rows = sorted((row for row in self.note_rows
                           if all(row.get(k) != v[1] if isinstance(v, list) and v[0] == "!="
                                  else row.get(k) == v for k, v in kwargs["filters"].items())),
                          key=lambda row: row["name"])
            start = kwargs["start"]
            return [{field: row[field] for field in kwargs["fields"]}
                    for row in rows[start:start + kwargs["page_length"]]]
        rows = [row for row in self.rows if row["patient"] == kwargs["filters"]["patient"]
                and row["name"] not in self.query_denied_docs]
        rows.sort(key=lambda row: (row["encounter_date"], row["name"]), reverse=True)
        start = kwargs["start"]
        return [{field: row[field] for field in kwargs["fields"]}
                for row in rows[start:start + kwargs["page_length"]]]

    def get_doc(self, doctype, name):
        if doctype == "Clinical Note":
            row = next((r for r in self.note_rows if r["name"] == name), None)
            if row is None:
                raise Missing()
            doc = SimpleNamespace(doctype=doctype, **row)
            doc.apply_fieldlevel_read_permissions = lambda: [
                setattr(doc, field, None) for field in self.stripped_note_fields
            ]
            return doc
        row = next((r for r in self.rows if r["name"] == name), None)
        if row is None:
            raise Missing()
        save, insert, delete = Mock(), Mock(), Mock()
        self.document_writes.extend((save, insert, delete))
        return SimpleNamespace(**{**row, "clinical_note": "secret"}, symptoms=[SimpleNamespace(complaint="Pain", note="secret")],
                               diagnosis=[SimpleNamespace(diagnosis="D1", note="secret")],
                               save=save, insert=insert, delete=delete,
                               )

    def throw(self, message, exc):
        raise exc(message)


class EncounterReadTests(unittest.TestCase):
    def setUp(self):
        self.frappe = Frappe()
        self.gateway = Gateway(self.frappe)
        self.gateway._site_config = {}

    def test_production_history_uses_creation_bound_patient_reference(self):
        from clinic_ui.core import production_patient_ref

        key = b"k" * 64
        created = datetime(2026, 1, 1)
        ref = production_patient_ref.encode(key, self.gateway.site, "PAT-1", created)
        with patch("clinic_ui.endpoints.production_read.authorize_if_selected", return_value=object()), \
             patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=key), \
             patch("clinic_ui.runtime.production_read_gateway.exact_readable", return_value=True), \
             patch("clinic_ui.runtime.production_read_gateway.patient_creation", return_value=created), \
             patch.object(self.gateway, "native_patient_view", return_value={"patient_name": "Patient One"}):
            page = self.gateway.list_patient_encounters(ref)
            detail = self.gateway.view_patient_encounter("ENC-00")
            self.assertEqual(page["items"][0]["patientId"], ref)
            self.assertEqual(detail["patientId"], ref)
            self.assertNotIn("PAT-1", repr((page, detail)))
            with self.assertRaises(Denied):
                self.gateway.list_patient_encounters("PAT-1")
            with self.assertRaises(Denied):
                self.gateway.list_patient_encounters(ref + "x" * 808)
            with patch("clinic_ui.runtime.production_read_gateway.exact_readable", return_value=False):
                with self.assertRaises(Denied):
                    self.gateway.list_patient_encounters(ref)
                with self.assertRaises(Denied):
                    self.gateway.view_patient_encounter("ENC-00")
            with patch("clinic_ui.runtime.production_read_gateway.patient_creation", return_value=datetime(2026, 1, 2)):
                with self.assertRaises(Denied):
                    self.gateway.list_patient_encounters(ref)

    def test_production_history_checks_patient_query_and_accepts_maximum_reference(self):
        from clinic_ui.core import production_patient_ref

        key = b"k" * 64
        created = datetime(2026, 1, 1)
        patient = "😀" * 140
        for row in self.frappe.rows:
            row["patient"] = patient
        ref = production_patient_ref.encode(key, self.gateway.site, patient, created)
        self.assertEqual(len(ref), 808)
        with patch("clinic_ui.endpoints.production_read.authorize_if_selected", return_value=object()), \
             patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=key), \
             patch("clinic_ui.runtime.production_read_gateway.patient_creation", return_value=created), \
             patch.object(self.gateway, "native_patient_view", return_value={"patient_name": "Patient One"}):
            self.assertEqual(self.gateway.list_patient_encounters(ref)["items"][0]["patientId"], ref)
            self.frappe.query_denied_docs.add(patient)
            with self.assertRaises(Denied):
                self.gateway.list_patient_encounters(ref)
            with self.assertRaises(Denied):
                self.gateway.view_patient_encounter("ENC-00")

    def test_production_history_rejects_unenrolled_role(self):
        from clinic_ui.core import production_enrollment
        from clinic_ui.runtime.production_read_gateway import history_notes, history_photo_appointment
        from .fake_gateway import session_view
        from .test_production_read_adapter import gateway

        configured = gateway()
        self.gateway._site_config = configured._settings
        self.frappe.local.site = configured.site
        self.frappe.get_site_path = lambda *args: "private"
        with patch.object(Gateway, "current_session", new_callable=PropertyMock,
                          return_value=session_view(roles=("Unrelated",))), \
             patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
            with self.assertRaises(Denied):
                self.gateway.list_patient_encounters("PAT-1")
            with self.assertRaises(Denied):
                self.gateway.view_patient_encounter("ENC-00")
            with self.assertRaises(Denied):
                history_photo_appointment(self.gateway, "ENC-00", "cpr1_invalid")
            with self.assertRaises(Denied):
                history_notes(self.gateway, "ENC-00", "cpr1_invalid", 0)

    def test_production_history_notes_bind_exact_rows_and_paginate_without_native_ids(self):
        from clinic_ui.runtime.production_read_gateway import history_notes

        ref, _ = self._note_history_refs()
        self.frappe.note_rows = [self._note_row(f"PAT-1-NOTE-{n:02}", note=f"<p>Note {n}</p>",
                                               clinical_note_type=(None, "", "Progress Note")[n % 3])
                                 for n in reversed(range(11))]
        self.frappe.note_rows.extend([
            self._note_row("CERTIFICATE", clinical_note_type="Medical Certificate"),
            self._note_row("OTHER-PATIENT", patient="PAT-2"),
            self._note_row("OTHER-ENCOUNTER", reference_name="ENC-01"),
            self._note_row("OTHER-DOCTYPE", reference_doc="Patient Appointment"),
        ])
        page = history_notes(self.gateway, "ENC-00", ref, 0)
        self.assertEqual(set(page), {"items", "nextOffset"})
        self.assertEqual([note["text"] for note in page["items"]], [f"<p>Note {n}</p>" for n in range(10)])
        self.assertEqual(page["nextOffset"], 10)
        self.assertTrue(all(set(note) == {"id", "text"} for note in page["items"]))
        self.assertNotIn("PAT-1", repr(page))
        self.assertEqual(len({note["id"] for note in page["items"]}), 10)
        next_page = history_notes(self.gateway, "ENC-00", ref, "10")
        self.assertEqual([note["text"] for note in next_page["items"]], ["<p>Note 10</p>"])
        self.assertNotIn(next_page["items"][0]["id"], {note["id"] for note in page["items"]})
        self.assertIsNone(next_page["nextOffset"])
        self.assertEqual(history_notes(self.gateway, "ENC-00", ref, 0), page)

    def test_production_history_notes_reject_unrelated_stale_and_unreadable_bindings(self):
        from clinic_ui.runtime.production_read_gateway import history_notes

        ref, other_ref = self._note_history_refs()
        for candidate, encounter, offset in (
            (other_ref, "ENC-00", 0), ("PAT-1", "ENC-00", 0), (ref + "x", "ENC-00", 0),
            (ref, "missing", 0), (ref, "ENC-00", 1000001), (ref, "ENC-00", True),
            (ref, "ENC-00", -1), (ref, "ENC-00", "0.1"),
        ):
            with self.subTest(candidate=candidate, encounter=encounter, offset=offset), self.assertRaisesRegex(Denied, "^Not permitted$"):
                history_notes(self.gateway, encounter, candidate, offset)
        self.frappe.denied_docs.add("ENC-00")
        with self.assertRaises(Denied):
            history_notes(self.gateway, "ENC-00", ref, 0)
        self.assertFalse(any(doctype == "Clinical Note" for doctype, _ in self.frappe.queries))

    def test_production_history_notes_distinguish_empty_from_denied_and_masked(self):
        from clinic_ui.runtime.production_read_gateway import history_notes

        ref, _ = self._note_history_refs()
        self.assertEqual(history_notes(self.gateway, "ENC-00", ref, 0), {"items": [], "nextOffset": None})
        self.frappe.note_read = False
        with self.assertRaises(Denied):
            history_notes(self.gateway, "ENC-00", ref, 0)
        self.frappe.note_read = True
        self.frappe.note_rows = [self._note_row("NOTE-1")]
        with patch.object(self.frappe, "denied_docs", {"NOTE-1"}):
            with self.assertRaises(Denied):
                history_notes(self.gateway, "ENC-00", ref, 0)
        meta = self.frappe.meta["Clinical Note"]
        with patch.object(meta, "masked", ("note",)):
            with self.assertRaises(Denied):
                history_notes(self.gateway, "ENC-00", ref, 0)
        with patch.object(meta, "levels", {"note": 1}):
            with self.assertRaises(Denied):
                history_notes(self.gateway, "ENC-00", ref, 0)
        with patch.object(self.frappe, "stripped_note_fields", ("note",)):
            with self.assertRaises(Denied):
                history_notes(self.gateway, "ENC-00", ref, 0)
        self.frappe.note_rows[0]["note"] = "XXXXXXXX"
        with self.assertRaises(Denied):
            history_notes(self.gateway, "ENC-00", ref, 0)

    def test_production_history_notes_recheck_each_document_against_the_listing(self):
        from clinic_ui.runtime.production_read_gateway import history_notes

        ref, _ = self._note_history_refs()
        self.frappe.note_rows = [self._note_row(f"NOTE-{n:02}") for n in range(11)]
        get_doc = self.frappe.get_doc

        for field, mismatch in (("name", "OTHER"), ("patient", "PAT-2"),
                                ("clinical_note_type", "Medical Certificate"),
                                ("clinical_note_type", "XXXXXXXX"),
                                ("reference_doc", "Patient Appointment"), ("reference_name", "ENC-01")):
            def raced_doc(doctype, name):
                doc = get_doc(doctype, name)
                if name == "NOTE-10":
                    setattr(doc, field, mismatch)
                return doc

            stripped = (field,) if field == "clinical_note_type" else ()
            with self.subTest(field=field, mismatch=mismatch), \
                    patch.object(self.frappe, "get_doc", side_effect=raced_doc), \
                    patch.object(self.frappe, "stripped_note_fields", stripped):
                with self.assertRaises(Denied):
                    history_notes(self.gateway, "ENC-00", ref, 0)

    def test_production_history_needs_readable_type_before_listing(self):
        from clinic_ui.runtime.production_read_gateway import history_notes

        ref, _ = self._note_history_refs()
        self.frappe.note_rows = [self._note_row("NOTE-01")]
        for meta in (
            Meta({field: None for field in ("patient", "reference_doc", "reference_name", "note")}),
            Meta(self.frappe.meta["Clinical Note"].fields, masked=("clinical_note_type",)),
        ):
            with self.subTest(fields=meta.fields, masked=meta.masked), \
                    patch.dict(self.frappe.meta, {"Clinical Note": meta}):
                self.frappe.queries.clear()
                with self.assertRaises(Denied):
                    history_notes(self.gateway, "ENC-00", ref, 0)
                self.assertNotIn("Clinical Note", [doctype for doctype, _ in self.frappe.queries])

    def test_production_history_denies_missing_type_value_but_hides_certificate_only_page(self):
        from clinic_ui.runtime.production_read_gateway import history_notes

        ref, _ = self._note_history_refs()
        self.frappe.note_rows = [self._note_row("CERT", clinical_note_type="Medical Certificate")]
        self.assertEqual(history_notes(self.gateway, "ENC-00", ref, 0),
                         {"items": [], "nextOffset": None})
        self.frappe.note_rows = [self._note_row("MISSING")]
        del self.frappe.note_rows[0]["clinical_note_type"]
        with self.assertRaises(Denied):
            history_notes(self.gateway, "ENC-00", ref, 0)

    def _note_history_refs(self):
        from clinic_ui.core import production_patient_ref

        key = b"k" * 64
        created = datetime(2026, 1, 1)
        for target, value in (
            ("clinic_ui.endpoints.production_read.authorize_if_selected", object()),
            ("clinic_ui.endpoints.production_read.patient_ref_key", key),
            ("clinic_ui.runtime.production_read_gateway.patient_creation", created),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(self.gateway, "native_patient_view", return_value={"patient_name": "Patient One"})
        patcher.start()
        self.addCleanup(patcher.stop)
        return tuple(production_patient_ref.encode(key, self.gateway.site, patient, created)
                     for patient in ("PAT-1", "PAT-2"))

    def _note_row(self, name, **overrides):
        return {"name": name, "patient": "PAT-1", "reference_doc": "Patient Encounter",
                "reference_name": "ENC-00", "note": "<p>Note</p>", "clinical_note_type": None, **overrides}

    def test_production_history_photo_binding_is_exact_and_authorized(self):
        from clinic_ui.core import production_patient_ref
        from clinic_ui.runtime import production_read_gateway

        key = b"k" * 64
        created = datetime(2026, 1, 1)
        ref = production_patient_ref.encode(key, self.gateway.site, "PAT-1", created)
        self.frappe.rows[0]["appointment"] = "APT-1"
        self.frappe.meta["Patient Encounter"].fields["appointment"] = None
        self.frappe.meta["Patient Appointment"] = Meta({"patient": None})
        with patch("clinic_ui.endpoints.production_read.authorize_if_selected", return_value=object()), \
             patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=key), \
             patch.object(production_read_gateway, "patient_creation", return_value=created), \
             patch.object(self.gateway, "native_patient_view", return_value={"patient_name": "Patient One"}), \
             patch.object(self.gateway, "native_appointment_view", return_value={"patient": "PAT-1"}):
            self.assertEqual(production_read_gateway.history_photo_appointment(
                self.gateway, "ENC-00", ref), {"appointment": "APT-1"})
            with self.assertRaises(Denied):
                production_read_gateway.history_photo_appointment(self.gateway, "ENC-00", "PAT-1")
            with patch.object(self.gateway, "native_appointment_view", return_value={"patient": "PAT-OTHER"}):
                with self.assertRaises(Denied):
                    production_read_gateway.history_photo_appointment(self.gateway, "ENC-00", ref)
            for name in ("PAT-1", "ENC-00", "APT-1"):
                self.frappe.query_denied_docs.add(name)
                with self.assertRaises(Denied):
                    production_read_gateway.history_photo_appointment(self.gateway, "ENC-00", ref)
                self.frappe.query_denied_docs.remove(name)
            self.frappe.denied_docs.add("ENC-00")
            with self.assertRaises(Denied):
                production_read_gateway.history_photo_appointment(self.gateway, "ENC-00", ref)
            self.frappe.denied_docs.clear()
            self.frappe.meta["Patient Encounter"].masked = None
            with self.assertRaises(Denied):
                production_read_gateway.history_photo_appointment(self.gateway, "ENC-00", ref)
            self.frappe.meta["Patient Encounter"].masked = ("appointment",)
            with self.assertRaises(Denied):
                production_read_gateway.history_photo_appointment(self.gateway, "ENC-00", ref)

    def test_native_patient_without_pilot_configuration_and_bounded_pagination(self):
        result = self.gateway.list_patient_encounters("PAT-1", 0)
        self.assertEqual(len(result["items"]), 20)
        self.assertEqual(result["nextOffset"], 20)
        self.assertEqual(result["items"][0], {
            "id": "ENC-24", "patientId": "PAT-1", "patientName": "Patient One",
            "practitioner": "DR-1", "encounterDate": "2026-01-01", "docstatus": 0,
        })
        self.assertEqual(self.frappe.queries[0][1]["page_length"], 21)
        self.assertEqual(self.frappe.queries[0][1]["order_by"], "encounter_date desc, name desc")
        self.assertEqual(self.gateway.list_patient_encounters("PAT-1", 20)["nextOffset"], None)

    def test_patient_denial_and_reserved_alias_never_fall_back(self):
        self.frappe.patient_allowed = False
        with self.assertRaises(Denied):
            self.gateway.list_patient_encounters("PAT-1", 0)
        self.frappe.patient_allowed = True
        with patch.object(self.gateway, "_resolve_encounter_alias", side_effect=Denied) as resolve:
            with self.assertRaises(Denied):
                self.gateway.list_patient_encounters("wpa1_invalid", 0)
            resolve.assert_not_called()
            valid_alias = "wpa1_" + "a" * 32 + "_" + "b" * 16 + "_" + "c" * 16
            with self.assertRaises(Denied):
                self.gateway.list_patient_encounters(valid_alias, 0)
            resolve.assert_called_once_with(valid_alias)
        self.assertEqual(self.frappe.queries, [])

    def test_configured_alias_resolves_before_patient_check_without_fallback(self):
        self.gateway._site_config = {
            "clinic_ui_synthetic_patients": [
                {"workspace_patient_id": "PAT-ALIAS", "native_patient_id": "PAT-1"}
            ]
        }
        with patch.object(self.gateway, "_resolve_encounter_alias", return_value="PAT-1") as resolve:
            result = self.gateway.list_patient_encounters("PAT-ALIAS", 0)
            self.assertEqual(result["items"][0]["patientId"], "PAT-1")
            resolve.assert_called_once_with("PAT-ALIAS")
        with patch.object(self.gateway, "_resolve_encounter_alias", side_effect=Denied):
            with self.assertRaises(Denied):
                self.gateway.list_patient_encounters("PAT-ALIAS", 0)

    def test_unrelated_patient_has_no_rows(self):
        result = self.gateway.list_patient_encounters("PAT-OTHER", 0)
        self.assertEqual(result, {"items": [], "nextOffset": None})

    def test_unreadable_display_fields_deny_instead_of_exposing_values(self):
        self.frappe.meta["Patient Encounter"].masked = ("practitioner",)
        with self.assertRaises(Denied):
            self.gateway.list_patient_encounters("PAT-1", 0)
        with self.assertRaises(Denied):
            self.gateway.view_patient_encounter("ENC-00")
        self.assertEqual(self.frappe.queries, [])

    def test_detail_checks_both_documents_and_projects_only_supported_fields(self):
        result = self.gateway.view_patient_encounter("ENC-00")
        self.assertEqual(result["symptoms"], ["Pain"])
        self.assertEqual(result["diagnoses"], ["D1"])
        self.assertNotIn("clinical_note", result)
        self.assertNotIn("note", str(result))
        self.frappe.patient_allowed = False
        with self.assertRaises(Denied):
            self.gateway.view_patient_encounter("ENC-00")
        self.frappe.patient_allowed = True
        self.frappe.allowed = False
        with self.assertRaises(Denied):
            self.gateway.view_patient_encounter("ENC-00")

    def test_unavailable_child_fields_are_null_and_empty_is_empty(self):
        self.frappe.meta["Patient Encounter Symptom"].masked = ("complaint",)
        self.assertIsNone(self.gateway.view_patient_encounter("ENC-00")["symptoms"])
        self.frappe.meta["Patient Encounter Symptom"].masked = ()
        original = self.frappe.get_doc
        def empty(doctype, name):
            doc = original(doctype, name)
            doc.symptoms = []
            return doc
        self.frappe.get_doc = empty
        self.assertEqual(self.gateway.view_patient_encounter("ENC-00")["symptoms"], [])

    def test_invalid_identifiers_and_offsets_are_rejected(self):
        for patient in ("", " ", "\n", None):
            with self.subTest(patient=patient), self.assertRaises(Denied):
                self.gateway.list_patient_encounters(patient, 0)
        for offset in (-1, "x", 1.5, True, "9" * 5000, "١"):
            with self.subTest(offset=offset), self.assertRaises(Denied):
                self.gateway.list_patient_encounters("PAT-1", offset)
        for encounter in ("", "\n", None):
            with self.subTest(encounter=encounter), self.assertRaises(Denied):
                self.gateway.view_patient_encounter(encounter)

    def test_offset_boundary_never_returns_an_unusable_continuation(self):
        with patch.object(self.frappe, "get_list", return_value=self.frappe.rows[:21]):
            self.assertEqual(self.gateway.list_patient_encounters("PAT-1", 1000000)["nextOffset"], None)
            self.assertEqual(self.gateway.list_patient_encounters("PAT-1", 999980)["nextOffset"], 1000000)
            self.assertEqual(self.gateway.list_patient_encounters("PAT-1", 999999)["nextOffset"], None)

    def test_document_permissions_order_projection_and_no_writes(self):
        self.frappe.rows[0]["clinical_note"] = "secret"
        self.frappe.rows[1]["encounter_date"] = "2027-01-01"
        self.frappe.denied_docs.add("ENC-24")
        result = self.gateway.list_patient_encounters("PAT-1", 0)
        ids = [item["id"] for item in result["items"]]
        self.assertEqual(ids[:3], ["ENC-01", "ENC-23", "ENC-22"])
        self.assertNotIn("ENC-24", ids)
        self.assertNotIn("secret", str(result))
        self.assertEqual(self.frappe.queries[0][1]["fields"],
                         ["name", "patient", "practitioner", "encounter_date", "docstatus"])
        with self.assertRaises(Denied):
            self.gateway.view_patient_encounter("ENC-24")
        self.gateway.view_patient_encounter("ENC-00")
        for call in (self.frappe.insert, self.frappe.save, self.frappe.delete_doc,
                     self.frappe.db.set_value, self.frappe.db.sql,
                     self.frappe.db.commit, self.frappe.db.rollback,
                     *self.frappe.document_writes):
            call.assert_not_called()

    def test_document_denial_does_not_leak_and_sparse_page_continues(self):
        self.frappe.denied_docs = {f"ENC-{n:02}" for n in range(5, 25)}
        first = self.gateway.list_patient_encounters("PAT-1", 0)
        self.assertEqual(first, {"items": [], "nextOffset": 20})
        second = self.gateway.list_patient_encounters("PAT-1", first["nextOffset"])
        self.assertEqual([item["id"] for item in second["items"]],
                         ["ENC-04", "ENC-03", "ENC-02", "ENC-01", "ENC-00"])
        self.assertIsNone(second["nextOffset"])

    def test_candidate_missing_or_denied_is_skipped_unexpected_error_propagates(self):
        original = self.frappe.get_doc
        def load(doctype, name):
            if name == "ENC-24":
                raise Missing()
            if name == "ENC-23":
                raise Denied()
            return original(doctype, name)
        with patch.object(self.frappe, "get_doc", side_effect=load):
            result = self.gateway.list_patient_encounters("PAT-1", 0)
        self.assertEqual(result["items"][0]["id"], "ENC-22")
        self.assertEqual(result["nextOffset"], 20)
        with patch.object(self.frappe, "get_doc", side_effect=RuntimeError("unexpected")):
            with self.assertRaisesRegex(RuntimeError, "unexpected"):
                self.gateway.list_patient_encounters("PAT-1", 0)

    def test_query_filter_and_document_hook_are_independent(self):
        self.frappe.query_denied_docs.add("ENC-24")
        original = self.frappe.has_permission
        def check(doctype, ptype="read", doc=None, user=None):
            if getattr(doc, "name", None) == "ENC-23":
                raise Denied()
            return original(doctype, ptype=ptype, doc=doc, user=user)
        with patch.object(self.frappe, "has_permission", side_effect=check):
            result = self.gateway.list_patient_encounters("PAT-1", 0)
        self.assertEqual(result["items"][0]["id"], "ENC-22")
        self.assertNotIn("ENC-23", str(result))
        self.assertNotIn("ENC-24", str(result))
        def broken(doctype, ptype="read", doc=None, user=None):
            if getattr(doc, "name", None) == "ENC-23":
                raise RuntimeError("hook failed")
            return original(doctype, ptype=ptype, doc=doc, user=user)
        with patch.object(self.frappe, "has_permission", side_effect=broken):
            with self.assertRaisesRegex(RuntimeError, "hook failed"):
                self.gateway.list_patient_encounters("PAT-1", 0)

    def test_actual_document_patient_and_fields_override_candidate(self):
        original = self.frappe.get_doc
        def load(doctype, name):
            doc = original(doctype, name)
            if name == "ENC-24":
                doc.patient = "PAT-OTHER"
            if name == "ENC-23":
                doc.practitioner = "ACTUAL-DOCTOR"
            return doc
        with patch.object(self.frappe, "get_doc", side_effect=load):
            result = self.gateway.list_patient_encounters("PAT-1", 0)
        self.assertEqual(result["items"][0]["id"], "ENC-23")
        self.assertEqual(result["items"][0]["practitioner"], "ACTUAL-DOCTOR")
        self.assertNotIn("ENC-24", str(result))

    def test_order_is_stable_across_pages_with_equal_dates(self):
        first = self.gateway.list_patient_encounters("PAT-1", 0)
        second = self.gateway.list_patient_encounters("PAT-1", first["nextOffset"])
        ids = [item["id"] for item in first["items"] + second["items"]]
        self.assertEqual(ids, [f"ENC-{n:02}" for n in reversed(range(25))])
        self.assertIsNone(second["nextOffset"])

    def test_missing_and_denied_detail_are_distinct(self):
        with self.assertRaises(Missing):
            self.gateway.view_patient_encounter("missing")
        self.frappe.denied_docs.add("ENC-00")
        with self.assertRaises(Denied):
            self.gateway.view_patient_encounter("ENC-00")

    def test_child_sections_fail_closed_on_restricted_masked_or_unknown_metadata(self):
        parent = self.frappe.meta["Patient Encounter"]
        child = self.frappe.meta["Patient Encounter Symptom"]
        for target, attr, value in (
            (parent, "masked", ("symptoms",)),
            (parent, "levels", {"symptoms": 1}),
            (child, "masked", ("complaint",)),
            (child, "levels", {"complaint": 1}),
            (parent, "masked", None),
            (child, "masked", None),
            (child, "fields", {}),
        ):
            with self.subTest(target=target, attr=attr, value=value):
                original = getattr(target, attr)
                setattr(target, attr, value)
                self.assertIsNone(self.gateway.view_patient_encounter("ENC-00")["symptoms"])
                setattr(target, attr, original)
        with patch.object(parent, "get_masked_fields", return_value=[SimpleNamespace()]):
            self.assertIsNone(self.gateway.view_patient_encounter("ENC-00")["symptoms"])
        diagnosis = self.frappe.meta["Patient Encounter Diagnosis"]
        diagnosis.levels = {"diagnosis": 1}
        self.assertIsNone(self.gateway.view_patient_encounter("ENC-00")["diagnoses"])
        diagnosis.levels = {}
        diagnosis.masked = ("diagnosis",)
        self.assertIsNone(self.gateway.view_patient_encounter("ENC-00")["diagnoses"])
        diagnosis.masked = ()
        with patch.object(diagnosis, "get_masked_fields", side_effect=RuntimeError):
            self.assertIsNone(self.gateway.view_patient_encounter("ENC-00")["diagnoses"])
        parent.fields["diagnosis"] = "Wrong Child"
        self.assertIsNone(self.gateway.view_patient_encounter("ENC-00")["diagnoses"])

    def test_malformed_child_mask_fieldnames_fail_closed(self):
        child = self.frappe.meta["Patient Encounter Symptom"]
        for entry in (SimpleNamespace(), SimpleNamespace(fieldname=None),
                      SimpleNamespace(fieldname=""), SimpleNamespace(fieldname=7)):
            with self.subTest(entry=entry), patch.object(
                child, "get_masked_fields", return_value=[entry]
            ):
                self.assertIsNone(self.gateway.view_patient_encounter("ENC-00")["symptoms"])

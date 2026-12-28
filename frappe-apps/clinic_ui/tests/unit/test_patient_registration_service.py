import base64
import unittest
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace

from clinic_ui.core import production_patient_ref
from clinic_ui.core.patient_registration_ack import issue_duplicate_ack
from clinic_ui.core.patient_write import operation_digest, validate_registration_create
from clinic_ui.endpoints.patient_registration_gate import OrdinaryRegistrationBinding
from clinic_ui.runtime import patient_registration_service as service
from clinic_ui.runtime.patient_registration_dispatch import UnsafeRegistrationTransaction
from clinic_ui.runtime.patient_registration_service import (
    RegistrationContext,
    register_patient,
    registration_status,
)
from clinic_ui.runtime.patient_registration_store import RegistrationOperation, RegistrationReceipt


class Cursor:
    def __init__(self, port):
        self.port = port
        self.rows = ()

    def execute(self, sql, values):
        self.port.events.append(("duplicate_sql", sql, values))

    def fetchall(self):
        return self.rows

    def close(self):
        pass


class Query:
    def __init__(self, criteria):
        self.criteria = criteria

    def walk(self):
        return "SELECT safe", tuple(value for _field, _op, value in self.criteria)


class FakeFrappe:
    def __init__(self, port):
        self.port = port
        self.session = SimpleNamespace(user=port.actor)
        self.permissions = SimpleNamespace(
            get_role_permissions=lambda meta, user, is_owner: {
                "read": True, "create": True, "if_owner": {},
            },
            get_user_permissions=lambda user: {},
            get_allowed_docs_for_doctype=lambda entries, doctype: [],
        )
        def get_value(doctype, filters, fields, **kwargs):
            assert doctype == "Patient" and fields == ["name", "creation"]
            assert kwargs == {"as_dict": True, "cache": False, "order_by": None}
            return {"name": filters["name"], "creation": port.creation}

        self.db = SimpleNamespace(
            db_type="mariadb",
            exists=lambda *args: False,
            _conn=SimpleNamespace(cursor=lambda: port.cursor),
            get_value=get_value,
        )
        self.qb = SimpleNamespace()
        self.conf = SimpleNamespace(db_type="mariadb")

    def get_meta(self, doctype):
        return SimpleNamespace(
            get_field=lambda field: SimpleNamespace(fieldname=field, permlevel=0),
            get_permlevel_access=lambda ptype, user: [0],
            get_masked_fields=lambda: [],
        )

    def get_hooks(self, hook, default=None):
        return {}

    def has_permission(self, doctype, ptype, user, doc=None):
        self.port.events.append(("native_permission", ptype, doc))
        return True

    def get_list(self, doctype, *, filters, fields, limit=20, run=True,
                 ignore_permissions=False, order_by=None, limit_page_length=None):
        if run is False:
            field = next(iter(filters))
            self.cursor_rows = self.port.rows_by_field.get(field, ())
            self.port.cursor.rows = self.cursor_rows
            return Query(((field, *filters[field]),))
        name = filters.get("name")
        return [{"name": name}] if name == self.port.native_id else []


class FakeGateway:
    def __init__(self, port):
        self.port = port
        self.site = port.site
        self.frappe = FakeFrappe(port)
        self.native_patient_can_create = lambda: True
        self.native_patient_can_read = lambda name: True
        self.native_gender_exists = lambda sex: port.gender_exists
        self.native_patient_view = lambda name: {"name": name}
        key = b"r" * 64
        self.reference_key = key
        self.encoded_reference_key = base64.urlsafe_b64encode(key).rstrip(b"=").decode("ascii")

    def setting(self, name):
        if name == "clinic_ui_production_patient_ref_key":
            return self.encoded_reference_key
        return None


class FakeStore:
    def __init__(self, port):
        self.port = port
        self.receipt = None

    def read_receipt(self, bound):
        self.port.events.append(("read_receipt", bound.digest))
        return self.receipt

    def read_status_receipt(self, *, site, actor, operation_key):
        self.port.events.append(("read_status", site, actor, operation_key))
        return self.receipt

    def claim_pending(self, bound):
        if not self.port.in_parent_claim:
            raise AssertionError("claim bypassed NativePatientRegistrationPort")
        self.port.events.append(("store_claim", bound.digest))
        return self.port.claim_result

    def lock_pending(self, bound):
        if not self.port.in_parent_lock:
            raise AssertionError("lock bypassed NativePatientRegistrationPort")
        self.port.events.append(("store_lock", bound.digest))
        return True


class FakePort:
    def __init__(self):
        self.site = "clinic.example.test"
        self.actor = "reception@example.test"
        self.session = "sid-bound-session"
        self.native_id = "PAT-0001"
        self.creation = datetime(2026, 12, 4, 10, 11, 12, 123456)
        self.modified = datetime(2026, 12, 4, 10, 11, 13, 123456)
        self.events = []
        self.rows_by_field = {"mobile": (), "email": ()}
        self.cursor = Cursor(self)
        self.store = FakeStore(self)
        self.gateway = FakeGateway(self)
        self.claim_result = True
        self.in_parent_claim = False
        self.in_parent_lock = False
        self.after_claim = None
        self.key_state = "new"
        self.lookup_error = None
        self.gender_exists = True
        self.after_settings = None
        self.context = RegistrationContext(
            site=self.site,
            actor=self.actor,
            session_identity=self.session,
            operation_secret=b"o" * 32,
            clinic_authorized=True,
            csrf_authorized=True,
            settings_allowed=True,
            owner_only=False,
        )

    def preflight_registration(self):
        self.events.append(("preflight",))
        return self.context

    def preflight_status(self):
        self.events.append(("preflight_status",))
        return self.context

    def session_identity(self):
        return self.session

    def claim_pending(self, bound):
        self.events.append(("port_claim", bound.digest))
        self.in_parent_claim = True
        try:
            return self.store.claim_pending(bound)
        finally:
            self.in_parent_claim = False

    def lock_pending(self, bound):
        self.events.append(("port_lock", bound.digest))
        self.in_parent_lock = True
        try:
            return self.store.lock_pending(bound)
        finally:
            self.in_parent_lock = False

    def lookup_key(self, bound):
        self.events.append(("lookup_key", bound.digest))
        if self.lookup_error is not None:
            raise self.lookup_error
        return self.key_state

    def commit_claim(self, bound):
        self.events.append(("commit_claim", bound.digest))
        if self.after_claim is not None:
            self.after_claim()
        return True

    def reauthorize(self, bound, context):
        self.events.append(("reauthorize", bound.digest))
        return True

    def recheck_settings(self, bound, context):
        self.events.append(("recheck_settings", bound.digest))
        if self.after_settings is not None:
            self.after_settings()
        return True

    def stage_write_and_receipt(self, bound, payload, context):
        self.events.append(("stage", bound.digest, payload["fields"]["mobile"]))
        self.store.receipt = RegistrationReceipt(
            self.native_id, self.creation, self.modified
        )
        return True

    def commit_write(self, bound):
        self.events.append(("commit_write", bound.digest))
        return True

    def rollback(self, bound):
        self.events.append(("rollback", bound.digest))
        return True

    def authorize_status(self, context, operation_key):
        self.events.append(("authorize_status", operation_key))
        return True


class PatientRegistrationServiceTests(unittest.TestCase):
    def setUp(self):
        self.port = FakePort()
        self.body = {
            "operation_key": "op-0123456789abcdef0123456789abcdef",
            "first_name": "Jane",
            "sex": "Female",
            "mobile": "081-234-5678",
            "email": "jane@example.test",
        }

    def ordinary_generation_review(self, **kwargs):
        context = self.port.context
        payload, bound = service._validated_payload(self.body, context)
        return service._ordinary_duplicate_evidence(self.port, context, payload, bound, **kwargs)

    def set_ordinary_generation_rows(self, *generations):
        name = self.port.native_id
        self.port.rows_by_field["mobile"] = (
            (name, "Jane Doe", "0812345678", self.port.creation),
        )
        self.port.rows_by_field["email"] = (
            (name, "Jane Doe", "jane@example.test", self.port.creation),
        )
        exact = iter(generations)

        def exact_lookup(doctype, filters, fields, *, as_dict, cache, order_by):
            if (doctype, filters, fields, as_dict, cache, order_by) != (
                "Patient", {"name": name}, ["name", "creation"], True, False, None,
            ):
                raise AssertionError("ordinary generation lookup was not exact")
            return {"name": name, "creation": next(exact)}

        self.port.gateway.frappe.db.get_value = exact_lookup

    def test_ordinary_generation_service_seals_captured_generation_with_masked_evidence(self):
        self.set_ordinary_generation_rows(*([self.port.creation] * 3))
        response = self.ordinary_generation_review()
        self.assertEqual(set(response), {"status", "candidates", "acknowledgement"})
        self.assertEqual(response["status"], "review")
        self.assertRegex(response["acknowledgement"], r"^[0-9a-f]{64}$")
        candidate, = response["candidates"]
        reference = candidate["workspace_patient_id"]
        self.assertEqual(candidate, {
            "workspace_patient_id": reference, "masked_mobile": "••••5678", "reason": "both",
        })
        self.assertEqual(
            production_patient_ref.decode(self.port.gateway.reference_key, self.port.site, reference),
            (self.port.native_id, self.port.creation),
        )
        for raw in ("Jane Doe", "0812345678", "jane@example.test", self.port.native_id,
                    self.port.creation.isoformat()):
            self.assertNotIn(raw, repr(response))

    def test_ordinary_generation_service_refuses_profile_denial_despite_document_read(self):
        creation = self.port.creation
        self.set_ordinary_generation_rows(creation, creation, creation)
        self.port.gateway.native_patient_view = (
            lambda name: None if name == self.port.native_id else {"name": name}
        )
        self.assertIsNone(self.ordinary_generation_review())
        self.assertIn(("native_permission", "read", self.port.native_id), self.port.events)

    def test_ordinary_generation_service_refuses_replacement_between_scan_and_seal(self):
        creation = self.port.creation
        self.set_ordinary_generation_rows(creation, creation, creation.replace(microsecond=123457))
        self.assertIsNone(self.ordinary_generation_review())

    def test_ordinary_generation_service_validates_only_fresh_v2_evidence(self):
        creation = self.port.creation
        self.set_ordinary_generation_rows(creation, creation, creation)
        token = self.ordinary_generation_review()["acknowledgement"]
        self.set_ordinary_generation_rows(creation, creation)
        self.assertIs(self.ordinary_generation_review(acknowledgement=token), True)
        context = self.port.context
        _, bound = service._validated_payload(self.body, context)
        legacy = issue_duplicate_ack(
            context.operation_secret, context.site, context.actor, bound.digest,
            [{"patient_id": self.port.native_id, "reason": "both"}],
        )
        self.set_ordinary_generation_rows(creation, creation)
        self.assertIs(self.ordinary_generation_review(acknowledgement=legacy), False)
        self.port.creation = creation.replace(microsecond=123457)
        self.set_ordinary_generation_rows(self.port.creation, self.port.creation)
        self.assertIs(self.ordinary_generation_review(acknowledgement=token), False)

    def test_no_duplicate_create_runs_one_dispatch_and_returns_readback_only(self):
        result = register_patient(self.port, self.body)
        self.assertEqual(result["status"], "committed")
        self.assertEqual(result["native_patient_id"], self.port.native_id)
        self.assertTrue(result["workspace_patient_id"].startswith("cpr1_"))
        events = [event[0] for event in self.port.events]
        self.assertLess(events.index("duplicate_sql"), events.index("port_claim"))
        self.assertLess(events.index("commit_write"), events.index("read_receipt", events.index("commit_write")))
        self.assertEqual(events.count("port_claim"), 1)
        self.assertEqual(events.count("store_claim"), 1)
        self.assertEqual(events.count("port_lock"), 1)
        self.assertEqual(events.count("store_lock"), 1)
        self.assertLess(events.index("port_claim"), events.index("store_claim"))
        self.assertLess(events.index("store_claim"), events.index("commit_claim"))
        self.assertLess(events.index("commit_claim"), events.index("port_lock"))
        self.assertLess(events.index("port_lock"), events.index("store_lock"))
        self.assertEqual(events.count("stage"), 1)
        self.assertEqual(events.count("commit_write"), 1)

    def test_duplicate_review_emits_only_sealed_masked_candidates_and_ack(self):
        self.port.rows_by_field["mobile"] = (
            (self.port.native_id, "Jane Doe", "0812345678"),
        )
        result = register_patient(self.port, self.body)
        self.assertEqual(result["status"], "review")
        self.assertEqual(len(result["candidates"]), 1)
        candidate = result["candidates"][0]
        self.assertIn("workspace_patient_id", candidate)
        self.assertNotIn("patient_id", candidate)
        self.assertNotIn(self.port.native_id, repr(result))
        self.assertNotIn(self.body["email"], repr(result))
        self.assertNotIn("0812345678", repr(result))
        self.assertNotIn("Jane Doe", repr(result))
        self.assertEqual(result["acknowledgement"], result["acknowledgement"].lower())
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

    def test_acknowledgement_with_empty_fresh_set_is_rejected_without_claim(self):
        result = register_patient(self.port, self.body, duplicate_ack="a" * 64)
        self.assertEqual(result, {"status": "rejected", "code": "unavailable"})
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

    def test_valid_ack_requeries_inside_dispatch_before_staging(self):
        self.port.rows_by_field["mobile"] = (
            (self.port.native_id, "Jane Doe", "0812345678"),
        )
        first = register_patient(self.port, self.body)
        self.port.events.clear()
        second = register_patient(
            self.port, self.body, duplicate_ack=first["acknowledgement"]
        )
        self.assertEqual(second["status"], "committed")
        self.assertEqual(
            sum(event[0] == "duplicate_sql" for event in self.port.events), 4
        )
        self.assertLess(
            [event[0] for event in self.port.events].index("duplicate_sql"),
            [event[0] for event in self.port.events].index("stage"),
        )

    def test_tx_b_changed_duplicate_set_stops_before_native_stage(self):
        self.port.rows_by_field["mobile"] = (
            (self.port.native_id, "Jane Doe", "0812345678"),
        )
        first = register_patient(self.port, self.body)

        def change_after_claim():
            self.port.rows_by_field["mobile"] = (
                ("PAT-0002", "Other Patient", "0812345678"),
            )

        self.port.after_claim = change_after_claim
        result = register_patient(
            self.port, self.body, duplicate_ack=first["acknowledgement"]
        )
        self.assertEqual(result, {"status": "status_only"})
        self.assertEqual(
            sum(event[0] == "port_claim" for event in self.port.events), 1
        )
        self.assertFalse(any(event[0] == "stage" for event in self.port.events))

    def test_tx_b_session_drift_stops_before_native_stage(self):
        def drift_session():
            self.port.session = "different-session"

        self.port.after_claim = drift_session
        result = register_patient(self.port, self.body)
        self.assertEqual(result, {"status": "status_only"})
        self.assertFalse(any(event[0] == "stage" for event in self.port.events))
        self.assertEqual(sum(event[0] == "port_claim" for event in self.port.events), 1)

    def test_stale_ack_and_unavailable_duplicate_review_never_claim(self):
        self.port.rows_by_field["mobile"] = (
            (self.port.native_id, "Jane Doe", "0812345678"),
        )
        first = register_patient(self.port, self.body)
        self.port.rows_by_field["mobile"] = (
            ("PAT-0002", "Other Patient", "0812345678"),
        )
        self.port.events.clear()
        stale = register_patient(
            self.port, self.body, duplicate_ack=first["acknowledgement"]
        )
        self.assertEqual(stale["status"], "rejected")
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

        self.port.events.clear()
        self.port.gateway.frappe.get_list = lambda *args, **kwargs: (
            (_ for _ in ()).throw(RuntimeError("sensitive database detail"))
        )
        unavailable = register_patient(self.port, self.body)
        self.assertEqual(unavailable, {"status": "rejected", "code": "unavailable"})
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

    def test_conflict_replay_and_key_only_status_never_redispatch(self):
        self.port.key_state = "conflict"
        conflict = register_patient(self.port, self.body)
        self.assertEqual(conflict, {"status": "rejected", "code": "conflict"})
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

        self.port.key_state = "same"
        self.port.store.receipt = RegistrationReceipt(
            self.port.native_id, self.port.creation, self.port.modified
        )
        replay = register_patient(self.port, self.body)
        self.assertEqual(replay["status"], "committed")
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

        self.port.events.clear()
        status = registration_status(self.port, self.body["operation_key"])
        self.assertEqual(status["status"], "committed")
        self.assertNotIn("native_patient_id", status)
        self.assertNotIn(self.port.native_id, repr(status))
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

    def test_preflight_denial_never_queries_or_claims(self):
        self.port.context = RegistrationContext(
            site=self.port.site,
            actor=self.port.actor,
            session_identity=self.port.session,
            operation_secret=b"o" * 32,
            clinic_authorized=True,
            csrf_authorized=True,
            settings_allowed=False,
            owner_only=False,
        )
        result = register_patient(self.port, self.body)
        self.assertEqual(result, {"status": "rejected", "code": "unavailable"})
        self.assertFalse(any(event[0] == "duplicate_sql" for event in self.port.events))
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

    def test_unknown_or_malformed_gender_never_reviews_or_claims(self):
        self.port.gender_exists = False
        self.assertEqual(
            register_patient(self.port, self.body),
            {"status": "rejected", "code": "invalid"},
        )
        self.assertFalse(any(event[0] == "duplicate_sql" for event in self.port.events))
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

        self.port.events.clear()
        self.port.gateway.native_gender_exists = lambda sex: (
            (_ for _ in ()).throw(RuntimeError("sensitive gender detail"))
        )
        malformed = register_patient(self.port, self.body)
        self.assertEqual(malformed, {"status": "rejected", "code": "invalid"})
        self.assertEqual(repr(malformed).find("sensitive"), -1)
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

    def test_gender_rechecked_after_tx_b_settings_before_duplicate_and_stage(self):
        def invalidate_gender():
            self.port.gender_exists = False

        self.port.after_settings = invalidate_gender
        result = register_patient(self.port, self.body)
        self.assertEqual(result, {"status": "status_only"})
        self.assertEqual(sum(event[0] == "port_claim" for event in self.port.events), 1)
        events = [event[0] for event in self.port.events]
        self.assertLess(events.index("recheck_settings"), events.index("rollback"))
        self.assertFalse(any(event[0] == "stage" for event in self.port.events))

    def test_lookup_key_failure_or_unknown_is_status_only_without_query(self):
        self.port.lookup_error = RuntimeError("sensitive lookup detail")
        failing = register_patient(self.port, self.body)
        self.assertEqual(failing, {"status": "status_only"})
        self.assertEqual(repr(failing).find("sensitive"), -1)
        self.assertFalse(any(event[0] == "duplicate_sql" for event in self.port.events))
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

        self.port.lookup_error = None
        self.port.events.clear()
        self.port.key_state = "unexpected"
        unknown = register_patient(self.port, self.body)
        self.assertEqual(unknown, {"status": "status_only"})
        self.assertFalse(any(event[0] == "duplicate_sql" for event in self.port.events))
        self.assertFalse(any(event[0] == "port_claim" for event in self.port.events))

    def test_review_exposes_exact_masked_source_evidence_only(self):
        self.port.rows_by_field["mobile"] = (
            (self.port.native_id, "Jane Doe", "0812345678"),
        )
        mobile = register_patient(self.port, self.body)
        self.assertEqual(
            set(mobile["candidates"][0]),
            {"workspace_patient_id", "reason", "masked_mobile"},
        )
        self.assertEqual(mobile["candidates"][0]["reason"], "mobile")
        self.assertTrue(mobile["candidates"][0]["masked_mobile"].endswith("5678"))
        self.assertEqual(set(mobile), {"status", "candidates", "acknowledgement"})

        self.port.events.clear()
        self.port.rows_by_field["mobile"] = ()
        self.port.rows_by_field["email"] = (
            (self.port.native_id, "Jane Doe", "jane@example.test"),
        )
        email = register_patient(self.port, self.body)
        self.assertEqual(
            set(email["candidates"][0]),
            {"workspace_patient_id", "reason", "masked_email"},
        )
        self.assertEqual(email["candidates"][0]["reason"], "email")
        self.assertNotIn("jane@example.test", repr(email))

        self.port.events.clear()
        self.port.rows_by_field["mobile"] = (
            (self.port.native_id, "Jane Doe", "0812345678"),
        )
        both = register_patient(self.port, self.body)
        self.assertEqual(both["candidates"][0]["reason"], "both")
        self.assertEqual(
            set(both["candidates"][0]),
            {"workspace_patient_id", "reason", "masked_mobile"},
        )
        for payload in (mobile, email, both):
            self.assertNotIn("patient_name", repr(payload))
            self.assertNotIn("Jane Doe", repr(payload))


class OrdinaryRegistrationServiceTests(unittest.TestCase):
    def setUp(self):
        class OrdinaryFakePort(FakePort):
            def recheck_duplicates(self, bound, evidence_check):
                self.events.append(("recheck_duplicates", bound.digest))
                return evidence_check(bound)

            def stage_write_and_receipt(self, bound, payload, context):
                self.events.append(("stage_boundary", bound.digest))
                return False

        self.port = OrdinaryFakePort()
        self.body = {
            "operation_key": "op-0123456789abcdef0123456789abcdef",
            "first_name": "Jane",
            "sex": "Female",
            "mobile": "081-234-5678",
        }
        context = self.port.context
        digest = operation_digest(context.operation_secret, validate_registration_create(self.body))
        self.binding = OrdinaryRegistrationBinding(
            context, RegistrationOperation(context.site, context.actor, "create",
                                            self.body["operation_key"], digest),
        )

    def register(self, **kwargs):
        return service.register_ordinary_patient(self.port, self.binding, self.body, **kwargs)

    def events(self):
        return [event[0] for event in self.port.events]

    def set_duplicate(self, generation):
        name = self.port.native_id
        self.port.rows_by_field["mobile"] = ((name, "Jane Doe", "0812345678", generation),)

        def lookup(doctype, filters, fields, *, as_dict, cache, order_by):
            self.assertEqual((doctype, filters, fields, as_dict, cache, order_by), (
                "Patient", {"name": name}, ["name", "creation"], True, False, None,
            ))
            return {"name": name, "creation": generation}

        self.port.gateway.frappe.db.get_value = lookup

    def get_acknowledgement(self):
        self.set_duplicate(self.port.creation)
        response = self.register()
        self.assertEqual(response["status"], "review")
        self.assertNotIn("port_claim", self.events())
        self.assertNotIn(self.port.native_id, repr(response))
        self.port.events.clear()
        return response["acknowledgement"]

    def test_ordinary_dispatch_requires_exact_binding_context_and_normalized_body(self):
        original_body = self.body
        original_context = self.port.context
        original_binding = self.binding
        for defect in ("binding_type", "context_identity", "payload"):
            with self.subTest(defect=defect):
                self.binding = original_binding
                self.body = original_body
                self.port.context = original_context
                if defect == "binding_type":
                    self.binding = SimpleNamespace(context=original_context, operation=original_binding.operation)
                elif defect == "context_identity":
                    self.port.context = replace(original_context)
                else:
                    self.body = {**original_body, "first_name": "Different"}
                self.assertEqual(self.register()["status"], "rejected")
                for event in ("lookup_key", "duplicate_sql", "port_claim"):
                    self.assertNotIn(event, self.events())

    def test_ordinary_dispatch_stale_ack_before_claim_refuses(self):
        token = self.get_acknowledgement()
        self.set_duplicate(self.port.creation.replace(microsecond=123457))
        self.assertEqual(self.register(duplicate_ack=token)["status"], "rejected")
        self.assertEqual(self.events().count("duplicate_sql"), 1)
        self.assertNotIn("port_claim", self.events())

    def test_ordinary_dispatch_stale_ack_after_lock_cleans_up_without_stage(self):
        token = self.get_acknowledgement()
        self.port.after_settings = lambda: self.set_duplicate(
            self.port.creation.replace(microsecond=123457)
        )
        self.assertEqual(self.register(duplicate_ack=token), {"status": "status_only"})
        events = self.events()
        self.assertEqual(events.count("duplicate_sql"), 2)
        self.assertLess(events.index("duplicate_sql"), events.index("port_claim"))
        self.assertLess(events.index("port_lock"), events.index("reauthorize"))
        self.assertLess(events.index("recheck_settings"), events.index("recheck_duplicates"))
        self.assertIn("duplicate_sql", events[events.index("recheck_duplicates") + 1:])
        self.assertNotIn("stage_boundary", events)
        self.assertEqual(events[-1], "rollback")

    def test_ordinary_dispatch_late_unacknowledged_match_never_builds_review(self):
        self.port.after_settings = lambda: self.set_duplicate(self.port.creation)
        self.port.gateway.native_patient_view = lambda name: self.port.events.append(("view", name))
        self.assertEqual(self.register(), {"status": "status_only"})
        self.assertEqual(self.events().count("duplicate_sql"), 2)
        self.assertNotIn("view", self.events())
        self.assertNotIn("stage_boundary", self.events())
        self.assertEqual(self.events()[-1], "rollback")

    def test_ordinary_dispatch_current_ack_reaches_dormant_stage_boundary(self):
        token = self.get_acknowledgement()
        self.body = {**self.body, "mobile": "0812345678"}
        self.assertEqual(self.register(duplicate_ack=token), {"status": "status_only"})
        events = self.events()
        self.assertEqual(events.count("duplicate_sql"), 2)
        self.assertEqual(events.count("stage_boundary"), 1)
        self.assertNotIn("commit_write", events)
        self.assertEqual(events[-1], "rollback")

    def test_ordinary_dispatch_rejects_ack_for_changed_phone_before_claim(self):
        def with_phone(phone):
            self.body["phone"] = phone
            # Bind independently of the validator, as if a fresh authorized request.
            base = validate_registration_create({k: v for k, v in self.body.items() if k != "phone"})
            base["fields"]["phone"] = phone
            self.binding = replace(self.binding, operation=replace(
                self.binding.operation, digest=operation_digest(self.port.context.operation_secret, base),
            ))

        with_phone("+66 2 123 4567")
        token = self.get_acknowledgement()
        with_phone("+66 2 123 4568")
        self.assertEqual(self.register(duplicate_ack=token)["status"], "rejected")
        self.assertNotIn("port_claim", self.events())
        self.assertNotIn("stage_boundary", self.events())
        self.assertEqual(self.events().count("duplicate_sql"), 1)

    def test_ordinary_dispatch_replay_conflict_pending_and_unknown_never_scan_or_claim(self):
        for state, receipt, expected in (
            ("same", RegistrationReceipt(self.port.native_id, self.port.creation, self.port.modified), "committed"),
            ("same", None, "status_only"),
            ("conflict", None, "rejected"),
            ("unknown", None, "status_only"),
        ):
            with self.subTest(state=state, expected=expected):
                self.port.key_state = state
                self.port.store.receipt = receipt
                self.port.events.clear()
                response = self.register()
                self.assertEqual(response["status"], expected)
                self.assertNotIn("native_patient_id", response)
                self.assertNotIn("duplicate_sql", self.events())
                self.assertNotIn("port_claim", self.events())
                self.assertNotIn("stage_boundary", self.events())
                self.assertEqual(self.events().count("read_receipt"), int(state == "same"))

    def test_ordinary_dispatch_propagates_unconfirmed_cleanup(self):
        self.port.after_settings = lambda: self.set_duplicate(self.port.creation)
        self.port.rollback = lambda bound: False
        with self.assertRaises(UnsafeRegistrationTransaction):
            self.register()
        self.assertNotIn("stage_boundary", self.events())


if __name__ == "__main__":
    unittest.main()

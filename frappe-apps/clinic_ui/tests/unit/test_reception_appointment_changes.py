import base64
import importlib
import sys
import unittest
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core import production_enrollment
from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import reception_appointment_changes as endpoint
from .fake_gateway import Denied, FakeGateway, NativeValidationError, SECRET, session_view

REF_KEY = bytes(range(64))
CSRF = "csrf-token-value"
BASE = "2026-11-25T09:00:00.123456"
NEXT = "2026-11-26T10:15:00.000002"

APPOINTMENT_FIELDS = {
    "appointment_for": ("Select", "\nPractitioner\nDepartment\nService Unit"),
    "practitioner": ("Link", "Healthcare Practitioner"),
    "practitioner_name": ("Data", ""),
    "department": ("Link", "Medical Department"),
    "service_unit": ("Link", "Healthcare Service Unit"),
    "appointment_type": ("Link", "Appointment Type"),
    "appointment_date": ("Date", ""),
    "appointment_time": ("Time", ""),
    "status": ("Select", ""),
    "patient": ("Link", "Patient"),
    "patient_name": ("Data", ""),
    "company": ("Link", "Company"),
    "appointment_based_on_check_in": ("Check", ""),
    "add_video_conferencing": ("Check", ""),
    "duration": ("Int", ""),
}
UPDATE_STATUS = "healthcare.healthcare.doctype.patient_appointment.patient_appointment.update_status"


class NativeOverlap(Exception):
    pass


class FakeMeta:
    def __init__(self, fields, *, levels=None, write_levels=None, masks=None):
        self.fields = {
            name: SimpleNamespace(
                fieldname=name, fieldtype=fieldtype, options=options, permlevel=0
            )
            for name, (fieldtype, options) in fields.items()
        }
        self.levels = [0] if levels is None else list(levels)
        self.write_levels = self.levels if write_levels is None else list(write_levels)
        self.masks = [] if masks is None else list(masks)

    def get_field(self, name):
        return self.fields.get(name)

    def get_permlevel_access(self, permission_type="read", parenttype=None, *, user=None):
        return list(self.levels if permission_type == "read" else self.write_levels)

    def get_masked_fields(self, parenttype=None):
        return [SimpleNamespace(fieldname=name) for name in self.masks]


class FakeDoc:
    def __init__(self, env, **values):
        object.__setattr__(self, "_env", env)
        object.__setattr__(self, "assignments", [])
        object.__setattr__(self, "save_calls", 0)
        for key, value in values.items():
            object.__setattr__(self, key, value)

    def __setattr__(self, key, value):
        if not key.startswith("_") and key not in ("assignments", "save_calls"):
            self.assignments.append(key)
        object.__setattr__(self, key, value)

    def save(self):
        self.save_calls += 1
        self._env.save_calls += 1
        if self._env.save_error is not None:
            raise self._env.save_error
        if self._env.on_save is not None:
            self._env.on_save(self)
        self.modified = self._env.next_modified


class FakeFrame:
    ValidationError = NativeValidationError

    def __init__(self, env):
        self.env = env
        self.session = SimpleNamespace(
            user="rec@example.com", sid="session-1", data={"csrf_token": CSRF}
        )
        self.local = SimpleNamespace(
            site="client.example",
            request=SimpleNamespace(headers={}, cookies={"sid": "session-1"}),
            response={},
            flags=SimpleNamespace(),
        )
        self.permissions = SimpleNamespace(
            get_roles=lambda actor, with_standard=False: list(self.env.cached_roles)
        )
        self.metas = {
            "Patient Appointment": FakeMeta(APPOINTMENT_FIELDS),
            "Medical Department": FakeMeta({"department": ("Data", "")}),
            "Healthcare Service Unit": FakeMeta(
                {"healthcare_service_unit_name": ("Data", "")}
            ),
            "Healthcare Practitioner": FakeMeta({"practitioner_name": ("Data", "")}),
        }
        self.docs = {
            ("Patient", "PAT-1"): SimpleNamespace(
                name="PAT-1", creation=datetime(2026, 11, 24, 8)
            ),
            ("Medical Department", "MED-1"): SimpleNamespace(
                name="MED-1", department="General medicine"
            ),
            ("Medical Department", "MED-2"): SimpleNamespace(
                name="MED-2", department="Cardiology"
            ),
            ("Healthcare Service Unit", "Room A"): SimpleNamespace(
                name="Room A",
                company="Clinic",
                is_group=0,
                allow_appointments=1,
                healthcare_service_unit_name="Front Room",
            ),
            ("Healthcare Service Unit", "Room B"): SimpleNamespace(
                name="Room B",
                company="Clinic",
                is_group=0,
                allow_appointments=1,
                healthcare_service_unit_name="Back Room",
            ),
        }
        self.get_doc_calls = []
        self.permission_calls = []
        self.get_attr_calls = []
        self.db = SimpleNamespace(
            db_type="mariadb", get_value=Mock(side_effect=self.current_value),
            get_values=Mock(side_effect=self.current_roles),
        )
        self.standard_queries = {
            "Healthcare Practitioner": [
                "healthcare.healthcare.doctype.healthcare_practitioner.healthcare_practitioner.get_practitioner_list"
            ]
        }
        self.utils = SimpleNamespace(
            now_datetime=lambda: datetime(2026, 11, 25, 9, 0, 0)
        )
        self.get_site_path = lambda *args: "sites/client.example/private"

    def get_meta(self, doctype):
        return self.metas.get(doctype)

    def get_hooks(self, key, default=None):
        assert key == "standard_queries"
        return self.standard_queries

    def current_value(self, doctype, name, fields, **kwargs):
        if doctype == "User":
            return self.env.current_account
        assert doctype == "Healthcare Service Unit"
        row = self.docs[(doctype, name)]
        return self.env.current_units.get(name, {key: getattr(row, key) for key in fields})

    def current_roles(self, doctype, filters, fieldname, **kwargs):
        assert doctype == "Has Role"
        return [(role,) for role in self.env.current_roles]

    def get_list(self, doctype, *, filters, fields, limit_page_length):
        assert doctype == "Patient Appointment" and fields == ["name"] and limit_page_length == 2
        return [{"name": self.env.appointment.name}] if filters["name"] == self.env.appointment.name else []

    def has_permission(self, doctype, ptype=None, doc=None, user=None, **kwargs):
        name = getattr(doc, "name", doc)
        self.permission_calls.append((doctype, ptype, name, user))
        if doctype == "Patient Appointment":
            if ptype == "read":
                return self.env.allow_appt_read
            if ptype == "write":
                return self.env.allow_appt_write
        return self.env.doctype_allowed.get(doctype, True)

    def get_doc(self, doctype, name, **kwargs):
        self.get_doc_calls.append((doctype, name, kwargs))
        if doctype == "Patient Appointment":
            if self.env.get_doc_error is not None:
                raise self.env.get_doc_error
            if self.env.appointment_doc_sequence:
                return self.env.appointment_doc_sequence.pop(0)
            if name != self.env.appointment.name:
                raise AssertionError(f"unexpected appointment {name}")
            return self.env.appointment
        try:
            return self.docs[(doctype, name)]
        except KeyError:
            raise AssertionError(f"unexpected document read: {doctype} {name}")

    def get_attr(self, path):
        self.get_attr_calls.append(path)
        if path.endswith(".get_availability_data"):
            return self.env.availability
        if path.endswith(".update_status"):
            return self.env.update_status
        if path.endswith(".OverlapError"):
            return NativeOverlap
        if path.endswith(".MaximumCapacityError"):
            return type("MaximumCapacityError", (Exception,), {})
        if path == "frappe.desk.search.search_widget":
            return self.env.search_widget
        raise AssertionError(f"unexpected get_attr {path}")


class NativeEnv:
    def __init__(self):
        self.cached_roles = ("Reception",)
        self.current_roles = ("Reception",)
        self.current_account = {"name": "rec@example.com", "enabled": 1, "user_type": "System User"}
        self.current_units = {}
        self.allow_appt_read = True
        self.allow_appt_write = True
        self.doctype_allowed = {}
        self.get_doc_error = None
        self.save_error = None
        self.save_calls = 0
        self.update_error = None
        self.update_calls = []
        self.availability_calls = []
        self.search_calls = []
        self.on_save = None
        self.next_modified = NEXT
        self.appointment_doc_sequence = None
        self.profile_units = ["Room A"]
        self.appointment = self.make_appointment()
        frame = FakeFrame(self)
        self.frame = frame
        self.frappe = frame
        self.availability = self.make_availability
        self.update_status = self.run_update_status
        self.search_widget = self.run_search_widget
        self.gateway = FakeGateway(
            site="client.example",
            settings={},
            current_session=session_view(
                user="rec@example.com", sid="session-1", roles=("Reception",)
            ),
            csrf_token=CSRF,
        )
        self.gateway.frappe = frame
        self.gateway._settings = {
            "clinic_ui_production_read_enabled": True,
            "clinic_ui_production_site": "client.example",
            "clinic_ui_production_marker_sha256": "a" * 64,
            "clinic_ui_production_epoch_secret": SECRET,
            "clinic_ui_production_role_map": {"REC": ["Reception"]},
            "clinic_ui_production_reception_appointment_read": {
                "site": "client.example",
                "company": "Clinic",
                "service_units": self.profile_units,
                "role_bundles": [
                    ["Reception"],
                    ["Reception", "Clinic Reception Patient Editor"],
                ],
                "patient_identity_mode": "native",
            },
            "clinic_ui_production_patient_ref_key": base64.urlsafe_b64encode(
                REF_KEY
            ).rstrip(b"=").decode("ascii"),
        }
        frame.local.request.headers = {
            "X-Clinic-Workspace": "REC",
            "X-Clinic-Session-Epoch": session_epoch(
                SECRET.encode(), "client.example", "session-1"
            ),
        }
        self.gateway.native_reception_appointment_profile_valid = Mock(return_value=True)
        self.gateway.site_today = Mock(return_value="2026-11-25")
        self.gateway.native_patient_can_read = Mock(return_value=True)
        self.gateway.queue_patient_creation = Mock(return_value=datetime(2026, 11, 24, 8))
        self.gateway.native_appointment_can_write = Mock(return_value=True)
        self.gateway.native_doctype_can_read = lambda doctype, doc=None: (
            self.doctype_allowed.get(doctype, True)
        )

    def make_appointment(self):
        return FakeDoc(
            self,
            name="APT-1",
            modified=datetime(2026, 11, 25, 9, 0, 0, 123456),
            patient="PAT-1",
            patient_name="Synthetic Patient",
            company="Clinic",
            service_unit="Room A",
            appointment_date="2026-11-25",
            appointment_time=time(9, 30, 0),
            status="Checked In",
            position_in_queue=7,
            appointment_for="Practitioner",
            appointment_type="APPT-TYPE-1",
            docstatus=0,
            creation=datetime(2026, 11, 24, 9),
            practitioner="PR-1",
            practitioner_name="Dr One",
            department="MED-1",
            duration=15,
            appointment_based_on_check_in=0,
            add_video_conferencing=0,
        )

    def make_availability(self, appointment_date, practitioner, doc):
        self.availability_calls.append((appointment_date, practitioner, doc))
        return {
            "slot_details": [
                {
                    "service_unit": "Room A",
                    "allow_overlap": 0,
                    "service_unit_capacity": 0,
                    "tele_conf": 0,
                    "appointments": [
                        {
                            "name": "APT-1",
                            "appointment_date": appointment_date,
                            "appointment_time": timedelta(hours=10),
                            "duration": 30,
                            "status": "Open",
                        }
                    ],
                    "avail_slot": [
                        {
                            "from_time": timedelta(hours=10),
                            "to_time": timedelta(hours=10, minutes=30),
                            "maximum_appointments": 0,
                            "duration": 30.0,
                        }
                    ],
                }
            ]
        }

    def run_update_status(self, appointment_id, status):
        self.update_calls.append((appointment_id, status))
        if self.update_error is not None:
            raise self.update_error
        self.appointment.status = status
        self.appointment.modified = self.next_modified

    def run_search_widget(self, **kwargs):
        self.search_calls.append(kwargs)
        doctype = kwargs["doctype"]
        if doctype == "Healthcare Practitioner":
            rows = [
                ("PR-1", "PR-1", "080-555-0100"),
                ("PR-2", "Dr Two", "080-555-0101"),
            ]
            name = kwargs["filters"].get("name")
            return [row for row in rows if row[0] == name] if name else rows
        if doctype == "Medical Department":
            return [("MED-1", "MED-1"), ("MED-2", "MED-2")]
        if doctype == "Healthcare Service Unit":
            return [("Room A", "Room A"), ("Room B", "Room B")]
        return []

    def target(self, **changes):
        body = {"appointment_id": "APT-1", "base_modified": BASE}
        body.update(changes)
        return body

    def practitioner_reschedule(self, **changes):
        body = self.target(
            appointment_date="2026-11-26",
            practitioner="PR-1",
            department="MED-1",
            appointment_time="10:00:00",
            service_unit="Room A",
        )
        body.update(changes)
        return body

    def call(self, name, body, csrf=CSRF):
        return getattr(endpoint, name)(self.gateway, body, csrf)

    def practitioner_availability(self, **changes):
        body = self.target(
            appointment_date="2026-11-26", practitioner="PR-1", department="MED-1"
        )
        body.update(changes)
        return body

    def opt_in_visit_timing(self, value="1"):
        self.frame.get_request_header = Mock(return_value=value)
        return self.frame.get_request_header

    def set_duration_refetch(
        self,
        fetch_from="appointment_type.default_duration",
        fetch_if_empty=0,
    ):
        field = self.frame.metas["Patient Appointment"].fields["duration"]
        field.fetch_from = fetch_from
        field.fetch_if_empty = fetch_if_empty

    def stub_slot_duration(self, duration):
        original = self.availability

        def native(appointment_date, practitioner, doc):
            result = original(appointment_date, practitioner, doc)
            result["slot_details"][0]["avail_slot"][0]["duration"] = duration
            return result

        self.availability = native

    def status(self):
        return self.gateway.write_responses[-1][0]


class ReceptionAppointmentChangesTests(unittest.TestCase):
    def setUp(self):
        self.env = NativeEnv()
        self.fake = self.env.gateway
        self.enrollment = patch.object(
            production_enrollment, "verify_production_enrollment", return_value=True
        )
        self.enrollment.start()
        self.addCleanup(self.enrollment.stop)

    def test_wrong_session_epoch_workspace_or_csrf_denies_before_dispatch(self):
        cases = []
        env = NativeEnv()
        env.gateway.current_session = session_view(
            user="rec@example.com", sid="other-session", roles=("Reception",)
        )
        cases.append(("session", env, CSRF))
        env = NativeEnv()
        env.frame.local.request.headers["X-Clinic-Session-Epoch"] = "wrong"
        cases.append(("epoch", env, CSRF))
        env = NativeEnv()
        del env.frame.local.request.headers["X-Clinic-Workspace"]
        cases.append(("workspace", env, CSRF))
        env = NativeEnv()
        cases.append(("csrf", env, "wrong-csrf"))
        for name, env, csrf in cases:
            with self.subTest(name=name):
                with self.assertRaises((Denied, PermissionError)):
                    env.call("cancel", env.target(), csrf)
                self.assertEqual(env.update_calls, [])
                self.assertEqual(env.frame.get_doc_calls, [])
                self.assertEqual(env.gateway.commit_calls, 0)
                self.assertEqual(env.gateway.rollback_calls, 0)

    def test_exact_profile_role_parity_scope_and_field_acl_deny(self):
        # Extra unrelated role is not an exact configured bundle.
        env = NativeEnv()
        env.gateway.current_session = session_view(
            user="rec@example.com",
            sid="session-1",
            roles=("Reception", "Cashier"),
        )
        with self.assertRaises(Denied):
            env.call("cancel", env.target())
        # Cached native roles disagree with fresh stored roles.
        env = NativeEnv()
        env.cached_roles = ("Reception", "Cashier")
        with self.assertRaises(Denied):
            env.call("cancel", env.target())
        # Source company/unit outside the exact Reception profile scope.
        for field, value in (("company", "Other Clinic"), ("service_unit", "Room B")):
            env = NativeEnv()
            env.appointment.__dict__[field] = value
            with self.subTest(field=field), self.assertRaises(Denied):
                env.call("cancel", env.target())
        # Masked reviewed appointment field denies the action surface.
        env = NativeEnv()
        env.frame.metas["Patient Appointment"].masks = ["practitioner_name"]
        with self.assertRaises(Denied):
            env.call("cancel", env.target())
        # Revoked native write authority denies before dispatch.
        env = NativeEnv()
        env.allow_appt_write = False
        with self.assertRaises(Denied):
            env.call("cancel", env.target())
        # Fresh roles that no longer match configured bundle are denied.
        env = NativeEnv()
        env.gateway.fresh_roles = ("Reception", "Cashier")
        with self.assertRaises(Denied):
            env.call("cancel", env.target())

    def test_changed_revision_returns_stale_without_dispatch_or_rollback(self):
        for name, body in (
            ("cancel", self.env.target(base_modified="2026-11-25T09:00:01.000000")),
            ("reschedule", self.env.practitioner_reschedule(base_modified="2026-11-25T09:00:01")),
            ("options", self.env.target(base_modified="2026-11-25T09:00:01", field="department", txt="")),
            ("availability", self.env.target(base_modified="2026-11-25T09:00:01", appointment_date="2026-11-26",
                                             practitioner="PR-1", department=None)),
        ):
            with self.subTest(name=name):
                result = self.env.call(name, body)
                self.assertEqual(result, {"code": "STALE_VERSION"})
                self.assertEqual(self.env.status(), 409)
        self.assertEqual(self.env.update_calls, [])
        self.assertEqual(self.env.appointment.save_calls, 0)
        self.assertEqual(self.env.gateway.rollback_calls, 0)
        self.assertEqual(self.env.gateway.commit_calls, 0)
        self.assertEqual(self.env.search_calls, [])
        self.assertEqual(self.env.availability_calls, [])

    def test_target_substitution_fields_and_locked_identity_change_are_refused(self):
        for extra in (
            {"patient": "PAT-2"},
            {"company": "Other Clinic"},
            {"status": "Open"},
            {"appointment_for": "Department"},
        ):
            env = NativeEnv()
            with self.subTest(extra=extra):
                self.assertEqual(env.call("cancel", env.target(**extra)), {"code": "VALIDATION"})
                self.assertEqual(env.call("reschedule", env.practitioner_reschedule(**extra)), {"code": "VALIDATION"})
            self.assertEqual(env.update_calls, [])
            self.assertEqual(env.appointment.save_calls, 0)

        env = NativeEnv()
        changed = env.make_appointment()
        changed.__dict__["patient"] = "PAT-2"
        env.appointment_doc_sequence = [env.appointment, changed]
        with self.assertRaises(Denied):
            env.call("cancel", env.target())
        self.assertEqual(env.update_calls, [])
        self.assertEqual(env.gateway.commit_calls, 0)

    def test_unavailable_slot_returns_slot_unavailable_without_mutation(self):
        env = NativeEnv()
        env.availability = env.make_availability
        original = env.make_availability

        def occupied(appointment_date, practitioner, doc):
            result = original(appointment_date, practitioner, doc)
            result["slot_details"][0]["appointments"].append(
                {
                    "name": "APT-OTHER",
                    "appointment_date": appointment_date,
                    "appointment_time": timedelta(hours=10),
                    "duration": 30,
                    "status": "Open",
                }
            )
            return result

        env.availability = occupied
        result = env.call("reschedule", env.practitioner_reschedule())
        self.assertEqual(result, {"code": "SLOT_UNAVAILABLE"})
        self.assertEqual(env.status(), 409)
        self.assertEqual(env.appointment.save_calls, 0)
        self.assertEqual(env.gateway.rollback_calls, 0)
        self.assertEqual(env.gateway.commit_calls, 0)
        self.assertNotIn("APT-OTHER", repr(result))
        self.assertNotIn("PAT-", repr(result))

        env = NativeEnv()
        result = env.call(
            "reschedule", env.practitioner_reschedule(appointment_time="11:00:00")
        )
        self.assertEqual(result, {"code": "SLOT_UNAVAILABLE"})
        self.assertEqual(env.appointment.save_calls, 0)

    def test_native_overlap_on_save_rolls_back_with_safe_slot_conflict(self):
        env = NativeEnv()
        env.save_error = NativeOverlap("another patient's reference")
        self.assertEqual(env.call("reschedule", env.practitioner_reschedule()),
                         {"code": "SLOT_UNAVAILABLE"})
        self.assertEqual(env.status(), 409)
        self.assertEqual(env.appointment.save_calls, 1)
        self.assertEqual(env.gateway.rollback_calls, 1)

    def test_native_schedule_validation_returns_empty_slots_or_safe_conflict(self):
        env = NativeEnv()
        env.availability = Mock(side_effect=NativeValidationError("clinic holiday"))
        body = env.practitioner_reschedule()
        self.assertEqual(env.call("availability", {
            key: value for key, value in body.items()
            if key not in {"appointment_time", "service_unit"}
        }), {"slots": []})
        self.assertEqual(env.call("reschedule", body), {"code": "SLOT_UNAVAILABLE"})
        self.assertEqual(env.appointment.save_calls, 0)

    def test_null_slot_unit_keeps_authorized_source_unit_and_native_duration(self):
        env = NativeEnv()
        env.appointment.duration = 0
        original = env.make_availability

        def native(day, practitioner, doc):
            result = original(day, practitioner, doc)
            group = result["slot_details"][0]
            group["service_unit"] = None
            group["avail_slot"][0].update(maximum_appointments=2, duration=15.0)
            return result

        env.availability = native
        self.assertEqual(env.call("reschedule", env.practitioner_reschedule(service_unit=None))["status"],
                         "Checked In")
        self.assertEqual(env.appointment.duration, 15)
        self.assertEqual(env.appointment.appointment_based_on_check_in, 1)
        self.assertEqual(env.appointment.service_unit, "Room A")

    def test_role_loss_after_initial_binding_refuses_write(self):
        env = NativeEnv()

        def lose_role(_):
            env.current_roles = ()

        env.gateway.on_snapshot_reset = lose_role
        with self.assertRaises(Denied):
            env.call("cancel", env.target())
        self.assertEqual(env.update_calls, [])
        env.frame.db.get_values.assert_called_once_with(
            "Has Role", {"parent": "rec@example.com", "parenttype": "User"}, "role",
            cache=False, for_update=True, wait=False,
        )

    def test_disabled_current_account_refuses_write(self):
        env = NativeEnv()
        env.gateway.on_snapshot_reset = lambda _: env.current_account.update(enabled=0)
        with self.assertRaises(Denied):
            env.call("cancel", env.target())
        self.assertEqual(env.update_calls, [])

    def test_native_patient_for_update_checks_name_creation_and_read(self):
        for failure in ("name", "creation", "permission"):
            with self.subTest(failure=failure):
                env = NativeEnv()
                patient = env.frame.docs[("Patient", "PAT-1")]

                def drift(_):
                    if failure == "permission":
                        env.doctype_allowed["Patient"] = False
                    elif failure == "name":
                        patient.name = "PAT-2"
                    else:
                        patient.creation += timedelta(seconds=1)

                env.gateway.on_snapshot_reset = drift
                with self.assertRaises(Denied):
                    env.call("cancel", env.target())
                self.assertIn(("Patient", "PAT-1", {"for_update": True}), env.frame.get_doc_calls)
                self.assertEqual(env.update_calls, [])

    def test_current_source_and_destination_units_required_before_save(self):
        for unit in ("Room A", "Room B"):
            with self.subTest(unit=unit):
                env = NativeEnv()
                env.profile_units.append("Room B")
                env.appointment.appointment_for = "Service Unit"
                env.current_units[unit] = {
                    "name": unit, "company": "Clinic", "is_group": 0, "allow_appointments": 0,
                }
                with self.assertRaises(Denied):
                    env.call("reschedule", env.target(appointment_date="2026-11-27", service_unit="Room B"))
                env.frame.db.get_value.assert_any_call(
                    "Healthcare Service Unit", unit, ["name", "company", "is_group", "allow_appointments"],
                    as_dict=True, for_update=True,
                )
                self.assertEqual(env.save_calls, 0)

    def test_revision_requires_strict_site_local_timestamp(self):
        for value in (
            "2026-11-25", "2026-11-25T09:00", "2026-11-25T09:00:00.1234567",
            "2026-11-25T09:00:00.123456Z", "2026-11-25T09:00:00.123456+00:00",
            "2026-11-25X09:00:00.123456", "2026-02-30T09:00:00",
            "2026-11-25T24:00:00", "2026-11-25T09:00:60",
        ):
            with self.subTest(value=value):
                env = NativeEnv()
                self.assertEqual(env.call("cancel", env.target(base_modified=value)), {"code": "VALIDATION"})
                self.assertEqual(env.status(), 422)
                self.assertEqual(env.update_calls, [])
        env = NativeEnv()
        env.appointment.modified = datetime(2026, 11, 25, 9, 0, 0, 100000)
        self.assertEqual(
            env.call("cancel", env.target(base_modified="2026-11-25 09:00:00.1"))["status"], "Cancelled",
        )

    def test_move_normalizes_minutes_and_compares_persisted_revision_not_mutated_doc(self):
        env = NativeEnv()
        result = env.call("reschedule", env.practitioner_reschedule(appointment_time="10:00"))
        self.assertEqual(result["appointment_time"], "10:00:00")
        self.assertEqual(result["modified"], NEXT)
        self.assertEqual(env.appointment.modified, NEXT)
        self.assertEqual(env.save_calls, 1)

    def test_dispatch_requires_changed_valid_persisted_revision(self):
        for method in ("reschedule", "cancel"):
            for value in ("2026-11-25 09:00:00.123456", "2026-11-26T10:15:00.000002Z", "invalid"):
                with self.subTest(method=method, value=value):
                    env = NativeEnv()
                    locked = env.make_appointment()
                    saved = env.make_appointment()
                    saved.modified = value
                    body = env.target()
                    if method == "reschedule":
                        saved.appointment_date = "2026-11-26"
                        saved.appointment_time = "10:00:00"
                        body = env.practitioner_reschedule()
                    else:
                        saved.status = "Cancelled"
                    env.appointment_doc_sequence = [env.appointment, locked, saved]
                    self.assertEqual(env.call(method, body), {"code": "WRITE_UNCERTAIN"})
                    if method == "reschedule":
                        self.assertEqual(locked.modified, NEXT)
                        self.assertEqual(env.save_calls, 1)
                    else:
                        self.assertEqual(env.update_calls, [("APT-1", "Cancelled")])
                    self.assertEqual(env.gateway.rollback_calls, 1)

    def test_cancel_refuses_status_write_level_without_dispatch(self):
        env = NativeEnv()
        meta = env.frame.metas["Patient Appointment"]
        meta.fields["status"].permlevel = 1
        meta.levels.append(1)
        meta.write_levels = [0]
        with self.assertRaises(Denied):
            env.call("cancel", env.target())
        self.assertEqual(env.update_calls, [])

    def test_availability_hides_booked_identity_and_respects_self_unavailability_scope(self):
        env = NativeEnv()
        env.frame.metas["Healthcare Service Unit"].masks = [
            "healthcare_service_unit_name"
        ]
        result = env.call(
            "availability",
            env.target(
                appointment_date="2026-11-26",
                practitioner="PR-1",
                department="MED-1",
            ),
        )
        self.assertEqual(
            result,
            {
                "slots": [
                    {
                        "appointment_time": "10:00:00",
                        "end_time": "10:30:00",
                        "service_unit": "Room A",
                        "service_unit_label": None,
                    }
                ]
            },
        )
        self.assertNotIn("APT-1", repr(result))
        self.assertNotIn("PAT-1", repr(result))
        # Target's own occupancy was excluded by exact identity only.
        call_date, call_practitioner, call_doc = env.availability_calls[0]
        self.assertEqual((call_date, call_practitioner), ("2026-11-26", "PR-1"))
        self.assertIs(call_doc, env.appointment)

        # Unavailable rows are never ignored, even though the target is skipped.
        env = NativeEnv()
        original = env.make_availability
        def unavailable(appointment_date, practitioner, doc):
            result = original(appointment_date, practitioner, doc)
            result["slot_details"][0]["appointments"].append(
                {
                    "name": "APT-1",  # Matching identity from another DocType is not self.
                    "type": "Unavailable",
                    "appointment_date": appointment_date,
                    "appointment_time": timedelta(hours=10),
                    "duration": 30,
                }
            )
            return result
        env.availability = unavailable
        result = env.call(
            "availability",
            env.target(
                appointment_date="2026-11-26",
                practitioner="PR-1",
                department="MED-1",
            ),
        )
        self.assertEqual(result, {"slots": []})

    def test_options_use_native_link_lookup_and_project_only_checked_id_label(self):
        env = NativeEnv()
        result = env.call(
            "options",
            env.target(field="practitioner", txt="Dr", department="MED-1"),
        )
        self.assertEqual(
            result,
            {
                "options": [
                    {"id": "PR-1", "label": "PR-1"},
                    {"id": "PR-2", "label": "Dr Two"},
                ]
            },
        )
        self.assertNotIn("080-555-0100", repr(result))
        call = env.search_calls[0]
        self.assertEqual(call["doctype"], "Healthcare Practitioner")
        self.assertEqual(call["reference_doctype"], "Patient Appointment")
        self.assertEqual(call["link_fieldname"], "practitioner")
        self.assertEqual(call["txt"], "Dr")
        self.assertEqual(call["filters"], {"department": "MED-1"})
        self.assertNotIn("query", call)

        env.frame.metas["Healthcare Practitioner"].masks = ["practitioner_name"]
        result = env.call("options", env.target(field="practitioner", txt="Dr"))
        self.assertEqual(result["options"][1], {"id": "PR-2", "label": "PR-2"})
        env.frame.metas["Healthcare Practitioner"].masks = []
        env.frame.standard_queries["Healthcare Practitioner"].append("other.search")
        env.search_widget = lambda **_: [("PR-1", "080-555-0100", "another field")]
        result = env.call("options", env.target(field="practitioner", txt="Dr"))
        self.assertEqual(result["options"], [{"id": "PR-1", "label": "PR-1"}])

        # Masked service-unit title never leaks; options are scoped to profile units.
        env = NativeEnv()
        env.frame.metas["Healthcare Service Unit"].masks = [
            "healthcare_service_unit_name"
        ]
        result = env.call("options", env.target(field="service_unit", txt=""))
        self.assertEqual(
            result,
            {"options": [{"id": "Room A", "label": "Room A"}]},
        )
        # Readable title is projected for Department options.
        result = env.call("options", env.target(field="department", txt=""))
        self.assertEqual(
            result,
            {
                "options": [
                    {"id": "MED-1", "label": "General medicine"},
                    {"id": "MED-2", "label": "Cardiology"},
                ]
            },
        )

    def test_exact_standard_practitioner_link_authorization(self):
        env = NativeEnv()
        body = env.target(appointment_date="2026-11-26", practitioner="PR-1", department="MED-1")
        self.assertTrue(env.call("availability", body)["slots"])
        self.assertEqual(env.search_calls, [{
            "doctype": "Healthcare Practitioner", "txt": "PR-1",
            "filters": {"department": "MED-1", "name": "PR-1"},
            "reference_doctype": "Patient Appointment", "link_fieldname": "practitioner",
        }])
        env.search_widget = lambda **_: [("PR-10", "PR-1", "080-555-0100")]
        with self.assertRaises(Denied):
            env.call("availability", body)
        self.assertEqual(len(env.availability_calls), 1)

    def test_maximum_counts_same_day_and_counts_overlapping_booking_again_excluding_self(self):
        for maximum, expected in ((3, False), (4, True)):
            with self.subTest(maximum=maximum):
                env = NativeEnv()

                def with_occupancy(day, practitioner, doc):
                    result = env.make_availability(day, practitioner, doc)
                    group = result["slot_details"][0]
                    group["allow_overlap"] = 1
                    group["avail_slot"][0]["maximum_appointments"] = maximum
                    group["appointments"].extend([
                        {"name": "APT-10", "appointment_date": day, "appointment_time": timedelta(hours=10),
                         "duration": 30},
                        {"name": "APT-2", "appointment_date": day, "appointment_time": timedelta(hours=11),
                         "duration": 30},
                    ])
                    return result

                env.availability = with_occupancy
                result = env.call("availability", env.target(
                    appointment_date="2026-11-26", practitioner="PR-1", department=None,
                ))
                self.assertEqual(bool(result["slots"]), expected)

    def test_reschedule_checked_in_practitioner_saves_once_and_returns_controller_result(self):
        env = NativeEnv()
        env.cached_roles = ("Reception", "Clinic Reception Patient Editor")
        env.gateway.fresh_roles = env.cached_roles
        env.current_roles = env.cached_roles
        # Source appointment need not qualify for same-day intake.
        env.appointment.appointment_date = "2026-11-24"
        env.appointment.assignments.clear()
        result = env.call("reschedule", env.practitioner_reschedule())
        self.assertEqual(
            result,
            {
                "appointment_id": "APT-1",
                "modified": NEXT,
                "status": "Checked In",
                "appointment_date": "2026-11-26",
                "appointment_time": "10:00:00",
            },
        )
        self.assertEqual(env.status(), 200)
        self.assertEqual(env.appointment.save_calls, 1)
        self.assertEqual(env.update_calls, [])
        self.assertEqual(env.gateway.commit_calls, 0)
        self.assertEqual(env.gateway.rollback_calls, 0)
        self.assertEqual(env.appointment.appointment_date, "2026-11-26")
        self.assertEqual(env.appointment.appointment_time, "10:00:00")
        self.assertEqual(env.appointment.practitioner, "PR-1")
        self.assertEqual(env.appointment.department, "MED-1")
        self.assertEqual(env.appointment.service_unit, "Room A")
        self.assertEqual(env.appointment.appointment_based_on_check_in, 0)
        self.assertEqual(env.appointment.add_video_conferencing, 0)
        self.assertEqual(env.appointment.status, "Checked In")
        self.assertEqual(env.appointment.position_in_queue, 7)
        self.assertNotIn("status", env.appointment.assignments)
        self.assertNotIn("position_in_queue", env.appointment.assignments)
        self.assertEqual(len(env.availability_calls), 1)
        self.assertIs(env.availability_calls[0][2], env.appointment)

    def test_reschedule_department_and_service_unit_types_apply_only_type_fields(self):
        env = NativeEnv()
        object.__setattr__(env.appointment, "appointment_for", "Department")
        env.appointment.assignments.clear()
        result = env.call(
            "reschedule",
            env.target(appointment_date="2026-11-27", department="MED-2"),
        )
        self.assertEqual(result["appointment_date"], "2026-11-27")
        self.assertEqual(result["appointment_time"], "09:30:00")
        self.assertEqual(result["status"], "Checked In")
        self.assertEqual(env.appointment.department, "MED-2")
        self.assertEqual(set(env.appointment.assignments) - {"modified"},
                         {"appointment_date", "department"})
        self.assertEqual(env.appointment.save_calls, 1)
        self.assertEqual(env.availability_calls, [])

        env = NativeEnv()
        env.gateway._settings["clinic_ui_production_reception_appointment_read"][
            "service_units"
        ] = ["Room A", "Room B"]
        object.__setattr__(env.appointment, "appointment_for", "Service Unit")
        env.appointment.assignments.clear()
        result = env.call(
            "reschedule",
            env.target(appointment_date="2026-11-27", service_unit="Room B"),
        )
        self.assertEqual(result["appointment_date"], "2026-11-27")
        self.assertEqual(env.appointment.service_unit, "Room B")
        self.assertEqual(set(env.appointment.assignments) - {"modified"},
                         {"appointment_date", "service_unit"})
        self.assertEqual(env.availability_calls, [])

        # Wrong selection kind for the source type is rejected before save.
        env = NativeEnv()
        self.assertEqual(env.call("reschedule", env.target(appointment_date="2026-11-27",
                                                          department="MED-1", practitioner="PR-1")),
                         {"code": "VALIDATION"})
        self.assertEqual(env.appointment.save_calls, 0)

    def test_visit_timing_legacy_headers_keep_exact_shapes(self):
        old_slot = {
            "appointment_time": "10:00:00",
            "end_time": "10:30:00",
            "service_unit": "Room A",
            "service_unit_label": "Front Room",
        }
        old_receipt = {
            "appointment_id": "APT-1",
            "modified": NEXT,
            "status": "Checked In",
            "appointment_date": "2026-11-26",
            "appointment_time": "10:00:00",
        }
        cases = (
            ("missing_getter", lambda env: None),
            ("none", lambda env: env.opt_in_visit_timing(None)),
            ("zero", lambda env: env.opt_in_visit_timing("0")),
            ("other", lambda env: env.opt_in_visit_timing("true")),
            (
                "raises",
                lambda env: setattr(
                    env.frame,
                    "get_request_header",
                    Mock(side_effect=RuntimeError("request unavailable")),
                ),
            ),
        )
        for label, configure in cases:
            env = NativeEnv()
            configure(env)
            env.set_duration_refetch()
            env.gateway.native_appointment_type_duration = Mock(return_value=30)
            with self.subTest(header=label):
                self.assertEqual(
                    env.call("availability", env.practitioner_availability()),
                    {"slots": [old_slot]},
                )
                self.assertEqual(env.call("reschedule", env.practitioner_reschedule()), old_receipt)
                self.assertEqual(env.status(), 200)
                env.gateway.native_appointment_type_duration.assert_not_called()

    def test_opt_in_availability_uses_retained_duration_or_slot_fallback(self):
        env = NativeEnv()
        header = env.opt_in_visit_timing()
        env.appointment.duration = 30
        env.stub_slot_duration(15.0)
        native_duration = Mock(return_value=30)
        env.gateway.native_appointment_type_duration = native_duration
        result = env.call("availability", env.practitioner_availability())
        self.assertEqual(
            result,
            {
                "slots": [
                    {
                        "appointment_time": "10:00:00",
                        "end_time": "10:30:00",
                        "service_unit": "Room A",
                        "service_unit_label": "Front Room",
                        "visit_end_time": "10:30",
                    }
                ]
            },
        )
        header.assert_called_once_with("X-Clinic-Visit-Timing")
        native_duration.assert_not_called()
        self.assertEqual(env.appointment.duration, 30)
        self.assertEqual(env.save_calls, 0)

        env = NativeEnv()
        env.opt_in_visit_timing()
        env.appointment.duration = 0
        env.stub_slot_duration(0)
        result = env.call("availability", env.practitioner_availability())
        self.assertEqual(result["slots"][0]["visit_end_time"], "10:30")
        self.assertEqual(env.save_calls, 0)

        for label, configure in (
            ("other_fetch_from", lambda env: env.set_duration_refetch(fetch_from="patient.name")),
            ("fetch_if_empty", lambda env: env.set_duration_refetch(fetch_if_empty=1)),
            (
                "submitted",
                lambda env: (
                    env.set_duration_refetch(),
                    setattr(env.appointment, "docstatus", 1),
                ),
            ),
        ):
            env = NativeEnv()
            env.opt_in_visit_timing()
            env.appointment.duration = 30
            env.stub_slot_duration(15.0)
            configure(env)
            native_duration = Mock(return_value=30)
            env.gateway.native_appointment_type_duration = native_duration
            with self.subTest(metadata=label):
                result = env.call("availability", env.practitioner_availability())
                self.assertEqual(result["slots"][0]["visit_end_time"], "10:30")
                native_duration.assert_not_called()

    def test_opt_in_availability_queue_slot_reports_null_from_server_mode(self):
        env = NativeEnv()
        env.opt_in_visit_timing()
        env.set_duration_refetch()
        env.appointment.docstatus = 0
        env.appointment.duration = 15
        env.stub_slot_duration(15.0)
        original = env.availability

        def queued(appointment_date, practitioner, doc):
            result = original(appointment_date, practitioner, doc)
            result["slot_details"][0]["avail_slot"][0]["maximum_appointments"] = 2
            return result

        env.availability = queued
        env.appointment.appointment_based_on_check_in = 0
        native_duration = Mock(return_value=30)
        env.gateway.native_appointment_type_duration = native_duration
        result = env.call("availability", env.practitioner_availability())
        self.assertEqual(len(result["slots"]), 1)
        self.assertIn("visit_end_time", result["slots"][0])
        self.assertIsNone(result["slots"][0]["visit_end_time"])
        native_duration.assert_not_called()
        self.assertEqual(env.save_calls, 0)

    def test_opt_in_draft_refetch_empty_availability_skips_type_lookup(self):
        env = NativeEnv()
        env.opt_in_visit_timing()
        env.set_duration_refetch()
        env.appointment.docstatus = 0
        env.appointment.duration = 15
        env.gateway.native_appointment_type_duration = Mock(return_value=30)
        env.availability = lambda appointment_date, practitioner, doc: {"slot_details": []}
        result = env.call("availability", env.practitioner_availability())
        self.assertEqual(result, {"slots": []})
        env.gateway.native_appointment_type_duration.assert_not_called()
        self.assertEqual(env.save_calls, 0)

    def test_opt_in_draft_refetch_availability_uses_type_duration_and_omits_when_denied(self):
        env = NativeEnv()
        env.opt_in_visit_timing()
        env.set_duration_refetch()
        env.appointment.docstatus = 0
        env.appointment.duration = 15
        env.stub_slot_duration(15.0)
        duration = Mock(return_value=30)
        env.gateway.native_appointment_type_duration = duration
        result = env.call("availability", env.practitioner_availability())
        self.assertEqual(result["slots"][0]["visit_end_time"], "10:30")
        duration.assert_called_once_with("APPT-TYPE-1")
        self.assertEqual(env.appointment.duration, 15)
        self.assertEqual(env.save_calls, 0)

        for label, side_effect in (
            ("denied", None),
            ("raises", RuntimeError("type read denied")),
            ("invalid", None),
        ):
            env = NativeEnv()
            env.opt_in_visit_timing()
            env.set_duration_refetch()
            env.appointment.docstatus = 0
            env.appointment.duration = 15
            env.stub_slot_duration(15.0)
            if label == "denied":
                duration = Mock(return_value=None)
            elif label == "raises":
                duration = Mock(side_effect=side_effect)
            else:
                duration = Mock(return_value="30")
            env.gateway.native_appointment_type_duration = duration
            with self.subTest(type_duration=label):
                result = env.call("availability", env.practitioner_availability())
                self.assertEqual(len(result["slots"]), 1)
                self.assertEqual(result["slots"][0]["appointment_time"], "10:00:00")
                self.assertNotIn("visit_end_time", result["slots"][0])
                duration.assert_called_once_with("APPT-TYPE-1")
                self.assertEqual(env.save_calls, 0)

    def test_opt_in_availability_omits_timing_when_fields_unreadable(self):
        for masked in ("duration", "appointment_based_on_check_in"):
            env = NativeEnv()
            env.opt_in_visit_timing()
            env.set_duration_refetch()
            env.appointment.docstatus = 0
            env.appointment.duration = 15
            env.stub_slot_duration(15.0)
            env.frame.metas["Patient Appointment"].masks = [masked]
            duration = Mock(return_value=30)
            env.gateway.native_appointment_type_duration = duration
            with self.subTest(field=masked):
                result = env.call("availability", env.practitioner_availability())
                self.assertEqual(len(result["slots"]), 1)
                self.assertNotIn("visit_end_time", result["slots"][0])
                duration.assert_not_called()
                self.assertEqual(env.save_calls, 0)

    def test_opt_in_practitioner_reschedule_reports_verified_saved_timing(self):
        env = NativeEnv()
        header = env.opt_in_visit_timing()
        env.set_duration_refetch()
        env.appointment.duration = 30
        env.stub_slot_duration(15.0)
        native_duration = Mock(return_value=30)
        env.gateway.native_appointment_type_duration = native_duration
        result = env.call("reschedule", env.practitioner_reschedule())
        self.assertEqual(
            result,
            {
                "appointment_id": "APT-1",
                "modified": NEXT,
                "status": "Checked In",
                "appointment_date": "2026-11-26",
                "appointment_time": "10:00:00",
                "visit_end_time": "10:30",
            },
        )
        header.assert_called_once_with("X-Clinic-Visit-Timing")
        native_duration.assert_not_called()
        self.assertEqual(env.save_calls, 1)
        self.assertEqual(env.appointment.duration, 30)
        self.assertEqual(env.gateway.rollback_calls, 0)

        env = NativeEnv()
        env.opt_in_visit_timing()
        env.appointment.duration = 30
        env.stub_slot_duration(15.0)
        env.on_save = lambda doc: setattr(doc, "duration", 45)
        result = env.call("reschedule", env.practitioner_reschedule())
        self.assertEqual(result["visit_end_time"], "10:45")
        self.assertEqual(env.save_calls, 1)

        env = NativeEnv()
        env.opt_in_visit_timing()
        env.appointment.duration = 0
        env.stub_slot_duration(0)
        result = env.call("reschedule", env.practitioner_reschedule())
        self.assertEqual(result["visit_end_time"], "10:30")
        self.assertEqual(env.appointment.duration, 30)
        self.assertEqual(env.save_calls, 1)

        env = NativeEnv()
        env.opt_in_visit_timing()
        env.stub_slot_duration(15.0)
        original = env.availability

        def queued(appointment_date, practitioner, doc):
            result = original(appointment_date, practitioner, doc)
            result["slot_details"][0]["avail_slot"][0]["maximum_appointments"] = 2
            return result

        env.availability = queued
        result = env.call("reschedule", env.practitioner_reschedule())
        self.assertIn("visit_end_time", result)
        self.assertIsNone(result["visit_end_time"])
        self.assertEqual(env.appointment.appointment_based_on_check_in, 1)
        self.assertEqual(env.save_calls, 1)

    def test_opt_in_timing_omits_non_whole_invalid_or_cross_midnight_values(self):
        for label, from_time, to_time in (
            ("non_whole_start", timedelta(hours=10, seconds=30),
             timedelta(hours=10, minutes=30, seconds=30)),
            ("cross_midnight", timedelta(hours=23, minutes=45),
             timedelta(hours=23, minutes=59)),
        ):
            env = NativeEnv()
            env.opt_in_visit_timing()
            env.appointment.duration = 15 if label == "non_whole_start" else 20
            original = env.make_availability

            def shaped(appointment_date, practitioner, doc):
                result = original(appointment_date, practitioner, doc)
                result["slot_details"][0]["avail_slot"][0].update(
                    from_time=from_time, to_time=to_time, duration=15.0
                )
                return result

            env.availability = shaped
            with self.subTest(case=label):
                result = env.call("availability", env.practitioner_availability())
                self.assertEqual(len(result["slots"]), 1)
                self.assertNotIn("visit_end_time", result["slots"][0])

        for malformed in (15.5, 10**400, 1e308, float("inf"), float("nan")):
            env = NativeEnv()
            env.opt_in_visit_timing()
            env.appointment.duration = malformed
            with self.subTest(malformed_duration=malformed):
                result = env.call("availability", env.practitioner_availability())
                self.assertEqual(len(result["slots"]), 1)
                self.assertNotIn("visit_end_time", result["slots"][0])

        for value in (0, None, 10**400):
            env = NativeEnv()
            env.opt_in_visit_timing()
            env.appointment.duration = 30
            env.on_save = lambda doc, value=value: setattr(doc, "duration", value)
            with self.subTest(saved_duration=value):
                result = env.call("reschedule", env.practitioner_reschedule())
                self.assertEqual(result["status"], "Checked In")
                self.assertNotIn("visit_end_time", result)
                self.assertEqual(env.save_calls, 1)

        env = NativeEnv()
        env.opt_in_visit_timing()
        env.appointment.duration = 30
        env.on_save = lambda doc: setattr(doc, "appointment_based_on_check_in", None)
        result = env.call("reschedule", env.practitioner_reschedule())
        self.assertEqual(result["status"], "Checked In")
        self.assertNotIn("visit_end_time", result)
        self.assertEqual(env.save_calls, 1)

    def test_opt_in_does_not_change_cancel_other_modes_or_validation(self):
        env = NativeEnv()
        env.opt_in_visit_timing()
        self.assertEqual(
            env.call("cancel", env.target()),
            {
                "appointment_id": "APT-1",
                "modified": NEXT,
                "status": "Cancelled",
                "appointment_date": "2026-11-25",
                "appointment_time": "09:30:00",
            },
        )

        env = NativeEnv()
        env.opt_in_visit_timing()
        object.__setattr__(env.appointment, "appointment_for", "Department")
        self.assertEqual(
            env.call(
                "reschedule",
                env.target(appointment_date="2026-11-27", department="MED-2"),
            ),
            {
                "appointment_id": "APT-1",
                "modified": NEXT,
                "status": "Checked In",
                "appointment_date": "2026-11-27",
                "appointment_time": "09:30:00",
            },
        )

        env = NativeEnv()
        env.opt_in_visit_timing()
        env.gateway._settings["clinic_ui_production_reception_appointment_read"][
            "service_units"
        ] = ["Room A", "Room B"]
        object.__setattr__(env.appointment, "appointment_for", "Service Unit")
        self.assertEqual(
            env.call(
                "reschedule",
                env.target(appointment_date="2026-11-27", service_unit="Room B"),
            ),
            {
                "appointment_id": "APT-1",
                "modified": NEXT,
                "status": "Checked In",
                "appointment_date": "2026-11-27",
                "appointment_time": "09:30:00",
            },
        )

        env = NativeEnv()
        env.opt_in_visit_timing()
        self.assertEqual(
            env.call("reschedule", env.practitioner_reschedule(visit_end_time="10:30")),
            {"code": "VALIDATION"},
        )
        self.assertEqual(
            env.call("availability", env.practitioner_availability(visit_end_time="10:30")),
            {"code": "VALIDATION"},
        )
        self.assertEqual(env.save_calls, 0)
        self.assertEqual(env.availability_calls, [])

    def test_opt_in_keeps_stale_and_uncertain_responses_unchanged(self):
        env = NativeEnv()
        env.opt_in_visit_timing()
        stale = "2026-11-25T09:00:01.000000"
        self.assertEqual(
            env.call("reschedule", env.practitioner_reschedule(base_modified=stale)),
            {"code": "STALE_VERSION"},
        )
        self.assertEqual(
            env.call("availability", env.practitioner_availability(base_modified=stale)),
            {"code": "STALE_VERSION"},
        )
        self.assertEqual(env.status(), 409)
        self.assertEqual(env.save_calls, 0)
        self.assertEqual(env.gateway.rollback_calls, 0)

        env = NativeEnv()
        env.opt_in_visit_timing()
        locked = env.make_appointment()
        saved = env.make_appointment()
        saved.modified = "invalid"
        saved.appointment_date = "2026-11-26"
        saved.appointment_time = "10:00:00"
        env.appointment_doc_sequence = [env.appointment, locked, saved]
        result = env.call("reschedule", env.practitioner_reschedule())
        self.assertEqual(result, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(env.gateway.rollback_calls, 1)

    def test_cancel_dispatches_update_status_once_and_rolls_back_nested_failure(self):
        env = NativeEnv()
        result = env.call("cancel", env.target())
        self.assertEqual(
            result,
            {
                "appointment_id": "APT-1",
                "modified": NEXT,
                "status": "Cancelled",
                "appointment_date": "2026-11-25",
                "appointment_time": "09:30:00",
            },
        )
        self.assertEqual(env.status(), 200)
        self.assertEqual(env.update_calls, [("APT-1", "Cancelled")])
        self.assertEqual(env.frame.get_attr_calls, [UPDATE_STATUS])
        self.assertEqual(env.appointment.save_calls, 0)
        self.assertEqual(env.gateway.commit_calls, 0)
        self.assertEqual(env.gateway.rollback_calls, 0)

        env = NativeEnv()
        native = env.run_update_status

        def failing_link(appointment_id, status):
            native(appointment_id, status)
            raise RuntimeError("nested cancellation failed")

        rollback = env.gateway.rollback
        def rollback_partial_write():
            self.assertEqual(env.appointment.status, "Cancelled")
            rollback()
            env.appointment.status = "Checked In"

        env.update_status = failing_link
        env.gateway.rollback = rollback_partial_write
        result = env.call("cancel", env.target())
        self.assertEqual(result, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(env.status(), 409)
        self.assertEqual(env.update_calls, [("APT-1", "Cancelled")])
        self.assertEqual(env.appointment.save_calls, 0)
        self.assertEqual(env.gateway.rollback_calls, 1)
        self.assertEqual(env.gateway.commit_calls, 0)
        self.assertNotIn("nested", repr(result))
        self.assertEqual(env.appointment.status, "Checked In")

    def test_failed_rollback_escapes_to_framework(self):
        env = NativeEnv()
        env.update_error = RuntimeError("nested cancellation failed")
        env.gateway.rollback = Mock(side_effect=RuntimeError("rollback failed"))
        with self.assertRaisesRegex(RuntimeError, "rollback failed"):
            env.call("cancel", env.target())
        env.gateway.rollback.assert_called_once_with()
        self.assertEqual(env.update_calls, [("APT-1", "Cancelled")])
        self.assertEqual(env.gateway.write_responses, [])

    def test_cancel_rejects_extra_fields_and_masked_source(self):
        env = NativeEnv()
        self.assertEqual(env.call("cancel", env.target(reason="because")), {"code": "VALIDATION"})
        self.assertEqual(env.update_calls, [])

        env = NativeEnv()
        env.frame.metas["Patient Appointment"].masks = ["department"]
        with self.assertRaises(Denied):
            env.call("cancel", env.target())
        self.assertEqual(env.update_calls, [])

    def test_readback_failure_after_dispatch_rolls_back_as_uncertain(self):
        env = NativeEnv()
        env.get_doc_error = None
        calls = {"count": 0}
        original = env.frame.get_doc

        def failing_readback(doctype, name, **kwargs):
            if doctype == "Patient Appointment":
                calls["count"] += 1
                if calls["count"] >= 3:
                    raise RuntimeError("readback unavailable")
            return original(doctype, name, **kwargs)

        env.frame.get_doc = failing_readback
        result = env.call("cancel", env.target())
        self.assertEqual(result, {"code": "WRITE_UNCERTAIN"})
        self.assertEqual(env.update_calls, [("APT-1", "Cancelled")])
        self.assertEqual(env.gateway.rollback_calls, 1)
        self.assertEqual(env.gateway.commit_calls, 0)


    def test_rpc_reads_direct_json_post_and_binds_header_csrf_only(self):
        env = NativeEnv()
        data = env.target(field="practitioner", txt="")
        request = SimpleNamespace(method="POST", args={}, form={}, is_json=True,
                                  get_json=Mock(return_value=data))
        frappe = SimpleNamespace(request=request, whitelist=lambda **kwargs: lambda fn: fn,
                                 get_request_header=Mock(return_value=CSRF))
        module = "clinic_ui.api.reception_appointment_changes"
        patient_api = "clinic_ui.api.patients"
        with patch.dict(sys.modules, {"frappe": frappe}):
            api = importlib.import_module(module)
            # The shared request helpers may already be bound to another test's Frappe.
            patients = sys.modules[patient_api]
            with patch.object(api, "Gateway", return_value=env.gateway), \
                 patch.object(patients, "Gateway", return_value=env.gateway), \
                 patch.object(patients, "frappe", frappe):
                self.assertEqual(api.options(**data)["options"][1], {"id": "PR-2", "label": "Dr Two"})
                frappe.get_request_header.assert_called_once_with("X-Frappe-CSRF-Token")
                for field, invalid in (("args", {"appointment_id": "APT-2"}),
                                       ("form", {"appointment_id": "APT-2"}),
                                       ("is_json", False)):
                    with patch.object(request, field, invalid), self.assertRaises(Denied):
                        api.options(**data)
                frappe.get_request_header.return_value = None
                with self.assertRaises(Denied):
                    api.options(**data)


if __name__ == "__main__":
    unittest.main()

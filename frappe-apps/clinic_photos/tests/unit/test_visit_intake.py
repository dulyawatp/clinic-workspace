"""Private visit intake contracts with narrow native-document fakes."""

import base64
import importlib
import sys
import types
from unittest.mock import Mock, patch

import pytest
from clinic_photos.publication.contracts import PublicationValidationError

PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGM4wcUFAAJ6AN1n"
    "J0J9AAAAAElFTkSuQmCC"
)


@pytest.fixture
def env():
    frappe = types.ModuleType("frappe")
    frappe.PermissionError = PermissionError
    frappe.ValidationError = ValueError
    frappe.session = types.SimpleNamespace(user="doctor")
    frappe.local = types.SimpleNamespace(site="site.test")
    frappe.conf = {"clinic_visit_photos_enabled": True, "clinic_visit_photos_site": "site.test"}
    appointment = types.SimpleNamespace(name="A", patient="P", creation="ac", practitioner="DR")
    visit = types.SimpleNamespace(appointment_creation="ac", patient_creation="pc",
                                  active_grant_audit="grant", consent_granted=1)
    encounter = types.SimpleNamespace(name="E", creation="ec")
    frappe.get_doc = Mock(return_value=encounter)
    with patch.dict(sys.modules, {"frappe": frappe}):
        sys.modules.pop("clinic_photos.visit.intake", None)
        intake = importlib.import_module("clinic_photos.visit.intake")
        with patch.object(intake.actor, "require_visit_actor", return_value="doctor") as actor, \
             patch.object(intake.state, "lock_visit", return_value=(appointment, visit)) as lock, \
             patch.object(intake.capture, "check_slot_availability") as check, \
             patch.object(intake, "_require_current_production_role"), \
             patch.object(intake.journal, "stage_submission", return_value="submitted") as stage, \
             patch.object(intake.frappe_context, "get_save_operation_by_identity", return_value=None):
            yield types.SimpleNamespace(intake=intake, frappe=frappe, appointment=appointment,
                visit=visit, encounter=encounter, actor=actor, lock=lock, check=check, stage=stage)
        sys.modules.pop("clinic_photos.visit.intake", None)


def payload(**changes):
    return {"appointment": "A", "slot": "Before", "body_area": "Arm",
            "viewpoint": "Front", "request_key": "request-key-0001",
            "image_base64": PNG, **changes}


def test_before_derives_authority_and_stages_typed_request(env):
    assert env.intake.stage_visit_upload(payload()) == "submitted"
    request = env.stage.call_args.args[0]
    binding = request.visit_binding
    assert (binding.patient, binding.grant_audit) == ("P", "grant")
    assert (binding.appointment_creation, binding.patient_creation) == ("ac", "pc")
    assert binding.encounter is None
    assert request.image_bytes == base64.b64decode(PNG)
    env.check.assert_called_once_with(binding)
    assert env.stage.call_args.kwargs == {"actor": "doctor", "site": "site.test"}

def test_rec_stamps_server_scope_after_visit_lock_before_staging(env):
    from clinic_photos.publication.contracts import BeforeScope
    order = []
    env.actor.side_effect = lambda **kw: order.append("actor") or "doctor"
    env.lock.side_effect = lambda *a: order.append("visit") or (env.appointment, env.visit)
    scope = BeforeScope(version=1, kind="REC", clinic_date="2026-11-25", company="Clinic")
    with patch.object(env.intake, "_reception_scope", create=True,
                      side_effect=lambda appointment: order.append("scope") or scope):
        env.intake.stage_visit_upload(payload(), production_role="REC")
    assert order == ["actor", "visit", "scope"]
    assert env.stage.call_args.args[0].visit_binding.before_scope == scope

def test_rec_outside_queue_never_stages(env):
    with patch.object(env.intake, "_reception_scope", create=True, side_effect=PermissionError):
        with pytest.raises(PermissionError):
            env.intake.stage_visit_upload(payload(), production_role="REC")
    env.check.assert_not_called()
    env.stage.assert_not_called()

def test_rec_scope_rechecks_both_authorities_on_same_locked_appointment(env):
    appointments = types.ModuleType("clinic_ui.endpoints.appointments")
    appointments.require_reception_mutation_scope = Mock(return_value=("2026-11-25", "Clinic"))
    appointments.require_reception_worker_scope = Mock()
    gateway_module = types.ModuleType("clinic_ui.runtime.frappe_gateway")
    gateway = object()
    gateway_module.Gateway = Mock(return_value=gateway)
    modules = {"clinic_ui": types.ModuleType("clinic_ui"),
               "clinic_ui.endpoints": types.ModuleType("clinic_ui.endpoints"),
               "clinic_ui.runtime": types.ModuleType("clinic_ui.runtime"),
               "clinic_ui.endpoints.appointments": appointments,
               "clinic_ui.runtime.frappe_gateway": gateway_module}
    with patch.dict(sys.modules, modules):
        scope = env.intake._reception_scope(env.appointment)
    appointments.require_reception_mutation_scope.assert_called_once_with(
        gateway, "A", locked=env.appointment, require_rec=True)
    appointments.require_reception_worker_scope.assert_called_once_with(gateway, env.appointment, scope)
    assert (scope.kind, scope.clinic_date, scope.company) == ("REC", "2026-11-25", "Clinic")

@pytest.mark.parametrize("role,expected", [("DOC", "non_REC"), ("ADM", "non_REC"), (None, None)])
def test_before_classification_preserves_legacy(env, role, expected):
    env.intake.stage_visit_upload(payload(), production_role=role)
    scope = env.stage.call_args.args[0].visit_binding.before_scope
    assert (scope.kind if scope else None) == expected
    if role is None:
        env.intake._require_current_production_role.assert_not_called()
    else:
        env.intake._require_current_production_role.assert_called_once_with(role)

@pytest.mark.parametrize("role", ["DOC", "ADM"])
def test_non_rec_role_revocation_refuses_before_staging(env, role):
    with patch.object(env.intake, "_require_current_production_role", create=True,
                      side_effect=PermissionError):
        with pytest.raises(PermissionError):
            env.intake.stage_visit_upload(payload(), production_role=role)
    env.stage.assert_not_called()

def test_after_never_stamped(env):
    env.intake.stage_visit_upload(payload(slot="After", encounter="E"), production_role="DOC")
    assert env.stage.call_args.args[0].visit_binding.before_scope is None

def test_legacy_replay_retains_original_unclassified_binding(env):
    from clinic_photos.access import frappe_context
    from clinic_photos.publication.contracts import BeforeScope, SaveRequest, VisitBinding, VISIT_ORIGINAL_CREATE
    legacy = VisitBinding(appointment="A", patient="P", slot="Before", encounter=None,
                          body_area="Arm", viewpoint="Front", appointment_creation="ac",
                          patient_creation="pc", encounter_creation=None, grant_audit="grant")
    request = SaveRequest(kind=VISIT_ORIGINAL_CREATE, request_key="request-key-0001",
                          image_bytes=base64.b64decode(PNG), visit_binding=legacy)
    operation = types.SimpleNamespace(id="existing", actor="doctor", site="site.test",
                                      kind=VISIT_ORIGINAL_CREATE, request_key=request.request_key,
                                      request=request)
    scope = BeforeScope(version=1, kind="REC", clinic_date="2026-11-25", company="Clinic")
    with patch.object(env.intake, "_reception_scope", return_value=scope), \
         patch.object(frappe_context, "get_save_operation_by_identity", return_value={"name": "existing"}) as lookup, \
         patch.object(env.intake.journal, "load_verified_operation", return_value=operation) as load, \
         patch.object(env.intake.journal, "require_visit_authorization") as authorize, \
         patch.object(env.intake.journal, "_resolve_existing", return_value="existing") as resolve:
        assert env.intake.stage_visit_upload(payload(), production_role="REC") == "existing"
    assert lookup.call_args.kwargs.get("for_update", False) is False
    assert load.call_args.kwargs.get("for_update", False) is False
    authorize.assert_called_once_with(request, "doctor", "site.test")
    resolve.assert_called_once_with({"name": "existing"}, env.intake.journal.payload_digest(request))
    env.stage.assert_not_called()


def test_private_intake_passes_optional_created_callback(env):
    callback = Mock()
    env.intake.stage_visit_upload(payload(), on_created=callback)
    assert env.stage.call_args.kwargs == {"actor": "doctor", "site": "site.test", "on_created": callback}


def test_after_locks_encounter_before_visit_and_uses_native_creation(env):
    order = []
    env.actor.side_effect = lambda **kw: order.append("actor") or "doctor"
    env.frappe.get_doc.side_effect = lambda *a, **kw: order.append("encounter") or env.encounter
    env.lock.side_effect = lambda *a: order.append("visit") or (env.appointment, env.visit)
    env.intake.stage_visit_upload(payload(slot="After", encounter="E"))
    assert order == ["actor", "encounter", "visit"]
    assert env.stage.call_args.args[0].visit_binding.encounter_creation == "ec"
    env.actor.assert_called_once_with(doctor=True)


def test_appointment_only_after_stamps_native_practitioner_without_loading_encounter(env):
    assert env.intake.stage_visit_upload(payload(slot="After"), production_role="DOC") == "submitted"
    binding = env.stage.call_args.args[0].visit_binding
    assert (binding.appointment, binding.patient, binding.doctor_practitioner) == ("A", "P", "DR")
    assert binding.encounter is binding.encounter_creation is None
    env.frappe.get_doc.assert_not_called()
    env.check.assert_called_once_with(binding)


@pytest.mark.parametrize("change", [
    {"patient": "attacker"}, {"grant_audit": "attacker"}, {"storage_key": "bad"},
    {"filename": "patient.jpg"}, {"slot": "Before", "encounter": "E"},
    {"slot": "After", "encounter": None}, {"slot": "After", "encounter": ""},
    {"slot": "After", "doctor_practitioner": "DR"}, {"appointment": " A"}, {"image_base64": "!!!"},
])
def test_rejects_untrusted_shape_without_staging(env, change):
    with pytest.raises(PublicationValidationError):
        env.intake.stage_visit_upload(payload(**change))
    env.stage.assert_not_called()


def test_occupied_slot_and_missing_grant_never_stage(env):
    env.check.side_effect = PermissionError("occupied")
    with pytest.raises(PermissionError):
        env.intake.stage_visit_upload(payload())
    env.check.assert_called_once()
    env.stage.assert_not_called()
    env.check.side_effect = None
    env.visit.active_grant_audit = None
    with pytest.raises(PermissionError):
        env.intake.stage_visit_upload(payload())
    env.stage.assert_not_called()


def test_retry_delegates_conflict_to_journal_only_while_slot_vacant(env):
    conflict = RuntimeError("journal conflict")
    env.stage.side_effect = ["same-id", "same-id", conflict]
    assert env.intake.stage_visit_upload(payload()) == "same-id"
    assert env.intake.stage_visit_upload(payload()) == "same-id"
    with pytest.raises(RuntimeError, match="journal conflict"):
        env.intake.stage_visit_upload(payload(body_area="Leg"))
    assert env.check.call_count == 3


def test_gate_and_actor_mismatch_deny_before_staging(env):
    env.frappe.conf["clinic_visit_photos_site"] = "another.test"
    with pytest.raises(PermissionError):
        env.intake.stage_visit_upload(payload())
    env.actor.assert_not_called()
    env.frappe.conf["clinic_visit_photos_site"] = "site.test"
    env.actor.return_value = "another-user"
    with pytest.raises(PermissionError):
        env.intake.stage_visit_upload(payload())
    env.stage.assert_not_called()

"""Receptionist original-read proof, using isolated Frappe fixture adapters."""
import importlib
import hashlib
import sys
import types
from dataclasses import replace
from unittest.mock import Mock, call

import pytest

from clinic_photos.publication.contracts import BeforeScope, VisitBinding, VISIT_ORIGINAL_CREATE
from test_async_publication_staging import PNG_BYTES


@pytest.fixture
def env(monkeypatch):
    frappe = types.ModuleType("frappe")
    frappe.PermissionError = PermissionError
    frappe.whitelist = lambda **kwargs: lambda fn: fn
    frappe.session = types.SimpleNamespace(user="reception")
    frappe.local = types.SimpleNamespace(site="site")
    frappe.conf = {"clinic_visit_photos_enabled": True, "clinic_visit_photos_site": "site"}
    frappe.db = types.SimpleNamespace(transaction_writes=0)
    frappe.throw = lambda msg, exc=ValueError: (_ for _ in ()).throw(exc(msg))
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    from clinic_photos.visit import capture
    key = "/private/files/clinic-visit-photo-" + "a" * 32 + ".png"
    binding = VisitBinding(appointment="A", patient="P", slot="Before", encounter=None,
                           body_area="Arm", viewpoint="Front", appointment_creation="ac",
                           patient_creation="pc", encounter_creation=None, grant_audit="G")
    slot_name = capture.slot_key("A", "Before")
    slot = types.SimpleNamespace(name=slot_name, slot_key=slot_name, appointment="A",
        patient="P", slot="Before", appointment_creation="ac", patient_creation="pc",
        body_area="Arm", viewpoint="Front", operation="OP", photo="PHOTO",
        photo_creation="2026-11-22 12:00:00.123456", file_name="FILE",
        file_creation="2026-11-22 12:00:01.123456")
    appointment = types.SimpleNamespace(name="A", patient="P", creation="ac")
    patient = types.SimpleNamespace(name="P", creation="pc")
    photo = types.SimpleNamespace(name="PHOTO", patient_reference="P", original_file="FILE",
        storage_key=key, original_sha256=hashlib.sha256(PNG_BYTES).hexdigest(), creation=slot.photo_creation)
    file = types.SimpleNamespace(name="FILE", file_url=key, is_private=1,
        attached_to_doctype="Clinic Photo", attached_to_name="PHOTO", attached_to_field=None,
        creation=slot.file_creation, file_size=len(PNG_BYTES), file_name=key.rsplit("/", 1)[-1], owner="reception")
    reservation = types.SimpleNamespace(key=key, expected_sha256=photo.original_sha256, expected_size=len(PNG_BYTES),
                                         visit_binding=binding, actor="reception", site="site")
    published = types.SimpleNamespace(domain_doctype="Clinic Photo", domain_name="PHOTO",
        file_name="FILE", creation_identity="1:2", reservation=reservation)
    operation = types.SimpleNamespace(id="OP", actor="reception", site="site",
        kind=VISIT_ORIGINAL_CREATE, state="PUBLISHED",
        request=types.SimpleNamespace(visit_binding=binding), published=published)
    docs = {("Patient Appointment", "A"): appointment, ("Patient", "P"): patient,
            (capture.SLOT, slot_name): slot, ("Clinic Photo", "PHOTO"): photo, ("File", "FILE"): file}
    frappe.get_doc = Mock(side_effect=lambda dt, name: docs[(dt, name)])
    frappe.get_list = Mock(side_effect=lambda dt, **kw: [{"name": kw["filters"]["name"]}])
    frappe.has_permission = Mock(return_value=True)
    user = {"name": "reception", "enabled": 1, "user_type": "System User"}
    row = {"name": "OP", "actor": "reception", "site": "site",
           "kind": VISIT_ORIGINAL_CREATE, "state": "PUBLISHED"}
    frappe.db.get_value = Mock(side_effect=lambda dt, name, fields, **kw:
        user if dt == "User" else row if dt == "Clinic Photo Save Operation" else None)
    roles = Mock(return_value=[("Receptionist",)])
    frappe.db.get_values = roles
    consent = {"name": "A", "appointment": "A", "patient": "P",
               "appointment_snapshot": "A", "patient_snapshot": "P",
               "appointment_creation": "ac", "patient_creation": "pc",
               "consent_granted": 1, "active_grant_audit": "G"}
    audit = types.SimpleNamespace(name="G", appointment="A", patient="P", action="Granted", attested=1)
    docs[("Clinic Visit Photo Consent Audit", "G")] = audit
    frappe.db.get_value.side_effect = lambda dt, name, fields, **kw: (
        user if dt == "User" else row if dt == "Clinic Photo Save Operation"
        else consent if dt == "Clinic Visit Photo State" else None)
    module = importlib.import_module("clinic_photos.visit.reception_read")
    verify = Mock(return_value=operation)
    monkeypatch.setattr(module.journal, "load_verified_operation", verify)
    annotation_read = importlib.import_module("clinic_photos.visit.annotation_read")
    read = Mock(return_value=PNG_BYTES)
    monkeypatch.setattr(annotation_read, "read_verified_original_bytes", read)
    monkeypatch.setattr(module, "frappe", frappe)
    return types.SimpleNamespace(module=module, frappe=frappe, slot=slot, photo=photo,
        file=file, row=row, user=user, operation=operation, verify=verify, read=read,
        consent=consent, audit=audit, appointment=appointment, roles=roles)


def test_own_before_resolves_exact_proof_and_rechecks(env):
    assert env.module.read_own_before("A") == (PNG_BYTES, "image/png")
    assert env.verify.call_count == 2
    reservation = env.operation.published.reservation
    env.read.assert_called_once_with(
        "site", reservation.key, reservation.expected_size,
        env.operation.published.creation_identity, reservation.expected_sha256,
    )


def test_own_before_reads_native_roles_twice(env):
    assert env.module.read_own_before("A") == (PNG_BYTES, "image/png")

    role_read = call(
        "Has Role", {"parent": "reception", "parenttype": "User"}, "role",
        order_by="name asc", cache=False,
    )
    assert env.frappe.db.get_values.call_args_list == [role_read, role_read]


def test_enrolled_reception_without_legacy_role_rechecks_proof(env):
    env.roles.return_value = [("Healthcare Administrator",)]
    current = Mock()
    assert env.module.read_own_before("A", enrolled_reception=True, current_authority=current) == (PNG_BYTES, "image/png")
    assert env.verify.call_count == 2
    current.assert_called_once_with()
    calls = [call for call in env.frappe.db.get_value.call_args_list if call.args[0] == "Clinic Visit Photo State"]
    assert len(calls) == 2
    assert calls[0].kwargs.get("for_update", False) is False
    assert calls[1].kwargs["for_update"] is True and calls[1].kwargs["wait"] is False and calls[1].kwargs["cache"] is False


@pytest.fixture
def covering_reception(env):
    viewer = "reception-covering-shift"
    env.frappe.session.user = viewer
    env.user["name"] = viewer
    env.roles.return_value = [("Healthcare Administrator",)]
    _set_before_scope(env, BeforeScope(1, "REC", "2026-11-22", "Clinic One"))
    return env


def _set_before_scope(env, scope):
    binding = replace(env.operation.request.visit_binding, before_scope=scope)
    env.operation.request.visit_binding = env.operation.published.reservation.visit_binding = binding


@pytest.fixture
def covering_route(covering_reception, monkeypatch):
    from clinic_photos.api import visit_photos
    from clinic_ui.endpoints import appointments, production_read
    from clinic_ui.runtime import production_site

    env = covering_reception
    env.frappe.conf["clinic_ui_production_read_enabled"] = True
    env.frappe.session.sid = "test-session"
    env.session_row = {"sid": "test-session", "user": env.frappe.session.user, "status": "Active"}
    env.duplicate_session = False
    view = types.SimpleNamespace(user=env.frappe.session.user)
    env.authorize = Mock(return_value=(None, view, "REC", ("Healthcare Administrator",)))
    env.detail = Mock(return_value={"reception_intake_eligible": True})
    env.locked = types.SimpleNamespace(**vars(env.appointment), service_unit="intake", company="Clinic One")
    env.contended = None
    get_value = env.frappe.db.get_value.side_effect
    get_doc = env.frappe.get_doc.side_effect

    def lookup(doctype, name, fields, **kwargs):
        if doctype in ("Patient Appointment", "Healthcare Service Unit"):
            assert kwargs == {"cache": False, "for_update": True, "wait": False}
            env.read.assert_called_once()
            if env.contended == doctype:
                raise RuntimeError("lock unavailable")
            return env.locked.name if doctype == "Patient Appointment" else env.locked.service_unit
        return get_value(doctype, name, fields, **kwargs)

    def sessions(*args, **kwargs):
        env.read.assert_called_once()
        if env.contended == "Sessions":
            raise RuntimeError("lock unavailable")
        if env.session_row is None:
            return []
        return [env.session_row, env.session_row.copy()] if env.duplicate_session else [env.session_row]

    def doc(doctype, name, **kwargs):
        if doctype == "Patient Appointment" and kwargs.get("for_update"):
            env.read.assert_called_once()
            return env.locked
        return get_doc(doctype, name)

    def current_scope(gateway, appointment, *, locked, require_rec):
        assert require_rec is True and locked is env.locked and appointment == "A"
        if locked.service_unit != "intake":
            raise PermissionError("outside visit scope")
        return "2026-12-05", locked.company

    env.frappe.db.get_value.side_effect = lookup
    env.sessions = Mock(side_effect=sessions)
    reads = {"Has Role": env.roles, "Sessions": env.sessions}
    env.frappe.db.get_values = lambda doctype, *args, **kwargs: reads[doctype](doctype, *args, **kwargs)
    env.frappe.get_doc.side_effect = doc
    wrappers = types.ModuleType("werkzeug.wrappers")
    wrappers.Response = lambda data, content_type: types.SimpleNamespace(
        data=data, content_type=content_type, headers={})
    monkeypatch.setitem(sys.modules, "werkzeug.wrappers", wrappers)
    monkeypatch.setattr(visit_photos.photo_save, "require_post", lambda: None)
    monkeypatch.setattr(visit_photos.photo_save, "require_native_session", lambda: None)
    monkeypatch.setattr(production_site, "enrolled", lambda *args: True)
    monkeypatch.setattr(production_read, "authorize_if_selected", env.authorize)
    monkeypatch.setattr(appointments, "appointment_detail", env.detail)
    monkeypatch.setattr(appointments, "require_reception_mutation_scope", current_scope)
    env.request = lambda: visit_photos.read_own_before({"appointment": "A"})
    return env


def test_enrolled_reception_can_read_same_visit_before_from_another_uploader(covering_route):
    env = covering_route
    image = env.request()

    assert (image.data, image.content_type) == (PNG_BYTES, "image/png")
    assert image.headers["Cache-Control"] == "no-store"
    assert env.operation.actor == env.file.owner == "reception"


def test_cross_uploader_queries_session_without_default_ordering(covering_route):
    env = covering_route
    assert env.request().data == PNG_BYTES
    env.sessions.assert_called_once_with(
        "Sessions", {"sid": "test-session"}, ["sid", "user", "status"],
        as_dict=True, cache=False, for_update=True, wait=False, order_by=None, limit=2,
    )


def test_cross_uploader_rejects_duplicate_exact_session_rows(covering_route):
    env = covering_route
    env.duplicate_session = True
    with pytest.raises(PermissionError, match="^Visit photo request unavailable$"):
        env.request()
    env.read.assert_called_once()


@pytest.mark.parametrize("flag", [{}, {"reception_intake_eligible": 1}])
def test_patient_read_without_eligible_visit_cannot_open_storage(covering_route, flag):
    env = covering_route
    env.detail.return_value = flag
    with pytest.raises(PermissionError, match="^Visit photo request unavailable$"):
        env.request()
    assert any(call.args[0] == "Patient" for call in env.frappe.has_permission.call_args_list)
    assert env.detail.call_args.args[1] == "A"
    env.read.assert_not_called()


@pytest.mark.parametrize("scope", [None, BeforeScope(1, "non_REC", None, None)])
def test_cross_uploader_requires_rec_capture_scope(covering_route, scope):
    env = covering_route
    _set_before_scope(env, scope)
    with pytest.raises(PermissionError, match="^Visit photo request unavailable$"):
        env.request()
    env.read.assert_not_called()


def test_cross_uploader_cannot_view_after_visit_moves_to_another_clinic(covering_route):
    env = covering_route

    def read(*args):
        env.locked.company = "Clinic Two"
        return PNG_BYTES

    env.read.side_effect = read
    with pytest.raises(PermissionError, match="^Visit photo request unavailable$"):
        env.request()
    env.read.assert_called_once()


@pytest.mark.parametrize("change", ["logout", "inactive", "viewer", "sid", "request_sid", "lock"])
def test_cross_uploader_discards_bytes_without_same_active_native_session(covering_route, change):
    env = covering_route

    def read(*args):
        if change == "logout":
            env.session_row = None
        elif change == "inactive":
            env.session_row["status"] = "Expired"
        elif change == "viewer":
            env.session_row["user"] = "other-viewer"
        elif change == "sid":
            env.session_row["sid"] = "another-session"
        elif change == "request_sid":
            env.frappe.session.sid = "another-session"
        else:
            env.contended = "Sessions"
        return PNG_BYTES

    env.read.side_effect = read
    with pytest.raises(PermissionError, match="^Visit photo request unavailable$"):
        env.request()
    env.read.assert_called_once()


@pytest.mark.parametrize("change", [
    "scope", "role", "consent", "uploader", "creation", "patient", "appointment_lock", "unit_lock",
])
def test_cross_uploader_read_discards_bytes_after_state_changes(covering_route, change):
    env = covering_route

    def read(*args):
        if change == "scope":
            env.locked.service_unit = "out-of-scope"
        elif change == "role":
            env.authorize.return_value = None
        elif change == "consent":
            env.consent["consent_granted"] = 0
        elif change == "uploader":
            env.row["actor"] = env.operation.actor = env.file.owner = "replacement"
            env.operation.published.reservation.actor = "replacement"
        elif change == "creation":
            env.locked.creation = "different-generation"
        elif change == "patient":
            env.locked.patient = "different-patient"
        elif change == "appointment_lock":
            env.contended = "Patient Appointment"
        else:
            env.contended = "Healthcare Service Unit"
        return PNG_BYTES

    env.read.side_effect = read
    with pytest.raises(PermissionError, match="^Visit photo request unavailable$"):
        env.request()
    env.read.assert_called_once()


@pytest.mark.parametrize("field", ["journal", "verified", "reservation", "file"])
def test_cross_uploader_read_denies_inconsistent_uploader_proof(covering_route, field):
    env = covering_route
    if field == "journal": env.row["actor"] = "other"
    if field == "verified": env.operation.actor = "other"
    if field == "reservation": env.operation.published.reservation.actor = "other"
    if field == "file": env.file.owner = "other"
    with pytest.raises(PermissionError, match="^Visit photo request unavailable$"):
        env.request()
    env.read.assert_not_called()


def test_legacy_reception_cannot_read_another_upload(covering_route):
    env = covering_route
    env.frappe.conf["clinic_ui_production_read_enabled"] = False
    env.roles.return_value = [("Receptionist",)]
    with pytest.raises(PermissionError, match="^Visit photo request unavailable$"):
        env.request()
    env.read.assert_not_called()


@pytest.mark.parametrize("failure", ["revoked", "replaced", "audit", "identity"])
def test_enrolled_consent_must_match_immutable_grant(env, failure):
    if failure == "revoked": env.consent["consent_granted"] = 0
    if failure == "replaced": env.consent["active_grant_audit"] = "other"
    if failure == "audit": env.audit.attested = 0
    if failure == "identity": env.consent["patient_creation"] = "other"
    with pytest.raises(ValueError):
        env.module.read_own_before("A", enrolled_reception=True, current_authority=Mock())
    env.read.assert_not_called()


@pytest.mark.parametrize("failure", ["revoked", "replaced", "authority"])
def test_enrolled_final_current_checks_deny_after_io(env, failure):
    current = Mock(side_effect=ValueError("denied") if failure == "authority" else None)
    def read(*args):
        if failure == "revoked": env.consent["consent_granted"] = 0
        if failure == "replaced": env.consent["active_grant_audit"] = "other"
        return PNG_BYTES
    env.read.side_effect = read
    with pytest.raises(ValueError):
        env.module.read_own_before("A", enrolled_reception=True, current_authority=current)
    current.assert_called_once_with()


def test_enrolled_final_locks_follow_io_and_second_proof(env):
    events = []
    get_value = env.frappe.db.get_value.side_effect
    def get(*args, **kwargs):
        if args[0] == "Clinic Visit Photo State":
            events.append("current consent" if kwargs.get("for_update") else "initial consent")
        return get_value(*args, **kwargs)
    env.frappe.db.get_value.side_effect = get
    env.verify.side_effect = lambda *args: (events.append("proof"), env.operation)[1]
    env.read.side_effect = lambda *args: (events.append("io"), PNG_BYTES)[1]
    env.module.read_own_before("A", enrolled_reception=True,
                               current_authority=lambda: events.append("current actor"))
    assert events == ["proof", "initial consent", "io", "proof", "current actor", "current consent"]


@pytest.mark.parametrize("failure", ["other", "unreadable", "privileged", "administrator", "file_owner"])
def test_enrolled_reception_still_denies_ineligible_reads(env, failure):
    env.roles.return_value = [("Healthcare Administrator",)]
    if failure == "other": env.row["actor"] = "other"
    if failure == "unreadable": env.frappe.has_permission.return_value = False
    if failure == "privileged": env.roles.return_value.append(("System Manager",))
    if failure == "administrator": env.roles.return_value.append(("Administrator",))
    if failure == "file_owner": env.file.owner = "other"
    with pytest.raises(ValueError):
        env.module.read_own_before("A", enrolled_reception=True, current_authority=Mock())
    env.read.assert_not_called()


def test_enrolled_reception_rechecks_authority_after_bytes(env):
    env.roles.return_value = [("Healthcare Administrator",)]
    def read(*args):
        env.roles.return_value.append(("System Manager",))
        return PNG_BYTES
    env.read.side_effect = read
    with pytest.raises(ValueError):
        env.module.read_own_before("A", enrolled_reception=True, current_authority=Mock())


@pytest.mark.parametrize("failure", ["other", "role", "disabled", "query", "doc",
                                     "old", "photo_generation", "file_generation",
                                     "pending", "tamper"])
def test_denies_ineligible_or_tampered_read_before_bytes(env, failure):
    if failure == "other": env.row["actor"] = "other"
    if failure == "role": env.roles.return_value = [("Physician",)]
    if failure == "disabled": env.user["enabled"] = 0
    if failure == "query": env.frappe.get_list.side_effect = lambda *args, **kwargs: []
    if failure == "doc": env.frappe.has_permission.return_value = False
    if failure == "old": env.slot.photo_creation = ""
    if failure == "photo_generation": env.photo.creation = "2026-11-22 12:00:00"
    if failure == "file_generation": env.file.creation = "2026-11-22 12:00:00"
    if failure == "pending": env.row["state"] = "PREPARED"
    if failure == "tamper": env.file.attached_to_name = "OTHER"
    with pytest.raises(Exception):
        env.module.read_own_before("A")
    env.read.assert_not_called()
    if failure in ("other", "pending"):
        env.verify.assert_not_called()


def test_denies_changed_authority_after_bytes(env):
    def read(*args):
        env.row["actor"] = "other"
        return PNG_BYTES
    env.read.side_effect = read
    with pytest.raises(Exception):
        env.module.read_own_before("A")


def test_denies_tampered_bytes(env):
    env.read.return_value = b"x" * len(PNG_BYTES)
    with pytest.raises(Exception):
        env.module.read_own_before("A")


def test_denies_unavailable_journal_or_private_bytes(env):
    env.verify.side_effect = ValueError("missing staging")
    with pytest.raises(Exception):
        env.module.read_own_before("A")
    env.read.assert_not_called()
    env.verify.side_effect = None
    env.read.side_effect = ValueError("missing bytes")
    with pytest.raises(Exception):
        env.module.read_own_before("A")


def test_patient_query_and_native_read_are_required(env):
    env.frappe.get_list.side_effect = lambda dt, **kw: (
        [] if dt == "Patient" else [{"name": kw["filters"]["name"]}]
    )
    with pytest.raises(Exception):
        env.module.read_own_before("A")
    env.read.assert_not_called()

"""Offline finish and review tests using the real gate and target checks."""

from types import SimpleNamespace as Doc
from unittest import mock

import pytest

from clinic_ui.endpoints import owner_doctor_finish as finish


@pytest.fixture(params=[False, True], ids=["publish", "reuse"])
def lane(request, monkeypatch):
    reuse = request.param
    gateway = mock.Mock(site="site")
    frappe = gateway.frappe
    frappe.PermissionError = PermissionError
    frappe.DoesNotExistError = LookupError
    frappe.session = Doc(user="delegate", sid="sid")
    gateway.deny.side_effect = PermissionError
    gateway.respond_write.side_effect = lambda status, body: (status, body)
    gateway.setting.side_effect = lambda key: True if key.endswith("_enabled") else "site"
    gateway._staff_role_map.return_value = {"DOC": ("Doctor",)}
    gateway._fields_readable.return_value = True
    frappe.has_permission.return_value = True
    frappe.db.exists.return_value = False
    frappe.db.sql.return_value = []
    frappe.get_meta.return_value.is_submittable = True
    meta = frappe.get_meta.return_value
    meta.get_field.return_value = Doc(fieldtype="Link", options="Medical Department", permlevel=0)
    meta.get_permlevel_access.return_value = [0]
    meta.get_masked_fields.return_value = []
    monkeypatch.setattr(finish.owner_doctor_access, "practitioner_scope",
                        lambda *a, **k: (Doc(**vars(frappe.session)), "Clinic"))
    monkeypatch.setattr(finish.staff_access, "eligible_role", lambda role: role == "Doctor")
    monkeypatch.setattr(finish.doctor_hours, "check_field_authority", mock.Mock())
    monkeypatch.setattr(finish.owner_doctor_profile, "check_field_authority", mock.Mock())
    check_fields = finish.doctor_hours._check_fields
    monkeypatch.setattr(finish.doctor_hours, "_check_fields",
                        lambda f, dt, fields, *a, **k: (
                            check_fields(f, dt, fields, *a, **k) if "department" in fields else None))
    current = mock.Mock(return_value=True)
    monkeypatch.setattr(finish, "staff_creation_current", current)
    target_current = mock.Mock(return_value=True)
    monkeypatch.setattr(finish, "doctor_finish_current", target_current, raising=False)
    def document(**fields):
        return Doc(check_permission=mock.Mock(), **fields)

    row = Doc(schedule="source", service_unit="unit")
    doc = document(name="doctor", department="dept", modified="p1", status="Disabled", user_id=None,
                   first_name="A", last_name="", show_in_portal=0, practitioner_schedules=[] if reuse else [row])
    department = document(name="dept")
    unit = document(name="unit", company="Clinic", is_group=0, allow_appointments=1)
    source = document(name="source", modified="s1", disabled=int(not reuse), allow_video_conferencing=0,
                      time_slots=[Doc(day="Monday", from_time="09:00:00", to_time="10:00:00",
                                      duration=30, maximum_appointments=2)])
    published = document(name="published", disabled=0, allow_video_conferencing=0, time_slots=source.time_slots)
    role = document(name="Doctor", disabled=0, desk_access=1)
    permission = document(user="new@example.test", allow="Healthcare Practitioner", for_value="doctor",
                          apply_to_all_doctypes=1, is_default=0)
    docs = {"Healthcare Practitioner": doc, "Medical Department": department, "Healthcare Service Unit": unit,
            "Role": role, "User Permission": permission}
    frappe.get_doc.side_effect = lambda dt, name=None, **kw: (
        document() if isinstance(dt, dict) else
        {"source": source, "published": published}[name] if dt == "Practitioner Schedule" else docs[dt])
    frappe.get_list.side_effect = lambda dt, **kw: [Doc(name={
        "Healthcare Service Unit": "unit", "Practitioner Schedule": "source", "User Permission": "permission",
    }[dt])]
    gateway.owner_role_readback.return_value = (Doc(enabled=1, user_type="System User", email=permission.user), ["Doctor"])

    def activate(*args):
        doc.user_id, doc.status = permission.user, "Active"
        doc.practitioner_schedules = [Doc(schedule="source" if reuse else "published", service_unit="unit")]
        return published

    gateway.owner_doctor_finish_link.side_effect = activate
    gateway.owner_doctor_finish_publish.side_effect = activate
    preview = (lambda: finish.reuse_review(gateway, "doctor", "source", "unit")) if reuse else (
        lambda: finish.options(gateway, "doctor"))
    review = preview()
    body = {key: review[key] for key in ("practitioner", "practitionerVersion", "schedule", "scheduleVersion", "slotDigest")}
    body.update(email=permission.user)
    if reuse:
        body.update(mode="reuse", serviceUnit="unit")
    return Doc(**locals())


def test_finish_with_readable_department(lane):
    result = finish.finish(lane.gateway, lane.body, "csrf")
    assert result["schedule"] == ("source" if lane.reuse else "published")
    lane.gateway.owner_doctor_finish_insert_user.assert_called_once()
    lane.gateway.commit.assert_called_once()


@pytest.mark.parametrize("failure", ["denied", "alias", "missing_doc", "missing_link", "masked"])
def test_department_failure_denies_review_and_finish_without_dispatch(lane, failure):
    if failure == "denied":
        lane.department.check_permission.side_effect = PermissionError
        lane.frappe.has_permission.side_effect = lambda dt, *a, **k: dt != "Medical Department"
    elif failure == "alias":
        lane.department.name = "DEPT"
    elif failure == "missing_doc":
        get_doc = lane.frappe.get_doc.side_effect
        def missing(dt, *args, **kwargs):
            if dt == "Medical Department":
                raise LookupError
            return get_doc(dt, *args, **kwargs)
        lane.frappe.get_doc.side_effect = missing
    elif failure == "missing_link":
        lane.doc.department = None
    else:
        lane.meta.get_masked_fields.return_value = [Doc(fieldname="department")]
    with pytest.raises(PermissionError):
        lane.preview()
    if lane.reuse:
        with pytest.raises(PermissionError):
            finish.reuse_options(lane.gateway, "doctor")
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()


@pytest.mark.parametrize("change", ["sid", "department"])
def test_final_recheck_denies_changed_sid_or_revoked_department(lane, change):
    def revoke(*args):
        if change == "sid":
            lane.frappe.session.sid = "another-sid"
        else:
            lane.department.check_permission.side_effect = PermissionError
            lane.frappe.has_permission.side_effect = lambda dt, *a, **k: dt != "Medical Department"
        return True

    lane.current.side_effect = revoke
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()


def test_changed_department_on_readback_rolls_back(lane):
    def change_department(*args):
        lane.doc.department = "other"
    lane.gateway.owner_doctor_finish_insert_user.side_effect = change_department
    assert finish.finish(lane.gateway, lane.body, "csrf") == (409, {"code": "WRITE_UNCERTAIN"})
    lane.gateway.owner_doctor_finish_insert_user.assert_called_once()
    lane.gateway.rollback.assert_called_once()
    lane.gateway.commit.assert_not_called()


@pytest.mark.parametrize("failure", ["writer evidence", "practitioner", "schedule", "unit"])
def test_finish_denies_revoked_exact_target_after_evidence(lane, failure):
    def revoke(*args, **kwargs):
        if failure == "writer evidence":
            return False
        target = {"practitioner": lane.doc, "schedule": lane.source, "unit": lane.unit}[failure]
        target.check_permission.side_effect = PermissionError
        return True
    lane.target_current.side_effect = revoke
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()

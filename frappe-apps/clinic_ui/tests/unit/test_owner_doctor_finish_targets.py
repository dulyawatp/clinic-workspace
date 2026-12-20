"""Offline finish and review tests using the real gate and target checks."""

import json
from types import SimpleNamespace as Doc
from unittest import mock

import pytest

from clinic_ui.endpoints import owner_doctor_finish as finish
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime.staff_access import CREATE_FIELDS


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
    monkeypatch.setattr(finish.owner_doctor_access, "practitioner_scope",
                        lambda *a, **k: (Doc(**vars(frappe.session)), "Clinic"))
    monkeypatch.setattr(finish.staff_access, "eligible_role", lambda role: role == "Doctor")
    hours = finish.doctor_hours
    shapes = {
        "Role": {},
        "User": {**{field: ("Data", None) for field in CREATE_FIELDS}, "roles": ("Table", "Has Role")},
        "Has Role": {"role": ("Link", "Role")},
        "Healthcare Practitioner": finish.owner_doctor_profile._PRACTITIONER,
        "Medical Department": {"department": ("Data", None)},
        "Healthcare Service Unit": hours._UNIT,
        "Practitioner Schedule": hours._SCHEDULE,
        "Practitioner Service Unit Schedule": hours._ATTACHMENT,
        "Healthcare Schedule Time Slot": hours._SLOT,
        "Practitioner Availability": {"scope_type": ("Link", "DocType"),
                                      "scope": ("Dynamic Link", "scope_type"), "status": ("Select", None)},
        "User Permission": {
            "user": ("Link", "User"), "allow": ("Link", "DocType"), "for_value": ("Dynamic Link", "allow"),
            "applicable_for": ("Link", "DocType"), "is_default": ("Check", None),
            "apply_to_all_doctypes": ("Check", None), "hide_descendants": ("Check", None),
        },
    }
    def native_meta(doctype, shape):
        fields = {key: Doc(fieldtype=kind, options=options, permlevel=0)
                  for key, (kind, options) in shape.items()}
        return Doc(
            get_field=fields.get, get_masked_fields=mock.Mock(return_value=[]), is_submittable=True,
            permissions=[],
            get_permlevel_access=lambda access, **kw: [] if access == "write" and doctype in (
                "Practitioner Schedule", "Healthcare Schedule Time Slot", "User Permission",
            ) else [0],
        )
    metas = {doctype: native_meta(doctype, shape) for doctype, shape in shapes.items()}
    schedule_meta = metas["Practitioner Schedule"]
    schedule_meta.autoname, schedule_meta.issingle, schedule_meta.is_virtual = "field:schedule_name", 0, 0
    metas["User"].autoname, metas["User"].issingle, metas["User"].is_virtual = None, 0, 0
    metas["Has Role"].istable = 1
    metas["User"].get_field("roles").permlevel = 1
    user_write_levels = [1]
    metas["User"].get_permlevel_access = lambda access, **kw: user_write_levels if access == "write" else [0, 1]
    gateway._staff_create_fields_authorized.side_effect = (
        lambda fields, *, user: Gateway._staff_create_fields_authorized(gateway, fields, user=user)
    )
    meta = metas["Healthcare Practitioner"]
    frappe.get_meta.side_effect = lambda doctype: metas.get(doctype, Doc(permissions=[]))
    frappe.has_permission.side_effect = lambda dt, ptype, **kw: not (
        dt == "Practitioner Schedule" and (ptype == "write" or (reuse and ptype == "create"))
    )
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
                          apply_to_all_doctypes=1, is_default=0, applicable_for=None, hide_descendants=0)
    permission_probe = mock.Mock()
    user = document(name=None, email=permission.user, flags=Doc(name_set=False),
                    _set_defaults=mock.Mock(), get=lambda key: None)
    gateway.owner_doctor_finish_insert_user.side_effect = lambda doc: setattr(doc, "name", permission.user)

    def compose(values):
        return Doc(name=None, _set_defaults=mock.Mock(), set_user_and_timestamp=mock.Mock(),
                   set_docstatus=mock.Mock(), is_new=lambda: True, check_permission=permission_probe, **values)
    docs = {"Healthcare Practitioner": doc, "Medical Department": department, "Healthcare Service Unit": unit,
            "Role": role, "User Permission": permission}
    frappe.get_doc.side_effect = lambda dt, name=None, **kw: (
        compose(dt) if isinstance(dt, dict) and dt["doctype"] == "User Permission" else
        user if isinstance(dt, dict) else
        (source if name == "source" else published) if dt == "Practitioner Schedule" else docs[dt])
    frappe.get_list.side_effect = lambda dt, **kw: [Doc(name={
        "Healthcare Service Unit": "unit", "Practitioner Schedule": "source", "User Permission": "permission",
    }[dt])]
    gateway.owner_role_readback.return_value = (Doc(enabled=1, user_type="System User", email=permission.user), ["Doctor"])

    def insert_schedule():
        prepared.name = published.name = published.schedule_name = prepared.schedule_name

    schedule_insert = mock.Mock(side_effect=insert_schedule)
    prepared = Doc(name=None, owner=frappe.session.user, is_new=lambda: True,
                   _set_defaults=mock.Mock(), check_permission=mock.Mock(),
                   set_user_and_timestamp=mock.Mock(), set_docstatus=mock.Mock(),
                   append=mock.Mock(), insert=schedule_insert, flags=Doc(name_set=False), get=lambda key: None)
    doc.save = mock.Mock()
    doc._set_defaults = mock.Mock()
    doc._restore_masked_fields_from_db = mock.Mock()
    doc.append = mock.Mock(side_effect=lambda key, values: getattr(doc, key).append(Doc(**values)))
    gateway.owner_doctor_finish_propose.side_effect = (
        lambda *args, **kwargs: Gateway.owner_doctor_finish_propose(gateway, *args, **kwargs)
    )
    gateway.owner_doctor_finish_publish.side_effect = (
        lambda *args: Gateway.owner_doctor_finish_publish(gateway, *args)
    )
    gateway.owner_doctor_finish_save_practitioner.side_effect = (
        lambda practitioner: Gateway.owner_doctor_finish_save_practitioner(gateway, practitioner)
    )
    frappe.get_doc_hooks.return_value = {}
    frappe.cache_manager.get_doctype_map.return_value = []
    frappe.client_cache.get_value.return_value = None
    gateway._doctor_finish_stock_schedule.return_value = True
    gateway._doctor_finish_require_native_naming.side_effect = (
        lambda *args: Gateway._doctor_finish_require_native_naming(gateway, *args)
    )
    gateway.owner_doctor_finish_require_user_name.side_effect = (
        lambda *args: Gateway.owner_doctor_finish_require_user_name(gateway, *args)
    )
    gateway.owner_doctor_finish_schedule_name.side_effect = (
        lambda schedule: Gateway.owner_doctor_finish_schedule_name(gateway, schedule)
    )
    frappe.new_doc.return_value = prepared
    gateway.owner_doctor_finish_prepare_schedule.side_effect = (
        lambda slots: Gateway.owner_doctor_finish_prepare_schedule(gateway, slots)
    )
    preview = (lambda: finish.reuse_review(gateway, "doctor", "source", "unit")) if reuse else (
        lambda: finish.options(gateway, "doctor"))
    review = preview()
    body = {key: review[key] for key in ("practitioner", "practitionerVersion", "schedule", "scheduleVersion", "slotDigest")}
    body.update(email=permission.user)
    if reuse:
        body.update(mode="reuse", serviceUnit="unit")
    return Doc(
        reuse=reuse, gateway=gateway, frappe=frappe, doc=doc, department=department, source=source,
        unit=unit, meta=meta, metas=metas, preview=preview, body=body, current=current,
        target_current=target_current, user_write_levels=user_write_levels,
        permission_probe=permission_probe, prepared=prepared,
    )


def test_finish_with_readable_department(lane):
    original_rows = lane.doc.practitioner_schedules[:]
    other_child = Doc(name="untouched-child")
    lane.doc.other_children = [other_child]
    result = finish.finish(lane.gateway, lane.body, "csrf")
    assert result["schedule"] == ("source" if lane.reuse else lane.prepared.schedule_name)
    lane.gateway.owner_doctor_finish_insert_user.assert_called_once()
    lane.permission_probe.assert_called_once_with("create")
    if lane.reuse:
        lane.doc.append.assert_called_once()
    else:
        lane.doc.append.assert_not_called()
        assert lane.doc.practitioner_schedules[0] is original_rows[0]
        lane.prepared.check_permission.assert_called_once_with("create")
        lane.prepared.insert.assert_called_once_with()
        lane.prepared._set_defaults.assert_called_once_with()
    assert lane.doc.other_children == [other_child]
    lane.gateway.owner_doctor_finish_save_practitioner.assert_called_once_with(lane.doc)
    lane.doc.save.assert_called_once_with()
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
    if failure == "masked":
        lane.gateway.rollback.assert_not_called()  # Initial gate, before acquiring locks.
    else:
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


def test_options_and_review_deny_without_user_roles_field_authority(lane):
    lane.user_write_levels[:] = [0]
    with pytest.raises(PermissionError):
        lane.preview()
    if lane.reuse:
        with pytest.raises(PermissionError):
            finish.reuse_options(lane.gateway, "doctor")
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()


def test_revoked_user_roles_field_at_final_gate_rolls_back(lane):
    def revoke(*args, **kwargs):
        lane.user_write_levels[:] = [0]
        return True

    lane.target_current.side_effect = revoke
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()


@pytest.mark.parametrize("legacy", [None, "other-site"])
def test_review_and_finish_ignore_legacy_marker(lane, legacy):
    key = "clinic_ui_owner_doctor_finish_hooks_reviewed_site"
    setting = lane.gateway.setting
    original = setting.side_effect
    setting.side_effect = lambda name: legacy if name == key else original(name)
    setting.reset_mock()
    lane.preview()
    assert finish.finish(lane.gateway, lane.body, "csrf")["enabled"] is True
    assert all(call.args != (key,) for call in setting.call_args_list)


def test_finish_rereads_revoked_mapping_after_lock(lane, tmp_path):
    path = tmp_path / "config.json"
    role_key = "clinic_ui_production_role_map"
    settings = {
        role_key: {"DOC": ["Doctor"]},
        "clinic_ui_owner_doctor_finish_reuse_enabled": True,
        "clinic_ui_owner_doctor_finish_reuse_site": "site",
        "clinic_ui_owner_doctor_finish_reuse_hooks_reviewed_site": "site",
    }
    path.write_text(json.dumps(settings), encoding="utf-8")
    gateway = lane.gateway
    gateway._site_config = None
    lane.frappe.get_site_path.return_value = str(path)
    for method in ("_configuration", "setting", "_staff_role_map", "refresh_site_config"):
        getattr(gateway, method).side_effect = getattr(Gateway, method).__get__(gateway)

    def revoke(*args, **kwargs):
        settings.pop(role_key)
        path.write_text(json.dumps(settings), encoding="utf-8")
        return True

    lane.target_current.side_effect = revoke
    with pytest.raises(PermissionError):
        finish.finish(gateway, lane.body, "csrf")
    lane.target_current.assert_called_once()
    gateway.owner_doctor_finish_insert_user.assert_not_called()
    gateway.commit.assert_not_called()
    gateway.rollback.assert_called_once()


def test_finish_accepts_conditional_practitioner_write_with_exact_target_grant(lane):
    native = lane.frappe.has_permission.side_effect
    lane.meta.permissions = [{"role": "Delegate", "permlevel": 0, "write": 1, "if_owner": 1}]
    lane.frappe.get_roles.return_value = ["Delegate"]
    lane.frappe.has_permission.side_effect = lambda dt, ptype, **kw: (
        False if dt == "Healthcare Practitioner" and ptype == "write" else native(dt, ptype, **kw)
    )
    assert finish.finish(lane.gateway, lane.body, "csrf")["enabled"] is True
    lane.doc.check_permission.assert_any_call("write")


def test_exact_user_permission_create_vetoes_both_lanes_before_dispatch(lane):
    lane.permission_probe.side_effect = PermissionError
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    lane.frappe.get_doc.assert_any_call({
        "doctype": "User Permission", "user": lane.body["email"], "allow": "Healthcare Practitioner",
        "for_value": lane.body["practitioner"], "applicable_for": None, "hide_descendants": 0,
        "is_default": 0, "apply_to_all_doctypes": 1, "__islocal": True, "owner": lane.frappe.session.user,
    })
    lane.permission_probe.assert_called_once_with("create")
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()


def test_user_permission_elevated_field_requires_native_write(lane):
    meta = lane.metas["User Permission"]
    meta.get_field("for_value").permlevel = 1
    meta.get_permlevel_access = lambda access, **kw: [0, 1] if access == "read" else [0]
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    lane.permission_probe.assert_not_called()
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()


def test_exact_schedule_create_vetoes_publish_not_reuse(lane):
    lane.prepared.check_permission.side_effect = PermissionError
    if lane.reuse:
        assert finish.finish(lane.gateway, lane.body, "csrf")["schedule"] == "source"
        lane.frappe.new_doc.assert_not_called()
        return
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    lane.prepared.check_permission.assert_called_once_with("create")
    assert lane.prepared.schedule_name.startswith("Clinic doctor hours ")
    lane.prepared.append.assert_called_once()
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()


@pytest.mark.parametrize("target", ["doc", "source", "unit"])
def test_finish_rejects_nonexact_locked_document(lane, target):
    getattr(lane, target).name = "not-requested"
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()


@pytest.mark.parametrize("restricted", ["user", "schedule"])
def test_proposed_practitioner_links_require_native_write_before_dispatch(lane, restricted):
    checked = []

    def check(access, *args):
        if access == "write":
            state = (lane.doc.status, lane.doc.user_id, tuple(
                (row.schedule, row.service_unit) for row in lane.doc.practitioner_schedules
            ))
            checked.append(state)
            if restricted == "user" and state[1] == lane.body["email"]:
                raise PermissionError
            if restricted == "schedule" and state[0] == "Active" and state[2]:
                raise PermissionError

    lane.doc.check_permission.side_effect = check
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    assert checked[0][0] == "Disabled" and checked[0][1] is None
    assert checked[-1][0:2] == ("Active", lane.body["email"])
    assert checked[-1][2] == ((
        lane.body["schedule"] if lane.reuse else lane.prepared.schedule_name, "unit",
    ),)
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.doc.save.assert_not_called()
    lane.gateway.rollback.assert_called_once()


@pytest.mark.parametrize("lane", [True], ids=["reuse"], indirect=True)
@pytest.mark.parametrize("target", ["Healthcare Practitioner", "Practitioner Schedule", "Healthcare Service Unit"])
def test_missing_reviewed_reuse_target_is_stale_not_permission_denial(lane, target):
    get_doc = lane.frappe.get_doc.side_effect

    def missing(dt, *args, **kwargs):
        if dt == target:
            raise LookupError("no longer present")
        return get_doc(dt, *args, **kwargs)

    lane.frappe.get_doc.side_effect = missing
    assert finish.finish(lane.gateway, lane.body, "csrf") == (409, {"code": "STALE_VERSION"})
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()


@pytest.mark.parametrize("change", ["company", "practitioner version", "schedule version"])
def test_changed_locked_target_is_stale_in_both_lanes(lane, change):
    if change == "company":
        lane.unit.company = "Other"
    elif change == "practitioner version":
        lane.doc.modified = "p2"
    else:
        lane.source.modified = "s2"
    assert finish.finish(lane.gateway, lane.body, "csrf") == (409, {"code": "STALE_VERSION"})
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()


@pytest.mark.parametrize("failure", ["duplicate role", "uncertain insert"])
def test_uncertain_completion_never_commits_or_retries(lane, failure):
    if failure == "duplicate role":
        lane.gateway.owner_role_readback.return_value[1].append("Doctor")
    else:
        lane.gateway.owner_doctor_finish_insert_user.side_effect = RuntimeError("uncertain")
    assert finish.finish(lane.gateway, lane.body, "csrf") == (409, {"code": "WRITE_UNCERTAIN"})
    lane.gateway.owner_doctor_finish_insert_user.assert_called_once()
    lane.gateway.rollback.assert_called_once()
    lane.gateway.commit.assert_not_called()


@pytest.mark.parametrize("lane", [False], ids=["publish"], indirect=True)
@pytest.mark.parametrize("override", [
    "metadata", "controller", "naming rule", "cached naming rule", "hook", "server script", "cached server script",
])
def test_publish_denies_unverified_naming_before_dispatch(lane, override):
    if override == "metadata":
        lane.metas["Practitioner Schedule"].autoname = "naming_series:"
    elif override == "controller":
        lane.gateway._doctor_finish_stock_schedule.return_value = False
    elif override == "cached naming rule":
        lane.frappe.cache_manager.get_doctype_map.side_effect = lambda dt, target, **kw: (
            [Doc(name="cached")] if target == "Practitioner Schedule" else []
        )
    elif override == "hook":
        lane.frappe.get_doc_hooks.return_value = {"Practitioner Schedule": {"before_naming": ["hook"]}}
    elif override == "cached server script":
        lane.frappe.client_cache.get_value.return_value = {"Practitioner Schedule": {"Before Insert": ["old-script"]}}
    else:
        dt, field = ("Document Naming Rule", "document_type") if override == "naming rule" else (
            "Server Script", "reference_doctype",
        )
        lane.frappe.db.exists.side_effect = lambda kind, filters=None: (
            kind == dt and filters[field] == "Practitioner Schedule"
        )
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.gateway.rollback.assert_called_once()


@pytest.mark.parametrize("override", ["metadata", "naming rule", "cached naming rule", "hook", "server script", "cached server script"])
def test_both_lanes_reject_user_naming_overrides_before_dispatch(lane, override):
    if override == "metadata":
        lane.metas["User"].autoname = "UUID"
    elif override == "cached naming rule":
        lane.frappe.cache_manager.get_doctype_map.side_effect = lambda dt, target, **kw: (
            [Doc(name="cached")] if target == "User" else []
        )
    elif override == "hook":
        lane.frappe.get_doc_hooks.return_value = {"User": {"before_insert": ["hook"]}}
    elif override == "cached server script":
        lane.frappe.client_cache.get_value.return_value = {"User": {"Before Insert": ["old-script"]}}
    elif override == "naming rule":
        lane.frappe.db.exists.side_effect = lambda dt, filters=None: (
            dt == "Document Naming Rule" and filters["document_type"] == "User"
        )
    else:
        lane.frappe.db.exists.side_effect = lambda dt, filters=None: (
            dt == "Server Script" and filters["reference_doctype"] == "User" and filters["doctype_event"] == "Before Insert"
        )
    with pytest.raises(PermissionError):
        finish.finish(lane.gateway, lane.body, "csrf")
    lane.gateway.owner_doctor_finish_insert_user.assert_not_called()
    lane.doc.save.assert_not_called()
    lane.gateway.rollback.assert_called_once()


def test_unrelated_cached_scripts_do_not_block_naming(lane):
    lane.frappe.client_cache.get_value.return_value = {
        "User": {"After Insert": ["user-script"]},
        "Practitioner Schedule": {
            "Before Insert" if lane.reuse else "Before Save": ["schedule-script"],
        },
        "Other": {"Before Insert": ["other-script"]},
    }
    assert finish.finish(lane.gateway, lane.body, "csrf")["enabled"] is True
    lane.gateway.commit.assert_called_once()


def test_unexpected_native_user_name_rolls_back_before_linking(lane):
    lane.gateway.owner_doctor_finish_insert_user.side_effect = lambda user: setattr(user, "name", "unexpected")
    assert finish.finish(lane.gateway, lane.body, "csrf") == (409, {"code": "WRITE_UNCERTAIN"})
    lane.gateway.owner_doctor_finish_insert_user.assert_called_once()
    lane.gateway.owner_doctor_finish_publish.assert_not_called()
    lane.doc.save.assert_not_called()
    lane.gateway.rollback.assert_called_once()
    lane.gateway.commit.assert_not_called()


@pytest.mark.parametrize("lane", [False], ids=["publish"], indirect=True)
def test_unexpected_native_schedule_name_rolls_back_before_practitioner_save(lane):
    lane.prepared.insert.side_effect = lambda: setattr(lane.prepared, "name", "different")
    assert finish.finish(lane.gateway, lane.body, "csrf") == (409, {"code": "WRITE_UNCERTAIN"})
    lane.gateway.owner_doctor_finish_insert_user.assert_called_once()
    lane.prepared.insert.assert_called_once_with()
    lane.doc.save.assert_not_called()
    lane.gateway.rollback.assert_called_once()
    lane.gateway.commit.assert_not_called()

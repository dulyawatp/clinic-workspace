from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from clinic_ui.core import production_enrollment, production_patient_ref
from clinic_ui.core.capabilities import ENABLED_STATE
from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import patients, patients_write, session
from clinic_ui.runtime.frappe_gateway import Gateway
from .fake_gateway import Denied, SECRET, session_view
from .test_endpoints_patient_view import DETAIL
from .test_production_read_adapter import CREATION, REF_KEY, gateway


class TimestampMismatch(Exception):
    pass


@pytest.fixture
def lane(monkeypatch):
    monkeypatch.setattr(production_enrollment, "verify_production_enrollment", lambda *args: True)
    fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"], "DOC": ["Physician"]})
    fake.current_session = session_view(roles=("Reception", "Editor"))
    fake.frappe.session = SimpleNamespace(user=fake.current_session.user)
    cached_roles = ["Reception", "Editor"]
    fake.frappe.permissions = SimpleNamespace(
        get_roles=lambda actor, *, with_standard: cached_roles if not with_standard else None,
    )
    fake.can_write = True
    fake.gender_options = ["Female", "Male"]
    name = "😀" * 140
    fake.readable_patients = [name]
    fake.patient_authority = {name: "Patient One"}
    fake.patient_view_detail = {name: dict(DETAIL)}
    ref = production_patient_ref.encode(REF_KEY, fake.site, name, CREATION)
    body = dict(
        operation_key="reception-edit-012345",
        workspace_patient_id=ref,
        base_modified=DETAIL["modified"],
        first_name="Changed",
        last_name="",
        sex="Female",
        dob="",
    )
    request = fake.frappe.local.request
    request.headers = {
        "X-Clinic-Workspace": "REC",
        "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), fake.site, fake.current_session.sid),
        "X-Frappe-CSRF-Token": "csrf-token-value",
    }
    request.cookies = {"sid": fake.current_session.sid}
    request.method, request.args, request.form, request.is_json = "POST", {}, {}, True
    request.get_json = lambda *, silent: body.copy()

    fake.masks = []
    fake.levels = {"read": [0], "write": [0]}
    definitions = {
        field: SimpleNamespace(permlevel=0, reqd=field in {"first_name", "sex"})
        for field in ("first_name", "last_name", "sex", "dob", "mobile", "phone", "email")
    }
    initial_contacts = {"mobile": "0812345678", "phone": None, "email": "old@example.test"}
    fake.contacts = initial_contacts.copy()
    fake.contact_reads = []
    get_value = fake.frappe.db.get_value

    def contact_value(doctype, filters, fields, **kwargs):
        if "modified" not in fields:
            return get_value(doctype, filters, fields, **kwargs)
        assert doctype == "Patient" and filters == {"name": name}
        assert kwargs == {"as_dict": True, "cache": False, "order_by": None}
        fake.contact_reads.append(tuple(fields))
        row = {
            "name": name, "creation": CREATION,
            "modified": fake.patient_view_detail[name]["modified"],
            **fake.contacts,
        }
        return {field: row[field] for field in fields}

    fake.frappe.db.get_value = contact_value
    fake.frappe.get_meta = lambda _: SimpleNamespace(
        get_field=definitions.get,
        get_permlevel_access=lambda ptype, *, user: fake.levels[ptype],
        get_masked_fields=lambda: fake.masks,
    )
    fake.frappe.has_permission = lambda doctype, *, ptype, user: True
    fake.frappe.TimestampMismatchError = TimestampMismatch
    fake.frappe.local.message_log = []
    fake.strip_message_channels = lambda: fake.frappe.local.message_log.clear()
    get_list = fake.frappe.get_list
    fake.frappe.get_list = lambda doctype, **kwargs: (
        [{"name": kwargs["filters"]["name"]}]
        if doctype == "Gender" and kwargs["filters"]["name"] in fake.gender_options
        else get_list(doctype, **kwargs)
    )

    class Patient:
        creation = CREATION
        modified = DETAIL["modified"]
        doctype = "Patient"
        before = SimpleNamespace(creation=CREATION, modified=DETAIL["modified"])
        concurrent = False
        nested_mismatch = False
        persisted = True
        contacts_persisted = True
        save_calls = 0

        def set(self, field, value):
            setattr(self, field, value)

        def get_doc_before_save(self):
            return self.before

        def check_if_latest(self):
            if self.concurrent:
                self.before.modified = "2026-11-14T09:31:00"
                fake.frappe.local.message_log.append(name)
                raise TimestampMismatch(name)

        def save(self):
            self.save_calls += 1
            self.check_if_latest()
            fake.effects.extend(["Customer-secret", "Contact-secret"])
            fake.frappe.local.message_log.extend(fake.effects)
            if self.nested_mismatch:
                raise TimestampMismatch("Customer-secret")
            self.modified = "2026-11-14T09:32:00"
            if self.persisted:
                fake.patient_view_detail[name] = dict(
                    DETAIL, patient_name=self.first_name, first_name=self.first_name,
                    last_name=self.last_name, sex=self.sex, dob=self.dob,
                    modified="2026-11-14T09:32:01",  # Native hook updates linked Patient row.
                )
            if self.contacts_persisted:
                fake.contacts.update(
                    {field: getattr(self, field) for field in initial_contacts if hasattr(self, field)}
                )

    doc = Patient()
    doc.name = name
    fake.frappe.get_doc = Mock(return_value=doc)
    fake.save_enrolled_patient_edit = Gateway(fake.frappe).save_enrolled_patient_edit
    fake.effects = []
    rollback = fake.rollback

    def undo():
        rollback()
        fake.effects.clear()
        fake.contacts.update(initial_contacts)
        fake.patient_view_detail[name] = dict(DETAIL)

    fake.rollback = undo
    return fake, doc, body, definitions


def test_profile_projects_readable_contacts_and_individual_writable_fields(lane):
    fake, _, body, definitions = lane
    definitions["email"].permlevel = 1
    fake.levels["read"] = [0, 1]
    profile = patients.view(fake, body["workspace_patient_id"])
    assert profile["mobile"] == "0812345678"
    assert profile["phone"] is None
    assert profile["email"] == "old@example.test"
    assert set(profile["editable_contact_fields"]) == {"mobile", "phone"}


@pytest.mark.parametrize("restriction", ["masked", "unreadable"])
def test_inaccessible_profile_contact_is_never_fetched(lane, restriction):
    fake, _, body, definitions = lane
    if restriction == "masked":
        fake.masks = [SimpleNamespace(fieldname="email")]
    else:
        definitions["email"].permlevel = 1
        fake.levels["write"] = [0, 1]
    profile = patients.view(fake, body["workspace_patient_id"])
    assert "email" not in profile
    assert set(profile["editable_contact_fields"]) == {"mobile", "phone"}
    assert fake.contact_reads and all("email" not in fields for fields in fake.contact_reads)


@pytest.mark.parametrize("selection", ["implicit", "doctor", "stale-roles"])
def test_contacts_require_explicit_reception_with_role_parity(lane, selection):
    fake, _, body, _ = lane
    request = fake.frappe.local.request
    if selection == "implicit":
        del request.headers["X-Clinic-Workspace"]
        del request.headers["X-Clinic-Session-Epoch"]
    elif selection == "doctor":
        fake.fresh_user_roles = lambda _: ("Physician",)
        request.headers["X-Clinic-Workspace"] = "DOC"
    else:
        fake.fresh_user_roles = lambda _: ("Reception",)
    profile = patients.view(fake, body["workspace_patient_id"])
    assert profile["first_name"] == DETAIL["first_name"]
    assert {"mobile", "phone", "email", "editable_contact_fields"}.isdisjoint(profile)
    assert fake.contact_reads == []


@pytest.mark.parametrize("column", ["creation", "modified"])
def test_contact_profile_drops_projection_if_row_changed(lane, column):
    fake, _, body, _ = lane
    get_value = fake.frappe.db.get_value

    def other_generation(*args, **kwargs):
        row = get_value(*args, **kwargs)
        if "modified" in row:
            row[column] = CREATION + timedelta(seconds=1)
        return row

    fake.frappe.db.get_value = other_generation
    profile = patients.view(fake, body["workspace_patient_id"])
    assert profile["editable"] is True
    assert {"mobile", "phone", "email", "editable_contact_fields"}.isdisjoint(profile)


def test_failed_contact_read_clears_native_messages_from_successful_profile(lane):
    fake, _, body, _ = lane
    local = fake.frappe.local
    local.response = {"safe": "preserved"}
    local.flags = SimpleNamespace(error_message=None)
    fake.strip_message_channels = Gateway(fake.frappe).strip_message_channels
    get_value = fake.frappe.db.get_value

    def fail_contact_read(doctype, filters, fields, **kwargs):
        if "modified" in fields:
            local.message_log.append({"message": "private-contact@example.test"})
            local.response["_server_messages"] = "private-contact@example.test"
            local.flags.error_message = "private-contact@example.test"
            raise RuntimeError("native contact read failed")
        return get_value(doctype, filters, fields, **kwargs)

    fake.frappe.db.get_value = fail_contact_read
    profile = patients.view(fake, body["workspace_patient_id"])
    assert profile["first_name"] == DETAIL["first_name"]
    assert {"mobile", "phone", "email", "editable_contact_fields"}.isdisjoint(profile)
    assert local.message_log == []
    assert local.response == {"safe": "preserved"}
    assert local.flags.error_message is None


def test_update_clears_explicit_contact_leaves_omissions_and_accepts_landline(lane):
    fake, doc, body, _ = lane
    body.update(phone="02-123-4567", email="")
    result = patients_write.update(fake, body)
    assert result["status"] == "updated"
    assert fake.contacts == {"mobile": "0812345678", "phone": "02-123-4567", "email": None}
    assert not hasattr(doc, "mobile")
    assert set(fake.contact_reads[-1]) == {"name", "creation", "modified", "phone", "email"}
    assert (doc.save_calls, fake.commit_calls, fake.rollback_calls) == (1, 1, 0)
    assert fake.frappe.local.message_log == []


@pytest.mark.parametrize("problem", ["masked", "not-writable", "not-readable", "stale-roles"])
def test_post_contact_permission_denial_never_dispatches(lane, problem):
    fake, doc, body, definitions = lane
    body["email"] = "new@example.test"
    if problem == "masked":
        fake.masks = [SimpleNamespace(fieldname="email")]
    elif problem == "stale-roles":
        fake.fresh_user_roles = lambda _: ("Reception",)
    else:
        definitions["email"].permlevel = 1
        fake.levels["read" if problem == "not-writable" else "write"] = [0, 1]
    with pytest.raises(Denied):
        patients_write.update(fake, body)
    assert (doc.save_calls, fake.commit_calls) == (0, 0)


@pytest.mark.parametrize("value", [None, 123, "", ["address@example.test"]])
def test_post_rejects_nonstring_contact_or_clearing_native_required_field(lane, value):
    fake, doc, body, definitions = lane
    definitions["email"].reqd = True
    body["email"] = value
    assert patients_write.update(fake, body) == {"code": "VALIDATION"}
    assert (doc.save_calls, fake.commit_calls) == (0, 0)


def test_contact_post_rolls_back_if_native_readback_does_not_match(lane):
    fake, doc, body, _ = lane
    doc.contacts_persisted = False
    body["mobile"] = "0898765432"
    assert patients_write.update(fake, body) == {"code": "WRITE_UNCERTAIN"}
    assert (doc.save_calls, fake.commit_calls, fake.rollback_calls) == (1, 0, 1)
    assert fake.frappe.local.message_log == [] and fake.effects == []


def test_baseline_update_survives_unavailable_contacts(lane):
    fake, doc, body, definitions = lane
    for field in ("mobile", "phone", "email"):
        del definitions[field]
    assert patients_write.update(fake, body)["status"] == "updated"
    assert fake.contact_reads == []
    assert (doc.save_calls, fake.commit_calls) == (1, 1)


def test_enrolled_u1_keeps_baseline_profile_and_update_without_contacts(lane):
    from clinic_ui.endpoints.patient_registration_gate import U1_SITE

    fake, doc, body, _ = lane
    fake.site = fake.frappe.local.site = U1_SITE
    fake._settings["clinic_ui_production_site"] = U1_SITE
    fake.frappe.local.request.headers["X-Clinic-Session-Epoch"] = session_epoch(
        SECRET.encode(), U1_SITE, fake.current_session.sid,
    )
    body["workspace_patient_id"] = production_patient_ref.encode(REF_KEY, U1_SITE, doc.name, CREATION)
    profile = patients.view(fake, body["workspace_patient_id"])
    assert profile["editable"] is True
    assert {"mobile", "phone", "email", "editable_contact_fields"}.isdisjoint(profile)
    assert fake.contact_reads == []
    body["phone"] = "02-123-4567"
    assert patients_write.update(fake, body) == {"code": "VALIDATION"}
    assert doc.save_calls == 0
    del body["phone"]
    assert patients_write.update(fake, body)["status"] == "updated"


def test_active_rec_bootstrap_profile_gender_and_update(lane):
    fake, doc, body, _ = lane
    ref = body["workspace_patient_id"]
    assert len(ref) == 808
    assert session.bootstrap(fake, "REC")["capabilities"]["write.patient.update"] == ENABLED_STATE
    profile = patients.view(fake, ref)
    assert profile["editable"] is True and profile["modified"] == body["base_modified"]
    assert patients.genders(fake) == {"items": ["Female", "Male"]}
    result = patients_write.update(fake, body)
    assert result["status"] == "updated"
    assert result["patient"]["workspace_patient_id"] == ref
    assert result["patient"]["first_name"] == "Changed"
    assert result["patient"]["last_name"] is None and result["patient"]["dob"] is None
    assert result["patient"]["modified"] == fake.patient_view_detail[doc.name]["modified"]
    assert fake.effects == ["Customer-secret", "Contact-secret"]
    assert fake.frappe.local.message_log == [] and "secret" not in repr(result)
    assert (doc.save_calls, fake.commit_calls, fake.rollback_calls) == (1, 1, 0)
    assert fake.update_calls == []


@pytest.mark.parametrize("problem", [
    "csrf", "body-only-csrf", "epoch", "cookie", "selection", "workspace", "fresh-role",
    "form", "query", "not-json", "different-json", "missing-read", "write", "write-level", "read-level",
    "masked", "raw", "forged", "generation", "loaded-generation",
])
def test_denials_never_dispatch(lane, problem):
    fake, doc, body, _ = lane
    request = fake.frappe.local.request
    if problem == "csrf":
        request.headers["X-Frappe-CSRF-Token"] = "wrong"
    elif problem == "body-only-csrf":
        del request.headers["X-Frappe-CSRF-Token"]
    elif problem == "epoch":
        request.headers["X-Clinic-Session-Epoch"] = "old"
    elif problem == "cookie":
        request.cookies = {}
    elif problem == "selection":
        del request.headers["X-Clinic-Workspace"]
    elif problem == "workspace":
        fake.current_session = session_view(roles=("Reception", "Physician"))
        request.headers["X-Clinic-Workspace"] = "DOC"
    elif problem == "fresh-role":
        fake.fresh_user_roles = lambda _: ()
    elif problem == "form":
        request.form = {"first_name": "External"}
    elif problem == "query":
        request.args = {"first_name": "External"}
    elif problem == "not-json":
        request.is_json = False
    elif problem == "different-json":
        request.get_json = lambda *, silent: dict(body, first_name="Different")
    elif problem == "missing-read":
        fake.readable_patients = []
    elif problem == "write":
        fake.write_authority = set()
    elif problem in {"read-level", "write-level"}:
        fake.levels[problem.removesuffix("-level")] = []
    elif problem == "masked":
        fake.masks = [SimpleNamespace(fieldname="dob")]
    elif problem == "raw":
        body["workspace_patient_id"] = doc.name
    elif problem == "forged":
        body["workspace_patient_id"] = body["workspace_patient_id"][:-5] + "xxxxx"
    elif problem == "generation":
        body["workspace_patient_id"] = production_patient_ref.encode(
            REF_KEY, fake.site, doc.name, CREATION - timedelta(seconds=1)
        )
    elif problem == "loaded-generation":
        doc.creation += timedelta(seconds=1)
    with pytest.raises(Denied):
        patients_write.update(fake, body, "csrf-token-value")
    assert (doc.save_calls, fake.commit_calls) == (0, 0)
    assert fake.update_calls == []


def test_readable_profile_without_edit_authority(lane):
    fake, _, body, _ = lane
    fake.levels["write"] = []
    assert session.bootstrap(fake, "REC")["capabilities"]["write.patient.update"] != ENABLED_STATE
    assert patients.view(fake, body["workspace_patient_id"])["editable"] is False


@pytest.mark.parametrize("surface", ["bootstrap", "profile", "post"])
def test_revoked_editor_cached_natively_cannot_edit_with_rec_still_granted(lane, surface):
    fake, doc, body, _ = lane
    fake.fresh_user_roles = Mock(return_value=("Reception",))
    if surface == "bootstrap":
        assert session.bootstrap(fake, "REC")["capabilities"]["write.patient.update"] != ENABLED_STATE
    elif surface == "profile":
        assert patients.view(fake, body["workspace_patient_id"])["editable"] is False
    else:
        with pytest.raises(Denied):
            patients_write.update(fake, body)
    fake.fresh_user_roles.assert_called_once_with(fake.current_session.user)
    assert (doc.save_calls, fake.commit_calls) == (0, 0)
    fake.frappe.get_doc.assert_not_called()


def test_implicit_rec_profile_remains_readable_but_not_editable(lane):
    fake, _, body, _ = lane
    request = fake.frappe.local.request
    del request.headers["X-Clinic-Workspace"]
    del request.headers["X-Clinic-Session-Epoch"]
    fake.fresh_user_roles = Mock(return_value=("Reception", "Editor"))
    profile = patients.view(fake, body["workspace_patient_id"])
    assert profile["first_name"] == DETAIL["first_name"]
    assert profile["editable"] is False
    fake.fresh_user_roles.assert_called_once_with(fake.current_session.user)


def test_gender_list_requires_selected_rec_and_native_read(lane):
    fake, _, _, _ = lane
    fake.gender_options = None
    with pytest.raises(Denied):
        patients.genders(fake)
    fake.gender_options = ["Female"]
    del fake.frappe.local.request.headers["X-Clinic-Workspace"]
    with pytest.raises(Denied):
        patients.genders(fake)


@pytest.mark.parametrize("problem", ["gender", "required", "unknown-field", "missing-field"])
def test_invalid_fields_rejected_before_save(lane, problem):
    fake, doc, body, definitions = lane
    if problem == "gender":
        body["sex"] = "NotReadable"
    elif problem == "required":
        definitions["last_name"].reqd = True
    elif problem == "unknown-field":
        body["customer"] = "Private"
    else:
        del body["dob"]
    assert patients_write.update(fake, body) == {"code": "VALIDATION"}
    assert fake.write_responses[-1][0] == 422
    assert (doc.save_calls, fake.commit_calls) == (0, 0)


@pytest.mark.parametrize("problem, code, saves, rollbacks", [
    ("old-form", "STALE_VERSION", 0, 0),
    ("concurrent", "STALE_VERSION", 1, 1),
    ("nested", "WRITE_UNCERTAIN", 1, 1),
    ("readback", "WRITE_UNCERTAIN", 1, 1),
    ("generation", "WRITE_UNCERTAIN", 1, 1),
    ("commit", "WRITE_UNCERTAIN", 1, 1),
])
def test_conflict_rolls_back_and_never_exposes_native_messages(lane, problem, code, saves, rollbacks):
    fake, doc, body, _ = lane
    if problem == "old-form":
        body["base_modified"] = datetime(2025, 1, 1).isoformat()
    elif problem == "concurrent":
        doc.concurrent = True
    elif problem == "nested":
        doc.nested_mismatch = True
    elif problem == "readback":
        doc.persisted = False
    elif problem == "generation":
        doc.before.creation += timedelta(seconds=1)
    elif problem == "commit":
        fake.commit = Mock(side_effect=RuntimeError("Customer-secret"))
    assert patients_write.update(fake, body) == {"code": code}
    assert fake.write_responses[-1][0] == 409
    assert (doc.save_calls, fake.commit_calls, fake.rollback_calls) == (saves, 0, rollbacks)
    assert fake.effects == [] and fake.frappe.local.message_log == []

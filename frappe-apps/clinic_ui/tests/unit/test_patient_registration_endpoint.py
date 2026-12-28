from datetime import datetime
from unittest.mock import Mock, call
import importlib
import sys
from types import ModuleType, SimpleNamespace

import pytest

from clinic_ui.core import patient_registration_schema, production_patient_ref
from clinic_ui.endpoints import patient_registration, production_read, session
from clinic_ui.endpoints.patient_registration_gate import U1_SITE
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime.patient_registration_dispatch import UnsafeRegistrationTransaction
from clinic_ui.runtime.patient_registration_store import ProductionRegistrationStore
from .test_patient_registration_gate import (
    Denied,
    ORDINARY_CREATE_BODY,
    ORDINARY_MARKER,
    ORDINARY_SECRET,
    ORDINARY_SWITCH,
    REC_BASE,
    REF_KEY,
    STATUS_KEY,
    enrolled_create_gateway,
    enrolled_status_gateway,
)


def test_register_endpoint_module_stays_default_off_without_authority():
    from clinic_ui.endpoints import patient_registration

    gateway = Mock()
    # The authority module is intentionally not available until its native
    # guards are complete; endpoint must refuse without falling back.
    assert patient_registration._registration_native_authority_current(
        gateway, object()
    ) is False


@pytest.mark.parametrize("phone", ["", "+66 2 123 4567"])
def test_u1_registration_refuses_phone_before_operation_binding(monkeypatch, phone):
    gateway = SimpleNamespace(site=U1_SITE, deny=Mock(side_effect=Denied))
    bind = Mock()
    monkeypatch.setattr(patient_registration, "bind_registration_operation", bind)
    with pytest.raises(Denied):
        patient_registration.register(gateway, {**ORDINARY_CREATE_BODY, "phone": phone})
    bind.assert_not_called()


@pytest.fixture
def ordinary_route(enrolled_create_gateway, monkeypatch):
    gateway = enrolled_create_gateway
    gateway.frappe.has_permission = Mock(return_value=True)
    gateway.native_patient_can_create = Gateway.native_patient_can_create.__get__(gateway)
    connection = gateway.frappe.db._conn
    cursor = Mock(rowcount=1)
    cursor.fetchall.return_value = [(DEDICATED_TABLE, patient_registration_schema.CREATE_DDL)]
    connection.cursor.side_effect = None
    connection.cursor.return_value = cursor
    profile = Mock(return_value=True)
    construct = Mock()
    dispatch = Mock(return_value={"status": "status_only"})
    for name, stub in (
        ("ordinary_registration_settings_safe", profile),
        ("OrdinaryPatientRegistrationPort", construct),
        ("register_ordinary_patient", dispatch),
    ):
        monkeypatch.setattr(patient_registration, name, stub, raising=False)
    for name in ("bind_registration_operation", "RegistrationStore", "register_patient"):
        monkeypatch.setattr(patient_registration, name, Mock(side_effect=Denied(name)))
    return gateway, cursor, profile, construct, dispatch


def assert_ordinary_read_scope(gateway):
    for name in ("bind_registration_operation", "RegistrationStore", "register_patient"):
        getattr(patient_registration, name).assert_not_called()
    assert {
        "clinic_ui_patient_registration_u1",
        "clinic_ui_patient_registration_operation_secret",
        "clinic_ui_patient_registration_schema_sha256",
    }.isdisjoint(call.args[0] for call in gateway.setting.call_args_list)
    for call in gateway.frappe.db.get_value.call_args_list:
        assert call.args == ("User", {"name": gateway.user}, ["name", "enabled", "user_type"])
        assert call.kwargs == {"as_dict": True, "cache": False}
    gateway.frappe.db.get_values.assert_not_called()


@pytest.mark.parametrize("phone", [None, "+66 2 123 4567"])
def test_ordinary_registration_route_passes_exact_candidate_to_guarded_port(ordinary_route, phone):
    gateway, cursor, profile, construct, dispatch = ordinary_route
    candidate = {**ORDINARY_CREATE_BODY}
    if phone is not None:
        candidate["phone"] = phone
    body = {**candidate, "duplicate_ack": "signed-ack"}

    assert patient_registration.register(gateway, body, gateway.csrf) == {"status": "status_only"}

    assert construct.call_args.args == (gateway,)
    kwargs = construct.call_args.kwargs
    binding = kwargs["binding"]
    context, operation = binding.context, binding.operation
    assert (context.site, context.actor, context.session_identity) == (
        gateway.site, gateway.user, gateway.sid,
    )
    assert context.owner_only is False
    assert (operation.site, operation.actor, operation.kind, operation.operation_key) == (
        gateway.site, gateway.user, "create", STATUS_KEY,
    )
    if phone is None:
        assert operation.digest == "8b0a1ae574a4980baf70e265ae3df2a50bdd81dc2ef8fa0e9faa9f010766ba26"
    assert kwargs["csrf_token"] == gateway.csrf
    assert type(kwargs["store"]) is ProductionRegistrationStore
    assert kwargs["store"]._connection is gateway.frappe.db._conn
    cursor.execute.assert_called_once_with(f"SHOW CREATE TABLE `{DEDICATED_TABLE}`", ())
    profile.assert_called_once()
    assert profile.call_args.args[0] is gateway
    assert profile.call_args.args[1]["mobile"] == "0812345678"
    assert profile.call_args.args[1].get("phone") == phone
    assert kwargs["preflight_ready"](context) is True
    assert kwargs["preflight_ready"](object()) is False
    assert kwargs["settings_guard"](operation, context) is True
    assert kwargs["settings_guard"](object(), context) is False
    profile.return_value = False
    assert kwargs["settings_guard"](operation, context) is False
    dispatch.assert_called_once_with(
        construct.return_value, binding, candidate, duplicate_ack="signed-ack",
    )
    gateway.strip_message_channels.assert_called_once_with()
    gateway.frappe.db.get_value.assert_called_once()
    gateway.frappe.has_permission.assert_called_with("Patient", ptype="create", user=gateway.user)
    assert_ordinary_read_scope(gateway)


@pytest.mark.parametrize("defect", [
    "marker", "site", "switch", "secret", "native-create",
    "parity", "workspace", "csrf", "schema", "profile", "constructor",
])
def test_ordinary_registration_route_denies_before_dispatch(ordinary_route, defect):
    gateway, cursor, profile, construct, dispatch = ordinary_route
    csrf = gateway.csrf
    if defect == "marker":
        gateway.settings.pop(ORDINARY_MARKER)
    elif defect == "site":
        gateway.settings[ORDINARY_MARKER]["site"] = "different.example"
    elif defect == "switch":
        gateway.settings[ORDINARY_SWITCH] = 1
    elif defect == "secret":
        gateway.settings.pop(ORDINARY_SECRET)
        gateway.settings["clinic_ui_patient_registration_operation_secret"] = "ab" * 32
    elif defect == "native-create":
        gateway.frappe.has_permission.return_value = False
    elif defect == "parity":
        gateway.frappe.permissions.get_roles.return_value = [REC_BASE]
    elif defect == "workspace":
        gateway.frappe.local.request.headers.pop("X-Clinic-Workspace")
    elif defect == "csrf":
        csrf = "wrong-csrf"
    elif defect == "schema":
        cursor.fetchall.return_value = [(DEDICATED_TABLE, "unreviewed definition")]
    elif defect == "profile":
        profile.side_effect = ValueError("private profile detail")
    elif defect == "constructor":
        construct.side_effect = ValueError("private adapter detail")

    with pytest.raises(Denied) as error:
        patient_registration.register(gateway, ORDINARY_CREATE_BODY, csrf)

    assert "private" not in str(error.value)
    dispatch.assert_not_called()
    if defect != "constructor":
        construct.assert_not_called()
    if defect not in {"schema", "profile", "constructor"}:
        cursor.execute.assert_not_called()
    assert_ordinary_read_scope(gateway)


def test_ordinary_registration_route_does_not_mask_unsafe_cleanup_as_status(ordinary_route):
    gateway, _cursor, _profile, _construct, dispatch = ordinary_route
    dispatch.side_effect = UnsafeRegistrationTransaction("private cleanup detail")

    with pytest.raises(Exception, match="Patient registration requires reconciliation") as error:
        patient_registration.register(gateway, ORDINARY_CREATE_BODY, gateway.csrf)

    assert "private cleanup detail" not in str(error.value)
    gateway.strip_message_channels.assert_called_once_with()
    assert_ordinary_read_scope(gateway)


@pytest.mark.parametrize("defect", [None, "switch", "native-create", "workspace", "schema", "cap"])
def test_ordinary_registration_route_genders_uses_read_gate_and_dedicated_schema(ordinary_route, defect):
    gateway, cursor, profile, construct, dispatch = ordinary_route
    request = gateway.frappe.local.request
    request.method = "GET"
    gateway.native_gender_options = Mock(return_value=["Female", "Male"])
    if defect == "switch":
        gateway.settings.pop(ORDINARY_SWITCH)
    elif defect == "native-create":
        gateway.frappe.has_permission.return_value = False
    elif defect == "workspace":
        request.headers.pop("X-Clinic-Session-Epoch")
    elif defect == "schema":
        cursor.fetchall.return_value = []
    elif defect == "cap":
        gateway.native_gender_options.return_value = [f"Gender {index}" for index in range(51)]

    if defect is None:
        assert patient_registration.registration_genders(gateway) == {
            "items": [{"value": "Female", "label": "Female"}, {"value": "Male", "label": "Male"}],
        }
    else:
        with pytest.raises(Denied):
            patient_registration.registration_genders(gateway)
    if defect in {None, "cap"}:
        gateway.native_gender_options.assert_called_once_with(51)
        gateway.frappe.db.get_value.assert_called_once()
        gateway.frappe.has_permission.assert_called_once_with("Patient", ptype="create", user=gateway.user)
    else:
        gateway.native_gender_options.assert_not_called()
    profile.assert_not_called()
    construct.assert_not_called()
    dispatch.assert_not_called()
    assert_ordinary_read_scope(gateway)


@pytest.fixture
def ordinary_route_bootstrap(ordinary_route, monkeypatch):
    gateway = ordinary_route[0]
    native_view = type(gateway).current_session.fget

    def bootstrap_view(gateway):
        view = native_view(gateway)
        view.full_name = "Fictional Reception"
        return view

    monkeypatch.setattr(type(gateway), "current_session", property(bootstrap_view))
    gateway.csrf_token = lambda: gateway.csrf
    return gateway


@pytest.mark.parametrize("defect", [None, "switch", "secret", "native-create", "role", "sid", "schema"])
def test_ordinary_registration_route_bootstrap_advertises_only_registration(
    ordinary_route, ordinary_route_bootstrap, monkeypatch, defect,
):
    gateway, cursor, profile, construct, dispatch = ordinary_route
    authorization = Mock(wraps=production_read.authorize_if_selected)
    monkeypatch.setattr(production_read, "authorize_if_selected", authorization)
    gateway.frappe.local.request.headers.clear()
    role = "REC"
    if defect == "switch":
        gateway.settings.pop(ORDINARY_SWITCH)
    elif defect == "secret":
        gateway.settings[ORDINARY_SECRET] = "invalid"
    elif defect == "native-create":
        gateway.frappe.has_permission.return_value = False
    elif defect == "role":
        gateway.frappe.db.get_all.return_value.append("Clinic Nurse")
        role = "NUR"
    elif defect == "sid":
        gateway.frappe.session.sid = "not-the-native-session"
    elif defect == "schema":
        cursor.fetchall.return_value = []

    result = session.bootstrap(gateway, workspace=role)

    assert result["user"]["roles"] == [role]
    enabled = {key for key, value in result["capabilities"].items() if value == "enabled"}
    assert enabled == ({"write.patient.register"} if defect is None else set())
    authorization.assert_called_once()
    if defect is None:
        gateway.frappe.db.get_value.assert_called_once()
        assert gateway.frappe.has_permission.call_args_list == [
            call("Patient", ptype="create", user=gateway.user),
            call("Patient", ptype="read", user=gateway.user),
        ]
    profile.assert_not_called()
    construct.assert_not_called()
    dispatch.assert_not_called()
    assert_ordinary_read_scope(gateway)


@pytest.mark.parametrize("lane", ["bootstrap", "genders", "post"])
@pytest.mark.parametrize("defect", [
    "website", "disabled", "wrong-name", "privileged",
])
def test_ordinary_registration_route_repair_refuses_inexact_native_preflight(
    ordinary_route, ordinary_route_bootstrap, lane, defect,
):
    gateway, cursor, profile, construct, dispatch = ordinary_route
    account = gateway.frappe.db.get_value.return_value
    direct = gateway.frappe.db.get_all.return_value
    if defect == "website":
        account["user_type"] = "Website User"
    elif defect == "disabled":
        account["enabled"] = 0
    elif defect == "wrong-name":
        account["name"] = "different@example.invalid"
    elif defect == "privileged":
        direct.append("sYsTeM MaNaGeR")

    gateway.native_gender_options = Mock(return_value=["Female"])
    if lane == "bootstrap":
        result = session.bootstrap(gateway, workspace="REC")
        assert result["capabilities"]["write.patient.register"] == "read_only"
    elif lane == "genders":
        gateway.frappe.local.request.method = "GET"
        with pytest.raises(Denied):
            patient_registration.registration_genders(gateway)
    else:
        with pytest.raises(Denied):
            patient_registration.register(gateway, ORDINARY_CREATE_BODY, gateway.csrf)

    gateway.native_gender_options.assert_not_called()
    cursor.execute.assert_not_called()
    profile.assert_not_called()
    construct.assert_not_called()
    dispatch.assert_not_called()
    assert_ordinary_read_scope(gateway)


def test_registration_genders_uses_gate_and_schema_without_tx_b_authority(monkeypatch):
    from clinic_ui.endpoints import patient_registration

    context = object()
    gateway = Mock()
    gateway.native_gender_options.return_value = ["Female", "Synthetic Unspecified 1128"]
    monkeypatch.setattr(
        patient_registration, "authorize_registration_genders", lambda _gateway: context
    )
    monkeypatch.setattr(patient_registration, "_schema_ready", lambda _gateway: True)
    monkeypatch.setattr(
        patient_registration,
        "_registration_native_authority_current",
        lambda *_args: pytest.fail("GET must not run locking Tx B authority"),
    )

    assert patient_registration.registration_genders(gateway) == {
        "items": [
            {"value": "Female", "label": "Female"},
            {"value": "Synthetic Unspecified 1128", "label": "Synthetic Unspecified 1128"},
        ]
    }


@pytest.mark.parametrize(
    "invalid",
    [
        None, "Male", ["Male", None], ["Male", "Male"],
        [f"Gender {index}" for index in range(51)],
    ],
)
def test_registration_genders_rejects_invalid_native_options(monkeypatch, invalid):
    from clinic_ui.endpoints import patient_registration

    class Denied(Exception):
        pass

    gateway = Mock()
    gateway.deny.side_effect = Denied
    gateway.native_gender_options.return_value = invalid
    monkeypatch.setattr(
        patient_registration, "authorize_registration_genders", lambda _gateway: object()
    )
    monkeypatch.setattr(patient_registration, "_schema_ready", lambda _gateway: True)

    with pytest.raises(Denied):
        patient_registration.registration_genders(gateway)


def test_status_api_rejects_extra_json_fields(monkeypatch):
    fake_frappe = ModuleType("frappe")
    fake_frappe.whitelist = lambda **_kwargs: lambda function: function
    fake_frappe.request = SimpleNamespace(
        method="POST",
        args={},
        form={},
        is_json=True,
        get_json=lambda **_kwargs: {
            "operation_key": "registration-key-0001",
            "mobile": "+15551234567",
        },
    )
    fake_frappe.get_request_header = lambda _name: "csrf-header"
    monkeypatch.setitem(sys.modules, "frappe", fake_frappe)
    monkeypatch.delitem(sys.modules, "clinic_ui.api.patients", raising=False)
    api = importlib.import_module("clinic_ui.api.patients")

    class Denied(Exception):
        pass

    class FakeGateway:
        def deny(self):
            raise Denied

    monkeypatch.setattr(api, "Gateway", FakeGateway)
    with pytest.raises(Denied):
        api.registration_status(
            operation_key="registration-key-0001", mobile="+15551234567"
        )
    monkeypatch.delitem(sys.modules, "clinic_ui.api.patients", raising=False)


NATIVE_ID = "PAT-EXAMPLE-PRIVATE"
CREATION = datetime(2025, 1, 1, 12, 0, 0, 123456)
DEDICATED_TABLE = "clinic_ui_patient_registration_operation"


@pytest.fixture
def status_receipt_store(enrolled_status_gateway, monkeypatch):
    fake = enrolled_status_gateway
    scope = (fake.site, fake.user, "create", STATUS_KEY)
    fixture = SimpleNamespace(
        scope=scope,
        definition=patient_registration_schema.CREATE_DDL,
        row=(*scope, "a" * 64, "committed", NATIVE_ID, CREATION, CREATION),
        lookup_failed=False,
        executed=[],
    )

    def execute(sql, params):
        fixture.executed.append((sql, params))
        if sql == f"SHOW CREATE TABLE `{DEDICATED_TABLE}`":
            assert params == ()
            rows = [(DEDICATED_TABLE, fixture.definition)]
        else:
            assert sql.lstrip().startswith("SELECT ")
            assert sql.split("FROM ", 1)[1].split() == (
                f"`{DEDICATED_TABLE}` WHERE site = BINARY %s AND actor = BINARY %s "
                "AND kind = BINARY %s AND operation_key = BINARY %s LIMIT 2"
            ).split()
            assert params == scope
            if fixture.lookup_failed:
                raise OSError("private driver detail")
            rows = [] if fixture.row is None else [fixture.row]
        cursor.rowcount = len(rows)
        cursor.fetchall.return_value = rows

    cursor = Mock(spec=["execute", "fetchall", "close"])
    cursor.execute.side_effect = execute
    fake.frappe.db._conn.cursor.side_effect = None
    fake.frappe.db._conn.cursor.return_value = cursor
    actor_row = fake.frappe.db.get_value.return_value

    def get_value(doctype, *args, **kwargs):
        if doctype == "User":
            return actor_row
        assert (doctype, args) == ("Patient", ({"name": NATIVE_ID}, ["name", "creation"]))
        assert kwargs == {"as_dict": True, "cache": False, "order_by": None}
        return {"name": NATIVE_ID, "creation": CREATION}

    fake.frappe.db.get_value.side_effect = get_value
    fake.frappe.get_list = Mock(return_value=[{"name": NATIVE_ID}])
    fake.native_patient_can_read = Mock(return_value=True)
    fake.native_patient_view = Mock(return_value={"name": NATIVE_ID})
    for name in ("RegistrationStore", "NativePatientRegistrationPort", "register_patient"):
        monkeypatch.setattr(patient_registration, name, Mock(side_effect=AssertionError(name)))
    fake.native_patient_can_create = Mock(side_effect=AssertionError("Create must not be checked"))
    yield fixture
    for name in ("RegistrationStore", "NativePatientRegistrationPort", "register_patient"):
        getattr(patient_registration, name).assert_not_called()
    fake.native_patient_can_create.assert_not_called()


def test_ordinary_status_reads_exact_scope_and_returns_only_sealed_reference(
    enrolled_status_gateway, status_receipt_store,
):
    fake = enrolled_status_gateway
    assert "clinic_ui_patient_registration_operation_secret" not in fake.settings
    fake.settings["clinic_ui_production_patient_registration_write_enabled"] = False

    result = patient_registration.registration_status(fake, STATUS_KEY, fake.csrf)

    assert set(result) == {"status", "workspace_patient_id"}
    assert result["status"] == "committed"
    assert NATIVE_ID not in result["workspace_patient_id"]
    assert production_patient_ref.decode(REF_KEY, fake.site, result["workspace_patient_id"]) == (
        NATIVE_ID, CREATION,
    )
    assert [params for _, params in status_receipt_store.executed] == [(), status_receipt_store.scope]
    fake.frappe.db.get_value.assert_any_call(
        "User", fake.user, ["name", "enabled", "user_type"],
        as_dict=True, cache=False, for_update=True, wait=False,
    )
    fake.frappe.db.get_values.assert_called_once_with(
        "Has Role", {"parent": fake.user, "parenttype": "User"}, "role",
        cache=False, for_update=True, wait=False,
    )
    assert {
        "clinic_ui_patient_registration_operation_secret",
        "clinic_ui_production_patient_registration_write_enabled",
    }.isdisjoint(call.args[0] for call in fake.setting.call_args_list)
    fake.strip_message_channels.assert_called_once_with()


@pytest.mark.parametrize("state", [
    "missing", "pending", "invalid", "wrong-scope", "lookup-failed", "stale", "unreadable",
])
def test_ordinary_status_masks_unavailable_receipt(
    enrolled_status_gateway, status_receipt_store, state,
):
    fake, fixture = enrolled_status_gateway, status_receipt_store
    if state == "missing":
        fixture.row = None
    elif state == "pending":
        fixture.row = (*fixture.row[:5], "pending", None, None, None)
    elif state == "invalid":
        fixture.row = (*fixture.row[:7], "invalid generation", CREATION)
    elif state == "wrong-scope":
        fixture.row = (fake.site, "different@example.invalid", *fixture.row[2:])
    elif state == "lookup-failed":
        fixture.lookup_failed = True
    elif state == "stale":
        fixture.row = (*fixture.row[:7], CREATION.replace(microsecond=0), CREATION)
    elif state == "unreadable":
        fake.native_patient_can_read.return_value = False

    assert patient_registration.registration_status(fake, STATUS_KEY, fake.csrf) == {
        "status": "status_only",
    }
    assert [params for _, params in fixture.executed] == [(), fixture.scope]
    fake.strip_message_channels.assert_called_once_with()


def test_ordinary_status_denies_unreviewed_schema_without_receipt_lookup(
    enrolled_status_gateway, status_receipt_store,
):
    fake = enrolled_status_gateway
    status_receipt_store.definition = patient_registration_schema.CREATE_DDL.replace(
        "ROW_FORMAT=DYNAMIC", "ROW_FORMAT=COMPACT"
    )

    with pytest.raises(Denied):
        patient_registration.registration_status(fake, STATUS_KEY, fake.csrf)

    assert status_receipt_store.executed == [(f"SHOW CREATE TABLE `{DEDICATED_TABLE}`", ())]

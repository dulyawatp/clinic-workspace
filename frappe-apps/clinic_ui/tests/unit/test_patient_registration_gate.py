import base64
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pytest

from clinic_ui.core.epoch import session_epoch
from clinic_ui.core.patient_write import operation_digest, validate_registration_create
from clinic_ui.endpoints import patient_registration
from clinic_ui.endpoints import patient_registration_gate as gate
from clinic_ui.runtime.frappe_gateway import Gateway


class Denied(Exception):
    pass


class FakeGateway:
    def __init__(self):
        self.site = "reception-attachments-uat-1128.local"
        self.user = "rec-add-patient-uat@example.invalid"
        self.sid = "bound-browser-session"
        self.csrf = "same-session-csrf"
        self.settings = {}
        self.events = []
        request = SimpleNamespace(
            method="POST",
            headers={
                "X-Clinic-Workspace": "REC",
                "X-Clinic-Session-Epoch": "epoch",
            },
            cookies={"sid": self.sid},
        )
        self.frappe = SimpleNamespace(
            local=SimpleNamespace(site=self.site, request=request),
            session=SimpleNamespace(user=self.user, sid=self.sid),
            permissions=SimpleNamespace(get_roles=lambda user, with_standard=False: ["Clinic Reception"]),
        )

    @property
    def current_session(self):
        return SimpleNamespace(user=self.user, sid=self.sid)

    def setting(self, key):
        return self.settings.get(key)

    def csrf_token_valid(self, supplied):
        self.events.append(("csrf", supplied))
        return supplied == self.csrf

    def deny(self):
        self.events.append(("deny",))
        raise Denied()

    def suppress_traceback(self):
        self.events.append(("suppress",))

    def mark_no_store(self):
        self.events.append(("no_store",))


class PatientRegistrationGateTests(unittest.TestCase):
    secret = b"g" * 32
    body = {
        "operation_key": "uat-registration-key-0001",
        "first_name": "Test",
        "sex": "Female",
        "mobile": "0812345678",
    }

    def setUp(self):
        self.gateway = FakeGateway()
        payload = validate_registration_create(self.body)
        self.digest = operation_digest(self.secret, payload)
        self.gateway.settings.update({
            gate.SETTING_NAME: {
                "enabled": True,
                "site": self.gateway.site,
                "actor": self.gateway.user,
                "operation_key": payload["operation_key"],
                "payload_digest": self.digest,
            },
            gate.SECRET_SETTING_NAME: self.secret.decode(),
        })
        self.auth_calls = []
        self.original_authorize = gate.production_read.authorize_if_selected
        gate.production_read.authorize_if_selected = self._authorize

    def tearDown(self):
        gate.production_read.authorize_if_selected = self.original_authorize

    def _authorize(self, gateway, allowed_codes, **kwargs):
        self.auth_calls.append((gateway, allowed_codes, kwargs))
        gateway.events.append(("authorize", kwargs.get("current_actor")))
        if gateway is not self.gateway or allowed_codes != {"REC"}:
            raise Denied()
        if kwargs != {
            "begun": True,
            "include_roles": True,
            "strict_selection": True,
            "current_actor": kwargs.get("current_actor"),
        } or type(kwargs.get("current_actor")) is not bool:
            raise AssertionError(kwargs)
        request = gateway.frappe.local.request
        if (
            request.headers.get("X-Clinic-Workspace") != "REC"
            or request.headers.get("X-Clinic-Session-Epoch") != "epoch"
            or request.cookies.get("sid") != gateway.sid
        ):
            raise Denied()
        return (object(), self.gateway.current_session, "REC", ("Clinic Reception",))

    def test_allowlist_is_default_off_and_never_uses_legacy_fallback(self):
        self.gateway.settings.pop(gate.SETTING_NAME)
        with self.assertRaises(Denied):
            gate.preflight_registration(self.gateway, self.gateway.csrf)
        self.assertEqual(len(self.auth_calls), 1)
        self.assertEqual(self.auth_calls[0][1], {"REC"})
        self.assertEqual([event[0] for event in self.gateway.events[:2]], ["suppress", "no_store"])

    def test_approved_exact_binding_returns_immutable_server_context_and_operation(self):
        binding = gate.bind_registration_operation(
            self.gateway, self.body, self.gateway.csrf
        )
        self.assertIs(type(binding), gate.RegistrationBinding)
        self.assertIs(type(binding.context), gate.RegistrationContext)
        self.assertEqual(binding.context.site, self.gateway.site)
        self.assertEqual(binding.context.actor, self.gateway.user)
        self.assertEqual(binding.context.session_identity, self.gateway.sid)
        self.assertIs(binding.context.owner_only, True)
        self.assertEqual(binding.operation.operation_key, self.body["operation_key"])
        self.assertEqual(binding.operation.digest, self.digest)
        with self.assertRaises((AttributeError, TypeError)):
            binding.context.actor = "attacker@example.test"
        self.assertEqual(len(self.auth_calls), 1)

    def test_wrong_actor_site_key_digest_or_secret_denies_before_binding(self):
        mutations = (
            ("site", "other-site.example.test"),
            ("actor", "other@example.test"),
            ("operation_key", "another-registration-key-0001"),
            ("payload_digest", "a" * 64),
        )
        for field, value in mutations:
            with self.subTest(field=field):
                self.gateway.settings[gate.SETTING_NAME][field] = value
                with self.assertRaises(Denied):
                    gate.bind_registration_operation(
                        self.gateway, self.body, self.gateway.csrf
                    )
                self.gateway.settings[gate.SETTING_NAME][field] = {
                    "site": self.gateway.site,
                    "actor": self.gateway.user,
                    "operation_key": self.body["operation_key"],
                    "payload_digest": self.digest,
                }[field]
        self.gateway.settings[gate.SECRET_SETTING_NAME] = "short"
        with self.assertRaises(Denied):
            gate.bind_registration_operation(
                self.gateway, self.body, self.gateway.csrf
            )

    def test_method_csrf_and_role_parity_are_mandatory(self):
        self.gateway.frappe.local.request.method = "GET"
        with self.assertRaises(Denied):
            gate.bind_registration_operation(self.gateway, self.body, self.gateway.csrf)
        self.gateway.frappe.local.request.method = "POST"
        with self.assertRaises(Denied):
            gate.bind_registration_operation(self.gateway, self.body, "wrong-csrf")

        self.gateway.csrf_token_valid = lambda supplied: 1
        with self.assertRaises(Denied):
            gate.bind_registration_operation(self.gateway, self.body, self.gateway.csrf)
        self.gateway.csrf_token_valid = lambda supplied: supplied == self.gateway.csrf
        self.gateway.frappe.permissions.get_roles = lambda user, with_standard=False: ["Other Role"]
        with self.assertRaises(Denied):
            gate.bind_registration_operation(self.gateway, self.body, self.gateway.csrf)

    def test_missing_workspace_epoch_or_native_cookie_denies(self):
        request = self.gateway.frappe.local.request
        request.headers.pop("X-Clinic-Workspace")
        with self.assertRaises(Denied):
            gate.bind_registration_operation(self.gateway, self.body, self.gateway.csrf)
        request.headers["X-Clinic-Workspace"] = "REC"
        request.headers.pop("X-Clinic-Session-Epoch")
        with self.assertRaises(Denied):
            gate.bind_registration_operation(self.gateway, self.body, self.gateway.csrf)
        request.headers["X-Clinic-Session-Epoch"] = "epoch"
        request.cookies["sid"] = "different-session"
        with self.assertRaises(Denied):
            gate.bind_registration_operation(self.gateway, self.body, self.gateway.csrf)

    def test_payload_digest_and_tx_b_binding_are_exact(self):
        changed = dict(self.body, first_name="Different")
        with self.assertRaises(Denied):
            gate.bind_registration_operation(self.gateway, changed, self.gateway.csrf)
        binding = gate.bind_registration_operation(
            self.gateway, self.body, self.gateway.csrf
        )
        self.gateway.settings[gate.SETTING_NAME]["payload_digest"] = "b" * 64
        with self.assertRaises(Denied):
            gate.reauthorize_registration_binding(
                self.gateway, binding, self.gateway.csrf
            )

    def test_tx_b_reauthorization_requires_locked_and_framework_roles_to_match(self):
        binding = gate.bind_registration_operation(
            self.gateway, self.body, self.gateway.csrf
        )
        self.assertTrue(
            gate.reauthorize_registration_binding(
                self.gateway, binding, self.gateway.csrf
            )
        )
        self.gateway.frappe.permissions.get_roles = lambda user, with_standard=False: ["Other Role"]
        with self.assertRaises(Denied):
            gate.reauthorize_registration_binding(
                self.gateway, binding, self.gateway.csrf
            )

    def test_tx_b_requires_post_and_the_original_csrf_token(self):
        binding = gate.bind_registration_operation(
            self.gateway, self.body, self.gateway.csrf
        )
        self.gateway.events.clear()
        self.assertTrue(
            gate.reauthorize_registration_binding(
                self.gateway, binding, self.gateway.csrf
            )
        )
        self.assertLess(
            [event[0] for event in self.gateway.events].index("authorize"),
            [event[0] for event in self.gateway.events].index("csrf"),
        )
        self.gateway.events.clear()
        self.gateway.frappe.local.request.method = "GET"
        with self.assertRaises(Denied):
            gate.reauthorize_registration_binding(
                self.gateway, binding, self.gateway.csrf
            )
        self.gateway.frappe.local.request.method = "POST"
        with self.assertRaises(Denied):
            gate.reauthorize_registration_binding(self.gateway, binding, "wrong-csrf")

    def test_status_binding_accepts_only_the_exact_configured_key(self):
        context = gate.bind_registration_status(
            self.gateway, self.body["operation_key"], self.gateway.csrf
        )
        self.assertIs(type(context), gate.RegistrationContext)
        self.assertIs(context.owner_only, True)
        with self.assertRaises(Denied):
            gate.bind_registration_status(
                self.gateway, "different-registration-key-0001", self.gateway.csrf
            )
        with self.assertRaises(Denied):
            gate.bind_registration_status(
                self.gateway, self.body["operation_key"], "wrong-csrf"
            )

    def test_registration_configured_for_is_nonthrowing_and_exact(self):
        self.gateway.events.clear()
        self.assertIs(
            gate.registration_configured_for(self.gateway, self.gateway.user), True
        )
        self.assertFalse(any(event[0] == "deny" for event in self.gateway.events))
        self.assertIs(
            gate.registration_configured_for(self.gateway, "other@example.test"),
            False,
        )
        self.assertIs(
            gate.registration_configured_for(
                self.gateway, self.gateway.user + " "
            ),
            False,
        )
        self.gateway.settings[gate.SETTING_NAME]["operation_key"] = "bad key"
        self.gateway.events.clear()
        self.assertIs(
            gate.registration_configured_for(self.gateway, self.gateway.user), False
        )
        self.assertFalse(any(event[0] == "deny" for event in self.gateway.events))
        self.gateway.settings[gate.SETTING_NAME]["operation_key"] = self.body["operation_key"]
        self.gateway.settings[gate.SECRET_SETTING_NAME] = None
        self.gateway.events.clear()
        self.assertIs(
            gate.registration_configured_for(self.gateway, self.gateway.user), False
        )
        self.assertFalse(any(event[0] == "deny" for event in self.gateway.events))

    def test_gender_options_gate_is_selected_get_without_csrf(self):
        self.gateway.frappe.local.request.method = "GET"
        context = gate.authorize_registration_genders(self.gateway)
        self.assertIs(type(context), gate.RegistrationContext)
        self.assertIs(context.owner_only, True)
        self.assertFalse(any(event[0] == "csrf" for event in self.gateway.events))
        self.assertEqual(self.auth_calls[-1][2]["current_actor"], False)
        self.gateway.frappe.local.request.headers.pop("X-Clinic-Workspace")
        with self.assertRaises(Denied):
            gate.authorize_registration_genders(self.gateway)
        self.gateway.frappe.local.request.headers["X-Clinic-Workspace"] = "REC"

    def test_gate_shape_rejects_missing_or_extra_fields_and_never_falls_back(self):
        entry = dict(self.gateway.settings[gate.SETTING_NAME])
        entry["legacy_patient_write_enabled"] = True
        self.gateway.settings[gate.SETTING_NAME] = entry
        with self.assertRaises(Denied):
            gate.bind_registration_operation(self.gateway, self.body, self.gateway.csrf)

    def test_gate_is_pinned_to_u1_site_and_actor_even_if_settings_are_copied(self):
        self.gateway.site = "another-enrolled-site.local"
        self.gateway.frappe.local.site = self.gateway.site
        self.gateway.settings[gate.SETTING_NAME]["site"] = self.gateway.site
        self.assertIs(
            gate.registration_configured_for(self.gateway, self.gateway.user), False
        )
        with self.assertRaises(Denied):
            gate.bind_registration_operation(
                self.gateway, self.body, self.gateway.csrf
            )

        self.gateway.site = "reception-attachments-uat-1128.local"
        self.gateway.frappe.local.site = self.gateway.site
        self.gateway.settings[gate.SETTING_NAME]["site"] = self.gateway.site
        self.gateway.user = "alternate-rec@example.invalid"
        self.gateway.frappe.session.user = self.gateway.user
        self.gateway.settings[gate.SETTING_NAME]["actor"] = self.gateway.user
        self.assertIs(
            gate.registration_configured_for(self.gateway, self.gateway.user), False
        )
        with self.assertRaises(Denied):
            gate.bind_registration_operation(
                self.gateway, self.body, self.gateway.csrf
            )

    def test_reserved_operation_key_is_not_configured(self):
        self.gateway.settings[gate.SETTING_NAME]["operation_key"] = (
            "clinic-ui-reserved-operation-0001"
        )
        self.assertIs(
            gate.registration_configured_for(self.gateway, self.gateway.user), False
        )
        with self.assertRaises(Denied):
            gate.bind_registration_operation(
                self.gateway, self.body, self.gateway.csrf
            )

        self.gateway.settings[gate.SETTING_NAME] = {"enabled": False}
        with self.assertRaises(Denied):
            gate.bind_registration_operation(self.gateway, self.body, self.gateway.csrf)


    def test_u1_status_keeps_legacy_path_when_ordinary_marker_is_present(self):
        key = self.body["operation_key"]
        for marker in (None, {"version": 1, "site": self.gateway.site}):
            with self.subTest(marker=marker):
                self.gateway.settings[ORDINARY_MARKER] = marker
                port = object()
                result = {"status": "status_only"}
                self.gateway.strip_message_channels = Mock()
                with (
                    patch.object(patient_registration, "_scope_ready", return_value=True),
                    patch.object(patient_registration, "_port", return_value=port) as legacy_port,
                    patch.object(patient_registration, "read_registration_status", return_value=result) as legacy_read,
                ):
                    self.assertEqual(
                        patient_registration.registration_status(self.gateway, key, self.gateway.csrf),
                        result,
                    )
                context = legacy_port.call_args.args[1]
                self.assertEqual((context.site, context.actor), (self.gateway.site, self.gateway.user))
                self.assertTrue(legacy_port.call_args.kwargs["status"])
                legacy_read.assert_called_once_with(port, key)
                self.gateway.strip_message_channels.assert_called_once_with()
                with self.assertRaises(Denied):
                    patient_registration.registration_status(self.gateway, STATUS_KEY, self.gateway.csrf)


ORDINARY_MARKER = "clinic_ui_production_patient_registration"
STATUS_KEY = "registration-key-0001"
REF_KEY = bytes(range(64))


class EnrolledStatusGateway(FakeGateway):
    @property
    def current_session(self):
        return SimpleNamespace(user=self.user, sid=self.sid, enabled=self.enabled)

    csrf_token_valid = Gateway.csrf_token_valid
    _saved_csrf_token = Gateway._saved_csrf_token


@pytest.fixture
def enrolled_status_gateway(tmp_path, monkeypatch):
    fake = EnrolledStatusGateway()
    fake.site, fake.user = "ordinary.example", "reception@example.invalid"
    fake.enabled = True
    fake.frappe.local.site = fake.site
    fake.frappe.session.user = fake.user
    fake.frappe.session.data = {"csrf_token": fake.csrf}
    fake.strip_message_channels = Mock()
    private = tmp_path.resolve() / "sites" / fake.site / "private"
    private.mkdir(parents=True)
    marker = tmp_path / "enrollment.json"
    raw = json.dumps({
        "version": 1, "site": fake.site, "private_path": str(private),
        "installation_id": "a" * 64,
    }).encode()
    marker.write_bytes(raw)
    marker.chmod(0o600)
    monkeypatch.setenv("CLINIC_UI_PRODUCTION_MARKER_PATH", str(marker.resolve()))
    fake.frappe.get_site_path = lambda name: str(private.parent / name)
    epoch_secret = "e" * 64
    fake.settings.update({
        ORDINARY_MARKER: {"version": 1, "site": fake.site},
        "clinic_ui_production_read_enabled": True,
        "clinic_ui_production_site": fake.site,
        "clinic_ui_production_marker_sha256": sha256(raw).hexdigest(),
        "clinic_ui_production_epoch_secret": epoch_secret,
        "clinic_ui_production_role_map": {
            "REC": ["Clinic Reception"], "NUR": ["Clinic Nurse"],
        },
        "clinic_ui_production_patient_ref_key": base64.urlsafe_b64encode(REF_KEY).rstrip(b"=").decode(),
    })
    fake.frappe.local.request.headers["X-Clinic-Session-Epoch"] = session_epoch(
        epoch_secret.encode(), fake.site, fake.sid
    )
    fake.frappe.db = SimpleNamespace(
        _conn=SimpleNamespace(cursor=Mock(side_effect=AssertionError("receipt store touched"))),
        get_value=Mock(return_value={
            "name": fake.user, "enabled": 1, "user_type": "System User",
        }),
        get_values=Mock(return_value=[("Clinic Reception",), ("Clinic Nurse",)]),
    )
    fake.frappe.permissions.get_roles = Mock(return_value=["Clinic Reception", "Clinic Nurse"])
    fake.setting = Mock(wraps=fake.setting)
    return fake


@pytest.mark.parametrize("marker", [
    None, True, [], {"version": 1}, {"version": 1, "site": "ORDINARY.example"},
    {"version": True, "site": "ordinary.example"},
    {"version": "1", "site": "ordinary.example"},
    {"version": 1.0, "site": "ordinary.example"},
    {"version": 1, "site": "ordinary.example", "extra": True},
])
def test_ordinary_status_requires_exact_marker_before_ledger(enrolled_status_gateway, marker):
    fake = enrolled_status_gateway
    fake.settings[ORDINARY_MARKER] = marker

    with pytest.raises(Denied):
        patient_registration.registration_status(fake, STATUS_KEY, fake.csrf)

    assert fake.events[:2] == [("suppress",), ("no_store",)]
    fake.frappe.db.get_value.assert_not_called()
    fake.frappe.db._conn.cursor.assert_not_called()


@pytest.mark.parametrize("defect", [
    "site", "proof", "production-read-off", "role", "missing-workspace",
    "missing-selection-single-role", "sid-cookie", "framework-sid",
    "framework-user", "token-auth", "disabled-session", "disabled-user",
    "role-parity", "epoch", "missing-epoch", "method", "reserved-key",
    "malformed-key", "csrf", "missing-csrf",
])
def test_ordinary_status_denies_defective_request_before_ledger(enrolled_status_gateway, defect):
    fake = enrolled_status_gateway
    request = fake.frappe.local.request
    key, csrf = STATUS_KEY, fake.csrf
    if defect == "site":
        fake.frappe.local.site = "other.example"
    elif defect == "proof":
        fake.settings["clinic_ui_production_marker_sha256"] = "b" * 64
    elif defect == "production-read-off":
        fake.settings["clinic_ui_production_read_enabled"] = False
    elif defect == "role":
        request.headers["X-Clinic-Workspace"] = "NUR"
    elif defect == "missing-workspace":
        request.headers.pop("X-Clinic-Workspace")
    elif defect == "missing-selection-single-role":
        request.headers.clear()
        fake.frappe.db.get_values.return_value = [("Clinic Reception",)]
        fake.frappe.permissions.get_roles.return_value = ["Clinic Reception"]
    elif defect == "sid-cookie":
        request.cookies["sid"] = "different-browser"
    elif defect == "framework-sid":
        fake.frappe.session.sid = "different-framework-sid"
    elif defect == "framework-user":
        fake.frappe.session.user = "different@example.invalid"
    elif defect == "token-auth":
        request.headers["Authorization"] = "token sample"
    elif defect == "disabled-session":
        fake.enabled = False
    elif defect == "disabled-user":
        fake.frappe.db.get_value.return_value["enabled"] = 0
    elif defect == "role-parity":
        fake.frappe.permissions.get_roles.return_value = ["Clinic Reception"]
    elif defect == "epoch":
        request.headers["X-Clinic-Session-Epoch"] = "stale"
    elif defect == "missing-epoch":
        request.headers.pop("X-Clinic-Session-Epoch")
    elif defect == "method":
        request.method = "GET"
    elif defect == "reserved-key":
        key = "clinic-ui-reserved-key"
    elif defect == "malformed-key":
        key = "short"
    elif defect == "csrf":
        csrf = "different-csrf"
    elif defect == "missing-csrf":
        csrf = None

    with pytest.raises(Denied):
        patient_registration.registration_status(fake, key, csrf)

    assert fake.events[:2] == [("suppress",), ("no_store",)]
    fake.frappe.db._conn.cursor.assert_not_called()


ORDINARY_SWITCH = "clinic_ui_production_patient_registration_write_enabled"
ORDINARY_SECRET = "clinic_ui_production_patient_registration_operation_secret"
REC_BASE = "Healthcare Administrator"
CUSTOM_CREATOR = "Clinic Front Desk Intake"
ORDINARY_CREATE_BODY = {
    "operation_key": STATUS_KEY,
    "first_name": "Test",
    "sex": "Female",
    "mobile": "081-234-5678",
}


@pytest.fixture
def enrolled_create_gateway(enrolled_status_gateway):
    fake = enrolled_status_gateway
    fake.settings.update({ORDINARY_SWITCH: True, ORDINARY_SECRET: "ab" * 32})
    fake.settings["clinic_ui_production_role_map"]["REC"] = [REC_BASE]
    roles = [REC_BASE, CUSTOM_CREATOR]
    fake.frappe.db.get_values.return_value = [(role,) for role in roles]
    fake.frappe.db.get_all = Mock(return_value=roles)
    fake.frappe.permissions.get_roles.return_value = roles
    fake.fresh_user_roles = Gateway.fresh_user_roles.__get__(fake)
    fake.native_patient_can_create = Mock(return_value=True)
    return fake


@pytest.mark.parametrize("allowed", [True, False])
def test_ordinary_native_preflight_defers_to_frappe_without_named_grants(enrolled_create_gateway, allowed):
    fake = enrolled_create_gateway
    roles = [REC_BASE, CUSTOM_CREATOR]
    fake.frappe.db.get_all.return_value = roles
    fake.frappe.permissions.get_roles.return_value = roles
    fake.native_patient_can_create.return_value = allowed

    gate.bind_enrolled_registration_create(fake, ORDINARY_CREATE_BODY, fake.csrf)
    assert gate.ordinary_registration_native_preflight(fake, fake.user) is allowed
    fake.native_patient_can_create.assert_called_once_with()


@pytest.mark.parametrize("allowed", [True, False])
def test_ordinary_tx_b_checks_native_create_after_current_principal_lock(enrolled_create_gateway, allowed):
    fake = enrolled_create_gateway
    roles = [REC_BASE, CUSTOM_CREATOR]
    fake.frappe.db.get_all.return_value = roles
    fake.frappe.db.get_values.return_value = [(role,) for role in roles]
    fake.frappe.permissions.get_roles.return_value = roles
    fake.refresh_site_config = Mock()
    binding = gate.bind_enrolled_registration_create(fake, ORDINARY_CREATE_BODY, fake.csrf)

    def can_create():
        assert fake.frappe.db.get_value.call_args.kwargs["for_update"] is True
        assert fake.frappe.db.get_values.call_args.kwargs["for_update"] is True
        return allowed

    fake.native_patient_can_create.side_effect = can_create
    assert gate.reauthorize_enrolled_registration_create(fake, binding, binding.operation, fake.csrf) is allowed
    fake.native_patient_can_create.assert_called_once_with()


def test_ordinary_create_binds_canonical_operation_without_u1_or_authority_locks(
    enrolled_create_gateway,
):
    fake = enrolled_create_gateway
    # Only one of the two configured names is actually held; use the parsed name.
    fake.settings["clinic_ui_production_role_map"]["REC"] = [
        "Other Reception", f" {REC_BASE} ",
    ]
    bind = getattr(gate, "bind_enrolled_registration_create", None)
    assert bind is not None, "ordinary preclaim binder is missing"
    binding = bind(fake, ORDINARY_CREATE_BODY, fake.csrf)

    assert binding.context.site == fake.site
    assert binding.context.actor == fake.user
    assert binding.context.session_identity == fake.sid
    assert binding.context.operation_secret == b"\xab" * 32
    assert binding.context.clinic_authorized is True
    assert binding.context.csrf_authorized is True
    assert binding.context.settings_allowed is True
    assert binding.context.owner_only is False
    assert binding.operation.site == fake.site
    assert binding.operation.actor == fake.user
    assert binding.operation.kind == "create"
    assert binding.operation.operation_key == STATUS_KEY
    assert binding.operation.digest == (
        "8b0a1ae574a4980baf70e265ae3df2a50bdd81dc2ef8fa0e9faa9f010766ba26"
    )
    assert repr(binding) == object.__repr__(binding)
    with pytest.raises(FrozenInstanceError):
        binding.operation = replace(binding.operation)
    assert fake.events[:2] == [("suppress",), ("no_store",)]
    assert fake.setting.call_args_list.count(unittest.mock.call(gate.SETTING_NAME)) == 0
    assert fake.setting.call_args_list.count(unittest.mock.call(gate.SECRET_SETTING_NAME)) == 0
    fake.frappe.db.get_all.assert_called_once()
    fake.frappe.db.get_value.assert_not_called()
    fake.frappe.db.get_values.assert_not_called()
    fake.frappe.db._conn.cursor.assert_not_called()


@pytest.fixture
def ordinary_reauthorization(enrolled_create_gateway):
    fake = enrolled_create_gateway
    binding = gate.bind_enrolled_registration_create(fake, ORDINARY_CREATE_BODY, fake.csrf)
    fake.refresh_site_config = Mock()
    return fake, binding, fake.native_patient_can_create


def test_ordinary_reauthorization_refreshes_before_locking_current_roles(ordinary_reauthorization):
    fake, binding, native_create = ordinary_reauthorization
    fake.refresh_site_config.side_effect = lambda: fake.frappe.db.get_value.assert_not_called()
    assert gate.reauthorize_enrolled_registration_create(
        fake, binding, replace(binding.operation), fake.csrf
    ) is True
    fake.refresh_site_config.assert_called_once_with()
    assert fake.frappe.db.get_value.call_args.kwargs["for_update"] is True
    assert fake.frappe.db.get_values.call_args.kwargs["for_update"] is True
    native_create.assert_called_once_with()


@pytest.mark.parametrize("defect", ["binding_type", "owner", "digest", "key", "site", "actor"])
def test_ordinary_reauthorization_rejects_bad_binding_or_operation_before_gateway(
    ordinary_reauthorization, defect,
):
    fake, binding, native_create = ordinary_reauthorization
    operation = binding.operation
    if defect == "binding_type":
        binding = gate.RegistrationBinding(binding.context, operation)
    elif defect == "owner":
        binding = replace(binding, context=replace(binding.context, owner_only=True))
    elif defect == "key":
        operation = replace(operation, operation_key="different-operation")
    else:
        operation = replace(operation, **{defect: "1" * 64 if defect == "digest" else "other"})
    fake.setting.reset_mock()
    assert gate.reauthorize_enrolled_registration_create(fake, binding, operation, fake.csrf) is False
    fake.refresh_site_config.assert_not_called()
    fake.setting.assert_not_called()
    native_create.assert_not_called()


@pytest.mark.parametrize("defect", [
    "marker", "switch", "secret", "rec_lost", "site", "session", "epoch", "cookie",
    "stale_framework_roles", "workspace", "web_user", "disabled", "post", "csrf", "native_create", "native_error",
])
def test_ordinary_reauthorization_denies_current_drift(ordinary_reauthorization, defect):
    fake, binding, native_create = ordinary_reauthorization

    def refresh():
        if defect in ("marker", "switch", "secret"):
            setting, value = {
                "marker": (ORDINARY_MARKER, {"version": 2, "site": fake.site}),
                "switch": (ORDINARY_SWITCH, 1),
                "secret": (ORDINARY_SECRET, "ac" * 32),
            }[defect]
            fake.settings[setting] = value
        elif defect in ("rec_lost", "stale_framework_roles"):
            roles = [CUSTOM_CREATOR] if defect == "rec_lost" else [REC_BASE]
            fake.frappe.db.get_values.return_value = [(role,) for role in roles]
            if defect == "rec_lost":
                fake.frappe.permissions.get_roles.return_value = roles
        elif defect == "workspace":
            fake.frappe.local.request.headers["X-Clinic-Workspace"] = "NUR"
        elif defect == "site":
            fake.site = "other.example"
        elif defect == "session":
            fake.frappe.session.sid = fake.sid = "new-sid"
            fake.frappe.local.request.cookies["sid"] = fake.sid
            fake.frappe.local.request.headers["X-Clinic-Session-Epoch"] = session_epoch(
                ("e" * 64).encode(), fake.site, fake.sid
            )
        elif defect == "epoch":
            fake.frappe.local.request.headers["X-Clinic-Session-Epoch"] = "wrong"
        elif defect == "cookie":
            fake.frappe.local.request.cookies.clear()
        elif defect == "web_user":
            fake.frappe.db.get_value.return_value["user_type"] = "Website User"
        elif defect == "disabled":
            fake.frappe.db.get_value.return_value["enabled"] = 0
        elif defect == "post":
            fake.frappe.local.request.method = "GET"
        elif defect == "csrf":
            fake.frappe.session.data["csrf_token"] = "different"
        elif defect == "native_create":
            native_create.return_value = False
        elif defect == "native_error":
            native_create.side_effect = RuntimeError

    fake.refresh_site_config.side_effect = refresh
    assert gate.reauthorize_enrolled_registration_create(fake, binding, binding.operation, fake.csrf) is False
    fake.refresh_site_config.assert_called_once_with()
    assert native_create.call_count == int(defect in ("native_create", "native_error"))


@pytest.mark.parametrize("setting,value", [
    (ORDINARY_MARKER, None),
    (ORDINARY_MARKER, True),
    (ORDINARY_MARKER, {"version": True, "site": "ordinary.example"}),
    (ORDINARY_MARKER, {"version": 1.0, "site": "ordinary.example"}),
    (ORDINARY_MARKER, {"version": 1, "site": "ORDINARY.example"}),
    (ORDINARY_MARKER, {"version": 1, "site": "ordinary.example", "extra": True}),
    (ORDINARY_SWITCH, None),
    (ORDINARY_SWITCH, False),
    (ORDINARY_SWITCH, 1),
    (ORDINARY_SWITCH, "true"),
    (ORDINARY_SECRET, None),
    (ORDINARY_SECRET, b"a" * 64),
    (ORDINARY_SECRET, "AB" * 32),
    (ORDINARY_SECRET, "g" * 64),
    (ORDINARY_SECRET, "a" * 63),
    (ORDINARY_SECRET, "a" * 65),
    (ORDINARY_SECRET, "a" * 64 + "\n"),
])
def test_ordinary_create_requires_exact_settings(enrolled_create_gateway, setting, value):
    fake = enrolled_create_gateway
    fake.settings[setting] = value
    # Never fall back to the otherwise valid U1 secret.
    fake.settings[gate.SECRET_SETTING_NAME] = "u" * 32
    with pytest.raises(Denied):
        gate.bind_enrolled_registration_create(fake, ORDINARY_CREATE_BODY, fake.csrf)


@pytest.mark.parametrize("configured,roles", [
    ([REC_BASE], [CUSTOM_CREATOR]),
    (["Other Reception"], [REC_BASE, CUSTOM_CREATOR]),
])
def test_ordinary_create_requires_configured_rec_membership(
    enrolled_create_gateway, configured, roles,
):
    fake = enrolled_create_gateway
    fake.settings["clinic_ui_production_role_map"]["REC"] = configured
    fake.frappe.db.get_all.return_value = roles
    fake.frappe.permissions.get_roles.return_value = roles
    with pytest.raises(Denied):
        gate.bind_enrolled_registration_create(fake, ORDINARY_CREATE_BODY, fake.csrf)


@pytest.mark.parametrize("defect", [
    "u1-site", "get", "wrong-workspace", "missing-workspace", "epoch", "sid-cookie",
    "framework-sid", "token-auth", "disabled-session", "role-parity", "csrf", "missing-csrf",
])
def test_ordinary_create_rejects_defective_request(enrolled_create_gateway, defect, monkeypatch):
    fake = enrolled_create_gateway
    request = fake.frappe.local.request
    csrf = fake.csrf
    if defect == "u1-site":
        fake.site = gate.U1_SITE
        fake.settings[ORDINARY_MARKER]["site"] = fake.site
        authorize = Mock(wraps=gate.production_read.authorize_if_selected)
        monkeypatch.setattr(gate.production_read, "authorize_if_selected", authorize)
    elif defect == "get":
        request.method = "GET"
    elif defect == "wrong-workspace":
        request.headers["X-Clinic-Workspace"] = "NUR"
    elif defect == "missing-workspace":
        request.headers.pop("X-Clinic-Workspace")
    elif defect == "epoch":
        request.headers["X-Clinic-Session-Epoch"] = "stale"
    elif defect == "sid-cookie":
        request.cookies["sid"] = "different-browser"
    elif defect == "framework-sid":
        fake.frappe.session.sid = "different-framework-sid"
    elif defect == "token-auth":
        request.headers["Authorization"] = "token sample"
    elif defect == "disabled-session":
        fake.enabled = False
    elif defect == "role-parity":
        fake.frappe.permissions.get_roles.return_value = [REC_BASE, CUSTOM_CREATOR, "Clinic Nurse"]
    elif defect == "csrf":
        csrf = "different-csrf"
    elif defect == "missing-csrf":
        csrf = None
    with pytest.raises(Denied):
        gate.bind_enrolled_registration_create(fake, ORDINARY_CREATE_BODY, csrf)
    if defect == "u1-site":
        authorize.assert_not_called()


@pytest.mark.parametrize("body", [
    {},
    {**ORDINARY_CREATE_BODY, "operation_key": "short"},
    {**ORDINARY_CREATE_BODY, "operation_key": "clinic-ui-reserved-key"},
    {**ORDINARY_CREATE_BODY, "mobile": "invalid"},
    {**ORDINARY_CREATE_BODY, "actor": "other@example.invalid"},
])
def test_ordinary_create_refuses_invalid_payload(enrolled_create_gateway, body):
    fake = enrolled_create_gateway
    with pytest.raises(Denied):
        gate.bind_enrolled_registration_create(fake, body, fake.csrf)


def test_ordinary_create_binds_phone_without_changing_omitted_digest(enrolled_create_gateway):
    fake = enrolled_create_gateway

    def bind(**contacts):
        return gate.bind_enrolled_registration_create(
            fake, {**ORDINARY_CREATE_BODY, **contacts}, fake.csrf,
        ).operation

    old = bind()
    assert bind(phone="") == old
    assert bind(phone=" +66 2 123 4567 ") == bind(phone="+66 2 123 4567")
    assert bind(phone="+66 2 123 4567").digest != old.digest
    assert bind(phone="+66 2 123 4568").digest != bind(phone="+66 2 123 4567").digest


if __name__ == "__main__":
    unittest.main()

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.runtime.frappe_gateway import Gateway as FrappeGateway
from clinic_ui.runtime import production_checkin


class ProductionCheckinBoundaryTests(unittest.TestCase):
    def test_native_datetime_matches_exact_gateway_iso_version_for_unlocked_and_locked_reads(self):
        native_modified = datetime(2026, 11, 26, 9, 30, 12, 123456)
        projected_modified = native_modified.isoformat()
        for lock in (False, True):
            with self.subTest(lock=lock):
                gateway = Mock()
                gateway.frappe.session.user = "rec@example.com"
                gateway._text_value.side_effect = FrappeGateway._text_value
                profile = {"company": "Clinic", "service_units": ["Unit"]}
                context = {
                    "actor": "rec@example.com",
                    "profile": profile,
                    "appointment": {
                        "appointment_id": "APT-1",
                        "modified": projected_modified,
                    },
                }
                gateway.frappe.get_doc.return_value = SimpleNamespace(
                    name="APT-1", modified=native_modified,
                    company="Clinic", service_unit="Unit", status="No Show",
                )
                gateway.frappe.has_permission.return_value = True
                with patch.object(production_checkin, "_authority", return_value=context):
                    result = production_checkin.qualify(gateway, "APT-1", lock=lock)
                self.assertEqual(
                    result,
                    {"appointment_id": "APT-1", "modified": projected_modified},
                )
                gateway._text_value.assert_called_once_with(native_modified)

    def test_native_datetime_stale_or_unrepresentable_version_still_fails_closed(self):
        projected = datetime(2026, 11, 26, 9, 30, 12, 123456)
        for native_modified in (
            datetime(2026, 11, 26, 9, 30, 12, 123457),
            object(),
        ):
            with self.subTest(native_modified=native_modified):
                gateway = Mock()
                gateway.frappe.session.user = "rec@example.com"
                gateway._text_value.side_effect = FrappeGateway._text_value
                context = {
                    "actor": "rec@example.com",
                    "profile": {"company": "Clinic", "service_units": ["Unit"]},
                    "appointment": {
                        "appointment_id": "APT-1",
                        "modified": projected.isoformat(),
                    },
                }
                gateway.frappe.get_doc.return_value = SimpleNamespace(
                    name="APT-1", modified=native_modified,
                    company="Clinic", service_unit="Unit",
                )
                gateway.frappe.has_permission.return_value = True
                with patch.object(production_checkin, "_authority", return_value=context):
                    self.assertIsNone(
                        production_checkin.qualify(gateway, "APT-1", lock=True)
                    )

    def test_qualification_uses_current_in_scope_appointment_without_new_status_rules(self):
        gateway = Mock()
        gateway.frappe.session.user = "rec@example.com"
        gateway._text_value.side_effect = FrappeGateway._text_value
        profile = {"company": "Clinic", "service_units": ["Unit"]}
        context = {
            "actor": "rec@example.com",
            "profile": profile,
            "appointment": {"appointment_id": "APT-1", "modified": "current"},
        }
        gateway.frappe.get_doc.return_value = SimpleNamespace(
            name="APT-1", modified="current", company="Clinic",
            service_unit="Unit", status="No Show",
        )
        gateway.frappe.has_permission.return_value = True
        with patch.object(production_checkin, "_authority", return_value=context):
            result = production_checkin.qualify(gateway, "APT-1", lock=True)
        self.assertEqual(result, {"appointment_id": "APT-1", "modified": "current"})
        gateway.frappe.get_doc.assert_called_once_with(
            "Patient Appointment", "APT-1", for_update=True,
        )
        gateway.frappe.db.get_value.assert_not_called()

    def test_qualification_rejects_out_of_scope_or_stale_locked_record(self):
        gateway = Mock()
        gateway.frappe.session.user = "rec@example.com"
        gateway._text_value.side_effect = FrappeGateway._text_value
        context = {
            "actor": "rec@example.com",
            "profile": {"company": "Clinic", "service_units": ["Unit"]},
            "appointment": {"appointment_id": "APT-1", "modified": "current"},
        }
        gateway.frappe.get_doc.return_value = SimpleNamespace(
            name="APT-1", modified="stale", company="Clinic",
            service_unit="Unit", status="Open",
        )
        gateway.frappe.has_permission.return_value = True
        with patch.object(production_checkin, "_authority", return_value=context):
            self.assertIsNone(production_checkin.qualify(gateway, "APT-1", lock=True))
            gateway.frappe.get_doc.return_value.modified = "current"
            gateway.frappe.get_doc.return_value.company = "Other"
            self.assertIsNone(production_checkin.qualify(gateway, "APT-1", lock=True))


class ProductionCheckinAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.gateway = Mock()
        self.gateway.site = "clinic.local"
        self.gateway.frappe.session.user = "rec@example.com"
        self.gateway.frappe.local.request.headers = {
            "X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": "epoch"
        }
        self.gateway.setting.side_effect = lambda key: {
            "clinic_ui_production_checkin_enabled": True,
            "clinic_ui_production_reception_appointment_read": {
                "site": "clinic.local", "company": "Clinic",
                "service_units": ["Unit"], "patient_naming_series": "HLC-PAT-.YYYY.-",
                "role_bundles": [["Reception"]],
            },
        }.get(key)
        self.gateway.native_reception_appointment_profile_valid.return_value = True
        self.gateway.frappe.has_permission.return_value = True
        self.gateway.frappe.get_list.return_value = [{"name": "APT-1"}]
        self.gateway.native_reception_appointment.return_value = {
            "company": "Clinic", "service_unit": "Unit",
            "patient": "HLC-PAT-2026-00001", "patient_name": "Patient",
            "appointment_date": "2026-11-25", "appointment_time": "10:00:00",
            "status": "Open", "modified": "2026-11-25 09:00:00",
        }
        self.view = SimpleNamespace(user="rec@example.com", sid="sid")
        self.gateway.frappe.local.request.cookies = {"sid": "sid"}
        self.settings = SimpleNamespace(
            as_role_map=lambda: {"REC": ("Reception",), "DOC": ("Clinic Doctor",)}
        )
        self.production = (
            self.settings, self.view, "REC", ("Reception",)
        )
        self.auth = patch("clinic_ui.endpoints.production_read.authorize_if_selected",
                          return_value=self.production)
        self.authorize = self.auth.start()
        self.addCleanup(self.auth.stop)

    def test_valid_authority_returns_private_context(self):
        result = production_checkin._authority(self.gateway, "APT-1")
        self.assertEqual(result["actor"], "rec@example.com")
        self.assertEqual(result["profile"]["company"], "Clinic")
        self.assertEqual(result["appointment"]["patient_number"], "HLC-PAT-2026-00001")
        self.authorize.assert_called_once_with(
            self.gateway, frozenset({"REC"}), include_roles=True
        )
        self.gateway.frappe.has_permission.assert_called_once_with(
            "Patient Appointment", ptype="write", doc="APT-1", user="rec@example.com"
        )

    def test_rejects_missing_explicit_workspace_epoch_or_cookie(self):
        for key in ("X-Clinic-Workspace", "X-Clinic-Session-Epoch"):
            with self.subTest(key=key):
                saved = self.gateway.frappe.local.request.headers.pop(key)
                self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))
                self.gateway.frappe.local.request.headers[key] = saved
        self.gateway.frappe.local.request.cookies = {"sid": "other"}
        self.gateway.deny.side_effect = PermissionError()
        self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))

    def test_rejects_flag_profile_scope_permission_and_aliases(self):
        for flag in (None, False, 1, "true"):
            with self.subTest(flag=flag):
                original = self.gateway.setting.side_effect
                self.gateway.setting.side_effect = lambda key: flag if key == "clinic_ui_production_checkin_enabled" else original(key)
                self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))
                self.gateway.setting.side_effect = original
        for appointment in ("wsa1_example", " APT-1", "", None):
            self.assertIsNone(production_checkin._authority(self.gateway, appointment))
        self.gateway.frappe.has_permission.return_value = False
        self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))
        self.gateway.frappe.has_permission.return_value = True
        self.gateway.native_reception_appointment.return_value["company"] = "Other"
        self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))
        self.gateway.native_reception_appointment.return_value["company"] = "Clinic"
        self.authorize.return_value = (*self.production[:3], ("Other",))
        self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))

    def test_rejects_unselected_or_failed_fresh_authorization(self):
        self.authorize.return_value = None
        self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))
        self.authorize.side_effect = PermissionError()
        self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))

    def test_rejects_read_actor_and_nonboolean_permission(self):
        self.gateway.frappe.get_list.return_value = []
        self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))
        self.gateway.frappe.get_list.return_value = [{"name": "APT-1"}]
        self.gateway.frappe.session.user = "other@example.com"
        self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))
        self.gateway.frappe.session.user = self.view.user
        self.gateway.frappe.has_permission.return_value = "yes"
        self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))

    def test_real_production_gate_rejects_stale_epoch(self):
        self.auth.stop()
        self.gateway.deny.side_effect = PermissionError()
        self.gateway.frappe.local.site = self.gateway.site
        self.gateway.frappe.get_site_path.return_value = "/site/private"
        self.gateway.current_session = self.view
        self.gateway.fresh_user_roles.return_value = ("Reception",)
        settings = SimpleNamespace(epoch_secret=b"x" * 32)
        settings.as_role_map = lambda: {"REC": ("Reception",)}
        original = self.gateway.setting.side_effect
        self.gateway.setting.side_effect = lambda key: {
            "clinic_ui_production_read_enabled": True,
            "clinic_ui_production_epoch_secret": "x" * 32,
        }.get(key, original(key))
        with patch("clinic_ui.endpoints.common.require_authorized_session"), \
             patch("clinic_ui.endpoints.production_read.production_enrollment.verify_production_enrollment", return_value=True), \
             patch("clinic_ui.endpoints.production_read.config._role_map", return_value=(("REC", ("Reception",)),)), \
             patch("clinic_ui.endpoints.production_read.config.Settings", return_value=settings), \
             patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=b"x" * 64), \
             patch("clinic_ui.endpoints.production_read.session_epoch", return_value="current"):
            self.assertIsNone(production_checkin._authority(self.gateway, "APT-1"))
            self.gateway.frappe.local.request.headers["X-Clinic-Session-Epoch"] = "current"
            self.assertIsNotNone(production_checkin._authority(self.gateway, "APT-1"))

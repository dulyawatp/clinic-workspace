"""Real-authorizer regression for the witness-free billing read.

Only enrollment, the common session calls, the patient-ref key and the
gateway are stubbed. Role policy, epoch derivation and browser-session binding
run for real.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import linked_encounter, production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError

SITE = "site.local"
SECRET = "s" * 40
SID = "sid-1"
ENABLED = production_read.ENABLED
SETTINGS = {
    ENABLED: True,
    "clinic_ui_production_site": SITE,
    "clinic_ui_production_marker_sha256": "marker",
    "clinic_ui_production_role_map": {"DOC": ["Doctor"], "NUR": ["Nurse"]},
    "clinic_ui_production_epoch_secret": SECRET,
}


def gateway(headers=None, cookie=SID):
    gw = Mock()
    gw.setting.side_effect = lambda key: SETTINGS.get(key)
    gw.site = SITE
    gw.current_session = SimpleNamespace(user="doctor@example.com", sid=SID, full_name="Doctor")
    gw.fresh_user_roles.return_value = ("Doctor",)
    gw.deny.side_effect = PermissionError("denied")
    gw.frappe.local.site = SITE
    gw.frappe.get_site_path.return_value = "/tmp/private"
    gw.frappe.local.request = SimpleNamespace(headers=headers or {}, cookies={"sid": cookie})
    return gw


def epoch(sid=SID):
    return session_epoch(SECRET.encode("utf-8"), SITE, sid)


class StrictAuthorizerTest(unittest.TestCase):
    def setUp(self):
        patches = [
            patch("clinic_ui.endpoints.production_read.common", Mock()),
            patch("clinic_ui.endpoints.production_read.production_enrollment.verify_production_enrollment",
                  return_value=True),
            patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=b"key"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def authorize(self, gw, *, strict):
        return production_read.authorize_if_selected(
            gw, frozenset({"DOC"}), strict_selection=strict,
        )

    def test_strict_denies_sole_doc_without_workspace_or_epoch(self):
        with self.assertRaises(PermissionError):
            self.authorize(gateway(), strict=True)

    def test_strict_denies_workspace_without_epoch(self):
        with self.assertRaises(PermissionError):
            self.authorize(gateway({"X-Clinic-Workspace": "DOC"}), strict=True)

    def test_strict_denies_wrong_workspace(self):
        with self.assertRaises(PermissionError):
            self.authorize(gateway({"X-Clinic-Workspace": "NUR", "X-Clinic-Session-Epoch": epoch()}), strict=True)

    def test_strict_denies_stale_epoch(self):
        with self.assertRaises(PermissionError):
            self.authorize(gateway({"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": epoch("old-sid")}), strict=True)

    def test_strict_denies_cookie_not_bound_to_session(self):
        gw = gateway({"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": epoch()}, cookie="other")
        with self.assertRaises(PermissionError):
            self.authorize(gw, strict=True)

    def test_strict_accepts_explicit_selected_doc_with_matching_epoch(self):
        settings, view, role = self.authorize(
            gateway({"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": epoch()}), strict=True,
        )
        self.assertEqual(role, "DOC")
        self.assertEqual(view.user, "doctor@example.com")

    def test_default_lane_keeps_implicit_singleton_for_existing_callers(self):
        _, _, role = self.authorize(gateway(), strict=False)
        self.assertEqual(role, "DOC")


class BillingEndpointRealAuthorizerTest(unittest.TestCase):
    def setUp(self):
        patches = [
            patch("clinic_ui.endpoints.production_read.common", Mock()),
            patch("clinic_ui.endpoints.production_read.production_enrollment.verify_production_enrollment",
                  return_value=True),
            patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=b"key"),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def test_sole_doc_without_context_never_reaches_billing(self):
        gw = gateway()
        with patch("clinic_ui.runtime.production_linked.billing_appointment") as billing:
            with self.assertRaises(PermissionError):
                linked_encounter.open_billing_for_appointment(gw, "APT-1")
        billing.assert_not_called()
        gw.linked_context.assert_not_called()

    def test_wrong_or_stale_context_never_reaches_billing(self):
        contexts = (
            {"X-Clinic-Workspace": "NUR", "X-Clinic-Session-Epoch": epoch()},
            {"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": epoch("old-sid")},
        )
        for headers in contexts:
            with self.subTest(headers=headers), patch(
                "clinic_ui.runtime.production_linked.billing_appointment"
            ) as billing, self.assertRaises(PermissionError):
                linked_encounter.open_billing_for_appointment(gateway(headers), "APT-1")
            billing.assert_not_called()

    def test_explicit_doc_context_returns_only_the_appointment(self):
        gw = gateway({"X-Clinic-Workspace": "DOC", "X-Clinic-Session-Epoch": epoch()})
        with patch("clinic_ui.runtime.production_linked.billing_appointment", return_value="APT-1") as billing:
            result = linked_encounter.open_billing_for_appointment(gw, "APT-1")
        self.assertEqual(result, {"appointment": "APT-1"})
        billing.assert_called_once()

    def test_invalid_reference_still_fails_before_authorizer(self):
        with patch("clinic_ui.endpoints.production_read.authorize_if_selected") as auth, \
             self.assertRaises(LinkedEncounterError):
            linked_encounter.open_billing_for_appointment(gateway(), "")
        auth.assert_not_called()


if __name__ == "__main__":
    unittest.main()

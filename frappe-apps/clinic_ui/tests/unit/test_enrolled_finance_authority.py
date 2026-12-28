"""Enrolled production authority for finance writes and bootstrap flags."""

import unittest
from types import SimpleNamespace
from unittest import mock

from clinic_ui.core import config, write_fence
from clinic_ui.endpoints import finance_write, production_read, session

from .fake_gateway import session_view

ENROLLED_ROLE = "CAS"
EPOCH = "current"
SITE = "synthetic.local"


def enrolled_gateway(*, enabled=True, headers=None, cookie="sid-cas", user="cas@example.test", csrf_ok=True):
    view = session_view(sid="sid-cas", user=user, roles=("Cashier",))
    gateway = mock.Mock()
    gateway.site = SITE
    gateway.current_session = view
    gateway.fresh_user_roles.return_value = ("Cashier",)
    gateway.csrf_token_valid.return_value = csrf_ok
    gateway.deny.side_effect = PermissionError("denied")
    gateway.frappe.local.site = SITE
    gateway.frappe.get_site_path.return_value = "/site/private"
    request = mock.Mock()
    request.headers = dict(headers or {})
    request.cookies = {"sid": cookie}
    gateway.frappe.local.request = request
    values = {
        production_read.ENABLED: True if enabled else None,
        "clinic_ui_production_epoch_secret": "x" * 32,
    }
    gateway.setting.side_effect = lambda key: values.get(key)
    return gateway, view


def patches(view):
    settings = SimpleNamespace(
        epoch_secret=b"x" * 32,
        as_role_map=lambda: {ENROLLED_ROLE: ("Cashier",)},
    )
    return [
        mock.patch("clinic_ui.endpoints.common.begin"),
        mock.patch("clinic_ui.endpoints.common.require_authorized_session"),
        mock.patch("clinic_ui.endpoints.production_read.production_enrollment.verify_production_enrollment", return_value=True),
        mock.patch("clinic_ui.endpoints.production_read.config._role_map", return_value=((ENROLLED_ROLE, ("Cashier",)),)),
        mock.patch("clinic_ui.endpoints.production_read.config.Settings", return_value=settings),
        mock.patch("clinic_ui.endpoints.production_read.patient_ref_key", return_value=b"x" * 64),
        mock.patch("clinic_ui.endpoints.production_read.session_epoch", return_value=EPOCH),
    ]


def authority(gateway, allowed=frozenset({ENROLLED_ROLE})):
    return finance_write._write_authority(gateway, allowed, "csrf")


class EnrolledWriteAuthorityTests(unittest.TestCase):
    def run_enrolled(self, gateway, view, allowed=frozenset({ENROLLED_ROLE})):
        active = patches(view)
        for patcher in active:
            patcher.start()
        self.addCleanup(lambda: [p.stop() for p in active])
        with mock.patch("clinic_ui.endpoints.common.authorize_invoice_write") as legacy:
            try:
                result = authority(gateway, allowed)
            except PermissionError:
                result = "denied"
            return result, legacy

    def test_selected_cas_with_matching_workspace_and_epoch_is_permitted(self):
        gateway, view = enrolled_gateway(headers={"X-Clinic-Workspace": ENROLLED_ROLE, "X-Clinic-Session-Epoch": EPOCH})
        result, legacy = self.run_enrolled(gateway, view)
        self.assertEqual(result[2], ENROLLED_ROLE)
        legacy.assert_not_called()

    def test_selected_single_eligible_role_needs_no_headers(self):
        gateway, view = enrolled_gateway()
        result, legacy = self.run_enrolled(gateway, view)
        self.assertEqual(result[2], ENROLLED_ROLE)
        legacy.assert_not_called()

    def test_wrong_workspace_is_refused(self):
        gateway, view = enrolled_gateway(headers={"X-Clinic-Workspace": "REC", "X-Clinic-Session-Epoch": EPOCH})
        result, legacy = self.run_enrolled(gateway, view)
        self.assertEqual(result, "denied")
        legacy.assert_not_called()

    def test_stale_session_epoch_is_refused(self):
        gateway, view = enrolled_gateway(headers={"X-Clinic-Workspace": ENROLLED_ROLE, "X-Clinic-Session-Epoch": "stale"})
        result, _ = self.run_enrolled(gateway, view)
        self.assertEqual(result, "denied")

    def test_cookie_mismatch_is_refused(self):
        gateway, view = enrolled_gateway(cookie="other-session")
        result, _ = self.run_enrolled(gateway, view)
        self.assertEqual(result, "denied")

    def test_authorization_header_is_refused(self):
        gateway, view = enrolled_gateway(headers={"Authorization": "Bearer x"})
        result, _ = self.run_enrolled(gateway, view)
        self.assertEqual(result, "denied")

    def test_bad_csrf_is_refused(self):
        gateway, view = enrolled_gateway(csrf_ok=False)
        result, _ = self.run_enrolled(gateway, view)
        self.assertEqual(result, "denied")

    def test_reserved_latch_actor_is_refused(self):
        gateway, view = enrolled_gateway(user=write_fence.LATCH_ACTOR)
        result, _ = self.run_enrolled(gateway, view)
        self.assertEqual(result, "denied")

    def test_role_outside_the_allowed_set_is_refused(self):
        gateway, view = enrolled_gateway()
        result, _ = self.run_enrolled(gateway, view, allowed=frozenset({"MGR"}))
        self.assertEqual(result, "denied")

    def test_unselected_production_falls_back_to_the_legacy_native_gate(self):
        gateway, view = enrolled_gateway(enabled=False)
        with mock.patch("clinic_ui.endpoints.production_read.config.Settings"):
            with mock.patch("clinic_ui.endpoints.common.authorize_invoice_write", return_value=("S", view, "CAS")) as legacy:
                result = authority(gateway)
        self.assertEqual(result, ("S", view, "CAS"))
        legacy.assert_called_once()


class EnrolledBootstrapFlagTests(unittest.TestCase):
    def bootstrap(self, flags):
        gateway, view = enrolled_gateway()
        gateway.csrf_token.return_value = "csrf-token-value-0123456789"
        settings = SimpleNamespace(epoch_secret=b"x" * 32)
        production = (settings, view, ENROLLED_ROLE, [ENROLLED_ROLE], ("Cashier",))
        with mock.patch("clinic_ui.endpoints.session.common.begin"), \
             mock.patch("clinic_ui.endpoints.session.common.live_view", return_value=view), \
             mock.patch("clinic_ui.endpoints.session.common.require_authorized_session"), \
             mock.patch("clinic_ui.endpoints.production_read.authorize_if_selected", return_value=production), \
             mock.patch("clinic_ui.endpoints.session.session_epoch", return_value=EPOCH), \
             mock.patch("clinic_ui.endpoints.session._production_booking_enabled", return_value=False), \
             mock.patch("clinic_ui.endpoints.session._production_owner_staff_enabled", return_value=False), \
             mock.patch("clinic_ui.endpoints.session._finance_write_flags", return_value=flags) as finance:
            result = session.bootstrap(gateway)
        finance.assert_called_once()
        return result

    def test_qualified_cas_advertises_finance_flags_and_settlement_marker(self):
        result = self.bootstrap((True, True))
        self.assertEqual(result["capabilities"]["write.invoice.submit"], "enabled")
        self.assertEqual(result["capabilities"]["write.payment.receive"], "enabled")
        self.assertEqual(result["paymentSettlement"], "full_balance_v1")

    def test_unqualified_enrolled_role_advertises_nothing_finance(self):
        result = self.bootstrap((False, False))
        self.assertNotEqual(result["capabilities"]["write.invoice.submit"], "enabled")
        self.assertNotEqual(result["capabilities"]["write.payment.receive"], "enabled")
        self.assertNotIn("paymentSettlement", result)


if __name__ == "__main__":
    unittest.main()

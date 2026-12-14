"""Owner-only creation tests for a narrowly mapped Clinic Cashier role."""

import types
import unittest
from unittest.mock import Mock, patch

from clinic_ui.endpoints import owner_staff


def owner_gateway():
    gateway = Mock()
    gateway.site = "clinic.local"
    gateway.frappe.db._conn = object()
    gateway.deny.side_effect = PermissionError("denied")
    gateway.respond_write.side_effect = lambda status, body: (status, body)
    return gateway


class OwnerCashierCreationTests(unittest.TestCase):
    def test_options_fail_closed_until_dedicated_cas_role_is_proven(self):
        gateway = owner_gateway()
        settings = object()
        view = types.SimpleNamespace(user="owner@example.test")
        role_map = {"CAS": ("Accounts User",)}
        with patch.object(
            owner_staff, "_assignment_gate",
            return_value=(settings, view, role_map, {}),
        ), patch.object(
            gateway, "owner_cashier_create_role", return_value=None
        ) as role:
            self.assertEqual(
                owner_staff.cashier_create_options(gateway),
                (503, {"code": "UNAVAILABLE"}),
            )
        role.assert_called_once_with(role_map)

    def test_options_offer_only_the_exact_proven_dedicated_cashier_role(self):
        gateway = owner_gateway()
        view = types.SimpleNamespace(user="owner@example.test")
        role_map = {"CAS": ("Accounts User", "Clinic Cashier")}
        with patch.object(
            owner_staff, "_assignment_gate",
            return_value=(object(), view, role_map, {}),
        ), patch.object(
            gateway, "owner_cashier_create_role", return_value="Clinic Cashier"
        ):
            self.assertEqual(
                owner_staff.cashier_create_options(gateway),
                {"choices": [{"role": "Clinic Cashier", "label": "Clinic Cashier"}]},
            )

    def test_create_uses_server_owned_exact_role_and_never_accepts_browser_roles(self):
        gateway = owner_gateway()
        view = types.SimpleNamespace(user="owner@example.test")
        role_map = {"CAS": ("Accounts User", "Clinic Cashier")}
        body = {
            "email": "cashier@example.test",
            "firstName": "Casey",
            "lastName": "Cashier",
        }
        with patch.object(
            owner_staff, "_assignment_gate",
            return_value=(object(), view, role_map, {}),
        ) as owner_gate, patch.object(
            gateway, "owner_cashier_create_role", return_value="Clinic Cashier"
        ), patch.object(
            gateway, "owner_staff_create", return_value={
                "userId": "cashier@example.test",
                "email": "cashier@example.test",
                "enabled": True,
                "roles": ["Clinic Cashier"],
            },
        ) as create:
            result = owner_staff.create_cashier(gateway, body, "csrf")
        self.assertEqual(result["roles"], ["Clinic Cashier"])
        create.assert_called_once_with(
            {
                **body,
                "roles": ["Clinic Cashier"],
                "send_welcome_email": 0,
            },
            "owner@example.test",
            strict_roles=("Clinic Cashier",),
        )
        owner_gate.assert_called_once_with(gateway, "csrf", write=True)

    def test_unprovisioned_role_never_calls_native_create(self):
        gateway = owner_gateway()
        view = types.SimpleNamespace(user="owner@example.test")
        with patch.object(
            owner_staff, "_assignment_gate",
            return_value=(object(), view, {"CAS": ("Accounts User",)}, {}),
        ), patch.object(
            gateway, "owner_cashier_create_role", return_value=None
        ), patch.object(gateway, "owner_staff_create") as create:
            self.assertEqual(
                owner_staff.create_cashier(
                    gateway,
                    {
                        "email": "cashier@example.test",
                        "firstName": "Casey",
                        "lastName": "Cashier",
                    },
                    "csrf",
                ),
                (503, {"code": "UNAVAILABLE"}),
            )
        create.assert_not_called()

    def test_legacy_generic_create_cannot_assign_accounts_user_as_cashier(self):
        gateway = owner_gateway()
        view = types.SimpleNamespace(user="owner@example.test")
        with patch.object(
            owner_staff, "_role_gate",
            return_value=(object(), view, ("Reception Role",)),
        ), patch.object(gateway, "owner_staff_create") as create:
            result = owner_staff.create_staff(
                gateway,
                {
                    "email": "cashier@example.test",
                    "firstName": "Casey",
                    "lastName": "Cashier",
                    "roles": ["Accounts User"],
                },
                "csrf",
            )
        self.assertEqual(result, (422, {"code": "VALIDATION"}))
        create.assert_not_called()

    def test_cashier_create_requires_csrf_and_rejects_extra_client_authority(self):
        gateway = owner_gateway()
        view = types.SimpleNamespace(user="owner@example.test")
        with patch.object(
            owner_staff, "_assignment_gate",
            return_value=(object(), view, {"CAS": ("Clinic Cashier",)}, {}),
        ), patch.object(gateway, "owner_cashier_create_role", return_value="Clinic Cashier"), patch.object(
            gateway, "owner_staff_create"
        ) as create:
            self.assertEqual(
                owner_staff.create_cashier(
                    gateway,
                    {
                        "email": "cashier@example.test",
                        "firstName": "Casey",
                        "lastName": "Cashier",
                        "roles": ["Accounts User"],
                    },
                    "csrf",
                ),
                (422, {"code": "VALIDATION"}),
            )
        create.assert_not_called()

    def test_native_duplicate_and_uncertain_outcomes_are_not_reported_as_success(self):
        gateway = owner_gateway()
        view = types.SimpleNamespace(user="owner@example.test")
        with patch.object(
            owner_staff, "_assignment_gate",
            return_value=(object(), view, {"CAS": ("Clinic Cashier",)}, {}),
        ), patch.object(
            gateway, "owner_cashier_create_role", return_value="Clinic Cashier"
        ), patch.object(
            gateway, "owner_staff_create",
            side_effect=[{"code": "EMAIL_IN_USE"}, {"code": "WRITE_UNCERTAIN"}],
        ):
            duplicate = owner_staff.create_cashier(
                gateway,
                {"email": "cashier@example.test", "firstName": "Casey", "lastName": "Cashier"},
                "csrf",
            )
            uncertain = owner_staff.create_cashier(
                gateway,
                {"email": "other@example.test", "firstName": "Casey", "lastName": "Cashier"},
                "csrf",
            )
        self.assertEqual(duplicate, (409, {"code": "EMAIL_IN_USE"}))
        self.assertEqual(uncertain, (409, {"code": "WRITE_UNCERTAIN"}))

    def test_unverified_native_role_readback_is_uncertain_and_rolled_back(self):
        gateway = owner_gateway()
        view = types.SimpleNamespace(user="owner@example.test")
        with patch.object(
            owner_staff, "_assignment_gate",
            return_value=(object(), view, {"CAS": ("Clinic Cashier",)}, {}),
        ), patch.object(
            gateway, "owner_cashier_create_role", return_value="Clinic Cashier"
        ), patch.object(
            gateway, "owner_staff_create",
            return_value={
                "userId": "cashier@example.test",
                "email": "cashier@example.test",
                "enabled": True,
                "roles": ["Clinic Cashier", "Accounts User"],
            },
        ):
            result = owner_staff.create_cashier(
                gateway,
                {"email": "cashier@example.test", "firstName": "Casey", "lastName": "Cashier"},
                "csrf",
            )
        self.assertEqual(result, (409, {"code": "WRITE_UNCERTAIN"}))
        gateway.rollback.assert_called_once()


if __name__ == "__main__":
    unittest.main()

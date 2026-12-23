"""Native site binding and dedicated-role qualification for Owner Cashier creation."""

import types
import unittest
from unittest.mock import Mock, patch

from clinic_ui.runtime.frappe_gateway import Gateway


def gateway():
    value = object.__new__(Gateway)
    value._frappe = Mock()
    value._frappe.local.site = "clinic.local"
    value.setting = lambda key: {
        "clinic_ui_owner_staff_create_enabled": True,
        "clinic_ui_owner_staff_create_site": "clinic.local",
        "clinic_ui_owner_staff_create_hooks_reviewed_site": "clinic.local",
        "clinic_ui_owner_assignable_roles": {"CAS": ["Clinic Cashier"]},
    }.get(key)
    role = types.SimpleNamespace(
        name="Clinic Cashier", disabled=0, desk_access=1, is_custom=1,
        check_permission=Mock(),
    )
    value.frappe.get_doc.return_value = role
    value._fields_readable = Mock(return_value=True)
    value.frappe.db.exists.return_value = False
    value.frappe.db.get_all.return_value = []
    value.frappe.get_meta.return_value = types.SimpleNamespace(permissions=[])
    value.frappe.permissions.get_doctype_ptype_map.return_value = {}
    value.frappe.permissions.get_rights.return_value = (
        "read", "write", "create", "delete", "submit", "cancel", "amend",
        "report", "export", "import", "share", "print", "email", "select",
        "set_user_permissions", "impersonate",
    )
    value.frappe.permissions.get_all_perms.return_value = [
        {"role": "Clinic Cashier", "parent": "Company", "read": 1},
        {"role": "Clinic Cashier", "parent": "Sales Invoice", "read": 1},
    ]
    return value


class OwnerCashierRoleGateTests(unittest.TestCase):
    def test_cashier_role_accepts_legacy_company_and_sales_invoice_read(self):
        value = gateway()
        value.owner_role_choices = Mock(return_value=())
        self.assertEqual(
            value.owner_cashier_create_role({"CAS": ("Clinic Cashier",)}),
            "Clinic Cashier",
        )

    def test_cashier_role_accepts_unconditional_customer_read_with_base_grants(self):
        value = gateway()
        value.frappe.permissions.get_all_perms.return_value.append(
            {"role": "Clinic Cashier", "parent": "Customer", "read": 1,
             "permlevel": 0, "if_owner": 0, "mask": 0, "match": ""}
        )
        value.owner_role_choices = Mock(return_value=())
        self.assertEqual(
            value.owner_cashier_create_role({"CAS": ("Clinic Cashier",)}),
            "Clinic Cashier",
        )

    def test_cashier_role_rejects_missing_required_financial_or_company_read(self):
        for permitted in (
            ("Company",),
            ("Sales Invoice",),
            (),
            ("Company", "Customer"),
            ("Sales Invoice", "Customer"),
            ("Customer",),
        ):
            with self.subTest(permitted=permitted):
                value = gateway()
                value.frappe.permissions.get_all_perms.return_value = [
                    {"role": "Clinic Cashier", "parent": parent, "read": 1}
                    for parent in permitted
                ]
                value.owner_role_choices = Mock(return_value=())
                self.assertIsNone(
                    value.owner_cashier_create_role({"CAS": ("Clinic Cashier",)})
                )

    def test_cashier_role_rejects_non_read_only_or_restricted_customer_grants(self):
        for extra in (
            {"write": 1},
            {"create": 1},
            {"select": 1},
            {"delete": 1},
            {"if_owner": 1},
            {"permlevel": 1},
            {"mask": 1},
            {"match": "restricted"},
            {"unknown_constraint": 1},
        ):
            with self.subTest(extra=extra):
                value = gateway()
                value.frappe.permissions.get_all_perms.return_value.append(
                    {"role": "Clinic Cashier", "parent": "Customer", "read": 1, **extra}
                )
                value.owner_role_choices = Mock(return_value=())
                self.assertIsNone(
                    value.owner_cashier_create_role({"CAS": ("Clinic Cashier",)})
                )

    def test_cashier_role_rejects_clinical_supplier_payment_write_and_export_rights(self):
        for extra in (
            {"parent": "Patient", "read": 1},
            {"parent": "Supplier", "read": 1},
            {"parent": "Payment Entry", "write": 1},
            {"parent": "Sales Invoice", "export": 1},
        ):
            for upgraded in (False, True):
                with self.subTest(extra=extra, upgraded=upgraded):
                    value = gateway()
                    rows = value.frappe.permissions.get_all_perms.return_value
                    if upgraded:
                        rows.append(
                            {"role": "Clinic Cashier", "parent": "Customer", "read": 1}
                        )
                    rows.append({"role": "Clinic Cashier", **extra})
                    value.owner_role_choices = Mock(return_value=())
                    self.assertIsNone(
                        value.owner_cashier_create_role({"CAS": ("Clinic Cashier",)})
                    )

    def test_cashier_role_effect_query_is_bounded(self):
        value = gateway()
        value.frappe.permissions.get_all_perms.return_value = [
            {"role": "Clinic Cashier", "parent": "Company", "read": 1}
        ] * 1001
        value.owner_role_choices = Mock(return_value=())
        self.assertIsNone(
            value.owner_cashier_create_role({"CAS": ("Clinic Cashier",)})
        )
        value.frappe.permissions.get_all_perms.assert_called_once_with(
            "Clinic Cashier"
        )

    def test_cashier_role_rejects_custom_docperm_extra_grants(self):
        value = gateway()
        value.frappe.permissions.get_all_perms.return_value = [
            {"role": "Clinic Cashier", "parent": "Company", "read": 1},
            {"role": "Clinic Cashier", "parent": "Sales Invoice", "read": 1},
            {"role": "Clinic Cashier", "parent": "Supplier", "read": 1},
        ]
        value.owner_role_choices = Mock(return_value=())
        self.assertIsNone(
            value.owner_cashier_create_role({"CAS": ("Clinic Cashier",)})
        )
        value.frappe.permissions.get_all_perms.assert_called_once_with(
            "Clinic Cashier"
        )

    def test_generic_native_create_allows_cashier_without_weakening_strict_create(self):
        self.assertTrue(
            Gateway.owner_staff_cashier_assignment_allowed(["Clinic Cashier", "Reception Role"])
        )
        self.assertFalse(
            Gateway.owner_staff_cashier_assignment_allowed(
                ["Clinic Cashier", "Accounts User"],
                strict_roles=("Clinic Cashier",),
            )
        )
        self.assertTrue(
            Gateway.owner_staff_cashier_assignment_allowed(
                ["Clinic Cashier"], strict_roles=("Clinic Cashier",)
            )
        )
        self.assertTrue(
            Gateway.owner_staff_cashier_assignment_allowed(["Reception Role"])
        )

    def test_native_create_readback_requires_exact_expected_roles_when_strict(self):
        doc = types.SimpleNamespace(
            enabled=1, email="cashier@example.test", user_type="System User"
        )
        self.assertTrue(
            Gateway.owner_staff_creation_matches(
                doc, "cashier@example.test", ["Clinic Cashier"],
                strict_roles=("Clinic Cashier",),
            )
        )
        self.assertFalse(
            Gateway.owner_staff_creation_matches(
                doc, "cashier@example.test",
                ["Clinic Cashier", "Accounts User"],
                strict_roles=("Clinic Cashier",),
            )
        )
        self.assertFalse(
            Gateway.owner_staff_creation_matches(
                doc, "cashier@example.test", [],
                strict_roles=("Clinic Cashier",),
            )
        )

    def test_dedicated_role_requires_exact_site_cas_only_mapping_and_reviewed_create_gate(self):
        value = gateway()
        role_map = {
            "CAS": ("Accounts User", "Clinic Cashier"),
            "REC": ("Reception Role",),
        }
        with patch.object(value, "owner_role_choices", return_value=("Reception Role",)) as reviewed:
            self.assertEqual(
                value.owner_cashier_create_role(role_map),
                "Clinic Cashier",
            )
        reviewed.assert_called_once_with(role_map, create=True)
        value.frappe.get_doc.assert_called_once_with("Role", "Clinic Cashier")
        value.frappe.get_doc.return_value.check_permission.assert_called_once_with("read")

    def test_unprovisioned_or_not_cas_only_role_is_unavailable(self):
        for configured, role_map in (
            (None, {"CAS": ("Clinic Cashier",)}),
            ({"CAS": ["Accounts User"]}, {"CAS": ("Accounts User",)}),
            ({"CAS": ["Clinic Cashier"]},
             {"CAS": ("Clinic Cashier",), "DOC": ("Clinic Cashier",)}),
        ):
            value = gateway()
            value.setting = lambda key, configured=configured: (
                configured if key == "clinic_ui_owner_assignable_roles"
                else {
                    "clinic_ui_owner_staff_create_enabled": True,
                    "clinic_ui_owner_staff_create_site": "clinic.local",
                    "clinic_ui_owner_staff_create_hooks_reviewed_site": "clinic.local",
                }.get(key)
            )
            value.owner_role_choices = Mock(return_value=())
            self.assertIsNone(value.owner_cashier_create_role(role_map))
            value.frappe.get_doc.assert_not_called()

    def test_disabled_or_noncustom_role_is_unavailable(self):
        for changes in ({"disabled": 1}, {"is_custom": 0}, {"desk_access": 0}):
            value = gateway()
            role = value.frappe.get_doc.return_value
            for field, replacement in changes.items():
                setattr(role, field, replacement)
            value.owner_role_choices = Mock(return_value=())
            self.assertIsNone(
                value.owner_cashier_create_role(
                    {"CAS": ("Clinic Cashier",)}
                )
            )

    def test_unreviewed_permission_access_blocks_dedicated_role(self):
        value = gateway()
        value.frappe.db.exists.side_effect = lambda doctype, filters: (
            doctype == "Custom DocPerm"
            and filters == {
                "role": "Clinic Cashier",
                "parent": "User",
                "create": 1,
            }
        )
        value.owner_role_choices = Mock(return_value=())
        self.assertIsNone(
            value.owner_cashier_create_role(
                {"CAS": ("Clinic Cashier",)}
            )
        )

    def test_create_catalog_does_not_offer_accounts_user_or_cashier_to_generic_staff_create(self):
        value = gateway()
        value.setting = lambda key: {
            "clinic_ui_owner_staff_create_enabled": True,
            "clinic_ui_owner_staff_create_site": "clinic.local",
            "clinic_ui_owner_staff_create_hooks_reviewed_site": "clinic.local",
            "clinic_ui_owner_assignable_roles": {
                "CAS": ["Accounts User", "Clinic Cashier"],
                "REC": ["Reception Role", "Accounts User"],
            },
        }.get(key)
        roles = {
            "Reception Role": types.SimpleNamespace(
                name="Reception Role", disabled=0, desk_access=1,
                check_permission=Mock(),
            )
        }
        value.frappe.get_doc.side_effect = lambda doctype, name: roles[name]
        value.frappe.permissions.get_all_perms.return_value = []
        with patch.object(value, "_fields_readable", return_value=True):
            choices = value.owner_role_choices(
                {"CAS": ("Accounts User", "Clinic Cashier"),
                 "REC": ("Reception Role", "Accounts User")},
                create=True,
            )
        self.assertEqual(choices, ("Reception Role",))
        value.frappe.get_doc.assert_called_once_with("Role", "Reception Role")


if __name__ == "__main__":
    unittest.main()

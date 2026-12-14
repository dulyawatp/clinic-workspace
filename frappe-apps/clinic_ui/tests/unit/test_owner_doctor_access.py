"""Owner doctor authorization and company-scope checks."""

import unittest
from types import SimpleNamespace
from unittest import mock

from clinic_ui.endpoints import owner_doctor_access


class Denied(Exception):
    pass


class OwnerDoctorAccessTests(unittest.TestCase):
    def test_owner_context_delegates_to_enrolled_owner_gate(self):
        gateway = mock.Mock()
        settings = mock.Mock()
        view = SimpleNamespace(user="owner@example.test")
        role_map = {"MGR": ("Clinic Manager",), "DOC": ("Doctor",)}
        gateway.deny.side_effect = Denied
        with mock.patch.object(
            owner_doctor_access.owner_staff, "_assignment_gate",
            return_value=(settings, view, role_map, {}),
        ) as gate:
            self.assertEqual(
                owner_doctor_access.owner_context(gateway, "csrf", write=True),
                (settings, view, role_map),
            )
        gate.assert_called_once_with(gateway, "csrf", write=True)

    def test_company_requires_exactly_one_readable_non_group_company(self):
        gateway = mock.Mock()
        gateway.deny.side_effect = Denied
        gateway._fields_readable.return_value = True
        gateway.frappe.get_list.return_value = [SimpleNamespace(name="Clinic")]
        company = SimpleNamespace(name="Clinic", is_group=0, check_permission=mock.Mock())
        gateway.frappe.get_doc.return_value = company
        self.assertEqual(owner_doctor_access.company(gateway), "Clinic")
        gateway.frappe.get_list.assert_called_once_with(
            "Company", filters={"is_group": 0}, fields=["name"], page_length=2,
        )
        company.check_permission.assert_called_once_with("read")

    def test_company_denies_zero_multiple_or_group_companies(self):
        for rows, is_group in (([], None), ([SimpleNamespace(name="A"), SimpleNamespace(name="B")], 0),
                               ([SimpleNamespace(name="A")], 1)):
            with self.subTest(rows=len(rows), is_group=is_group):
                gateway = mock.Mock()
                gateway.deny.side_effect = Denied
                gateway._fields_readable.return_value = True
                gateway.frappe.get_list.return_value = rows
                gateway.frappe.get_doc.return_value = SimpleNamespace(
                    name="A", is_group=is_group, check_permission=mock.Mock(),
                )
                with self.assertRaises(Denied):
                    owner_doctor_access.company(gateway)


if __name__ == "__main__":
    unittest.main()

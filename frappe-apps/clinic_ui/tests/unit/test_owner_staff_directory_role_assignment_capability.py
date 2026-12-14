import unittest
from types import SimpleNamespace
from unittest import mock

from clinic_ui.endpoints import owner_staff


CAPABILITY = "write.owner.staff.role_assignment"
DIRECTORY = {
    "staff": [], "start": 0, "pageSize": 25, "hasMore": False,
}


class DirectoryGateway:
    def __init__(self, *, actor="owner@example.test", roles=("System Manager",)):
        self.frappe = SimpleNamespace(local=SimpleNamespace(request=SimpleNamespace(
            headers={
                "X-Clinic-Workspace": "MGR",
                "X-Clinic-Session-Epoch": "session-epoch",
            },
        )))
        self.actor = actor
        self.roles = roles
        self.owner_staff_list = mock.Mock(return_value=dict(DIRECTORY))
        self.native_doctype_can_read = mock.Mock(return_value=True)

    def fresh_user_roles(self, user):
        assert user == self.actor
        return self.roles

    def deny(self):
        raise PermissionError("denied")


class OwnerStaffDirectoryRoleAssignmentCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.settings = SimpleNamespace(as_role_map=mock.Mock(return_value={
            "MGR": ("Clinic Manager",),
        }))
        self.view = SimpleNamespace(user="owner@example.test")
        self.authorize = mock.patch.object(
            owner_staff.production_read, "authorize_if_selected",
            return_value=(self.settings, self.view, "MGR"),
        )
        self.authorize.start()
        self.addCleanup(self.authorize.stop)

    def directory(self, gateway):
        return owner_staff.list_staff(gateway, 0, 25)

    def test_missing_readiness_predicate_never_emits_assignment_capability(self):
        gateway = DirectoryGateway()
        gateway.owner_staff_list.return_value["capabilities"] = {
            CAPABILITY: "enabled",
        }
        result = self.directory(gateway)
        self.assertNotIn(CAPABILITY, result.get("capabilities", {}))

    def test_predicate_exception_fails_closed_without_failing_directory_read(self):
        gateway = DirectoryGateway()
        gateway.owner_role_assignment_directory_capable = mock.Mock(
            side_effect=RuntimeError("readiness unavailable"),
        )
        result = self.directory(gateway)
        self.assertNotIn(CAPABILITY, result.get("capabilities", {}))

    def test_ordinary_manager_cannot_gain_assignment_capability_from_mgr_workspace(self):
        gateway = DirectoryGateway(
            actor="manager@example.test",
            roles=("System Manager", "Clinic Manager"),
        )
        self.view.user = "manager@example.test"
        gateway.owner_role_assignment_directory_capable = mock.Mock(return_value=False)
        result = self.directory(gateway)
        self.assertNotIn(CAPABILITY, result.get("capabilities", {}))
        gateway.owner_role_assignment_directory_capable.assert_called_once_with(
            "manager@example.test", "MGR", self.settings.as_role_map.return_value,
        )

    def test_only_verified_readiness_predicate_emits_enabled_capability(self):
        gateway = DirectoryGateway()
        gateway.owner_role_assignment_directory_capable = mock.Mock(return_value=True)
        result = self.directory(gateway)
        self.assertEqual(result["capabilities"], {CAPABILITY: "enabled"})
        gateway.owner_role_assignment_directory_capable.assert_called_once_with(
            "owner@example.test", "MGR", self.settings.as_role_map.return_value,
        )


if __name__ == "__main__":
    unittest.main()

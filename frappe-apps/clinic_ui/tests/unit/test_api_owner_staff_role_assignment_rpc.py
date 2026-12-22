import importlib
import sys
import types
import unittest
from unittest.mock import Mock, patch


class OwnerStaffRoleAssignmentRpcApiTests(unittest.TestCase):
    def setUp(self):
        self.registered = {}

        class FrameworkValidationError(Exception):
            pass

        self.frappe = types.ModuleType("frappe")
        self.frappe.ValidationError = FrameworkValidationError
        self.frappe.local = types.SimpleNamespace(
            response={}, flags=types.SimpleNamespace(clinic_ui_write_error_code=None),
            request=types.SimpleNamespace(method=None, path=None),
            form_dict=types.SimpleNamespace(cmd=None),
        )

        def whitelist(**options):
            def decorate(function):
                self.registered[function.__name__] = options
                return function
            return decorate

        self.frappe.whitelist = whitelist
        patients = types.ModuleType("clinic_ui.api.patients")
        patients._body = lambda form: {
            key: value for key, value in form.items() if key not in {"csrf_token", "cmd"}
        }
        patients._csrf_token = lambda form: form.get("csrf_token")
        runtime = types.ModuleType("clinic_ui.runtime.frappe_gateway")
        runtime.Gateway = Mock
        self.modules = patch.dict(sys.modules, {
            "frappe": self.frappe,
            "clinic_ui.api.patients": patients,
            "clinic_ui.runtime.frappe_gateway": runtime,
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)
        sys.modules.pop("clinic_ui.api.owner_staff", None)
        self.api = importlib.import_module("clinic_ui.api.owner_staff")
        self.addCleanup(lambda: sys.modules.pop("clinic_ui.api.owner_staff", None))
        self.gateway = object()
        self.gateway_patch = patch.object(self.api, "Gateway", return_value=self.gateway)
        self.gateway_patch.start()
        self.addCleanup(self.gateway_patch.stop)

    def set_request(self, method, command):
        self.frappe.local.request.method = method
        self.frappe.local.request.path = f"/api/method/{command}"
        self.frappe.local.form_dict.cmd = command

    def test_list_staff_get_forwards_optional_query(self):
        with patch.object(self.api.owner_staff, "list_staff", return_value={"staff": []}) as delegate:
            self.assertEqual(self.api.list_staff("1", "2", query=" Staff "), {"staff": []})
        self.assertEqual(self.registered["list_staff"], {"methods": ["GET"]})
        delegate.assert_called_once_with(self.gateway, "1", "2", query=" Staff ")

    def test_preview_is_post_and_delegates_exact_user_id_and_csrf(self):
        self.set_request(
            "POST", "clinic_ui.api.owner_staff.role_assignment_options",
        )
        delegate = Mock(return_value={"reviewId": "opaque"})
        form = {"user_id": "staff@example.test", "csrf_token": "csrf", "cmd": "ignored"}
        with patch.object(self.api.owner_staff, "role_assignment_options", delegate):
            self.assertEqual(self.api.role_assignment_options(**form), {"reviewId": "opaque"})
        self.assertEqual(self.registered["role_assignment_options"], {"methods": ["POST"]})
        delegate.assert_called_once_with(
            self.gateway, {"user_id": "staff@example.test"}, "csrf",
        )

    def test_confirmation_is_post_and_delegates_existing_payload_shape_and_csrf(self):
        self.set_request(
            "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
        )
        delegate = Mock(return_value={"userId": "staff@example.test"})
        form = {
            "userId": "staff@example.test", "version": "v1", "reviewId": "opaque",
            "additions": ["CLINICAL_MASTER_MAINTAINER"], "csrf_token": "csrf",
        }
        body = {key: value for key, value in form.items() if key != "csrf_token"}
        with patch.object(self.api.owner_staff, "confirm_role_assignment", delegate):
            self.assertEqual(self.api.confirm_role_assignment(**form),
                             {"userId": "staff@example.test"})
        self.assertEqual(self.registered["confirm_role_assignment"], {"methods": ["POST"]})
        delegate.assert_called_once_with(self.gateway, body, "csrf")

    def test_readback_is_get_and_does_not_issue_or_require_a_csrf_token(self):
        self.set_request(
            "GET", "clinic_ui.api.owner_staff.reconcile_role_assignment",
        )
        delegate = Mock(return_value={"status": "unknown"})
        with patch.object(self.api.owner_staff, "reconcile_role_assignment", delegate):
            self.assertEqual(
                self.api.reconcile_role_assignment(review_id="opaque"),
                {"status": "unknown"},
            )
        self.assertEqual(
            self.registered["reconcile_role_assignment"], {"methods": ["GET"]},
        )
        delegate.assert_called_once_with(self.gateway, "opaque")

    def test_close_unused_review_is_post_and_delegates_exact_receipt_and_csrf(self):
        self.set_request(
            "POST", "clinic_ui.api.owner_staff.close_unused_role_assignment",
        )
        delegate = Mock(return_value={"status": "not_applied", "reviewId": "opaque"})
        with patch.object(
            self.api.owner_staff, "close_unused_role_assignment", delegate,
        ):
            self.assertEqual(
                self.api.close_unused_role_assignment(
                    reviewId="opaque", csrf_token="csrf",
                ),
                {"status": "not_applied", "reviewId": "opaque"},
            )
        self.assertEqual(
            self.registered["close_unused_role_assignment"], {"methods": ["POST"]},
        )
        delegate.assert_called_once_with(
            self.gateway, {"reviewId": "opaque"}, "csrf",
        )

    def test_error_response_is_raised_at_rpc_boundary_with_status_and_safe_code(self):
        self.set_request(
            "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
        )
        self.frappe.local.response["http_status_code"] = 409
        self.frappe.local.flags.clinic_ui_write_error_code = "STALE_REVIEW"
        with patch.object(
            self.api.owner_staff, "confirm_role_assignment",
            return_value={"code": "STALE_REVIEW"},
        ):
            with self.assertRaises(self.frappe.ValidationError) as raised:
                self.api.confirm_role_assignment(
                    userId="staff@example.test", version="v1", reviewId="opaque",
                    additions=["CLINICAL_MASTER_MAINTAINER"], csrf_token="csrf",
                )
        self.assertEqual(raised.exception.http_status_code, 409)
        self.assertEqual(self.frappe.local.flags.clinic_ui_write_error_code, "STALE_REVIEW")

    def test_returned_error_tuples_are_never_normal_rpc_success(self):
        for result, expected_code in (
            ((409, {"code": "STALE_REVIEW"}), "STALE_REVIEW"),
            ((200, {"code": "STALE_REVIEW"}), "WRITE_UNCERTAIN"),
        ):
            with self.subTest(result=result):
                self.set_request(
                    "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
                )
                self.frappe.local.response.clear()
                self.frappe.local.flags.clinic_ui_write_error_code = None
                with patch.object(
                    self.api.owner_staff, "confirm_role_assignment",
                    return_value=result,
                ):
                    with self.assertRaises(self.frappe.ValidationError) as raised:
                        self.api.confirm_role_assignment(
                            userId="staff@example.test", version="v1", reviewId="opaque",
                            additions=["CLINICAL_MASTER_MAINTAINER"], csrf_token="csrf",
                        )
                self.assertEqual(raised.exception.http_status_code, 409)
                self.assertEqual(
                    self.frappe.local.flags.clinic_ui_write_error_code, expected_code,
                )

    def test_exception_after_possible_write_propagates_for_framework_rollback(self):
        self.set_request(
            "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
        )
        writer_failure = self.api.owner_staff.RoleAssignmentWriteUncertain()
        with patch.object(
            self.api.owner_staff, "confirm_role_assignment", side_effect=writer_failure,
        ):
            with self.assertRaises(self.frappe.ValidationError) as raised:
                self.api.confirm_role_assignment(
                    userId="staff@example.test", version="v1", reviewId="opaque",
                    additions=["CLINICAL_MASTER_MAINTAINER"], csrf_token="csrf",
                )
        self.assertEqual(raised.exception.http_status_code, 409)
        self.assertEqual(
            self.frappe.local.flags.clinic_ui_write_error_code, "WRITE_UNCERTAIN",
        )

    def test_preview_rejects_get_or_wrong_rpc_command_before_delegating(self):
        self.set_request(
            "GET", "clinic_ui.api.owner_staff.role_assignment_options",
        )
        delegate = Mock(return_value={"reviewId": "opaque"})
        with patch.object(self.api.owner_staff, "role_assignment_options", delegate):
            with self.assertRaises(self.frappe.ValidationError):
                self.api.role_assignment_options(
                    user_id="staff@example.test", csrf_token="csrf",
                )
        delegate.assert_not_called()


if __name__ == "__main__":
    unittest.main()

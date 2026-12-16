"""Boundary tests for the separate additive Owner role-grant confirmation API.

These tests exercise the endpoint contract with gateway doubles only.  They do
not prove Frappe's native User lifecycle, permission hooks, profile expansion,
transaction isolation, or after-commit behavior; those need a pinned-native
integration test on an isolated site.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

from clinic_ui.endpoints import owner_staff


class PermissionDenied(Exception):
    pass


class StatefulAdditiveGateway:
    """Small endpoint seam fake; stored state is independent of the reviewed doc."""

    def __init__(self, *, commit_then_lose_response=False):
        self.roles = {
            "staff@example.test": [
                "Clinic Admin", "Clinic Reception Patient Reader",
                "Unrelated Native Role",
            ],
        }
        self.profiles = {"staff@example.test": "Existing Staff Profile"}
        self.target_version = "v1"
        self.review = {
            "review-1": {
                "state": "pending",
                "userId": "staff@example.test",
                "version": "v1",
                "additions": ("CLINICAL_MASTER_MAINTAINER",),
                "nativeRoles": ("Clinic Clinical Master Maintainer",),
                "beforeRoles": (
                    "Clinic Admin", "Clinic Reception Patient Reader",
                    "Unrelated Native Role",
                ),
            },
        }
        self.additive_save_calls = []
        self.commit_then_lose_response = commit_then_lose_response
        self.reconciliation_calls = []
        self.receipt_issue_calls = []

    def owner_role_assignment_receipt_issue(
        self, actor, target_id, version, catalog, roles, profile, *, csrf,
    ):
        self.receipt_issue_calls.append((actor, target_id, version, catalog, list(roles)))
        if target_id not in self.roles:
            return None
        self.review["review-1"].update({
            "actor": actor,
            "userId": target_id,
            "version": version,
            "catalog": catalog,
            "roles": list(roles),
            "profile": profile,
            "allowedKeys": tuple(catalog),
        })
        return "review-1"

    def owner_role_assignment_receipt_read(self, actor, review_id):
        record = self.review.get(review_id)
        if record is None or record["actor"] != actor:
            return None
        return dict(record)

    def owner_assignment_target(self, target_id, actor, role_map):
        if target_id == actor or target_id not in self.roles:
            raise PermissionDenied("self or unknown target")
        if any("system manager" in role.casefold() for role in self.roles[target_id]):
            raise PermissionDenied("protected target")
        return SimpleNamespace(
            name=target_id, modified=self.target_version, user_type="System User",
            role_profile_name=self.profiles.get(target_id),
        ), list(self.roles[target_id])

    def owner_role_additive_save(
        self, actor, review_id, target_id, expected_version, additions, receipt, *, csrf,
    ):
        self.additive_save_calls.append((
            actor, review_id, target_id, expected_version, tuple(additions), dict(receipt),
        ))
        reviewed = self.review.get(review_id)
        if (reviewed is None or reviewed["actor"] != actor
                or reviewed["userId"] != target_id
                or reviewed["version"] != expected_version):
            return 409, {"code": "STALE_REVIEW"}
        if self.target_version != expected_version:
            return 409, {"code": "STALE_VERSION"}
        if not set(additions).issubset(reviewed["allowedKeys"]):
            return 422, {"code": "VALIDATION"}
        reviewed["requestedAdditions"] = list(additions)
        reviewed["state"] = "dispatched"
        expected_native = [
            native for key in additions for native in reviewed["catalog"][key]
        ]
        if any(role not in reviewed["roles"] for role in expected_native):
            self.roles[target_id] = list(dict.fromkeys(
                self.roles[target_id] + expected_native
            ))
            self.target_version = "v2"
        if self.commit_then_lose_response:
            raise RuntimeError("response lost after commit")
        before = set(reviewed["roles"])
        after = set(self.roles[target_id])
        before_roles = list(reviewed["roles"])
        after_roles = list(self.roles[target_id])
        before = set(before_roles)
        after = set(after_roles)
        return {
            "status": "applied",
            "reviewId": review_id,
            "userId": target_id,
            "requestedAdditions": list(additions),
            "version": self.target_version,
            "beforeRoles": before_roles,
            "afterRoles": after_roles,
            "added": sorted(after - before),
            "removed": sorted(before - after),
            "beforeProfile": reviewed["profile"],
            "afterProfile": self.profiles.get(target_id),
        }

    def owner_role_reconcile(self, actor, review_id):
        self.reconciliation_calls.append(review_id)
        review = self.review.get(review_id)
        if (review is None or review.get("actor") != actor
                or review["userId"] not in self.roles
                or "requestedAdditions" not in review):
            return {"status": "unknown"}
        before_roles = list(review["roles"])
        after_roles = list(self.roles[review["userId"]])
        before = set(before_roles)
        after = set(after_roles)
        expected_after = before | {
            role for key in review["requestedAdditions"]
            for role in review["catalog"][key]
        }
        if after == expected_after:
            status = "applied"
        elif (after == before and not any(
            role in before for key in review["requestedAdditions"]
            for role in review["catalog"][key]
        )):
            status = "not_applied"
        else:
            status = "unknown"
        return {
            "status": status,
            "reviewId": review_id,
            "userId": review["userId"],
            "requestedAdditions": list(review["requestedAdditions"]),
            "version": self.target_version,
            "beforeRoles": before_roles,
            "afterRoles": after_roles,
            "added": sorted(after - before),
            "removed": sorted(before - after),
            "beforeProfile": review["profile"],
            "afterProfile": self.profiles.get(review["userId"]),
        }


class OwnerClinicRoleGrantConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.gateway = mock.Mock()
        self.gateway.deny.side_effect = PermissionDenied
        self.gateway.respond_write.side_effect = lambda status, body: (status, body)
        self.settings = SimpleNamespace(as_role_map=mock.Mock(return_value={
            "MGR": ("Clinic Manager",),
            "CLINICAL_MASTER_MAINTAINER": ("Clinic Clinical Master Maintainer",),
        }))
        self.view = SimpleNamespace(user="owner@example.test")
        self.catalog = {
            "CLINICAL_MASTER_MAINTAINER": ("Clinic Clinical Master Maintainer",),
        }
        self.choices = self.catalog
        self.target = SimpleNamespace(
            name="staff@example.test", modified="v1", user_type="System User",
            role_profile_name="Existing Staff Profile",
        )
        self.before = [
            "Clinic Admin", "Clinic Reception Patient Reader", "Unrelated Native Role",
        ]
        self.production_authorize = mock.Mock(
            return_value=(self.settings, self.view, "MGR"),
        )
        self.production_auth = mock.patch.object(
            owner_staff.production_read, "authorize_if_selected",
            self.production_authorize,
        )
        self.production_auth.start()
        self.addCleanup(self.production_auth.stop)
        self.gateway.owner_assignment_actor_authorized.return_value = True
        self.gateway.owner_assignment_role_choices.return_value = self.catalog
        self.state = StatefulAdditiveGateway()
        self.gateway.owner_assignment_target.side_effect = self.state.owner_assignment_target
        self.gateway.owner_role_assignment_receipt_issue.side_effect = (
            self.state.owner_role_assignment_receipt_issue
        )
        self.gateway.owner_role_assignment_receipt_read.side_effect = (
            self.state.owner_role_assignment_receipt_read
        )
        self.gateway.owner_role_assignment_additive_save.side_effect = (
            self.state.owner_role_additive_save
        )
        self.gateway.owner_role_assignment_reconcile.side_effect = (
            self.state.owner_role_reconcile
        )
        self.gateway.csrf_token_valid.return_value = True
        self.gateway.rollback = mock.Mock()

    def review_body(self, target_id="staff@example.test", additions=None):
        review = owner_staff.role_assignment_options(
            self.gateway, {"user_id": target_id}, "csrf",
        )
        return {
            "userId": review["userId"],
            "version": review["version"],
            "reviewId": review["reviewId"],
            "additions": additions if additions is not None else ["CLINICAL_MASTER_MAINTAINER"],
        }

    def test_configuration_unavailable_denies_but_configured_empty_catalog_is_valid(self):
        self.gateway.owner_assignment_role_choices.return_value = None
        self.assertEqual(
            owner_staff.role_assignment_options(
                self.gateway, {"user_id": "staff@example.test"}, "csrf",
            ),
            (503, {"code": "UNAVAILABLE"}),
        )
        self.gateway.owner_assignment_role_choices.return_value = {}
        result = owner_staff.role_assignment_options(
            self.gateway, {"user_id": "staff@example.test"}, "csrf",
        )
        self.assertEqual(result["allowedAdditions"], [])
        self.assertEqual(result["currentRoles"], sorted(self.before))

    def test_valid_empty_catalog_is_a_read_only_preview_without_a_review_receipt(self):
        self.gateway.owner_assignment_role_choices.return_value = {}
        result = owner_staff.role_assignment_options(
            self.gateway, {"user_id": "staff@example.test"}, "csrf",
        )
        self.assertEqual(result, {
            "userId": "staff@example.test",
            "version": "v1",
            "reviewId": None,
            "currentRoles": sorted(self.before),
            "allowedAdditions": [],
        })
        self.gateway.owner_role_assignment_receipt_issue.assert_not_called()
        # Actor authority and eligible-target resolution are not relaxed.
        self.gateway.owner_assignment_actor_authorized.assert_called_with(self.view)
        self.gateway.owner_assignment_target.assert_called_once_with(
            "staff@example.test", "owner@example.test",
            self.settings.as_role_map.return_value,
        )

    def test_pharmacy_preview_scoped_to_stock_manager_on_complete_release(self):
        catalog = self.catalog | {
            "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
            "REC_PATIENT_CREATOR": ("Clinic Reception Patient Creator",),
            "PHA_BATCH_CREATOR": ("Clinic Pharmacy Batch Creator",),
            "PHA_PURCHASING": ("Clinic Pharmacy Purchasing",),
        }
        self.gateway.owner_assignment_role_choices.return_value = catalog
        target = "staff@example.test"
        self.state.roles[target] = ["Stock Manager"]
        result = owner_staff.role_assignment_options(self.gateway, {"user_id": target}, "csrf")
        self.assertIsInstance(result, dict)
        self.assertEqual(
            [option["key"] for option in result["allowedAdditions"]],
            ["PHA_BATCH_CREATOR", "PHA_PURCHASING"],
        )
        self.assertEqual(self.state.receipt_issue_calls, [
            (self.view.user, target, "v1", catalog, ["Stock Manager"]),
        ])
        for key in ("PHA_BATCH_CREATOR", "PHA_PURCHASING", "REC_PATIENT_CREATOR"):
            self.assertFalse(owner_staff._valid_assignment_catalog(
                {k: roles for k, roles in catalog.items() if k != key},
            ))

    def test_reception_preview_offers_only_supplements_but_issues_full_catalog(self):
        catalog = self.catalog | {
            "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
            "REC_PATIENT_CREATOR": ("Clinic Reception Patient Creator",),
        }
        self.gateway.owner_assignment_role_choices.return_value = catalog
        target = "staff@example.test"
        roles = ["Healthcare Administrator", "Clinic Reception Patient Reader"]
        self.state.roles[target] = roles
        result = owner_staff.role_assignment_options(self.gateway, {"user_id": target}, "csrf")
        self.assertEqual(
            [option["key"] for option in result["allowedAdditions"]],
            ["REC_PATIENT_CREATOR", "REC_PATIENT_READER"],
        )
        self.assertEqual(
            self.state.receipt_issue_calls, [(self.view.user, target, "v1", catalog, roles)],
        )

    def test_confirmation_rejects_wrong_reception_receipt_keys(self):
        catalog = self.catalog | {
            "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
            "REC_PATIENT_CREATOR": ("Clinic Reception Patient Creator",),
        }
        self.gateway.owner_assignment_role_choices.return_value = catalog
        target = "staff@example.test"
        roles = ["Healthcare Administrator"]
        self.state.roles[target] = list(roles)
        body = {
            "userId": target, "version": "v1", "reviewId": "review-1",
            "additions": ["REC_PATIENT_CREATOR"],
        }
        self.state.review["review-1"].update(
            actor=self.view.user, catalog=catalog, roles=roles,
            profile=self.state.profiles[target],
        )
        for allowed in (
            tuple(catalog),
            ("REC_PATIENT_CREATOR",),
            ("REC_PATIENT_CREATOR", "CLINICAL_MASTER_MAINTAINER"),
            ("REC_PATIENT_CREATOR", "REC_PATIENT_READER", "FORGED"),
            None,
        ):
            with self.subTest(allowed=allowed):
                self.state.review["review-1"]["allowedKeys"] = allowed
                self.assertEqual(
                    owner_staff.confirm_role_assignment(self.gateway, body, "csrf"),
                    (409, {"code": "STALE_REVIEW"}),
                )
        self.gateway.owner_role_assignment_additive_save.assert_not_called()

    def test_confirmation_rejects_mixed_reception_request_without_trimming(self):
        catalog = self.catalog | {
            "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
            "REC_PATIENT_CREATOR": ("Clinic Reception Patient Creator",),
        }
        self.gateway.owner_assignment_role_choices.return_value = catalog
        self.state.roles["staff@example.test"] = ["Healthcare Administrator"]
        body = self.review_body(additions=["REC_PATIENT_CREATOR", "CLINICAL_MASTER_MAINTAINER"])
        self.state.review["review-1"]["allowedKeys"] = ("REC_PATIENT_CREATOR", "REC_PATIENT_READER")
        self.assertEqual(
            owner_staff.confirm_role_assignment(self.gateway, body, "csrf"),
            (409, {"code": "STALE_REVIEW"}),
        )
        self.gateway.owner_role_assignment_additive_save.assert_not_called()

    def test_empty_preview_receipt_cannot_be_confirmed_or_reconciled(self):
        self.gateway.owner_assignment_role_choices.return_value = {}
        preview = owner_staff.role_assignment_options(
            self.gateway, {"user_id": "staff@example.test"}, "csrf",
        )
        self.assertIsNone(preview["reviewId"])
        self.assertEqual(
            owner_staff.confirm_role_assignment(self.gateway, {
                "userId": preview["userId"], "version": preview["version"],
                "reviewId": preview["reviewId"],
                "additions": ["CLINICAL_MASTER_MAINTAINER"],
            }, "csrf"),
            (422, {"code": "VALIDATION"}),
        )
        self.gateway.owner_role_assignment_additive_save.assert_not_called()
        self.assertEqual(
            owner_staff.reconcile_role_assignment(self.gateway, None),
            (422, {"code": "VALIDATION"}),
        )
        self.assertEqual(self.state.reconciliation_calls, [])

    def test_reconciliation_uses_the_receipt_snapshot_when_the_live_catalog_shrinks(self):
        body = self.review_body()
        self.state.roles["staff@example.test"].append("Clinic Clinical Master Maintainer")
        self.state.review["review-1"]["requestedAdditions"] = [
            "CLINICAL_MASTER_MAINTAINER"
        ]
        self.state.review["review-1"]["state"] = "dispatched"
        self.gateway.owner_assignment_role_choices.return_value = {}
        result = owner_staff.reconcile_role_assignment(self.gateway, body["reviewId"])
        self.assertEqual(result["status"], "applied")
        self.assertEqual(self.state.reconciliation_calls, ["review-1"])

    def test_reconciliation_refuses_live_catalog_drift_and_malformed_receipt_snapshot(self):
        body = self.review_body()
        self.gateway.owner_assignment_role_choices.return_value = {
            "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
        }
        self.assertEqual(
            owner_staff.reconcile_role_assignment(self.gateway, body["reviewId"]),
            {"status": "unknown"},
        )
        self.gateway.owner_assignment_role_choices.return_value = self.catalog
        self.state.review["review-1"]["catalog"] = {
            "CLINICAL_MASTER_MAINTAINER": ("System Manager",),
        }
        self.assertEqual(
            owner_staff.reconcile_role_assignment(self.gateway, body["reviewId"]),
            {"status": "unknown"},
        )
        self.assertEqual(self.state.reconciliation_calls, [])

    def test_closed_empty_receipt_reconciles_as_not_applied_only_with_durable_proof(self):
        body = self.review_body()
        receipt = self.state.review["review-1"]
        receipt.update(state="closed", requestedAdditions=[])
        self.gateway.owner_role_assignment_reconcile.side_effect = None
        self.gateway.owner_role_assignment_reconcile.return_value = {
            "status": "closed",
            "reviewId": "review-1",
            "proof": "closed",
        }
        result = owner_staff.reconcile_role_assignment(
            self.gateway, body["reviewId"],
        )
        self.assertEqual(result, {
            "status": "not_applied", "reviewId": "review-1",
        })

    def test_pending_empty_receipt_stays_unknown_even_if_gateway_claims_not_applied(self):
        body = self.review_body()
        receipt = self.state.review["review-1"]
        receipt.update(state="pending", requestedAdditions=[])
        self.gateway.owner_role_assignment_reconcile.return_value = {
            "status": "not_applied",
            "reviewId": "review-1",
            "proof": "closed",
        }
        self.assertEqual(
            owner_staff.reconcile_role_assignment(
                self.gateway, body["reviewId"],
            ),
            {"status": "unknown"},
        )

    def test_close_unused_receipt_requires_csrf_exact_body_and_validated_closed_result(self):
        review_id = "a" * 64
        self.gateway.owner_role_assignment_close_unused.return_value = {
            "status": "closed", "reviewId": review_id, "proof": "closed",
        }
        self.assertEqual(
            owner_staff.close_unused_role_assignment(
                self.gateway, {"reviewId": review_id}, "csrf",
            ),
            {"status": "not_applied", "reviewId": review_id},
        )
        self.gateway.owner_role_assignment_close_unused.assert_called_once_with(
            "owner@example.test", review_id, csrf="csrf",
        )
        self.gateway.owner_role_assignment_close_unused.reset_mock()
        self.gateway.csrf_token_valid.return_value = False
        with self.assertRaises(PermissionDenied):
            owner_staff.close_unused_role_assignment(
                self.gateway, {"reviewId": review_id}, "bad-csrf",
            )
        self.gateway.owner_role_assignment_close_unused.assert_not_called()
        self.gateway.csrf_token_valid.return_value = True
        self.assertEqual(
            owner_staff.close_unused_role_assignment(
                self.gateway, {"reviewId": review_id, "userId": "other"}, "csrf",
            ),
            (422, {"code": "VALIDATION"}),
        )
        self.gateway.owner_role_assignment_close_unused.assert_not_called()

    def test_confirmed_result_matches_the_frontend_outcome_contract(self):
        result = owner_staff.confirm_role_assignment(
            self.gateway, self.review_body(), "csrf",
        )
        self.assertEqual(result["userId"], "staff@example.test")
        self.assertEqual(result["afterRoles"], self.before + [
            "Clinic Clinical Master Maintainer"
        ])
        self.assertEqual(result["added"], ["Clinic Clinical Master Maintainer"])
        self.assertEqual(result["removed"], [])
        self.assertIs(result["profilePreserved"], True)
        # Evidence the endpoint used to accept the write stays visible.
        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["beforeProfile"], "Existing Staff Profile")
        self.assertEqual(result["afterProfile"], "Existing Staff Profile")

    def test_review_returns_version_and_additions_without_replacing_current_roles(self):
        result = owner_staff.role_assignment_options(
            self.gateway, {"user_id": "staff@example.test"}, "csrf",
        )
        self.assertEqual(result, {
            "userId": "staff@example.test",
            "version": "v1",
            "reviewId": "review-1",
            "currentRoles": sorted(self.before),
            "allowedAdditions": [{
                "key": "CLINICAL_MASTER_MAINTAINER",
                "role": "Clinic Clinical Master Maintainer",
                "label": "Clinic Clinical Master Maintainer",
            }],
        })
        self.gateway.owner_assignment_target.assert_called_once_with(
            "staff@example.test", "owner@example.test", self.settings.as_role_map.return_value
        )
        self.production_authorize.assert_called_with(
            self.gateway, owner_staff.SUPPORTED_ROLE_CODES, strict_selection=True,
        )
        self.gateway.owner_assignment_actor_authorized.assert_called_with(self.view)

    def test_preview_rpc_requires_exact_user_id_body_and_csrf(self):
        self.gateway.csrf_token_valid.return_value = False
        with self.assertRaises(PermissionDenied):
            owner_staff.role_assignment_options(
                self.gateway, {"user_id": "staff@example.test"}, "bad-csrf",
            )
        self.gateway.owner_role_assignment_receipt_issue.assert_not_called()

        self.gateway.csrf_token_valid.return_value = True
        self.assertEqual(
            owner_staff.role_assignment_options(
                self.gateway, {"user_id": "staff@example.test", "roles": ["System Manager"]},
                "csrf",
            ),
            (422, {"code": "VALIDATION"}),
        )
        self.gateway.owner_role_assignment_receipt_issue.assert_not_called()

    def test_review_preview_allows_selected_non_manager_with_native_authority(self):
        settings, view, _ = self.production_authorize.return_value
        self.production_authorize.return_value = (settings, view, "REC")
        result = owner_staff.role_assignment_options(
            self.gateway, {"user_id": "staff@example.test"}, "csrf",
        )
        self.assertEqual(result["reviewId"], "review-1")
        self.assertEqual(len(result["allowedAdditions"]), 1)

    def test_duplicate_addition_is_idempotent_and_atomic_seam_makes_no_native_change(self):
        self.state.roles["staff@example.test"].append("Clinic Clinical Master Maintainer")
        body = self.review_body()
        result = owner_staff.confirm_role_assignment(self.gateway, body, "csrf")
        self.assertEqual(result["added"], [])
        self.gateway.owner_role_assignment_additive_save.assert_called_once()
        self.assertEqual(
            self.state.roles["staff@example.test"],
            self.before + ["Clinic Clinical Master Maintainer"],
        )
        self.assertEqual(self.state.target_version, "v1")

    def test_stale_review_is_conflict_and_never_writes(self):
        body = self.review_body()
        self.state.target_version = "v2"
        result = owner_staff.confirm_role_assignment(self.gateway, body, "csrf")
        self.assertEqual(result, (409, {"code": "STALE_VERSION"}))
        self.gateway.owner_role_assignment_additive_save.assert_called_once()

    def test_self_and_protected_targets_are_denied_before_write(self):
        for target_id, target_roles in (
            ("owner@example.test", ["Clinic Reception Patient Reader"]),
            ("system@example.test", ["System Manager"]),
        ):
            with self.subTest(target=target_id):
                if target_id == "system@example.test":
                    self.state.roles[target_id] = target_roles
                with self.assertRaises(PermissionDenied):
                    owner_staff.role_assignment_options(
                        self.gateway, {"user_id": target_id}, "csrf",
                    )
                self.gateway.owner_role_assignment_additive_save.assert_not_called()

    def test_absent_actor_authority_is_denied_without_native_write(self):
        self.gateway.owner_assignment_actor_authorized.return_value = False
        with self.assertRaises(PermissionDenied):
            owner_staff.role_assignment_options(
                self.gateway, {"user_id": "staff@example.test"}, "csrf",
            )
        self.gateway.owner_role_assignment_additive_save.assert_not_called()

    def test_confirm_preserves_all_existing_roles_and_adds_only_catalog_role(self):
        body = self.review_body()
        result = owner_staff.confirm_role_assignment(self.gateway, body, "csrf")
        self.gateway.owner_role_assignment_additive_save.assert_called_once()
        args = self.gateway.owner_role_assignment_additive_save.call_args.args
        self.assertEqual(args[:5], (
            "owner@example.test", "review-1", "staff@example.test", "v1",
            ["CLINICAL_MASTER_MAINTAINER"],
        ))
        self.assertEqual(args[5]["roles"], self.before)
        self.assertEqual(args[5]["profile"], "Existing Staff Profile")
        self.assertEqual(self.state.profiles["staff@example.test"], "Existing Staff Profile")
        self.assertEqual(self.state.roles["staff@example.test"], self.before + [
            "Clinic Clinical Master Maintainer"
        ])
        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["beforeProfile"], "Existing Staff Profile")
        self.assertEqual(result["afterProfile"], "Existing Staff Profile")
        self.assertEqual(set(result["added"]), {"Clinic Clinical Master Maintainer"})
        self.assertEqual(set(result["removed"]), set())
        self.assertEqual(set(result["afterRoles"]), set(
            self.before + ["Clinic Clinical Master Maintainer"]
        ))

    def test_lost_response_returns_uncertain_and_reconciliation_never_retries_write(self):
        self.state.commit_then_lose_response = True
        body = self.review_body()
        with self.assertRaises(owner_staff.RoleAssignmentWriteUncertain):
            owner_staff.confirm_role_assignment(self.gateway, body, "csrf")
        self.gateway.rollback.assert_not_called()
        self.gateway.owner_role_assignment_additive_save.assert_called_once()
        reconciled = owner_staff.reconcile_role_assignment(self.gateway, "review-1")
        self.assertEqual(reconciled["status"], "applied")
        self.assertEqual(reconciled["userId"], "staff@example.test")
        self.assertEqual(self.state.reconciliation_calls, ["review-1"])
        self.assertEqual(len(self.state.receipt_issue_calls), 1)
        self.gateway.owner_role_assignment_additive_save.assert_called_once()

    def test_reconciliation_has_deterministic_applied_not_applied_and_ambiguous_results(self):
        for mutate, expected in (
            (lambda state: state.roles["staff@example.test"].append(
                "Clinic Clinical Master Maintainer"
            ), {"status": "applied"}),
            (lambda state: None, {"status": "not_applied"}),
            (lambda state: state.roles["staff@example.test"].append("Unexpected Role"),
             {"status": "unknown"}),
        ):
            with self.subTest(expected=expected["status"]):
                state = StatefulAdditiveGateway()
                self.gateway.owner_role_assignment_receipt_issue.side_effect = (
                    state.owner_role_assignment_receipt_issue
                )
                self.gateway.owner_role_assignment_receipt_read.side_effect = (
                    state.owner_role_assignment_receipt_read
                )
                self.gateway.owner_role_assignment_additive_save.side_effect = (
                    state.owner_role_additive_save
                )
                self.gateway.owner_role_assignment_reconcile.side_effect = (
                    state.owner_role_reconcile
                )
                self.gateway.owner_assignment_target.side_effect = (
                    state.owner_assignment_target
                )
                self.review_body()
                state.review["review-1"]["requestedAdditions"] = [
                    "CLINICAL_MASTER_MAINTAINER"
                ]
                state.review["review-1"]["state"] = "dispatched"
                mutate(state)
                result = owner_staff.reconcile_role_assignment(self.gateway, "review-1")
                self.assertEqual(result["status"], expected["status"])
                self.assertEqual(state.reconciliation_calls, ["review-1"])
                self.gateway.owner_role_assignment_additive_save.assert_not_called()

    def test_reconciliation_rejects_wrong_binding_incomplete_delta_extra_role_or_changed_profile(self):
        mutations = (
            lambda evidence: evidence.update(userId="different@example.test"),
            lambda evidence: evidence.update(requestedAdditions=["REC_PATIENT_READER"]),
            lambda evidence: evidence.update(afterRoles=list(evidence["beforeRoles"])),
            lambda evidence: evidence["afterRoles"].append("Unexpected Role"),
            lambda evidence: evidence.update(afterProfile="Changed Profile"),
            lambda evidence: evidence.update(status="unknown"),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                state = StatefulAdditiveGateway()
                self.gateway.owner_role_assignment_receipt_issue.side_effect = (
                    state.owner_role_assignment_receipt_issue
                )
                self.gateway.owner_role_assignment_receipt_read.side_effect = (
                    state.owner_role_assignment_receipt_read
                )
                self.gateway.owner_role_assignment_additive_save.side_effect = (
                    state.owner_role_additive_save
                )
                self.gateway.owner_role_assignment_reconcile.side_effect = (
                    state.owner_role_reconcile
                )
                self.gateway.owner_assignment_target.side_effect = (
                    state.owner_assignment_target
                )
                self.review_body()
                state.review["review-1"]["requestedAdditions"] = [
                    "CLINICAL_MASTER_MAINTAINER"
                ]
                state.review["review-1"]["state"] = "dispatched"
                state.roles["staff@example.test"].append(
                    "Clinic Clinical Master Maintainer"
                )
                reconcile = state.owner_role_reconcile

                def reconcile_then_corrupt(actor, receipt_id):
                    evidence = reconcile(actor, receipt_id)
                    mutate(evidence)
                    return evidence

                self.gateway.owner_role_assignment_reconcile.side_effect = (
                    reconcile_then_corrupt
                )
                self.assertEqual(
                    owner_staff.reconcile_role_assignment(self.gateway, "review-1"),
                    {"status": "unknown"},
                )
                self.gateway.owner_role_assignment_additive_save.assert_not_called()

    def test_unreviewed_key_and_native_role_name_are_rejected_without_additive_save(self):
        for addition in ("UNREVIEWED_KEY", "System Manager"):
            with self.subTest(addition=addition):
                self.gateway.owner_role_assignment_additive_save.reset_mock()
                result = owner_staff.confirm_role_assignment(self.gateway, {
                    "userId": "staff@example.test", "version": "v1",
                    "reviewId": "review-1", "additions": [addition],
                }, "csrf")
                self.assertEqual(result, (422, {"code": "VALIDATION"}))
                self.gateway.owner_role_assignment_additive_save.assert_not_called()

    def test_receipt_cannot_be_replayed_for_another_target(self):
        body = self.review_body()
        body["userId"] = "other@example.test"
        result = owner_staff.confirm_role_assignment(self.gateway, body, "csrf")
        self.assertEqual(result, (409, {"code": "STALE_REVIEW"}))
        self.gateway.owner_role_assignment_additive_save.assert_not_called()

    def test_malformed_confirmation_payloads_are_rejected(self):
        valid = self.review_body()
        malformed = (
            dict(valid, currentRoles=self.before),
            dict(valid, additions=["CLINICAL_MASTER_MAINTAINER",
                                   "CLINICAL_MASTER_MAINTAINER"]),
            dict(valid, version=""),
            {key: value for key, value in valid.items() if key != "reviewId"},
        )
        for body in malformed:
            with self.subTest(body=body):
                self.gateway.owner_role_assignment_additive_save.reset_mock()
                self.assertEqual(
                    owner_staff.confirm_role_assignment(self.gateway, body, "csrf"),
                    (422, {"code": "VALIDATION"}),
                )
                self.gateway.owner_role_assignment_additive_save.assert_not_called()

    def test_empty_additions_are_rejected_before_writer(self):
        body = self.review_body(additions=[])
        self.assertEqual(
            owner_staff.confirm_role_assignment(self.gateway, body, "csrf"),
            (422, {"code": "VALIDATION"}),
        )
        self.gateway.owner_role_assignment_additive_save.assert_not_called()

    def test_forged_success_tuple_and_unknown_writer_failure_are_uncertain(self):
        for forged in (
            (200, {"status": "applied", "userId": "staff@example.test"}),
            (409, {"code": "UNREVIEWED_FAILURE"}),
        ):
            with self.subTest(result=forged):
                body = self.review_body()
                self.gateway.owner_role_assignment_additive_save.reset_mock()
                self.gateway.owner_role_assignment_additive_save.side_effect = None
                self.gateway.owner_role_assignment_additive_save.return_value = forged
                result = owner_staff.confirm_role_assignment(self.gateway, body, "csrf")
                self.assertEqual(result, (409, {"code": "WRITE_UNCERTAIN"}))

    def test_writer_requires_complete_exact_fresh_result_evidence(self):
        mutations = (
            lambda evidence: evidence.update(userId="wrong@example.test"),
            lambda evidence: evidence.update(requestedAdditions=["REC_PATIENT_READER"]),
            lambda evidence: evidence.update(afterRoles=list(evidence["beforeRoles"])),
            lambda evidence: evidence["afterRoles"].append("Unexpected Role"),
            lambda evidence: evidence.update(afterProfile="Changed Profile"),
            lambda evidence: evidence.pop("added"),
        )
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.state = StatefulAdditiveGateway()
                self.gateway.owner_assignment_target.side_effect = self.state.owner_assignment_target
                self.gateway.owner_role_assignment_receipt_issue.side_effect = (
                    self.state.owner_role_assignment_receipt_issue
                )
                self.gateway.owner_role_assignment_receipt_read.side_effect = (
                    self.state.owner_role_assignment_receipt_read
                )
                self.gateway.owner_role_assignment_additive_save.side_effect = (
                    self.state.owner_role_additive_save
                )
                body = self.review_body()
                writer = self.state.owner_role_additive_save

                def write_then_corrupt(*args, **kwargs):
                    evidence = writer(*args, **kwargs)
                    mutate(evidence)
                    return evidence

                self.gateway.owner_role_assignment_additive_save.side_effect = write_then_corrupt
                self.assertEqual(
                    owner_staff.confirm_role_assignment(self.gateway, body, "csrf"),
                    (409, {"code": "WRITE_UNCERTAIN"}),
                )

    def test_malformed_receipt_keys_and_catalog_bundles_fail_closed(self):
        body = self.review_body()
        self.gateway.owner_role_assignment_receipt_read.side_effect = None
        self.gateway.owner_role_assignment_receipt_read.return_value = {
            "actor": "owner@example.test", "userId": "staff@example.test",
            "version": "v1", "catalog": self.catalog, "roles": self.before,
            "profile": "Existing Staff Profile",
            "allowedKeys": [["unhashable"], "CLINICAL_MASTER_MAINTAINER"],
        }
        self.assertEqual(
            owner_staff.confirm_role_assignment(self.gateway, body, "csrf"),
            (409, {"code": "STALE_REVIEW"}),
        )
        self.gateway.owner_assignment_role_choices.return_value = {
            "CLINICAL_MASTER_MAINTAINER": [["unreviewed bundle member"]],
        }
        self.assertEqual(
            owner_staff.role_assignment_options(
                self.gateway, {"user_id": "staff@example.test"}, "csrf",
            ),
            (503, {"code": "UNAVAILABLE"}),
        )

    def test_write_requires_csrf_and_missing_runtime_receipt_or_write_capability_is_unavailable(self):
        body = self.review_body()
        self.gateway.csrf_token_valid.return_value = False
        with self.assertRaises(PermissionDenied):
            owner_staff.confirm_role_assignment(self.gateway, body, "bad-csrf")
        self.gateway.owner_role_assignment_additive_save.assert_not_called()

        self.gateway.csrf_token_valid.return_value = True
        self.gateway.owner_role_assignment_additive_save = None
        self.assertEqual(
            owner_staff.confirm_role_assignment(self.gateway, body, "csrf"),
            (503, {"code": "UNAVAILABLE"}),
        )

        self.gateway.owner_role_assignment_receipt_issue = None
        self.assertEqual(
            owner_staff.role_assignment_options(
                self.gateway, {"user_id": "staff@example.test"}, "csrf",
            ),
            (503, {"code": "UNAVAILABLE"}),
        )

    def test_writer_exception_propagates_without_service_rollback(self):
        body = self.review_body()
        failure = RuntimeError("native save outcome unknown")
        self.gateway.owner_role_assignment_additive_save.side_effect = failure
        with self.assertRaises(owner_staff.RoleAssignmentWriteUncertain) as raised:
            owner_staff.confirm_role_assignment(self.gateway, body, "csrf")
        self.assertEqual(raised.exception.http_status_code, 409)
        self.assertEqual(raised.exception.safe_code, "WRITE_UNCERTAIN")
        self.gateway.rollback.assert_not_called()


if __name__ == "__main__":
    unittest.main()

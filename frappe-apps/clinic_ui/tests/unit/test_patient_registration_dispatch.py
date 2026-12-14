"""Standalone proof of registration dispatch ordering and refusal."""

import unittest
from typing import NamedTuple
from unittest.mock import Mock, call


class BoundOperation(NamedTuple):
    site: str = "clinic.example"
    actor: str = "rec@example.test"
    session: str = "bound-session"
    kind: str = "create"
    operation_key: str = "op-0123456789abcdef"
    digest: str = "a" * 64


class RegistrationDispatchTests(unittest.TestCase):
    steps = (
        "claim_pending",
        "commit_claim",
        "lock_pending",
        "reauthorize",
        "recheck_settings",
        "recheck_duplicates",
        "stage_write_and_receipt",
        "commit_write",
    )

    def setUp(self):
        self.bound = BoundOperation()
        self.port = Mock(spec=[*self.steps, "rollback"])
        for step in self.steps:
            getattr(self.port, step).return_value = True
        self.port.rollback.return_value = True

    def dispatch(self, bound=None):
        from clinic_ui.runtime.patient_registration_dispatch import dispatch_registration

        return dispatch_registration(self.bound if bound is None else bound, self.port)

    def assert_calls(self, steps, bound=None):
        bound = self.bound if bound is None else bound
        self.assertEqual(self.port.mock_calls, [getattr(call, step)(bound) for step in steps])
        for invocation in self.port.mock_calls:
            self.assertIs(invocation.args[0], bound)

    def test_first_claim_runs_in_order_existing_and_untyped_claims_stop(self):
        claimed = {}

        def claim(bound):
            key = (bound.site, bound.actor, bound.kind, bound.operation_key)
            if key in claimed:
                return False if claimed[key] == bound.digest else "conflict"
            claimed[key] = bound.digest
            return True

        self.port.claim_pending.side_effect = claim
        self.assertEqual(self.dispatch(), "committed")
        self.assert_calls(self.steps)
        for bound in (self.bound, self.bound._replace(digest="b" * 64)):
            with self.subTest(bound=bound):
                self.port.reset_mock()
                self.assertEqual(self.dispatch(bound), "status_only")
                self.assert_calls(("claim_pending", "rollback"), bound)

    def test_authoritative_digest_conflict_stops_before_tx_b(self):
        from clinic_ui.runtime.patient_registration_dispatch import CLAIM_CONFLICT

        bound = self.bound._replace(digest="b" * 64)
        self.port.claim_pending.return_value = CLAIM_CONFLICT

        self.assertEqual(self.dispatch(bound), "conflict")
        self.assert_calls(("claim_pending", "rollback"), bound)

    def test_uncertain_claim_or_claim_commit_never_enters_tx_b(self):
        for step in self.steps[:2]:
            for outcome in (None, False, 1, RuntimeError("private transaction data")):
                with self.subTest(step=step, outcome=outcome):
                    self.setUp()
                    method = getattr(self.port, step)
                    if isinstance(outcome, Exception):
                        method.side_effect = outcome
                    else:
                        method.return_value = outcome
                    self.assertEqual(self.dispatch(), "status_only")
                    self.assert_calls((*self.steps[: self.steps.index(step) + 1], "rollback"))

    def test_lock_authorization_settings_and_duplicate_rechecks_fail_before_write(self):
        for step in self.steps[2:6]:
            for outcome in (False, 1, RuntimeError("private decision data")):
                with self.subTest(step=step, outcome=outcome):
                    self.setUp()
                    method = getattr(self.port, step)
                    if isinstance(outcome, Exception):
                        method.side_effect = outcome
                    else:
                        method.return_value = outcome
                    self.assertEqual(self.dispatch(), "status_only")
                    self.assert_calls((*self.steps[: self.steps.index(step) + 1], "rollback"))

    def test_stage_error_or_unconfirmed_stage_is_not_committed(self):
        for ambiguous in (None, "native-secret-id", RuntimeError("native-secret-id")):
            with self.subTest(ambiguous=ambiguous):
                self.setUp()
                if isinstance(ambiguous, Exception):
                    self.port.stage_write_and_receipt.side_effect = ambiguous
                else:
                    self.port.stage_write_and_receipt.return_value = ambiguous
                self.assertEqual(self.dispatch(), "status_only")
                self.assert_calls((*self.steps[:-1], "rollback"))

    def test_lost_or_non_boolean_final_commit_remains_status_only_after_safe_cleanup(self):
        for ambiguous in (None, False, 1, RuntimeError("lost final commit response")):
            with self.subTest(ambiguous=ambiguous):
                self.setUp()
                if isinstance(ambiguous, Exception):
                    self.port.commit_write.side_effect = ambiguous
                else:
                    self.port.commit_write.return_value = ambiguous
                self.assertEqual(self.dispatch(), "status_only")
                self.assert_calls((*self.steps, "rollback"))

    def test_unsafe_cleanup_raises_instead_of_returning_a_normal_status(self):
        from clinic_ui.runtime.patient_registration_dispatch import UnsafeRegistrationTransaction

        for outcome in (None, False, 1, RuntimeError("private rollback failure")):
            with self.subTest(outcome=outcome):
                self.setUp()
                self.port.stage_write_and_receipt.side_effect = RuntimeError("native-secret-id")
                if isinstance(outcome, Exception):
                    self.port.rollback.side_effect = outcome
                else:
                    self.port.rollback.return_value = outcome

                with self.assertRaisesRegex(
                    UnsafeRegistrationTransaction, "^registration transaction cleanup unconfirmed$"
                ) as raised:
                    self.dispatch()

                self.assertTrue(raised.exception.__suppress_context__)
                self.assert_calls((*self.steps[:-1], "rollback"))

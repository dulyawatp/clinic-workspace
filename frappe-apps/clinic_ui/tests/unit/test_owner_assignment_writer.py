"""Offline DB-API fake proof for the private Owner assignment review store.

Covers statement shape, exact scope and request binding, rejection rules and
generic failure handling only. It does not prove MariaDB row locking, CHECK
constraint enforcement or transaction rollback; those live in
``test_owner_assignment_writer_mariadb.py`` against a disposable database, and
native Frappe ``User`` lifecycle proof remains outstanding. Nothing here
imports Frappe or opens a connection.
"""

import hashlib
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock


class DriverIntegrityError(Exception):
    """Test double for the connection's integrity exception class."""


class RoleAssignmentReviewStoreTests(unittest.TestCase):
    def setUp(self):
        from clinic_ui.runtime import owner_assignment_writer as writer

        self.api = writer
        self.cursor = Mock(spec=["execute", "fetchall", "close", "rowcount"])
        self.cursor.rowcount = 1
        # No commit/rollback on the spec: the adapter must never own them.
        self.connection = Mock(spec=["cursor", "IntegrityError"])
        self.connection.cursor.return_value = self.cursor
        self.connection.IntegrityError = DriverIntegrityError
        self.store = writer.RoleAssignmentReviewStore(self.connection)
        self.created = datetime(2026, 12, 9, 9, 0, 0, 123456)
        self.expires = self.created + timedelta(minutes=10)
        self.now = self.created + timedelta(minutes=1)
        self.site = "clinic.example"
        self.actor = "owner@example.test"
        self.target = "staff@example.test"
        self.version = "2026-12-09 08:00:00.000001"
        self.after_version = "2026-12-09 09:01:00.000002"
        self.review_id = "a" * 64
        self.catalog = {
            "CLINICAL_MASTER_MAINTAINER": ["Clinic Clinical Master Maintainer"],
            "REC_PATIENT_READER": ["Clinic Reception Patient Reader"],
        }
        self.roles = ("Clinic Admin",)
        self.profile = {"role_profile_name": None, "role_profiles": ()}
        self.allowed = ("CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER")
        self.outcome = {
            "reviewId": self.review_id,
            "userId": self.target,
            "requestedAdditions": ["CLINICAL_MASTER_MAINTAINER"],
            "beforeRoles": ["Clinic Admin"],
            "afterRoles": ["Clinic Admin", "Clinic Clinical Master Maintainer"],
            "added": ["Clinic Clinical Master Maintainer"],
            "removed": [],
            "beforeProfile": {"role_profile_name": None, "role_profiles": []},
            "afterProfile": {"role_profile_name": None, "role_profiles": []},
            "version": self.after_version,
        }

    # -- helpers ---------------------------------------------------------

    def issue(self, **overrides):
        values = {
            "site": self.site,
            "actor": self.actor,
            "target_user": self.target,
            "target_version": self.version,
            "catalog": self.catalog,
            "roles": self.roles,
            "profile": self.profile,
            "allowed_keys": self.allowed,
            "created_at": self.created,
            "expires_at": self.expires,
            "review_id": self.review_id,
        }
        return self.store.issue_review(**(values | overrides))

    def inserted_params(self):
        self.connection.cursor.assert_called_once_with()
        self.cursor.close.assert_called_once_with()
        self.cursor.execute.assert_called_once()
        sql, params = self.cursor.execute.call_args.args
        self.assertEqual(sql.count("%s"), len(params))
        for secret in (
            self.site, self.actor, self.review_id, self.target,
            self.version, self.api.canonical_json(self.catalog),
        ):
            self.assertNotIn(secret, sql)
        return " ".join(sql.split()), params

    def row(self, **overrides):
        values = {
            "site": self.site,
            "actor": self.actor,
            "review_id": self.review_id,
            "target_user": self.target,
            "target_version": self.version,
            "catalog_json": self.api.canonical_json(self.catalog),
            "roles_json": self.api.canonical_json(["Clinic Admin"]),
            "profile_json": self.api.canonical_json(
                {"role_profile_name": None, "role_profiles": []}
            ),
            "allowed_keys_json": self.api.canonical_json(list(self.allowed)),
            "state": "pending",
            "expires_at": self.expires,
            "request_digest": None,
            "requested_additions_json": None,
            "outcome_json": None,
            "receipt_modified": None,
            "creation": self.created,
            "modified": self.created,
            "catalog_digest": None,
            "profile_digest": None,
        }
        values.update(overrides)
        return (
            values["site"], values["actor"], values["review_id"],
            values["target_user"], values["target_version"],
            values["catalog_digest"] or self.digest(values["catalog_json"]),
            values["catalog_json"], values["roles_json"], values["profile_json"],
            values["profile_digest"] or self.digest(values["profile_json"]),
            values["allowed_keys_json"],
            values["state"], values["expires_at"], values["request_digest"],
            values["requested_additions_json"], values["outcome_json"],
            values["receipt_modified"], values["creation"], values["modified"],
        )

    def digest(self, text):
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def read(self, rows=()):
        self.cursor.rowcount = len(rows)
        self.cursor.fetchall.return_value = rows
        return self.store.read_review(
            site=self.site, actor=self.actor, review_id=self.review_id
        )

    def review(self):
        self.cursor.fetchall.return_value = (self.row(),)
        self.cursor.rowcount = 1
        record = self.store.read_review(
            site=self.site, actor=self.actor, review_id=self.review_id
        )
        self.assertIsNotNone(record)
        return record

    def request(self, review, **overrides):
        values = {
            "site": review.site,
            "actor": review.actor,
            "review_id": review.review_id,
            "target_user": review.target_user,
            "target_version": review.target_version,
            "catalog_digest": review.catalog_digest,
            "additions": ("CLINICAL_MASTER_MAINTAINER",),
        }
        return self.api.RoleAssignmentRequest(**(values | overrides))

    def request_digest(self, additions=("CLINICAL_MASTER_MAINTAINER",),
                       **overrides):
        values = {
            "site": self.site, "actor": self.actor,
            "review_id": self.review_id, "target_user": self.target,
            "target_version": self.version,
            "catalog_digest": self.digest(
                self.api.canonical_json(self.catalog)
            ),
            "additions": tuple(additions),
        }
        return self.api.RoleAssignmentRequest(**(values | overrides)).digest

    def applied_row(self, additions=("CLINICAL_MASTER_MAINTAINER",), **overrides):
        values = {
            "state": "applied",
            "request_digest": self.request_digest(additions),
            "requested_additions_json": self.api.canonical_json(list(additions)),
            "outcome_json": self.api.canonical_json(self.outcome),
            "receipt_modified": self.now,
            "modified": self.now,
        }
        values.update(overrides)
        return self.row(**values)

    def outcome_json(self, **overrides):
        return self.api.canonical_json(self.outcome | overrides)

    # -- issuing ---------------------------------------------------------

    def test_issue_inserts_only_a_pending_review_row(self):
        record = self.issue()
        sql, params = self.inserted_params()
        self.assertTrue(sql.startswith(
            "INSERT INTO `clinic_ui_role_assignment_review` "
        ))
        self.assertNotIn("ON DUPLICATE", sql)
        self.assertNotIn("IGNORE", sql)
        self.assertIn(
            "state, expires_at, request_digest, requested_additions_json, "
            "outcome_json, receipt_modified, creation, modified", sql
        )
        self.assertIn("'pending', %s, NULL, NULL, NULL, NULL", sql)
        self.assertEqual(len(params), sql.count("%s"))
        self.assertEqual(params[:5], (
            self.site, self.actor, self.review_id, self.target, self.version,
        ))
        self.assertEqual(params[6], self.api.canonical_json(self.catalog))
        self.assertEqual(params[7], self.api.canonical_json(["Clinic Admin"]))
        self.assertEqual(params[10], self.api.canonical_json(list(self.allowed)))
        self.assertEqual(params[-3:], (self.expires, self.created, self.created))
        self.assertEqual(record.state, "pending")

    def test_issue_returns_the_exact_bound_snapshot(self):
        record = self.issue()
        self.assertEqual(record.site, self.site)
        self.assertEqual(record.actor, self.actor)
        self.assertEqual(record.review_id, self.review_id)
        self.assertEqual(record.target_user, self.target)
        self.assertEqual(record.target_version, self.version)
        self.assertEqual(record.roles, ("Clinic Admin",))
        self.assertEqual(record.allowed_keys, self.allowed)
        self.assertEqual(record.profile,
                         {"role_profile_name": None, "role_profiles": ()})
        self.assertEqual(record.catalog, {
            "CLINICAL_MASTER_MAINTAINER": ("Clinic Clinical Master Maintainer",),
            "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
        })
        self.assertEqual(record.expires_at, self.expires)
        self.assertEqual(record.requested_additions, ())
        self.assertIsNone(record.request_digest)
        self.assertRegex(record.catalog_digest, r"^[0-9a-f]{64}$")
        self.assertRegex(record.profile_digest, r"^[0-9a-f]{64}$")
        self.assertNotIn(self.actor, repr(record))

    def test_issue_rejects_invalid_scope_and_snapshot_before_opening_cursor(self):
        invalid = (
            {"site": "clinic.example "},
            {"actor": ""},
            {"target_user": "staff@example.test\n"},
            {"target_version": " v1"},
            {"review_id": "not-a-review-id"},
            {"catalog": {}},
            {"catalog": {"KEY": []}},
            {"catalog": {"KEY": ["Role", "Role"]}},
            {"catalog": {"KEY": [""]}},
            {"allowed_keys": ("UNKNOWN_KEY",)},
            {"allowed_keys": ("CLINICAL_MASTER_MAINTAINER",
                              "CLINICAL_MASTER_MAINTAINER")},
            {"roles": ("Clinic Admin", "Clinic Admin")},
            {"roles": ["x" * 141]},
            {"profile": {"role_profile_name": None, "role_profiles": ["P", "P"]}},
            {"profile": {"role_profile_name": None, "role_profiles": ()} | {"x": 1}},
            {"profile": {"role_profile_name": None, "role_profiles": ()} | {
                "role_profile_name": "P"
            } | {"x": 1}},
        )
        for overrides in invalid:
            with self.subTest(overrides=overrides), self.assertRaises(
                self.api.RoleAssignmentReviewUnavailable
            ):
                self.issue(**overrides)
        self.connection.cursor.assert_not_called()

    def test_issue_rejects_lifetime_window_outside_reviewed_bounds(self):
        for expires_at in (
            self.created,
            self.created - timedelta(seconds=1),
            self.created + timedelta(minutes=31),
        ):
            with self.subTest(expires_at=expires_at), self.assertRaises(
                self.api.RoleAssignmentReviewUnavailable
            ):
                self.issue(expires_at=expires_at)
        self.connection.cursor.assert_not_called()

    def test_issue_rejects_an_oversized_snapshot_before_opening_cursor(self):
        with self.assertRaises(self.api.RoleAssignmentReviewUnavailable):
            self.issue(catalog={"K" * 140: ["R" * 140] * 32})
        self.connection.cursor.assert_not_called()

    def test_issue_driver_failure_is_generic_and_closes_the_cursor(self):
        for error in (DriverIntegrityError(1062, "private review id"),
                      RuntimeError("private driver detail")):
            with self.subTest(error=error):
                self.setUp()
                self.cursor.execute.side_effect = error
                with self.assertRaisesRegex(
                    self.api.RoleAssignmentReviewUnavailable,
                    "^role assignment review store unavailable$",
                ) as denied:
                    self.issue()
                self.assertTrue(denied.exception.__suppress_context__)
                self.cursor.close.assert_called_once_with()

    # -- reading ---------------------------------------------------------

    def test_read_requires_the_exact_site_actor_and_review_binding(self):
        record = self.read(rows=(self.row(),))
        self.assertIsNotNone(record)
        sql, params = self.inserted_params()
        self.assertTrue(sql.startswith("SELECT "))
        self.assertNotIn("FOR UPDATE", sql)
        self.assertEqual(params, (self.site, self.actor, self.review_id))
        for field in ("site", "actor", "review_id"):
            self.assertIn(f"{field} = BINARY %s", sql)
        for rows in (
            (),
            (self.row(), self.row()),
            (self.row(site="other.example"),),
            (self.row(actor="other@example.test"),),
            (self.row(review_id="b" * 64),),
            (self.row()[:-1],),
        ):
            with self.subTest(rows=rows):
                self.setUp()
                self.assertIsNone(self.read(rows=rows))

    def test_read_verifies_canonical_json_and_stored_digests(self):
        forged = self.api.canonical_json(self.catalog)
        for row in (
            self.row(catalog_json=forged.replace(",", ", ")),
            self.row(profile_json=self.api.canonical_json(
                {"role_profile_name": None, "role_profiles": []}
            ).replace(":", ": ")),
            self.row(catalog_digest="b" * 64),
            self.row(state="pending", request_digest="c" * 64),
            self.row(state="applied"),
            self.row(roles_json=self.api.canonical_json(["Clinic Admin", ""])),
            self.row(allowed_keys_json=self.api.canonical_json(["CLINICAL_MASTER_MAINTAINER",
                                                                "CLINICAL_MASTER_MAINTAINER"])),
        ):
            with self.subTest(row=row):
                self.setUp()
                self.assertIsNone(self.read(rows=(row,)))

    def test_review_carries_only_a_consumed_request_binding(self):
        consumed = self.row(
            state="dispatched",
            request_digest=self.request_digest(),
            requested_additions_json=self.api.canonical_json(
                ["CLINICAL_MASTER_MAINTAINER"]
            ),
        )
        record = self.read(rows=(consumed,))
        self.assertIsNotNone(record)
        self.assertEqual(record.requested_additions,
                         ("CLINICAL_MASTER_MAINTAINER",))
        self.assertEqual(record.request_digest, self.request_digest())
        for row in (
            self.row(state="pending",
                     request_digest=self.request_digest()),
            self.row(state="pending",
                     requested_additions_json=self.api.canonical_json(
                         ["CLINICAL_MASTER_MAINTAINER"]
                     )),
            self.row(state="dispatched"),
            self.row(state="dispatched",
                     request_digest=self.request_digest(),
                     requested_additions_json=self.api.canonical_json([])),
            self.row(state="dispatched",
                     request_digest=self.request_digest(),
                     requested_additions_json=self.api.canonical_json(
                         ["UNREVIEWED_KEY"]
                     )),
        ):
            with self.subTest(row=row):
                self.setUp()
                self.assertIsNone(self.read(rows=(row,)))

    def test_issue_and_read_reject_missing_permitted_keys(self):
        with self.assertRaises(self.api.RoleAssignmentReviewUnavailable):
            self.issue(allowed_keys=("REC_PATIENT_READER",))
        self.connection.cursor.assert_not_called()
        self.assertIsNone(self.read(rows=(self.row(
            allowed_keys_json=self.api.canonical_json(["REC_PATIENT_READER"]),
        ),)))

    def test_an_empty_reviewed_catalog_is_an_inert_preview(self):
        record = self.issue(catalog={}, allowed_keys=())
        self.assertEqual(record.catalog, {})
        self.assertEqual(record.allowed_keys, ())
        self.assertEqual(record.requested_additions, ())
        loaded = self.read(rows=(self.row(
            catalog_json=self.api.canonical_json({}),
            allowed_keys_json=self.api.canonical_json([]),
        ),))
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.catalog, {})
        self.cursor.reset_mock()
        self.connection.reset_mock()
        for additions in (
            ("CLINICAL_MASTER_MAINTAINER",),
            ("REC_PATIENT_READER",),
        ):
            with self.subTest(additions=additions):
                self.assertIs(
                    self.store.claim(
                        loaded, self.request(loaded, additions=additions),
                        now=self.now,
                    ),
                    False,
                )
        self.connection.cursor.assert_not_called()

    def test_lock_reads_the_same_exact_row_for_update(self):
        self.cursor.fetchall.return_value = (self.row(),)
        self.cursor.rowcount = 1
        self.assertIsNotNone(self.store.lock_review(
            site=self.site, actor=self.actor, review_id=self.review_id
        ))
        sql, params = self.inserted_params()
        self.assertTrue(sql.endswith("LIMIT 2 FOR UPDATE"))
        self.assertEqual(params, (self.site, self.actor, self.review_id))

    # -- consuming -------------------------------------------------------

    def test_claim_binds_exact_scope_request_state_and_expiry(self):
        review = self.review()
        request = self.request(review)
        self.cursor.reset_mock()
        self.connection.reset_mock()
        self.cursor.rowcount = 1
        self.assertIs(self.store.claim(review, request, now=self.now), True)
        self.connection.cursor.assert_called_once_with()
        sql, params = self.cursor.execute.call_args.args
        sql = " ".join(sql.split())
        self.assertTrue(sql.startswith(
            "UPDATE `clinic_ui_role_assignment_review` SET state = 'dispatched'"
        ))
        self.assertIn("request_digest = %s", sql)
        self.assertIn("requested_additions_json = %s", sql)
        self.assertIn("state = BINARY 'pending'", sql)
        self.assertIn("request_digest IS NULL", sql)
        self.assertIn("requested_additions_json IS NULL", sql)
        self.assertIn("outcome_json IS NULL", sql)
        self.assertIn("receipt_modified IS NULL", sql)
        self.assertIn("expires_at > UTC_TIMESTAMP(6)", sql)
        for field in ("site", "actor", "review_id", "target_user",
                      "target_version", "catalog_digest"):
            self.assertIn(f"{field} = BINARY %s", sql)
        self.assertEqual(params, (
            request.digest, self.api.canonical_json(["CLINICAL_MASTER_MAINTAINER"]),
            self.site, self.actor, self.review_id,
            self.target, self.version, review.catalog_digest,
            review.profile_digest,
        ))
        self.cursor.fetchall.assert_not_called()
        for count in (0, 2, True, -1):
            with self.subTest(count=count):
                self.cursor.rowcount = count
                self.assertIs(self.store.claim(review, request, now=self.now), False)

    def test_expired_pending_can_be_closed_only_under_locked_cas_and_db_clock(self):
        self.cursor.fetchall.side_effect = [
            (self.row(),),
            ((self.expires,),),
        ]
        self.cursor.rowcount = 1
        result = self.store.close_unused_review(
            site=self.site, actor=self.actor, review_id=self.review_id,
        )
        self.assertEqual(result.state, "closed")
        first_sql = self.cursor.execute.call_args_list[0].args[0]
        clock_sql = self.cursor.execute.call_args_list[1].args[0]
        update_sql, params = self.cursor.execute.call_args_list[2].args
        self.assertTrue(first_sql.rstrip().endswith("FOR UPDATE"))
        self.assertIn("UTC_TIMESTAMP(6)", clock_sql)
        self.assertIn("expires_at <= UTC_TIMESTAMP(6)", update_sql)
        self.assertIn("state = BINARY 'pending'", update_sql)
        self.assertIn("request_digest IS NULL", update_sql)
        self.assertIn("requested_additions_json IS NULL", update_sql)
        self.assertIn("outcome_json IS NULL", update_sql)
        self.assertEqual(params, (
            self.site, self.actor, self.review_id,
        ))

    def test_closed_receipt_is_durable_and_cannot_be_claimed_after_clock_rollback(self):
        closed_row = self.row(
            state="closed",
            expires_at=self.expires,
            receipt_modified=self.now,
        )
        self.cursor.fetchall.return_value = (closed_row,)
        self.cursor.rowcount = 1
        closed = self.store.read_review(
            site=self.site, actor=self.actor, review_id=self.review_id,
        )
        self.assertEqual(closed.state, "closed")
        self.assertEqual(closed.requested_additions, ())
        self.assertIsNone(closed.request_digest)
        self.cursor.reset_mock()
        self.connection.reset_mock()
        self.assertFalse(self.store.claim(
            closed, self.request(closed), now=self.created,
        ))
        self.connection.cursor.assert_not_called()

    def test_claim_refuses_unreviewed_or_mismatched_requests_without_sql(self):
        review = self.review()
        self.cursor.reset_mock()
        self.connection.reset_mock()
        for overrides in (
            {"additions": ("UNREVIEWED",)},
            {"additions": ()},
            {"site": "other.example"},
            {"actor": "other@example.test"},
            {"review_id": "b" * 64},
            {"target_user": "other@example.test"},
            {"target_version": "stale"},
            {"catalog_digest": "b" * 64},
        ):
            with self.subTest(overrides=overrides):
                self.assertIs(
                    self.store.claim(review, self.request(review, **overrides),
                                     now=self.now),
                    False,
                )
        for overrides in (
            {"additions": ("CLINICAL_MASTER_MAINTAINER",
                           "CLINICAL_MASTER_MAINTAINER")},
            {"additions": ("REC_PATIENT_READER",
                           "CLINICAL_MASTER_MAINTAINER",
                           "REC_PATIENT_READER")},
            {"additions": ("",)},
            {"review_id": "short"},
            {"catalog_digest": "not-a-digest"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(
                self.api.RoleAssignmentReviewUnavailable
            ):
                self.request(review, **overrides)
        self.connection.cursor.assert_not_called()
        for forged in (Mock(), None, "review", self.request(review)):
            with self.subTest(forged=forged):
                self.assertIs(
                    self.store.claim(forged, self.request(review), now=self.now),
                    False,
                )
        self.connection.cursor.assert_not_called()

    def test_claim_refuses_a_review_that_is_no_longer_pending(self):
        review = self.review()
        for state in ("dispatched", "applied", "unknown", "closed"):
            with self.subTest(state=state):
                self.cursor.reset_mock()
                self.connection.reset_mock()
                settled = self.api.RoleAssignmentReview(
                    site=review.site, actor=review.actor, review_id=review.review_id,
                    target_user=review.target_user,
                    target_version=review.target_version, catalog=review.catalog,
                    roles=review.roles, profile=review.profile,
                    allowed_keys=review.allowed_keys,
                    catalog_digest=review.catalog_digest,
                    profile_digest=review.profile_digest, state=state,
                    expires_at=review.expires_at,
                    requested_additions=(
                        () if state == "closed"
                        else ("CLINICAL_MASTER_MAINTAINER",)
                    ),
                    request_digest=None if state == "closed" else "c" * 64,
                    receipt_modified=self.now if state == "closed" else None,
                )
                self.assertIs(
                    self.store.claim(settled, self.request(review), now=self.now),
                    False,
                )
                self.connection.cursor.assert_not_called()

    # -- finalizing ------------------------------------------------------

    def finalize(self, outcome=None, **requests):
        review = self.review()
        request = self.request(review, **requests)
        self.cursor.reset_mock()
        self.connection.reset_mock()
        self.cursor.rowcount = 1
        return self.store.finalize_applied(
            review, request, self.outcome if outcome is None else outcome,
            now=self.now,
        )

    def test_finalize_applied_requires_the_exact_dispatched_binding(self):
        review = self.review()
        request = self.request(review)
        self.cursor.reset_mock()
        self.connection.reset_mock()
        self.cursor.rowcount = 1
        self.assertIs(
            self.store.finalize_applied(review, request, self.outcome,
                                        now=self.now),
            True,
        )
        self.connection.cursor.assert_called_once_with()
        sql, params = self.cursor.execute.call_args.args
        sql = " ".join(sql.split())
        self.assertTrue(sql.startswith(
            "UPDATE `clinic_ui_role_assignment_review` SET state = 'applied'"
        ))
        self.assertIn("outcome_json = %s", sql)
        self.assertIn("receipt_modified = %s", sql)
        self.assertIn("state = BINARY 'dispatched'", sql)
        self.assertIn("request_digest = BINARY %s", sql)
        for field in ("site", "actor", "review_id"):
            self.assertIn(f"{field} = BINARY %s", sql)
        self.assertEqual(params, (
            self.api.canonical_json(self.outcome), self.now, self.now,
            self.site, self.actor, self.review_id, request.digest,
        ))
        self.cursor.fetchall.assert_not_called()
        for count in (0, 2, True):
            with self.subTest(count=count):
                self.cursor.reset_mock()
                self.cursor.rowcount = count
                self.assertIs(
                    self.store.finalize_applied(review, request, self.outcome,
                                                now=self.now),
                    False,
                )

    def test_finalize_applied_refuses_inconsistent_outcomes_without_sql(self):
        for overrides in (
            {"reviewId": "b" * 64},
            {"userId": "other@example.test"},
            {"requestedAdditions": ["REC_PATIENT_READER"]},
            {"requestedAdditions": []},
            {"beforeRoles": ["Clinic Admin", "Unrelated Native Role"]},
            {"afterRoles": ["Clinic Admin"]},
            {"added": []},
            {"removed": ["Clinic Admin"]},
            {"beforeProfile": {"role_profile_name": "P", "role_profiles": []}},
            {"afterProfile": {"role_profile_name": None}},
            {"afterProfile": {"role_profile_name": "Added Profile",
                              "role_profiles": ["Added Profile"]}},
            {"version": self.version},
            {"version": ""},
            {"extra": True},
        ):
            with self.subTest(overrides=overrides):
                self.setUp()
                outcome = self.outcome | overrides
                self.assertIs(self.finalize(outcome=outcome), False)
                self.connection.cursor.assert_not_called()

    def test_a_duplicate_grant_no_op_keeps_the_reviewed_version(self):
        review = self.review()
        request = self.request(
            review, additions=("CLINICAL_MASTER_MAINTAINER",)
        )
        duplicate = review.__class__(
            site=review.site, actor=review.actor, review_id=review.review_id,
            target_user=review.target_user, target_version=review.target_version,
            catalog=review.catalog,
            roles=("Clinic Admin", "Clinic Clinical Master Maintainer"),
            profile=review.profile, allowed_keys=review.allowed_keys,
            catalog_digest=review.catalog_digest,
            profile_digest=review.profile_digest, state="pending",
            expires_at=review.expires_at,
        )
        duplicate_request = self.request(duplicate)
        no_op = {
            "reviewId": self.review_id,
            "userId": self.target,
            "requestedAdditions": ["CLINICAL_MASTER_MAINTAINER"],
            "beforeRoles": ["Clinic Admin", "Clinic Clinical Master Maintainer"],
            "afterRoles": ["Clinic Admin", "Clinic Clinical Master Maintainer"],
            "added": [],
            "removed": [],
            "beforeProfile": {"role_profile_name": None, "role_profiles": []},
            "afterProfile": {"role_profile_name": None, "role_profiles": []},
            "version": self.version,
        }
        self.cursor.reset_mock()
        self.connection.reset_mock()
        self.cursor.rowcount = 1
        self.assertIs(self.store.finalize_applied(
            duplicate, duplicate_request, no_op, now=self.now
        ), True)
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("state = 'applied'", " ".join(sql.split()))
        self.assertEqual(params[0], self.api.canonical_json(no_op))
        # An unchanged version with a real delta stays refused.
        self.cursor.reset_mock()
        self.connection.reset_mock()
        self.assertIs(self.store.finalize_applied(
            review, request, self.outcome | {"version": self.version},
            now=self.now,
        ), False)
        self.connection.cursor.assert_not_called()

    def test_finalize_unknown_binds_the_same_dispatched_consumption(self):
        review = self.review()
        request = self.request(review)
        self.cursor.reset_mock()
        self.connection.reset_mock()
        self.cursor.rowcount = 1
        self.assertIs(
            self.store.finalize_unknown(review, request, now=self.now), True
        )
        sql, params = self.cursor.execute.call_args.args
        sql = " ".join(sql.split())
        self.assertTrue(sql.startswith(
            "UPDATE `clinic_ui_role_assignment_review` SET state = 'unknown'"
        ))
        self.assertNotIn("outcome_json", sql)
        self.assertIn("receipt_modified = %s", sql)
        self.assertIn("state = BINARY 'dispatched'", sql)
        self.assertIn("request_digest = BINARY %s", sql)
        self.assertEqual(params, (
            self.now, self.now, self.site, self.actor, self.review_id,
            request.digest,
        ))
        for count in (0, 2):
            with self.subTest(count=count):
                self.cursor.rowcount = count
                self.assertIs(
                    self.store.finalize_unknown(review, request, now=self.now),
                    False,
                )

    # -- lost-response read ----------------------------------------------

    def read_outcome(self, rows=()):
        self.cursor.rowcount = len(rows)
        self.cursor.fetchall.return_value = rows
        return self.store.read_outcome(
            site=self.site, actor=self.actor, review_id=self.review_id
        )

    def test_read_outcome_is_read_only_and_maps_progress(self):
        for row, status in (
            (self.row(), "unknown"),
            (self.row(state="closed", receipt_modified=self.now), "not_applied"),
            (self.row(state="dispatched",
                      request_digest=self.request_digest(),
                      requested_additions_json=self.api.canonical_json(
                          ["CLINICAL_MASTER_MAINTAINER"])), "unknown"),
            (self.row(state="unknown",
                      request_digest=self.request_digest(),
                      requested_additions_json=self.api.canonical_json(
                          ["CLINICAL_MASTER_MAINTAINER"]),
                      receipt_modified=self.now), "unknown"),
            (self.applied_row(), "applied"),
        ):
            with self.subTest(status=status):
                self.setUp()
                progress = self.read_outcome(rows=(row,))
                self.assertIsNotNone(progress)
                self.assertEqual(progress.status, status)
                sql, params = self.inserted_params()
                self.assertTrue(sql.startswith("SELECT "))
                self.assertNotIn("FOR UPDATE", sql)
                self.assertNotIn("UPDATE", sql)
                self.assertEqual(params, (self.site, self.actor, self.review_id))
                if status == "applied":
                    self.assertEqual(progress.outcome.version, self.after_version)
                    self.assertEqual(progress.outcome.review_id, self.review_id)
                    self.assertEqual(progress.outcome.requested_additions,
                                     ("CLINICAL_MASTER_MAINTAINER",))
                    self.assertTrue(progress.outcome.profile_preserved)
                else:
                    self.assertIsNone(progress.outcome)

    def test_read_outcome_refuses_substituted_or_divergent_evidence(self):
        both = ("REC_PATIENT_READER", "CLINICAL_MASTER_MAINTAINER")
        both_outcome = self.outcome | {
            "requestedAdditions": list(both),
            "afterRoles": ["Clinic Admin", "Clinic Clinical Master Maintainer",
                           "Clinic Reception Patient Reader"],
            "added": ["Clinic Clinical Master Maintainer",
                      "Clinic Reception Patient Reader"],
        }
        for rows in (
            (),
            (self.row(), self.row()),
            (self.row(state="applied"),),
            (self.row(state="pending", outcome_json=self.outcome_json()),),
            (self.applied_row(outcome_json="{}"),),
            (self.applied_row(outcome_json=self.outcome_json(
                reviewId="b" * 64)),),
            (self.applied_row(outcome_json=self.outcome_json(
                userId="other@example.test")),),
            (self.applied_row(outcome_json=self.outcome_json(
                beforeRoles=["Clinic Admin", "Different Role"])),),
            (self.applied_row(outcome_json=self.outcome_json(
                afterRoles=["Clinic Admin", "Different Role"])),),
            (self.applied_row(outcome_json=self.outcome_json(
                added=["Different Role"])),),
            (self.applied_row(outcome_json=self.outcome_json(
                removed=["Clinic Admin"])),),
            (self.applied_row(outcome_json=self.outcome_json(
                beforeProfile={"role_profile_name": "P",
                               "role_profiles": []})),),
            (self.applied_row(outcome_json=self.outcome_json(
                afterProfile={"role_profile_name": "P",
                              "role_profiles": []})),),
            (self.applied_row(outcome_json=self.outcome_json(
                version=self.version)),),
            (self.applied_row(requested_additions_json=None),),
            (self.applied_row(requested_additions_json=(
                self.api.canonical_json([
                    "CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER",
                ])
            ).replace(",", ", ")),),
            (self.applied_row(request_digest="b" * 64),),
            (self.applied_row(request_digest=self.request_digest(
                **{"target_version": "v0"})),),
            (self.applied_row(additions=both,
                              outcome_json=self.api.canonical_json(
                                  both_outcome | {
                                      "requestedAdditions": list(reversed(both)),
                                  })),),
            (self.applied_row(additions=("REC_PATIENT_READER",))[0:2],),
            ((self.site, self.actor, "b" * 64, self.target, "pending",
              None),),
            ((self.site, "other@example.test", self.review_id, self.target,
              "pending", None),),
            (self.row(state="settled"),),
        ):
            with self.subTest(rows=rows):
                self.setUp()
                self.assertIsNone(self.read_outcome(rows=rows))

    def test_read_outcome_accepts_only_the_exact_consumed_order(self):
        both = ("CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER")
        outcome = self.outcome | {
            "requestedAdditions": list(both),
            "afterRoles": ["Clinic Admin", "Clinic Clinical Master Maintainer",
                           "Clinic Reception Patient Reader"],
            "added": ["Clinic Clinical Master Maintainer",
                      "Clinic Reception Patient Reader"],
        }
        progress = self.read_outcome(rows=(self.applied_row(
            additions=both,
            outcome_json=self.api.canonical_json(outcome),
        ),))
        self.assertIsNotNone(progress)
        self.assertEqual(progress.outcome.requested_additions, both)

    def test_reconcile_status_is_closed_and_forged_states_fail_closed(self):
        self.assertEqual(self.api.review_reconcile_status("applied"), "applied")
        self.assertEqual(self.api.review_reconcile_status("pending"), "unknown")
        self.assertEqual(self.api.review_reconcile_status("closed"), "not_applied")
        for state in ("dispatched", "unknown"):
            self.assertEqual(self.api.review_reconcile_status(state), "unknown")
        for state in ("", "settled", "PENDING", None, True):
            with self.subTest(state=state):
                self.assertEqual(self.api.review_reconcile_status(state), "unknown")

    # -- ownership -------------------------------------------------------

    def test_the_store_never_commits_or_rolls_back(self):
        review = self.review()
        request = self.request(review)
        self.assertIs(self.store.claim(review, request, now=self.now), True)
        self.assertIs(self.store.finalize_applied(
            review, request, self.outcome, now=self.now
        ), True)
        for name in ("commit", "rollback", "begin"):
            self.assertFalse(hasattr(self.connection, name))
            self.assertFalse(any(name in str(call) for call in self.connection.mock_calls))
        for call in self.connection.mock_calls:
            self.assertTrue(call[0].startswith("cursor"), call)

    def test_invalid_inputs_never_open_a_cursor(self):
        review = self.review()
        self.cursor.reset_mock()
        self.connection.reset_mock()
        for site, actor, review_id in (
            ("clinic.example ", self.actor, self.review_id),
            (self.site, "", self.review_id),
            (self.site, self.actor, "short"),
            (self.site, self.actor, "A" * 64),
        ):
            with self.subTest(site=site, actor=actor, review_id=review_id):
                self.assertIsNone(self.store.read_review(
                    site=site, actor=actor, review_id=review_id
                ))
                self.assertIsNone(self.store.read_outcome(
                    site=site, actor=actor, review_id=review_id
                ))
        self.connection.cursor.assert_not_called()


class RoleAssignmentReviewSchemaTests(unittest.TestCase):
    def setUp(self):
        from clinic_ui.core import role_assignment_review_schema as schema

        self.schema = schema

    def test_schema_matches_only_the_reviewed_definition(self):
        self.assertEqual(self.schema.TABLE, "clinic_ui_role_assignment_review")
        self.assertEqual(
            self.schema.SHOW_CREATE,
            "SHOW CREATE TABLE `clinic_ui_role_assignment_review`",
        )
        ddl = self.schema.CREATE_DDL
        self.assertIn("`clinic_ui_role_assignment_review`", ddl)
        self.assertNotIn("patient_registration", ddl)
        self.assertIn("PRIMARY KEY (`site`,`actor`,`review_id`)", ddl)
        self.assertIn("`review_id` varchar(64) NOT NULL", ddl)
        self.assertIn("`expires_at` datetime(6) NOT NULL", ddl)
        self.assertIn("`request_digest` varchar(64) DEFAULT NULL", ddl)
        self.assertIn("^[0-9a-f]{64}$", ddl)
        self.assertEqual(ddl.count("^[0-9a-f]{64}$"), 3)
        self.assertIn("`receipt_modified` datetime(6) DEFAULT NULL", ddl)
        self.assertIn("`state` = 'pending'", ddl)
        self.assertIn("`state` = 'applied'", ddl)
        self.assertIn("ROW_FORMAT=DYNAMIC", ddl)
        self.assertIs(
            self.schema.reviewed_definition(
                (("clinic_ui_role_assignment_review", ddl),)
            ),
            True,
        )
        reflowed = ddl.replace("\n", " ").replace("  ", " ")
        self.assertIs(
            self.schema.reviewed_definition(
                (("clinic_ui_role_assignment_review", reflowed),)
            ),
            True,
        )
        self.assertIs(
            self.schema.reviewed_definition(
                (("clinic_ui_role_assignment_review", ddl + " ROW_FORMAT=COMPACT"),)
            ),
            False,
        )
        self.assertIs(
            self.schema.reviewed_definition(
                (("clinic_ui_patient_registration_operation", ddl),)
            ),
            False,
        )
        self.assertIs(self.schema.reviewed_definition(
            (("clinic_ui_role_assignment_review", ddl),
             ("clinic_ui_role_assignment_review", ddl))
        ), False)
        self.assertIs(self.schema.reviewed_definition(()), False)
        self.assertIs(self.schema.reviewed_definition(
            [["clinic_ui_role_assignment_review", ddl]]
        ), False)
        self.assertIs(self.schema.reviewed_definition(
            (("clinic_ui_role_assignment_review", 42),)
        ), False)
        self.assertIn("`state` = 'closed'", ddl)
        self.assertTrue(self.schema.reviewed_v1_definition((
            (self.schema.TABLE, self.schema.V1_CREATE_DDL),
        )))
        self.assertFalse(self.schema.reviewed_v1_definition((
            (self.schema.TABLE, ddl),
        )))


if __name__ == "__main__":
    unittest.main()

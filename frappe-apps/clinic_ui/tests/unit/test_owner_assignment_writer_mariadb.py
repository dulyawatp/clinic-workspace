"""Disposable-database proof for the private role-assignment review store.

Runs only when the CLINIC_UI_REVIEW_TEST_* variables point at a disposable,
non-clinic MariaDB database. It creates and drops its own reviewed table and a
private simulation table there, and never touches a site, Frappe, an account or
a deployment. Skips loudly otherwise.

This proves DDL round-trip, CHECK enforcement, row locking, single consumption
and same-transaction rollback of a simulated native grant plus receipt. It does
not prove Frappe's native ``User`` lifecycle, hooks, cache or after-commit
behavior; that remains an outstanding isolated-site verification.
"""

import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta

REQUIRED_ENV = (
    "CLINIC_UI_REVIEW_TEST_HOST",
    "CLINIC_UI_REVIEW_TEST_USER",
    "CLINIC_UI_REVIEW_TEST_DATABASE",
)
SIMULATION_TABLE = "clinic_ui_review_test_grant"


def _config():
    return {
        "host": os.environ.get("CLINIC_UI_REVIEW_TEST_HOST", ""),
        "port": int(os.environ.get("CLINIC_UI_REVIEW_TEST_PORT", "3306")),
        "user": os.environ.get("CLINIC_UI_REVIEW_TEST_USER", ""),
        "password": os.environ.get("CLINIC_UI_REVIEW_TEST_PASSWORD", ""),
        "database": os.environ.get("CLINIC_UI_REVIEW_TEST_DATABASE", ""),
        "charset": "utf8mb4",
        "autocommit": False,
    }


def _missing_driver():
    try:
        import pymysql  # noqa: F401
    except Exception:
        return True
    return False


class RoleAssignmentReviewMariaDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if any(not os.environ.get(name) for name in REQUIRED_ENV):
            raise unittest.SkipTest(
                "set CLINIC_UI_REVIEW_TEST_HOST/USER/DATABASE to a disposable "
                "database to run the MariaDB review-store proof"
            )
        if _missing_driver():
            raise unittest.SkipTest("pymysql is not installed for this interpreter")
        import pymysql
        from clinic_ui.core import role_assignment_review_schema as schema
        from clinic_ui.runtime import owner_assignment_writer as writer

        cls.pymysql = pymysql
        cls.schema = schema
        cls.writer = writer
        cls.config = _config()

    def setUp(self):
        self.connection = self.connect()
        cursor = self.connection.cursor()
        try:
            cursor.execute(f"DROP TABLE IF EXISTS `{self.schema.TABLE}`")
            cursor.execute(f"DROP TABLE IF EXISTS `{SIMULATION_TABLE}`")
            cursor.execute(self.schema.CREATE_DDL)
            cursor.execute(
                f"CREATE TABLE `{SIMULATION_TABLE}` ("
                "`user` varchar(140) NOT NULL, `role` varchar(140) NOT NULL, "
                "PRIMARY KEY (`user`, `role`)) ENGINE=InnoDB "
                "DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_nopad_bin"
            )
        finally:
            cursor.close()
        self.connection.commit()
        self.store = self.writer.RoleAssignmentReviewStore(self.connection)
        cursor = self.connection.cursor()
        try:
            cursor.execute("SELECT UTC_TIMESTAMP(6)")
            self.created = cursor.fetchone()[0]
        finally:
            cursor.close()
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
        self.profile = {"role_profile_name": None, "role_profiles": []}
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

    def tearDown(self):
        try:
            self.connection.rollback()
            cursor = self.connection.cursor()
            try:
                cursor.execute(f"DROP TABLE IF EXISTS `{self.schema.TABLE}`")
                cursor.execute(f"DROP TABLE IF EXISTS `{SIMULATION_TABLE}`")
            finally:
                cursor.close()
            self.connection.commit()
        finally:
            self.connection.close()

    # -- helpers ---------------------------------------------------------

    def connect(self, lock_wait_timeout=None):
        connection = self.pymysql.connect(**self.config)
        if lock_wait_timeout is not None:
            cursor = connection.cursor()
            try:
                cursor.execute(
                    f"SET SESSION innodb_lock_wait_timeout = {int(lock_wait_timeout)}"
                )
            finally:
                cursor.close()
        return connection

    def issue(self, store=None, **overrides):
        values = {
            "site": self.site,
            "actor": self.actor,
            "target_user": self.target,
            "target_version": self.version,
            "catalog": self.catalog,
            "roles": self.roles,
            "profile": self.profile,
            "allowed_keys": ("CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"),
            "created_at": self.created,
            "expires_at": self.expires,
            "review_id": self.review_id,
        }
        return (store or self.store).issue_review(**(values | overrides))

    def read(self, store=None, **overrides):
        values = {"site": self.site, "actor": self.actor,
                  "review_id": self.review_id}
        return (store or self.store).read_review(**(values | overrides))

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
        return self.writer.RoleAssignmentRequest(**(values | overrides))

    def progress(self, store=None, **overrides):
        values = {"site": self.site, "actor": self.actor,
                  "review_id": self.review_id}
        return (store or self.store).read_outcome(**(values | overrides))

    def simulate_native_grant(self, connection=None, role="Clinic Clinical Master Maintainer"):
        cursor = (connection or self.connection).cursor()
        try:
            cursor.execute(
                f"INSERT INTO `{SIMULATION_TABLE}` (`user`, `role`) VALUES (%s, %s)",
                (self.target, role),
            )
        finally:
            cursor.close()

    def simulated_grants(self):
        cursor = self.connection.cursor()
        try:
            cursor.execute(f"SELECT `role` FROM `{SIMULATION_TABLE}`")
            return tuple(row[0] for row in cursor.fetchall())
        finally:
            cursor.close()

    def stored_state(self, review_id=None):
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                f"SELECT state, request_digest, outcome_json, receipt_modified "
                f"FROM `{self.schema.TABLE}` WHERE site = %s AND actor = %s "
                f"AND review_id = %s",
                (self.site, self.actor, review_id or self.review_id),
            )
            return cursor.fetchone()
        finally:
            cursor.close()

    # -- reviewed DDL ----------------------------------------------------

    def test_schema_matches_the_reviewed_definition_on_this_server(self):
        self.assertTrue(self.store.schema_ready())
        self.connection.commit()
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                "SELECT TABLE_COLLATION FROM information_schema.TABLES "
                "WHERE BINARY TABLE_SCHEMA = BINARY DATABASE() "
                "AND BINARY TABLE_NAME = BINARY %s",
                (self.schema.TABLE,),
            )
            self.assertEqual(cursor.fetchone(), ("utf8mb4_nopad_bin",))
            cursor.execute(
                "SELECT COUNT(*) FROM information_schema.TRIGGERS "
                "WHERE BINARY EVENT_OBJECT_SCHEMA = BINARY DATABASE() "
                "AND BINARY EVENT_OBJECT_TABLE = BINARY %s",
                (self.schema.TABLE,),
            )
            self.assertEqual(cursor.fetchone(), (0,))
        finally:
            cursor.close()

    def test_check_constraints_refuse_contradictory_receipts(self):
        review = self.issue()
        self.connection.commit()
        cursor = self.connection.cursor()
        try:
            with self.assertRaises(
                (self.pymysql.err.IntegrityError, self.pymysql.err.OperationalError)
            ):
                cursor.execute(
                    f"UPDATE `{self.schema.TABLE}` SET request_digest = %s "
                    "WHERE site = %s AND actor = %s AND review_id = %s",
                    ("b" * 64, self.site, self.actor, review.review_id),
                )
            with self.assertRaises(
                (self.pymysql.err.IntegrityError, self.pymysql.err.OperationalError)
            ):
                cursor.execute(
                    f"UPDATE `{self.schema.TABLE}` SET state = 'applied', "
                    "request_digest = %s, receipt_modified = %s "
                    "WHERE site = %s AND actor = %s AND review_id = %s",
                    ("b" * 64, self.now, self.site, self.actor, review.review_id),
                )
            with self.assertRaises(
                (self.pymysql.err.IntegrityError, self.pymysql.err.OperationalError)
            ):
                cursor.execute(
                    f"UPDATE `{self.schema.TABLE}` SET state = 'settled' "
                    "WHERE site = %s AND actor = %s AND review_id = %s",
                    (self.site, self.actor, review.review_id),
                )
            with self.assertRaises(
                (self.pymysql.err.IntegrityError, self.pymysql.err.OperationalError)
            ):
                cursor.execute(
                    f"UPDATE `{self.schema.TABLE}` SET state = 'closed' "
                    "WHERE site = %s AND actor = %s AND review_id = %s",
                    (self.site, self.actor, review.review_id),
                )
        finally:
            cursor.close()
        self.connection.rollback()
        self.assertEqual(self.stored_state()[0], "pending")

    # -- exact binding ---------------------------------------------------

    def test_issue_read_claim_and_finalize_round_trip(self):
        review = self.issue()
        self.connection.commit()
        self.assertEqual(
            (review.site, review.actor, review.review_id, review.target_user,
             review.state),
            (self.site, self.actor, self.review_id, self.target, "pending"),
        )
        loaded = self.read()
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.catalog, review.catalog)
        self.assertEqual(loaded.roles, review.roles)
        self.assertEqual(loaded.profile, review.profile)
        self.assertEqual(loaded.catalog_digest, review.catalog_digest)
        request = self.request(loaded)
        self.assertTrue(self.store.claim(loaded, request, now=self.now))
        self.connection.commit()
        self.assertEqual(self.stored_state()[0], "dispatched")
        self.assertEqual(self.progress().status, "unknown")
        self.assertFalse(self.store.claim(loaded, request, now=self.now))
        self.connection.rollback()
        self.assertTrue(self.store.finalize_applied(
            loaded, request, self.outcome, now=self.now
        ))
        self.connection.commit()
        result = self.progress()
        self.assertEqual(result.status, "applied")
        self.assertEqual(result.outcome.as_result(), self.outcome)
        self.assertTrue(result.outcome.profile_preserved)
        self.assertFalse(self.store.claim(loaded, request, now=self.now))

    def test_a_changed_request_never_consumes_or_reuses_the_review(self):
        review = self.issue()
        self.connection.commit()
        for overrides in (
            {"target_version": "2026-12-09 08:00:00.000002"},
            {"target_user": "other@example.test"},
            {"review_id": "b" * 64},
            {"site": "other.example"},
            {"actor": "other@example.test"},
            {"additions": ("UNKNOWN_KEY",)},
            {"catalog_digest": "b" * 64},
        ):
            with self.subTest(overrides=overrides):
                forged = self.request(review, **overrides)
                self.assertFalse(self.store.claim(review, forged, now=self.now))
        self.connection.rollback()
        self.assertEqual(self.stored_state(), ("pending", None, None, None))

    def test_expired_and_forged_reviews_never_consume(self):
        expired = self.issue(
            review_id="d" * 64,
            created_at=self.created - timedelta(minutes=5),
            expires_at=self.created - timedelta(minutes=4),
        )
        self.connection.commit()
        self.assertFalse(self.store.claim(
            expired, self.request(expired), now=self.created
        ))
        self.connection.rollback()
        self.assertEqual(
            self.stored_state("d" * 64), ("pending", None, None, None)
        )

        review = self.issue()
        self.connection.commit()
        loaded = self.read()
        for forged in (
            replace(loaded, target_version="2026-12-09 08:00:00.000009"),
            replace(loaded, target_user="other@example.test"),
            replace(loaded, actor="other@example.test"),
            replace(loaded, site="other.example"),
        ):
            with self.subTest(forged=forged.target_version):
                self.assertFalse(self.store.claim(
                    forged, self.request(forged), now=self.now
                ))
        self.connection.rollback()
        self.assertEqual(self.stored_state(), ("pending", None, None, None))
        self.assertIsNone(self.read(actor="other@example.test"))
        self.assertIsNone(self.read(site="other.example"))
        self.assertIsNone(self.read(review_id="b" * 64))

    def test_close_unused_is_only_for_expired_pending_rows(self):
        live = self.issue()
        self.connection.commit()
        self.assertIsNone(self.store.close_unused_review(
            site=self.site, actor=self.actor, review_id=live.review_id,
        ))
        self.connection.rollback()
        self.assertEqual(self.stored_state()[0], self.writer.PENDING)

        expired = self.issue(
            review_id="e" * 64,
            created_at=self.created - timedelta(minutes=2),
            expires_at=self.created - timedelta(microseconds=1),
        )
        self.connection.commit()
        closed = self.store.close_unused_review(
            site=self.site, actor=self.actor, review_id=expired.review_id,
        )
        self.assertIsNotNone(closed)
        self.assertEqual(closed.state, self.writer.CLOSED)
        self.assertEqual(closed.requested_additions, ())
        self.assertIsNone(closed.request_digest)
        self.connection.commit()
        self.assertEqual(
            self.stored_state(expired.review_id)[0], self.writer.CLOSED,
        )
        progress = self.progress(review_id=expired.review_id)
        self.assertEqual(progress.status, "not_applied")
        self.assertIsNone(progress.outcome)

    # -- transactional rollback -----------------------------------------

    def test_rollback_reverts_both_the_simulated_grant_and_the_receipt(self):
        self.issue()
        self.connection.commit()
        loaded = self.read()
        request = self.request(loaded)
        self.simulate_native_grant()
        self.assertTrue(self.store.claim(loaded, request, now=self.now))
        self.assertTrue(self.store.finalize_applied(
            loaded, request, self.outcome, now=self.now
        ))
        self.assertEqual(self.simulated_grants(),
                         ("Clinic Clinical Master Maintainer",))
        self.assertEqual(self.stored_state()[0], "applied")
        self.assertEqual(self.progress().status, "applied")
        self.connection.rollback()
        self.assertEqual(self.simulated_grants(), ())
        self.assertEqual(self.stored_state(), ("pending", None, None, None))
        self.assertEqual(self.progress().status, "unknown")

    def test_an_uncertain_terminal_is_readable_without_replay(self):
        self.issue()
        self.connection.commit()
        loaded = self.read()
        request = self.request(loaded)
        self.assertTrue(self.store.claim(loaded, request, now=self.now))
        self.assertTrue(self.store.finalize_unknown(
            loaded, request, now=self.now
        ))
        self.connection.commit()
        outcome = self.stored_state()
        self.assertEqual(outcome[0], "unknown")
        self.assertIsNone(outcome[2])
        progress = self.progress()
        self.assertEqual(progress.status, "unknown")
        self.assertIsNone(progress.outcome)
        self.assertFalse(self.store.claim(loaded, request, now=self.now))
        self.assertFalse(self.store.finalize_applied(
            loaded, request, self.outcome, now=self.now
        ))

    def test_duplicate_grant_terminal_is_applied_and_readable_without_native_delta(self):
        review = self.issue(
            review_id="d" * 64,
            roles=("Clinic Admin", "Clinic Clinical Master Maintainer"),
        )
        self.connection.commit()
        request = self.request(review)
        before = ["Clinic Admin", "Clinic Clinical Master Maintainer"]
        duplicate_outcome = {
            "reviewId": review.review_id,
            "userId": review.target_user,
            "requestedAdditions": ["CLINICAL_MASTER_MAINTAINER"],
            "beforeRoles": before,
            "afterRoles": before,
            "added": [],
            "removed": [],
            "beforeProfile": {
                "role_profile_name": None, "role_profiles": [],
            },
            "afterProfile": {
                "role_profile_name": None, "role_profiles": [],
            },
            "version": review.target_version,
        }
        self.assertTrue(self.store.claim(review, request, now=self.now))
        self.assertTrue(self.store.finalize_applied(
            review, request, duplicate_outcome, now=self.now,
        ))
        self.connection.commit()
        progress = self.progress(review_id=review.review_id)
        self.assertEqual(progress.status, "applied")
        self.assertEqual(progress.outcome.added, ())
        self.assertEqual(progress.outcome.before_roles, tuple(before))
        self.assertEqual(progress.outcome.after_roles, tuple(before))
        self.assertEqual(self.simulated_grants(), ())

    # -- concurrency -----------------------------------------------------

    def test_two_connections_cannot_consume_the_same_review(self):
        self.issue()
        self.connection.commit()
        loaded = self.read()
        request = self.request(loaded)

        other = self.connect(lock_wait_timeout=1)
        try:
            other_store = self.writer.RoleAssignmentReviewStore(other)
            other_loaded = other_store.read_review(
                site=self.site, actor=self.actor, review_id=self.review_id
            )
            self.assertIsNotNone(other_loaded)
            other_request = self.request(other_loaded)
            self.assertTrue(self.store.claim(loaded, request, now=self.now))
            with self.assertRaises(self.writer.RoleAssignmentReviewUnavailable):
                other_store.claim(other_loaded, other_request, now=self.now)
            other.rollback()
            self.connection.rollback()
            self.assertEqual(self.stored_state()[0], "pending")
            self.assertTrue(other_store.claim(
                other_loaded, other_request, now=self.now
            ))
            other.commit()
            # A later confirmation from any stale or fresh reader must never
            # consume a review that another transaction already consumed.
            try:
                self.assertFalse(self.store.claim(loaded, request, now=self.now))
            except self.writer.RoleAssignmentReviewUnavailable:
                pass
            self.assertEqual(self.stored_state()[0], "dispatched")
            self.assertEqual(self.progress().status, "unknown")
        finally:
            other.close()

    def test_close_lock_wins_then_stale_claim_cannot_win_even_after_clock_rollback(self):
        self.issue(
            created_at=self.created - timedelta(minutes=2),
            expires_at=self.created - timedelta(minutes=1),
        )
        self.connection.commit()
        stale = self.read()
        request = self.request(stale)

        self.assertEqual(
            self.store.close_unused_review(
                site=self.site, actor=self.actor, review_id=self.review_id,
            ).state,
            self.writer.CLOSED,
        )
        other = self.connect(lock_wait_timeout=4)
        claim_started = threading.Event()

        def delayed_claim():
            claim_started.set()
            return self.writer.RoleAssignmentReviewStore(other).claim(
                stale, request, now=self.created,
            )

        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(delayed_claim)
                self.assertTrue(claim_started.wait(timeout=2))
                with self.assertRaises(TimeoutError):
                    future.result(timeout=0.15)
                self.connection.commit()
                self.assertFalse(future.result(timeout=5))
            other.rollback()
        finally:
            other.close()

        # Simulate the DB UTC clock moving backwards: the timestamp is again
        # before expiry. CLOSED, not wall-clock monotonicity, must fence claims.
        cursor = self.connection.cursor()
        try:
            cursor.execute(
                f"UPDATE `{self.schema.TABLE}` SET expires_at = "
                "UTC_TIMESTAMP(6) + INTERVAL 1 HOUR "
                "WHERE site = %s AND actor = %s AND review_id = %s",
                (self.site, self.actor, self.review_id),
            )
        finally:
            cursor.close()
        self.connection.commit()

        other = self.connect(lock_wait_timeout=2)
        try:
            other_store = self.writer.RoleAssignmentReviewStore(other)
            self.assertFalse(other_store.claim(stale, request, now=self.created))
            other.rollback()
            self.assertEqual(self.stored_state()[0], self.writer.CLOSED)
        finally:
            other.close()

    def test_inflight_claim_holds_row_lock_and_close_waits_then_preserves_dispatched(self):
        self.issue(expires_at=self.created + timedelta(minutes=20))
        self.connection.commit()
        review = self.read()
        request = self.request(review)
        self.assertTrue(self.store.claim(review, request, now=self.created))

        close_started = threading.Event()
        other = self.connect(lock_wait_timeout=4)

        def close_after_claim():
            close_started.set()
            store = self.writer.RoleAssignmentReviewStore(other)
            result = store.close_unused_review(
                site=self.site, actor=self.actor, review_id=self.review_id,
            )
            other.commit()
            return result

        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(close_after_claim)
                self.assertTrue(close_started.wait(timeout=2))
                with self.assertRaises(TimeoutError):
                    future.result(timeout=0.15)
                self.connection.commit()
                result = future.result(timeout=5)
            self.assertIsNone(result)
            self.assertEqual(self.stored_state()[0], "dispatched")
        finally:
            self.connection.rollback()
            other.close()


if __name__ == "__main__":
    unittest.main()

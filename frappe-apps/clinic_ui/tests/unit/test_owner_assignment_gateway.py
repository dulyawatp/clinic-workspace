"""Offline proof for the private Owner assignment gateway capabilities.

These tests use an in-memory store that mirrors the reviewed receipt rules and
a fake native User doc. Gateway commit and rollback call both the fake database
and the fake store, modelling the shared request transaction, so a rolled-back
native save also reverts its receipt in this model. Nothing here imports a site
or opens a connection; pinned native ``User`` behavior remains an outstanding
isolated-site verification.
"""

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from clinic_ui.runtime import owner_assignment_writer as writer
from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.runtime.frappe_gateway import Gateway
from clinic_ui.runtime.owner_assignment_gateway import (
    OwnerAssignmentGatewayMixin,
)


class Denied(Exception):
    """Stand-in for the framework permission error raised by ``deny``."""


class NativeDenied(Exception):
    """Stand-in for the framework's own permission exception type."""


CATALOG = {
    "CLINICAL_MASTER_MAINTAINER": ("Clinic Clinical Master Maintainer",),
    "REC_PATIENT_READER": ("Clinic Reception Patient Reader",),
}
OPTED_IN_CATALOG = CATALOG | {
    "REC_PATIENT_CREATOR": ("Clinic Reception Patient Creator",),
}
CONFIG_CATALOG = {
    key: definition for key, definition in assignment.site_catalog_definition().items()
    if key in CATALOG
}
OPTED_IN_CONFIG = {
    key: definition for key, definition in assignment.site_catalog_definition().items()
    if key in OPTED_IN_CATALOG
}
PROFILE = {"role_profile_name": None, "role_profiles": ()}


class RoleRow:
    def __init__(self, role):
        self.role = role


class UserDoc:
    """Fake locked native User with exactly the fields the facade verifies."""

    def __init__(self, name="staff@example.test", roles=("Clinic Admin",),
                 modified="v1", enabled=1, user_type="System User",
                 role_profile_name=None, role_profiles=()):
        self.name = name
        self.roles = [RoleRow(role) for role in roles]
        self.modified = modified
        self.modified_by = "owner@example.test"
        self.enabled = enabled
        self.user_type = user_type
        self.role_profile_name = role_profile_name
        self.role_profiles = [SimpleNamespace(role_profile=profile)
                              for profile in role_profiles]
        self.save_calls = []
        self.on_save = lambda doc: None

    def append(self, field, values):
        assert field == "roles"
        self.roles.append(RoleRow(values["role"]))

    def save(self, *args, **kwargs):
        self.save_calls.append((args, kwargs))
        self.on_save(self)
        if self.modified == "v1":
            self.modified = "v2"

    def role_names(self):
        return [row.role for row in self.roles]


class MemoryStore:
    """In-memory stand-in for ``RoleAssignmentReviewStore`` semantics."""

    def __init__(self):
        self.ready = True
        self.records = {}
        self.committed = {}
        self.writes = 0
        self.claims = 0
        self.now = datetime(2026, 12, 9, 9, 1, 0)

    # -- transaction model ---------------------------------------------

    def commit(self):
        self.committed = {key: dict(entry) for key, entry in self.records.items()}

    def rollback(self):
        self.records = {key: dict(entry) for key, entry in self.committed.items()}

    # -- store API -----------------------------------------------------

    def schema_ready(self):
        return self.ready

    def issue_review(self, *, site, actor, target_user, target_version, catalog,
                     roles, profile, allowed_keys, created_at, expires_at,
                     review_id=None):
        record = writer.RoleAssignmentReview(
            site=site, actor=actor, review_id=review_id or "a" * 64,
            target_user=target_user, target_version=target_version,
            catalog=catalog, roles=tuple(roles), profile=profile,
            allowed_keys=tuple(allowed_keys),
            catalog_digest=writer._digest(writer._catalog(catalog)),
            profile_digest=writer._digest(writer._profile(profile)),
            state="pending", expires_at=expires_at,
        )
        self.records[(record.site, record.actor, record.review_id)] = {
            "record": record, "state": "pending", "digest": None,
            "additions": (), "outcome": None,
        }
        self.writes += 1
        return record

    def _entry(self, site, actor, review_id):
        return self.records.get((site, actor, review_id))

    @staticmethod
    def _rebuild(entry):
        record = entry["record"]
        consumed = entry["state"] != "pending"
        return writer.RoleAssignmentReview(
            site=record.site, actor=record.actor, review_id=record.review_id,
            target_user=record.target_user,
            target_version=record.target_version, catalog=record.catalog,
            roles=record.roles, profile=record.profile,
            allowed_keys=record.allowed_keys,
            catalog_digest=record.catalog_digest,
            profile_digest=record.profile_digest, state=entry["state"],
            expires_at=record.expires_at,
            requested_additions=(
                tuple(entry["additions"]) if consumed else ()
            ),
            request_digest=entry["digest"] if consumed else None,
            receipt_modified=entry.get("receipt_modified"),
        )

    def read_review(self, *, site, actor, review_id):
        entry = self._entry(site, actor, review_id)
        return None if entry is None else self._rebuild(entry)

    def lock_review(self, *, site, actor, review_id):
        return self.read_review(site=site, actor=actor, review_id=review_id)

    def claim(self, review, request, *, now):
        entry = self._entry(review.site, review.actor, review.review_id)
        if entry is None or entry["state"] != "pending":
            return False
        if not writer._bindings_match(review, request):
            return False
        if not review.expires_at > now:
            return False
        entry["state"] = "dispatched"
        entry["digest"] = request.digest
        entry["additions"] = tuple(request.additions)
        self.writes += 1
        self.claims += 1
        return True

    def finalize_applied(self, review, request, outcome, *, now):
        entry = self._entry(review.site, review.actor, review.review_id)
        if (entry is None or entry["state"] != "dispatched"
                or entry["digest"] != request.digest):
            return False
        settled = writer._outcome(outcome)
        if not writer._outcome_matches(review, request, settled):
            return False
        entry["state"] = "applied"
        entry["outcome"] = settled
        self.writes += 1
        return True

    def finalize_unknown(self, review, request, *, now):
        entry = self._entry(review.site, review.actor, review.review_id)
        if (entry is None or entry["state"] != "dispatched"
                or entry["digest"] != request.digest):
            return False
        entry["state"] = "unknown"
        self.writes += 1
        return True

    def read_outcome(self, *, site, actor, review_id):
        entry = self._entry(site, actor, review_id)
        if entry is None:
            return None
        return writer.ReviewProgress(state=entry["state"],
                                     outcome=entry["outcome"])

    def close_unused_review(self, *, site, actor, review_id):
        entry = self._entry(site, actor, review_id)
        if entry is None or entry["state"] != writer.PENDING:
            return None
        if entry["record"].expires_at > self.now:
            return None
        entry["state"] = writer.CLOSED
        entry["receipt_modified"] = self.now
        self.writes += 1
        return self._rebuild(entry)


class FakeDB:
    _conn = object()

    def __init__(self):
        self.commits = 0
        self.rollbacks = 0
        self.pending_work = []
        self.savepoints = set()

    def savepoint(self, name):
        self.savepoints.add(name)

    def release_savepoint(self, name):
        self.savepoints.remove(name)

    def commit(self):
        self.savepoints.clear()
        self.commits += 1

    def rollback(self):
        self.savepoints.clear()
        self.rollbacks += 1
        self.pending_work.clear()


class FakeFrappe:
    def __init__(self, user):
        self.session = SimpleNamespace(user=user, sid="session")
        self.db = FakeDB()
        self.local = SimpleNamespace(
            request=SimpleNamespace(
                method="GET",
                path="/api/method/clinic_ui.api.owner_staff.list_staff",
            ),
            form_dict=SimpleNamespace(
                cmd="clinic_ui.api.owner_staff.list_staff",
            ),
        )
        self.readback = None
        self.readback_calls = 0

    def get_doc(self, doctype, name):
        assert doctype == "User"
        self.readback_calls += 1
        return self.readback


class AssignmentGateway(OwnerAssignmentGatewayMixin):
    """Offline-only facade double; its store readiness is never production."""

    def __init__(self, *, actor="owner@example.test"):
        self.site = "clinic.example"
        self.store = MemoryStore()
        self.frappe = FakeFrappe(actor)
        self.doc = UserDoc()
        self.doc.modified_by = actor
        self.frappe.readback = self.doc
        self.catalog = dict(CATALOG)
        self.database_catalog = CONFIG_CATALOG
        self.rpc_context = None
        self.directory_ready = False
        self.workspace = "MGR"
        self.roles = ["Clinic Admin"]
        self.authorized = True
        self.database_facts_match = True
        self.native_policy_attested = True
        self.freshness_calls = []
        self.target_error = None
        self.target_calls = []
        self.commits = 0
        self.rollbacks = 0
        self.now = datetime(2026, 12, 9, 9, 1, 0)
        self.settings = {
            "clinic_ui_owner_role_assignment_enabled": True,
            "clinic_ui_owner_role_assignment_owner_user": "owner@example.test",
            "clinic_ui_owner_role_assignment_site": "clinic.example",
            "clinic_ui_owner_role_assignment_catalog": CONFIG_CATALOG,
            "clinic_ui_production_role_map": {
                "MGR": ["Clinic Admin", "System Manager"],
            },
        }

    # -- gateway primitives --------------------------------------------

    def setting(self, key):
        return self.settings.get(key)

    def deny(self):
        raise Denied("denied")

    def respond_write(self, status, payload):
        return (status, payload)

    def is_native_permission_denial(self, exc):
        return isinstance(exc, NativeDenied)

    def commit(self):
        self.commits += 1
        self.frappe.db.commit()
        self.store.commit()

    def rollback(self):
        self.rollbacks += 1
        self.frappe.db.rollback()
        self.store.rollback()

    def framework_commit(self):
        """Model Frappe's normal unsafe-request completion outside the facade."""
        self.commits += 1
        self.frappe.db.commit()
        self.store.commit()
        self.committed_user = (
            list(self.doc.roles), self.doc.modified, self.doc.enabled,
            self.doc.user_type, self.doc.role_profile_name,
            list(self.doc.role_profiles),
        )

    def framework_rollback(self):
        """Model request exception rollback of both staged receipt and User."""
        self.rollbacks += 1
        self.frappe.db.rollback()
        self.store.rollback()
        (roles, self.doc.modified, self.doc.enabled, self.doc.user_type,
         self.doc.role_profile_name, self.doc.role_profiles) = self.committed_user
        self.doc.roles = list(roles)

    def owner_assignment_rpc_context(self, method, command):
        return self.rpc_context == (method, command)

    def _assignment_site_policy_ready(self):
        return self.directory_ready

    # -- injected seams -------------------------------------------------

    def _assignment_store(self):
        return self.store
    def _assignment_ready(self):
        return self.store if self.store.schema_ready() else None

    def _assignment_now(self):
        return self.now

    def _assignment_selection(self):
        raw = self.settings.get("clinic_ui_production_role_map", {})
        if not raw.get(self.workspace):
            return None
        settings = SimpleNamespace(as_role_map=lambda: {
            key: tuple(names) for key, names in raw.items()
        })
        return settings, self.frappe.session, self.workspace

    def csrf_token_valid(self, csrf):
        return csrf == "csrf"

    def refresh_site_config(self):
        pass

    def owner_assignment_actor_authorized(self, view):
        return "Clinic Company" if self.authorized else None

    def owner_assignment_receipt_actor_current(self, connection, actor, company):
        return self.authorized and connection is self.frappe.db._conn and company == "Clinic Company"

    def owner_assignment_receipt_roles_current(self, connection, actor, roles):
        return self.authorized and connection is self.frappe.db._conn and bool(roles)

    def owner_assignment_lock_database_facts(
        self, *, actor, target, target_version, company, site_catalog,
    ):
        self.freshness_calls.append(
            (actor, target, target_version, company, site_catalog)
        )
        return {
            "database_facts_match": self.database_facts_match and site_catalog == self.database_catalog,
            "catalog": {key: (value["role"],) for key, value in site_catalog.items()},
        }

    def owner_assignment_native_policy_attested(self, database_facts, *, actor, target):
        if (actor, target) != self.freshness_calls[-1][:2]:
            return False
        return self.native_policy_attested

    def owner_assignment_save_user_roles(self, doc, roles):
        for role in roles:
            doc.append("roles", {"role": role})
        doc.save()

    def _assignment_user_automation_safe(self):
        return True

    def _staff_role_other_fields(self, doc):
        return (doc.name, doc.enabled, doc.user_type, doc.role_profile_name, tuple(doc.role_profiles))

    def _staff_role_proposal_allowed(self, doc, actor):
        return True

    def owner_assignment_proposal_allowed(self, doc, actor, roles, *, lock=False):
        return True

    def owner_assignment_role_choices(self):
        return dict(self.catalog)

    def owner_assignment_target(self, user, actor, role_map, lock=False):
        self.target_calls.append((user, lock))
        if self.target_error is not None:
            raise self.target_error
        return self.doc, list(self.roles)


class AssignmentGatewayTests(unittest.TestCase):
    def setUp(self):
        self.gateway = AssignmentGateway()
        self.actor = "owner@example.test"
        self.target = "staff@example.test"

    def opt_in(self):
        self.gateway.catalog = dict(OPTED_IN_CATALOG)
        self.gateway.database_catalog = OPTED_IN_CONFIG
        self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = OPTED_IN_CONFIG

    # -- issuing --------------------------------------------------------

    def issue(self, **overrides):
        self.set_rpc_context(
            "POST", "clinic_ui.api.owner_staff.role_assignment_options",
        )
        values = {
            "actor": self.actor,
            "target": self.target,
            "version": "v1",
            "catalog": dict(CATALOG),
            "roles": ["Clinic Admin"],
            "profile": None,
            "csrf": "csrf",
        }
        result = self.gateway.owner_role_assignment_receipt_issue(
            **(values | overrides)
        )
        if result:
            self.gateway.framework_commit()
        return result

    def test_issue_requires_selected_workspace_native_authority_and_reviewed_table(self):
        for overrides in (
            {"clinic_ui_production_role_map": {}},
            {"clinic_ui_production_role_map": {"MGR": []}},
        ):
            with self.subTest(overrides=overrides):
                self.setUp()
                self.gateway.settings.update(overrides)
                with self.assertRaises(Denied):
                    self.issue()
        self.setUp()
        self.gateway.authorized = False
        with self.assertRaises(Denied):
            self.issue()
        self.setUp()
        self.gateway.frappe.session.user = "other@example.test"
        with self.assertRaises(Denied):
            self.issue()
        self.setUp()
        self.gateway.store.ready = False
        self.assertIsNone(self.issue())
        self.setUp()
        self.gateway.catalog = {}
        self.assertIsNone(self.issue())

    def test_issue_refuses_unreviewed_target_state(self):
        for overrides in (
            {"version": "v0"},
            {"roles": ["Clinic Admin", "Unreviewed Role"]},
            {"catalog": {"REC_PATIENT_READER": ["Clinic Reception Patient Reader"]}},
        ):
            with self.subTest(overrides=overrides):
                self.setUp()
                self.assertIsNone(self.issue(**overrides))
        for overrides in ({"profile": "Existing Profile"},):
            with self.subTest(overrides=overrides):
                self.setUp()
                with self.assertRaises(Denied):
                    self.issue(**overrides)
        self.setUp()
        self.gateway.target_error = ValueError("ineligible target")
        with self.assertRaises(Denied):
            self.issue()
        self.setUp()
        self.gateway.target_error = NativeDenied("native denial")
        with self.assertRaises(NativeDenied):
            self.issue()
        self.assertEqual(self.gateway.store.claims, 0)

    def test_custom_actor_completes_review_with_different_enrolled_owner(self):
        self.actor = "custom@example.test"
        self.gateway = AssignmentGateway(actor=self.actor)
        self.gateway.workspace = "REC"
        self.gateway.settings["clinic_ui_production_role_map"] = {"REC": ["Custom Staff"]}
        review_id = self.issue()
        result = self.save(review_id)
        self.assertEqual(result["status"], "applied")
        self.gateway.framework_commit()
        self.assertEqual(self.reconcile(review_id)["status"], "applied")

    def test_lost_target_authority_hides_receipt_and_outcome(self):
        review_id = self.issue()
        self.assertEqual(self.save(review_id)["status"], "applied")
        self.gateway.framework_commit()
        self.gateway.target_error = NativeDenied("native denial")
        self.assertIsNone(self.receipt(review_id))
        self.assertIsNone(self.reconcile(review_id))

    def test_equally_authorized_actor_cannot_read_confirm_reconcile_or_close_foreign_review(self):
        review_id = self.issue()
        receipt = self.receipt(review_id)
        self.actor = "other@example.test"
        self.gateway.frappe.session.user = self.actor
        self.gateway.workspace = "REC"
        self.gateway.settings["clinic_ui_production_role_map"] = {"REC": ["Custom Staff"]}
        self.gateway.store.now = self.gateway.now + timedelta(hours=1)
        self.assertIsNone(self.receipt(review_id))
        self.assertEqual(self.save(review_id, receipt=receipt), (409, {"code": "STALE_REVIEW"}))
        self.assertIsNone(self.reconcile(review_id))
        self.set_rpc_context("POST", "clinic_ui.api.owner_staff.close_unused_role_assignment")
        self.assertIsNone(self.gateway.owner_role_assignment_close_unused(
            self.actor, review_id, csrf="csrf",
        ))
        self.assertEqual(self.gateway.store.writes, 1)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_actor_revoked_after_database_locks_cannot_claim_review(self):
        review_id = self.issue()
        facts = self.gateway.owner_assignment_lock_database_facts

        def revoke(**kwargs):
            self.gateway.authorized = False
            return facts(**kwargs)

        self.gateway.owner_assignment_lock_database_facts = revoke
        with self.assertRaises(Denied):
            self.save(review_id)
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_revoked_proposed_role_cannot_claim_review(self):
        review_id = self.issue()
        self.gateway.owner_assignment_proposal_allowed = lambda *args, **kwargs: False
        self.assertEqual(self.save(review_id), (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_wrong_writer_connection_before_claim_cannot_save(self):
        review_id = self.issue()

        def switch_connection(*args, **kwargs):
            self.gateway.frappe.db._conn = object()
            return True

        self.gateway.owner_assignment_proposal_allowed = switch_connection
        self.assertEqual(self.save(review_id), (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_close_denies_when_target_or_actor_authority_is_revoked(self):
        review_id = self.issue()
        self.gateway.store.now = self.gateway.now + timedelta(hours=1)
        self.set_rpc_context("POST", "clinic_ui.api.owner_staff.close_unused_role_assignment")
        self.gateway.target_error = NativeDenied("native denial")
        with self.assertRaises(Denied):
            self.gateway.owner_role_assignment_close_unused(self.actor, review_id, csrf="bad")
        self.assertIsNone(self.gateway.owner_role_assignment_close_unused(
            self.actor, review_id, csrf="csrf",
        ))
        self.gateway.target_error = None
        self.gateway.authorized = False
        with self.assertRaises(Denied):
            self.gateway.owner_role_assignment_close_unused(self.actor, review_id, csrf="csrf")
        self.assertEqual(self.gateway.store.writes, 1)

    def test_issue_binds_target_roles_profile_and_catalog_once(self):
        review_id = self.issue()
        self.assertRegex(review_id, r"^[0-9a-f]{64}$")
        self.assertEqual(self.gateway.commits, 1)
        self.assertEqual(self.gateway.target_calls, [(self.target, True)])
        entry = self.gateway.store.records[
            (self.gateway.site, self.actor, review_id)
        ]
        record = entry["record"]
        self.assertEqual(record.target_user, self.target)
        self.assertEqual(record.target_version, "v1")
        self.assertEqual(record.roles, ("Clinic Admin",))
        self.assertEqual(record.profile, PROFILE)
        self.assertEqual(record.catalog, dict(CATALOG))
        self.assertEqual(set(record.allowed_keys), set(CATALOG))
        self.assertEqual(entry["state"], "pending")
        self.assertTrue(record.expires_at > self.gateway.now)

    def test_pharmacy_release_binds_full_catalog_but_applies_only_selected_grants(self):
        pharmacy = {
            "PHA_PURCHASING": ("Clinic Pharmacy Purchasing",),
            "PHA_BATCH_CREATOR": ("Clinic Pharmacy Batch Creator",),
        }
        catalog = OPTED_IN_CATALOG | pharmacy
        definitions = assignment.site_catalog_definition()
        config = {key: definitions[key] for key in catalog}
        for additions in (["PHA_PURCHASING"], ["PHA_BATCH_CREATOR"], sorted(pharmacy)):
            with self.subTest(additions=additions):
                self.setUp()
                self.gateway.catalog = catalog
                self.gateway.directory_ready = True
                self.gateway.database_catalog = config
                self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = config
                self.gateway.roles = ["Stock Manager"]
                self.gateway.doc.roles = [RoleRow("Stock Manager")]
                with patch("clinic_ui.runtime.owner_assignment_gateway.eligible_role", return_value=True):
                    self.assertTrue(self.gateway.owner_assignment_catalog_deployment_ready(catalog))
                    self.assertFalse(self.gateway.owner_assignment_catalog_deployment_ready(
                        OPTED_IN_CATALOG | {"PHA_PURCHASING": pharmacy["PHA_PURCHASING"]},
                    ))
                review_id = self.issue(catalog=catalog, roles=self.gateway.roles)
                receipt = self.receipt(review_id)
                self.assertEqual(receipt["catalog"], catalog)
                self.assertEqual(set(receipt["allowedKeys"]), set(pharmacy))
                result = self.save(review_id, additions=additions)
                expected = {pharmacy[key][0] for key in additions}
                self.assertEqual(set(result["added"]), expected)
                self.assertEqual(set(result["afterRoles"]), {"Stock Manager"} | expected)
                self.assertEqual(self.gateway.store.claims, 1)

    def test_own_medication_submitter_confirmation_preserves_prior_doctor_readers(self):
        config = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
            include_customer_selector=True, include_item_reader=True, include_account_selector=True,
            include_cashier_posting=True, include_medication_catalog=True, include_dispensing_link=True,
            include_own_medication_submitter=True,
        )
        catalog = {key: (d["role"],) for key, d in config.items()}
        self.gateway.catalog = catalog
        self.gateway.database_catalog = config
        self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = config
        before = ["Physician", "Clinic Doctor Item Reader", "Clinic Doctor Medication Reader"]
        self.gateway.roles = list(before)
        self.gateway.doc.roles = [RoleRow(role) for role in before]
        review_id = self.issue(catalog=catalog, roles=before)
        self.assertEqual(set(self.receipt(review_id)["allowedKeys"]), {
            "DOC_ITEM_READER", "DOC_MEDICATION_READER", "DOC_OWN_MEDICATION_SUBMITTER",
        })
        self.assertEqual([row.role for row in self.gateway.doc.roles], before)
        result = self.save(review_id, additions=["DOC_OWN_MEDICATION_SUBMITTER"])
        self.assertEqual(result["added"], ["Clinic Doctor Own Medication Submitter"])
        self.assertEqual(result["removed"], [])
        self.assertEqual(set(result["afterRoles"]), {*before, "Clinic Doctor Own Medication Submitter"})

    def test_dispensing_confirmation_only_adds_selected_role_and_preserves_existing_roles(self):
        config = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
            include_customer_selector=True, include_item_reader=True, include_account_selector=True,
            include_cashier_posting=True, include_medication_catalog=True, include_dispensing_link=True,
        )
        catalog = {key: (definition["role"],) for key, definition in config.items()}
        self.gateway.catalog = catalog
        self.gateway.database_catalog = config
        self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = config
        before = ["Stock Manager", "Clinic Pharmacy Purchasing", "Clinic Pharmacy Medication Creator"]
        self.gateway.roles = list(before)
        self.gateway.doc.roles = [RoleRow(role) for role in before]
        self.gateway.directory_ready = True
        with patch("clinic_ui.runtime.owner_assignment_gateway.eligible_role", return_value=True):
            self.assertTrue(self.gateway.owner_assignment_catalog_deployment_ready(catalog))
            self.assertTrue(self.gateway.owner_assignment_catalog_deployment_ready({
                key: bundle for key, bundle in catalog.items() if key != "PHA_DISPENSING_LINK"
            }))
        review_id = self.issue(catalog=catalog, roles=before)
        self.assertIn("PHA_DISPENSING_LINK", self.receipt(review_id)["allowedKeys"])
        self.assertEqual([row.role for row in self.gateway.doc.roles], before)
        self.gateway.database_facts_match = False
        self.assertEqual(
            self.save(review_id, additions=["PHA_DISPENSING_LINK"]), (409, {"code": "STALE_REVIEW"}),
        )
        self.assertEqual([row.role for row in self.gateway.doc.roles], before)
        self.assertEqual(self.gateway.store.claims, 0)
        self.gateway.framework_rollback()
        self.gateway.database_facts_match = True
        result = self.save(review_id, additions=["PHA_DISPENSING_LINK"])
        self.assertEqual(result["added"], ["Clinic Pharmacy Dispensing Link"])
        self.assertEqual(result["removed"], [])
        self.assertEqual(set(result["afterRoles"]), {*before, "Clinic Pharmacy Dispensing Link"})

    @staticmethod
    def _pick_list_catalog(*, enabled=True):
        return assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
            include_customer_selector=True, include_item_reader=True, include_account_selector=True,
            include_cashier_posting=True, include_medication_catalog=True, include_dispensing_link=True,
            include_own_medication_submitter=True, include_pick_list_link=enabled,
        )

    def test_pick_list_review_keeps_the_grant_independent_and_preserves_existing_roles(self):
        pick_list = "PHA_PICK_LIST_LINK"
        dispensing = "PHA_DISPENSING_LINK"
        for enabled, selected, expected in (
            (False, dispensing, "Clinic Pharmacy Dispensing Link"),
            (True, dispensing, "Clinic Pharmacy Dispensing Link"),
            (True, pick_list, "Clinic Pharmacy Pick List Link"),
        ):
            with self.subTest(enabled=enabled, selected=selected):
                self.setUp()
                config = self._pick_list_catalog(enabled=enabled)
                catalog = {key: (d["role"],) for key, d in config.items()}
                before = ["Stock Manager", "Clinic Pharmacy Purchasing", "Clinic Pharmacy Medication Creator"]
                self.gateway.catalog = catalog
                self.gateway.database_catalog = config
                self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = config
                self.gateway.roles = list(before)
                self.gateway.doc.roles = [RoleRow(role) for role in before]
                review_id = self.issue(catalog=catalog, roles=before)
                allowed = self.receipt(review_id)["allowedKeys"]
                self.assertEqual(pick_list in allowed, enabled)
                self.assertIn(dispensing, allowed)
                self.assertEqual([row.role for row in self.gateway.doc.roles], before)
                result = self.save(review_id, additions=[selected])
                self.assertEqual(result["added"], [expected])
                self.assertEqual(result["removed"], [])
                self.assertEqual(set(result["afterRoles"]), {*before, expected})

    def test_pick_list_review_denies_pharmacy_target_without_stock_manager(self):
        config = self._pick_list_catalog()
        catalog = {key: (d["role"],) for key, d in config.items()}
        before = ["Clinic Pharmacy Purchasing", "Clinic Pharmacy Medication Creator"]
        self.gateway.catalog = catalog
        self.gateway.database_catalog = config
        self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = config
        self.gateway.roles = list(before)
        self.gateway.doc.roles = [RoleRow(role) for role in before]
        self.assertIsNone(self.issue(catalog=catalog, roles=before))
        self.assertEqual([row.role for row in self.gateway.doc.roles], before)

    def test_pick_list_target_uses_existing_pharmacy_workspace_without_mapping_the_supplement(self):
        catalog = self._pick_list_catalog()
        keys = assignment.assignment_allowed_keys(("Stock Manager",), catalog)
        supplement = "Clinic Pharmacy Pick List Link"
        self.assertIn("PHA_PICK_LIST_LINK", keys)
        settings = {
            "clinic_ui_production_role_map": {"PHA": ["Stock Manager"]},
            "clinic_ui_owner_assignable_roles": {"PHA": ["Stock Manager"]},
        }
        native = Gateway.__new__(Gateway)
        native.setting = settings.get
        self.assertTrue(native._owner_assignment_target_mapped(keys, {"PHA": ("Stock Manager",)}))
        self.assertFalse(native._owner_assignment_target_mapped(keys, {"CAS": ("Clinic Cashier",)}))
        self.assertFalse(native._owner_assignment_target_mapped(
            keys, {"PHA": ("Stock Manager",), "CAS": (supplement,)},
        ))
        settings["clinic_ui_owner_assignable_roles"]["CAS"] = [supplement]
        self.assertFalse(native._owner_assignment_target_mapped(keys, {"PHA": ("Stock Manager",)}))

    def test_reader_confirmation_preserves_existing_pharmacy_roles(self):
        catalog = OPTED_IN_CATALOG | {
            "PHA_PURCHASING": ("Clinic Pharmacy Purchasing",),
            "PHA_BATCH_CREATOR": ("Clinic Pharmacy Batch Creator",),
            "PHA_BATCH_READER": ("Clinic Pharmacy Batch Reader",),
        }
        definitions = assignment.site_catalog_definition()
        config = {key: definitions[key] for key in catalog}
        self.gateway.catalog = catalog
        self.gateway.database_catalog = config
        self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = config
        before = ["Stock Manager", "Clinic Pharmacy Purchasing", "Clinic Pharmacy Batch Creator"]
        self.gateway.roles = list(before)
        self.gateway.doc.roles = [RoleRow(role) for role in before]
        review_id = self.issue(catalog=catalog, roles=before)
        self.assertEqual(set(self.receipt(review_id)["allowedKeys"]), {
            "PHA_PURCHASING", "PHA_BATCH_CREATOR", "PHA_BATCH_READER",
        })
        result = self.save(review_id, additions=["PHA_BATCH_READER"])
        self.assertEqual(result["added"], ["Clinic Pharmacy Batch Reader"])
        self.assertEqual(set(result["afterRoles"]), {*before, "Clinic Pharmacy Batch Reader"})
        self.assertEqual(self.gateway.store.claims, 1)

    def test_payment_method_selector_is_granted_only_when_selected(self):
        pharmacy = {
            "PHA_PURCHASING": ("Clinic Pharmacy Purchasing",),
            "PHA_BATCH_CREATOR": ("Clinic Pharmacy Batch Creator",),
            "PHA_BATCH_READER": ("Clinic Pharmacy Batch Reader",),
            "PHA_PAYMENT_METHOD_SELECTOR": ("Clinic Pharmacy Payment Method Selector",),
        }
        catalog = OPTED_IN_CATALOG | pharmacy
        definitions = assignment.site_catalog_definition()
        definitions["PHA_PAYMENT_METHOD_SELECTOR"] = {
            "role": "Clinic Pharmacy Payment Method Selector", "desk_access": 0, "permlevel": 0,
            "permissions": {"Mode of Payment": {"select": True}},
        }
        config = {key: definitions[key] for key in catalog}
        for key in ("PHA_BATCH_READER", "PHA_PAYMENT_METHOD_SELECTOR"):
            with self.subTest(key=key):
                self.setUp()
                self.gateway.catalog = catalog
                self.gateway.database_catalog = config
                self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = config
                before = ["Stock Manager", "Clinic Pharmacy Purchasing"]
                self.gateway.roles = list(before)
                self.gateway.doc.roles = [RoleRow(role) for role in before]

                review_id = self.issue(catalog=catalog, roles=before)
                receipt = self.receipt(review_id)
                self.assertEqual(receipt["catalog"], catalog)
                self.assertEqual(set(receipt["allowedKeys"]), set(pharmacy))
                result = self.save(review_id, additions=[key])
                self.assertEqual(result["added"], list(pharmacy[key]))
                self.assertEqual(set(result["afterRoles"]), {*before, *pharmacy[key]})

    def test_account_reader_is_granted_only_when_selected(self):
        pharmacy = {
            "PHA_PURCHASING": ("Clinic Pharmacy Purchasing",),
            "PHA_BATCH_CREATOR": ("Clinic Pharmacy Batch Creator",),
            "PHA_BATCH_READER": ("Clinic Pharmacy Batch Reader",),
            "PHA_PAYMENT_METHOD_SELECTOR": ("Clinic Pharmacy Payment Method Selector",),
            "PHA_ACCOUNT_READER": ("Clinic Pharmacy Account Reader",),
        }
        catalog = OPTED_IN_CATALOG | pharmacy
        definitions = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True,
        )
        definitions["PHA_ACCOUNT_READER"] = {
            "role": "Clinic Pharmacy Account Reader", "desk_access": 0, "permlevel": 0,
            "permissions": {"Account": {"read": True}},
        }
        for key in ("PHA_PAYMENT_METHOD_SELECTOR", "PHA_ACCOUNT_READER"):
            with self.subTest(key=key):
                self.setUp()
                self.gateway.catalog = catalog
                self.gateway.database_catalog = definitions
                self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = definitions
                before = ["Stock Manager", "Clinic Pharmacy Purchasing"]
                self.gateway.roles = list(before)
                self.gateway.doc.roles = [RoleRow(role) for role in before]
                review_id = self.issue(catalog=catalog, roles=before)
                receipt = self.receipt(review_id)
                self.assertEqual(receipt["catalog"], catalog)
                self.assertEqual(set(receipt["allowedKeys"]), set(pharmacy))
                result = self.save(review_id, additions=[key])
                self.assertEqual(result["added"], list(pharmacy[key]))
                self.assertEqual(set(result["afterRoles"]), {*before, *pharmacy[key]})

    def test_customer_selector_receipt_preserves_cashier_without_other_supplements(self):
        definitions = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
            include_customer_selector=True,
        )
        catalog = {key: (value["role"],) for key, value in definitions.items()}
        self.gateway.catalog = catalog
        self.gateway.database_catalog = definitions
        self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = definitions
        self.gateway.roles = ["Clinic Cashier"]
        self.gateway.doc.roles = [RoleRow("Clinic Cashier")]
        review_id = self.issue(catalog=catalog, roles=["Clinic Cashier"])
        self.assertEqual(set(self.receipt(review_id)["allowedKeys"]), {"CAS_CUSTOMER_SELECTOR"})
        result = self.save(review_id, additions=["CAS_CUSTOMER_SELECTOR"])
        self.assertEqual(result["added"], ["Clinic Cashier Customer Selector"])
        self.assertEqual(set(result["afterRoles"]), {"Clinic Cashier", "Clinic Cashier Customer Selector"})

    def test_item_reader_preserves_existing_customer_select(self):
        self.assert_cashier_addition(["Clinic Cashier", "Clinic Cashier Customer Selector"],
                                     "CAS_ITEM_READER", "Clinic Cashier Item Reader")

    def test_account_selector_adds_no_pharmacy_account_reader(self):
        self.assert_cashier_addition(
            ["Clinic Cashier", "Clinic Cashier Customer Selector", "Clinic Cashier Item Reader"],
            "CAS_ACCOUNT_SELECTOR", "Clinic Cashier Account Selector", include_account_selector=True,
        )

    def assert_cashier_addition(self, before, key, role, **options):
        self.assert_cashier_additions(before, {key: role}, **options)

    def test_posting_roles_require_explicit_independent_selection(self):
        before = ["Clinic Cashier", "Clinic Cashier Customer Selector",
                  "Clinic Cashier Item Reader", "Clinic Cashier Account Selector"]
        invoice = {"CAS_INVOICE_POSTER": "Clinic Cashier Invoice Poster"}
        payment = {"CAS_PAYMENT_POSTER": "Clinic Cashier Payment Poster"}
        for selected in (invoice, payment, invoice | payment):
            with self.subTest(selected=selected):
                self.setUp()
                self.assert_cashier_additions(
                    before, selected, include_account_selector=True, include_cashier_posting=True,
                )

    def test_cashier_print_review_adds_only_the_explicit_owner_grant(self):
        self.assert_cashier_additions(
            ["Clinic Cashier", "Clinic Cashier Customer Selector", "Clinic Cashier Item Reader",
             "Clinic Cashier Account Selector", "Clinic Cashier Invoice Poster", "Clinic Cashier Payment Poster"],
            {"CAS_OWN_PAYMENT_PRINTER": "Clinic Cashier Own Payment Printer"},
            include_account_selector=True, include_cashier_posting=True,
            include_medication_catalog=True, include_dispensing_link=True,
            include_own_medication_submitter=True, include_pick_list_link=True,
            include_own_payment_printer=True,
        )

    def assert_cashier_additions(self, before, selected, **options):
        definitions = assignment.release_catalog_definition(
            include_creator=True, include_pharmacy=True, include_batch_reader=True,
            include_payment_method_selector=True, include_account_reader=True,
            include_customer_selector=True, include_item_reader=True, **options,
        )
        catalog = {key: (value["role"],) for key, value in definitions.items()}
        self.gateway.catalog = catalog
        self.gateway.database_catalog = definitions
        self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = definitions
        self.gateway.roles = list(before)
        self.gateway.doc.roles = [RoleRow(name) for name in before]
        review_id = self.issue(catalog=catalog, roles=before)
        result = self.save(review_id, additions=list(selected))
        self.assertCountEqual(result["added"], selected.values())
        self.assertCountEqual(result["afterRoles"], [*before, *selected.values()])

    def test_issue_binds_reception_scope_and_keeps_full_catalog(self):
        self.opt_in()
        self.gateway.roles = ["Healthcare Administrator", "Clinic Reception Patient Reader"]
        review_id = self.issue(catalog=OPTED_IN_CATALOG, roles=self.gateway.roles)
        receipt = self.receipt(review_id)
        self.assertEqual(receipt["catalog"], OPTED_IN_CATALOG)
        self.assertEqual(
            set(receipt["allowedKeys"]), {"REC_PATIENT_READER", "REC_PATIENT_CREATOR"},
        )

    def test_issue_does_not_grant_creator_scope_to_ordinary_target(self):
        self.opt_in()
        review_id = self.issue(catalog=OPTED_IN_CATALOG)
        receipt = self.receipt(review_id)
        self.assertEqual(receipt["catalog"], OPTED_IN_CATALOG)
        self.assertEqual(
            set(receipt["allowedKeys"]), {"CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"},
        )

    def test_issue_refuses_a_profile_backed_target(self):
        self.gateway.doc.role_profiles = [SimpleNamespace(role_profile="P")]
        self.gateway.doc.role_profile_name = "P"
        with self.assertRaises(Denied):
            self.issue()
        self.setUp()
        self.gateway.doc.role_profile_name = "P"
        with self.assertRaises(Denied):
            self.issue()
        self.assertEqual(self.gateway.commits, 0)

    # -- reading --------------------------------------------------------

    def receipt(self, review_id):
        return self.gateway.owner_role_assignment_receipt_read(
            self.actor, review_id
        )

    def test_receipt_read_returns_only_the_exact_actor_binding(self):
        review_id = self.issue()
        receipt = self.receipt(review_id)
        self.assertEqual(receipt["actor"], self.actor)
        self.assertEqual(receipt["userId"], self.target)
        self.assertEqual(receipt["version"], "v1")
        self.assertEqual(receipt["catalog"], dict(CATALOG))
        self.assertEqual(set(receipt["roles"]), {"Clinic Admin"})
        self.assertEqual(set(receipt["allowedKeys"]), set(CATALOG))
        self.assertEqual(receipt["requestedAdditions"], [])
        self.assertEqual(self.gateway.commits, 1)
        for actor, review in (
            (self.actor, "b" * 64),
            (self.actor, "short"),
            (self.actor, None),
        ):
            with self.subTest(actor=actor, review=review):
                self.assertIsNone(
                    self.gateway.owner_role_assignment_receipt_read(actor, review)
                )
        with self.assertRaises(Denied):
            self.gateway.owner_role_assignment_receipt_read(
                "other@example.test", review_id
            )

    # -- confirming ------------------------------------------------------

    def save(self, review_id, **overrides):
        self.set_rpc_context(
            "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
        )
        values = {
            "actor": self.actor,
            "review_id": review_id,
            "target": self.target,
            "version": "v1",
            "additions": ["CLINICAL_MASTER_MAINTAINER"],
            "receipt": self.receipt(review_id),
            "csrf": "csrf",
        }
        return self.gateway.owner_role_assignment_additive_save(
            **(values | overrides)
        )

    def set_rpc_context(self, method, command):
        self.gateway.frappe.local.request.method = method
        self.gateway.frappe.local.request.path = f"/api/method/{command}"
        self.gateway.frappe.local.form_dict.cmd = command

    def reconcile(self, review_id):
        self.set_rpc_context(
            "GET", "clinic_ui.api.owner_staff.reconcile_role_assignment",
        )
        return self.gateway.owner_role_assignment_reconcile(
            self.actor, review_id,
        )

    def test_save_grant_uses_the_native_save_with_strict_readback(self):
        review_id = self.issue()
        result = self.save(review_id)
        self.assertEqual(result["reviewId"], review_id)
        self.assertEqual(result["userId"], self.target)
        self.assertEqual(result["requestedAdditions"],
                         ["CLINICAL_MASTER_MAINTAINER"])
        self.assertEqual(set(result["beforeRoles"]), {"Clinic Admin"})
        self.assertEqual(set(result["afterRoles"]), {
            "Clinic Admin", "Clinic Clinical Master Maintainer",
        })
        self.assertEqual(set(result["added"]),
                         {"Clinic Clinical Master Maintainer"})
        self.assertEqual(result["removed"], [])
        self.assertEqual(result["beforeProfile"], result["afterProfile"])
        self.assertEqual(result["version"], "v2")
        self.assertEqual(self.gateway.target_calls,
                         [(self.target, True), (self.target, False),
                          (self.target, True)])
        self.assertEqual(len(self.gateway.doc.save_calls), 1)
        self.assertEqual(self.gateway.doc.save_calls[0], ((), {}))
        self.assertEqual(self.gateway.commits, 1)
        self.assertEqual(self.gateway.rollbacks, 0)
        self.assertEqual(self.gateway.frappe.readback_calls, 1)
        self.assertEqual(
            self.gateway.store.records[
                (self.gateway.site, self.actor, review_id)
            ]["state"],
            "applied",
        )
        self.assertEqual(len(self.gateway.freshness_calls), 1)
        self.assertIs(self.gateway.freshness_calls[0][-1], CONFIG_CATALOG)

    def test_locked_confirmation_rejects_injected_allowed_key_even_if_receipt_agrees(self):
        self.opt_in()
        review_id = self.issue(catalog=OPTED_IN_CATALOG)
        review = self.gateway.store.read_review(
            site=self.gateway.site, actor=self.actor, review_id=review_id,
        )
        # Bypass store parsing to exercise the locked runtime boundary itself.
        object.__setattr__(review, "allowed_keys", tuple(OPTED_IN_CATALOG))
        receipt = self.gateway._assignment_receipt(review)
        with patch.object(self.gateway.store, "lock_review", return_value=review):
            result = self.save(
                review_id, receipt=receipt, additions=["REC_PATIENT_CREATOR"],
            )
        self.assertEqual(result, (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_locked_confirmation_rejects_reception_membership_drift(self):
        self.opt_in()
        self.gateway.roles = ["Healthcare Administrator"]
        self.gateway.doc.roles = [RoleRow("Healthcare Administrator")]
        review_id = self.issue(catalog=OPTED_IN_CATALOG, roles=self.gateway.roles)
        checked_facts = self.gateway.owner_assignment_lock_database_facts

        def lose_membership(**kwargs):
            facts = checked_facts(**kwargs)
            self.gateway.roles = ["Clinic Admin"]
            self.gateway.doc.roles = [RoleRow("Clinic Admin")]
            return facts

        with patch.object(
            self.gateway, "owner_assignment_lock_database_facts", side_effect=lose_membership,
        ):
            result = self.save(review_id, additions=["REC_PATIENT_CREATOR"])
        self.assertEqual(result, (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_locked_confirmation_applies_only_selected_reception_grant(self):
        for key, role in (
            ("REC_PATIENT_READER", "Clinic Reception Patient Reader"),
            ("REC_PATIENT_CREATOR", "Clinic Reception Patient Creator"),
        ):
            with self.subTest(key=key):
                self.setUp()
                self.opt_in()
                self.gateway.roles = ["Healthcare Administrator"]
                self.gateway.doc.roles = [RoleRow("Healthcare Administrator")]
                review_id = self.issue(catalog=OPTED_IN_CATALOG, roles=self.gateway.roles)
                result = self.save(review_id, additions=[key])
                self.assertEqual(result["added"], [role])
                self.assertEqual(set(result["afterRoles"]), {"Healthcare Administrator", role})
                self.assertEqual(self.gateway.store.claims, 1)
                self.assertIs(self.gateway.freshness_calls[0][-1], OPTED_IN_CONFIG)

    def test_locked_confirmation_applies_only_selected_editor(self):
        self.opt_in()
        key = "REC_PATIENT_EDITOR"
        editor = "Clinic Reception Patient Editor"
        definitions = assignment.site_catalog_definition()
        catalog = {key: (row["role"],) for key, row in definitions.items()}
        self.assertEqual(len(catalog), 29)
        self.gateway.catalog = catalog
        self.gateway.database_catalog = definitions
        self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = definitions
        before = ["Healthcare Administrator", "Clinic Reception Patient Reader"]
        self.gateway.roles = before.copy()
        self.gateway.doc.roles = [RoleRow(role) for role in before]
        review_id = self.issue(catalog=catalog, roles=before)
        self.assertEqual(set(self.receipt(review_id)["allowedKeys"]),
                         {"REC_PATIENT_READER", "REC_PATIENT_CREATOR", key})
        result = self.save(review_id, additions=[key])
        self.assertEqual(result["added"], [editor])
        self.assertEqual(set(result["afterRoles"]), {*before, editor})
        self.assertEqual(self.gateway.store.claims, 1)

    def test_confirmation_refuses_different_locked_release_before_claim(self):
        review_id = self.issue()
        self.gateway.database_catalog = OPTED_IN_CONFIG
        self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = OPTED_IN_CONFIG
        self.assertEqual(self.save(review_id), (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_confirmation_rechecks_current_site_setting_not_resolved_choices(self):
        review_id = self.issue()
        changed = dict(CONFIG_CATALOG)
        changed.pop("REC_PATIENT_READER")
        self.gateway.settings["clinic_ui_owner_role_assignment_catalog"] = changed
        self.assertEqual(self.save(review_id), (409, {"code": "STALE_REVIEW"}))
        self.assertIs(self.gateway.freshness_calls[0][-1], changed)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_confirmation_refuses_when_fresh_database_authority_is_revoked(self):
        review_id = self.issue()
        self.gateway.database_facts_match = False
        response = self.save(review_id)
        self.assertEqual(response, (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(self.gateway.doc.save_calls, [])
        self.assertEqual(self.gateway.store.claims, 0)

    def test_confirmation_has_explicit_closed_gate_for_unattested_native_policy(self):
        review_id = self.issue()
        self.gateway.native_policy_attested = False
        response = self.save(review_id)
        self.assertEqual(response, (503, {"code": "UNAVAILABLE"}))
        self.assertEqual(self.gateway.doc.save_calls, [])
        self.assertEqual(self.gateway.store.claims, 0)

    def test_confirmation_first_503_logs_only_fixed_stage_and_fresh_correlation(self):
        review_id = self.issue()
        logger = Mock()
        self.gateway.frappe.logger = Mock(return_value=logger)
        self.gateway._assignment_capability = lambda actor, **kwargs: None
        for _ in range(2):
            self.assertEqual(self.save(review_id), (503, {"code": "UNAVAILABLE"}))
        self.assertEqual(self.gateway.freshness_calls, [])
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])
        self.gateway.frappe.logger.assert_called_with(
            "clinic_ui_owner_assignment", with_more_info=False, allow_site=False,
        )
        self.assertEqual(logger.error.call_count, 2)
        correlations = set()
        for args, kwargs in logger.error.call_args_list:
            self.assertEqual(kwargs, {})
            message, stage, correlation = args
            self.assertEqual(message, "stage=%s correlation=%s")
            self.assertEqual(stage, "confirm.capability_unavailable")
            self.assertRegex(correlation, r"^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$")
            correlations.add(correlation)
        self.assertEqual(len(correlations), 2)

    def test_confirmation_503_ignores_private_logger_failure(self):
        review_id = self.issue()
        self.gateway.native_policy_attested = False
        logger = Mock()
        logger.error.side_effect = RuntimeError("log sink unavailable")
        self.gateway.frappe.logger = Mock(return_value=logger)
        self.assertEqual(self.save(review_id), (503, {"code": "UNAVAILABLE"}))
        self.assertEqual(logger.error.call_count, 1)
        self.assertEqual(logger.error.call_args.args[1], "confirm.native_policy_denied")
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_confirmation_non_503_does_not_log_gate_diagnostic(self):
        review_id = self.issue()
        self.gateway.database_facts_match = False
        self.gateway.frappe.logger = Mock()
        self.assertEqual(self.save(review_id), (409, {"code": "STALE_REVIEW"}))
        self.gateway.frappe.logger.assert_not_called()

    def test_unverified_user_automation_refuses_before_claim_and_save(self):
        review_id = self.issue()
        self.gateway._assignment_user_automation_safe = lambda: False
        self.assertEqual(self.save(review_id), (503, {"code": "UNAVAILABLE"}))
        self.assertEqual(self.gateway.doc.save_calls, [])
        self.assertEqual(self.gateway.store.claims, 0)

    def test_native_save_and_receipt_are_visible_only_after_caller_commit(self):
        review_id = self.issue()
        committed_roles = [row.role for row in self.gateway.committed_user[0]]
        self.gateway.commits = 0
        result = self.save(review_id)
        self.assertEqual(result["status"], "applied")
        key = (self.gateway.site, self.actor, review_id)
        self.assertEqual(self.gateway.commits, 0)
        self.assertEqual(self.gateway.store.committed[key]["state"], "pending")
        self.assertEqual(committed_roles, ["Clinic Admin"])
        self.assertEqual(self.gateway.committed_user[0][0].role, "Clinic Admin")
        self.gateway.framework_commit()
        self.assertEqual(self.gateway.store.committed[key]["state"], "applied")
        self.assertEqual(
            {row.role for row in self.gateway.committed_user[0]},
            {"Clinic Admin", "Clinic Clinical Master Maintainer"},
        )
        self.assertEqual(self.gateway.commits, 1)

    def test_directory_capability_is_read_only_and_not_a_post_confirmation_check(self):
        self.gateway.frappe.local.request.method = "GET"
        self.gateway.frappe.local.request.path = (
            "/api/method/clinic_ui.api.owner_staff.list_staff"
        )
        self.gateway.frappe.local.form_dict.cmd = (
            "clinic_ui.api.owner_staff.list_staff"
        )
        self.gateway.directory_ready = True
        role_map = self.gateway.settings["clinic_ui_production_role_map"]
        with patch("clinic_ui.runtime.owner_assignment_gateway.eligible_role", return_value=True):
            self.assertTrue(self.gateway.owner_role_assignment_directory_capable(
                self.actor, "MGR", role_map,
            ))
            self.opt_in()
            self.assertTrue(self.gateway.owner_role_assignment_directory_capable(
                self.actor, "MGR", role_map,
            ))
            self.gateway.catalog.pop("REC_PATIENT_READER")
            self.assertFalse(self.gateway.owner_role_assignment_directory_capable(
                self.actor, "MGR", role_map,
            ))
            self.gateway.catalog = dict(CATALOG)
            with patch.object(self.gateway, "_assignment_user_automation_safe", return_value=False):
                self.assertFalse(self.gateway.owner_role_assignment_directory_capable(
                    self.actor, "MGR", role_map,
                ))
        with patch("clinic_ui.runtime.owner_assignment_gateway.eligible_role",
                   side_effect=lambda role: role != "Clinic Reception Patient Reader"):
            self.assertFalse(self.gateway.owner_role_assignment_directory_capable(
                self.actor, "MGR", role_map,
            ))
        self.assertEqual(self.gateway.store.writes, 0)
        self.assertEqual(self.gateway.target_calls, [])
        self.assertEqual(self.gateway.freshness_calls, [])

    def test_production_directory_readiness_stays_closed_without_attestations(self):
        from unittest.mock import patch

        self.gateway.frappe.local.request.method = "GET"
        self.gateway.frappe.local.request.path = (
            "/api/method/clinic_ui.api.owner_staff.list_staff"
        )
        self.gateway.frappe.local.form_dict.cmd = (
            "clinic_ui.api.owner_staff.list_staff"
        )
        role_map = self.gateway.settings["clinic_ui_production_role_map"]
        with patch.object(
            AssignmentGateway,
            "_assignment_site_policy_ready",
            OwnerAssignmentGatewayMixin._assignment_site_policy_ready,
        ):
            self.assertFalse(
                self.gateway.owner_role_assignment_directory_capable(
                    self.actor, "MGR", role_map,
                )
            )
        self.assertEqual(self.gateway.store.writes, 0)
        self.assertEqual(self.gateway.target_calls, [])

        self.gateway.frappe.local.request.method = "POST"
        self.gateway.frappe.local.request.path = (
            "/api/method/clinic_ui.api.owner_staff.confirm_role_assignment"
        )
        self.gateway.frappe.local.form_dict.cmd = (
            "clinic_ui.api.owner_staff.confirm_role_assignment"
        )
        self.assertFalse(self.gateway.owner_role_assignment_directory_capable(
            self.actor, "MGR", role_map,
        ))
        self.assertEqual(self.gateway.store.writes, 0)
        self.assertEqual(self.gateway.target_calls, [])

    def test_database_facts_alone_do_not_authorize_native_save(self):
        from clinic_ui.runtime.frappe_gateway import Gateway

        self.assertFalse(
            Gateway.owner_assignment_native_policy_attested(
                object(), {"database_facts_match": True},
                actor="owner@example.test", target="staff@example.test",
            )
        )

    def test_save_rejects_additions_outside_the_live_catalog(self):
        review_id = self.issue()
        for additions in (
            ["UNKNOWN_KEY"],
            [],
            ["CLINICAL_MASTER_MAINTAINER", "CLINICAL_MASTER_MAINTAINER"],
        ):
            with self.subTest(additions=additions):
                result = self.save(review_id, additions=additions)
                self.assertEqual(result, (422, {"code": "VALIDATION"}))
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_save_refuses_missing_foreign_or_stale_bindings(self):
        review_id = self.issue()
        receipt = self.receipt(review_id)
        cases = (
            {"review_id": "b" * 64, "receipt": None},
            {"review_id": review_id, "receipt": None},
            {"version": "v0"},
            {"target": "other@example.test"},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides):
                self.set_rpc_context(
                    "POST",
                    "clinic_ui.api.owner_staff.confirm_role_assignment",
                )
                values = {"review_id": review_id, "receipt": receipt}
                values.update(overrides)
                result = self.gateway.owner_role_assignment_additive_save(
                    actor=self.actor, target=overrides.get("target", self.target),
                    version=overrides.get("version", "v1"),
                    additions=["CLINICAL_MASTER_MAINTAINER"],
                    review_id=values["review_id"], receipt=values["receipt"], csrf="csrf",
                )
                self.assertEqual(result, (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])
        self.assertEqual(self.gateway.commits, 1)

    def test_save_refuses_a_drifted_catalog_before_claiming(self):
        review_id = self.issue()
        self.gateway.catalog = {
            "CLINICAL_MASTER_MAINTAINER": ("Clinic Clinical Master Maintainer",),
        }
        self.assertEqual(self.save(review_id),
                         (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(self.gateway.store.claims, 0)

    def test_save_refuses_a_mismatched_receipt_snapshot(self):
        review_id = self.issue()
        receipt = self.receipt(review_id)
        for field, value in (
            ("actor", "other@example.test"),
            ("userId", "other@example.test"),
            ("version", "v0"),
            ("roles", ["Unrelated Role"]),
            ("allowedKeys", ["CLINICAL_MASTER_MAINTAINER"]),
            ("catalog", {"CLINICAL_MASTER_MAINTAINER":
                         ("Clinic Clinical Master Maintainer",)}),
        ):
            with self.subTest(field=field):
                forged = dict(receipt)
                forged[field] = value
                self.assertEqual(self.save(review_id, receipt=forged),
                                 (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_save_duplicate_grant_is_a_no_op_without_native_hooks(self):
        self.gateway.roles = ["Clinic Admin", "Clinic Clinical Master Maintainer"]
        self.gateway.doc.roles = [RoleRow("Clinic Admin"),
                                  RoleRow("Clinic Clinical Master Maintainer")]
        self.assertTrue(assignment.target_eligible(
            self.actor, self.target, self.gateway.roles,
        ))
        self.assertFalse(assignment.target_eligible(
            self.actor, self.target, ["Clinic Admin", "System Manager"],
        ))
        review_id = self.issue(roles=list(self.gateway.roles))
        result = self.save(review_id)
        self.assertEqual(result["added"], [])
        self.assertEqual(set(result["afterRoles"]), {
            "Clinic Admin", "Clinic Clinical Master Maintainer",
        })
        self.assertEqual(result["version"], "v1")
        self.assertEqual(self.gateway.doc.save_calls, [])
        self.assertEqual(self.gateway.frappe.readback_calls, 0)
        self.assertEqual(self.gateway.commits, 1)
        # A stale replay did not mutate the transaction; it must not discard
        # unrelated work owned by the caller.
        self.assertEqual(self.gateway.rollbacks, 0)
        self.assertEqual(self.gateway.store.claims, 1)
        self.assertEqual(
            self.gateway.store.records[
                (self.gateway.site, self.actor, review_id)
            ]["state"],
            "applied",
        )

    def test_save_refuses_unprovable_profile_or_account_state_before_claim(self):
        for attribute, value in (
            ("role_profile_name", "Existing Profile"),
            ("role_profiles", [SimpleNamespace(role_profile="Existing Profile")]),
            ("enabled", 0),
            ("user_type", "Website User"),
        ):
            with self.subTest(attribute=attribute):
                self.setUp()
                review_id = self.issue()
                setattr(self.gateway.doc, attribute, value)
                self.assertEqual(self.save(review_id),
                                 (409, {"code": "STALE_REVIEW"}))
                self.assertEqual(self.gateway.store.claims, 0)
                self.assertEqual(self.gateway.doc.save_calls, [])

    def test_a_hook_that_changes_account_state_rolls_back_everything(self):
        changes = {
            "enabled": lambda doc: setattr(doc, "enabled", 0),
            "user_type": lambda doc: setattr(doc, "user_type", "Website User"),
            "extra_role": lambda doc: doc.roles.append(RoleRow("System Manager")),
            "profile": lambda doc: setattr(doc, "role_profile_name", "Injected"),
        }
        for change, mutate in changes.items():
            with self.subTest(change=change):
                self.setUp()
                review_id = self.issue()
                self.gateway.doc.on_save = mutate
                with self.assertRaises(RuntimeError):
                    self.save(review_id)
                self.assertEqual(self.gateway.commits, 1)
                self.assertEqual(self.gateway.rollbacks, 0)
                self.assertEqual(
                    self.gateway.store.records[
                        (self.gateway.site, self.actor, review_id)
                    ]["state"],
                    "dispatched",
                )
                self.gateway.framework_rollback()
                self.assertEqual(self.gateway.rollbacks, 1)
                self.assertEqual(
                    self.gateway.store.records[
                        (self.gateway.site, self.actor, review_id)
                    ]["state"],
                    "pending",
                )

    def test_a_native_save_failure_escapes_for_framework_owned_rollback(self):
        review_id = self.issue()

        def explode(doc):
            raise RuntimeError("native save failed")

        self.gateway.doc.on_save = explode
        with self.assertRaisesRegex(RuntimeError, "native save failed"):
            self.save(review_id)
        self.assertEqual(self.gateway.commits, 1)
        self.assertEqual(self.gateway.rollbacks, 0)
        self.assertEqual(
            self.gateway.store.records[
                (self.gateway.site, self.actor, review_id)
            ]["state"],
            "dispatched",
        )
        self.gateway.framework_rollback()
        self.assertEqual(self.gateway.rollbacks, 1)
        self.assertEqual(
            self.gateway.store.records[
                (self.gateway.site, self.actor, review_id)
            ]["state"],
            "pending",
        )

    def test_receipt_finalization_failure_escapes_without_gateway_rollback(self):
        review_id = self.issue()
        self.gateway.store.finalize_applied = lambda *args, **kwargs: False
        with self.assertRaisesRegex(RuntimeError, "finalization failed"):
            self.save(review_id)
        self.assertEqual(self.gateway.rollbacks, 0)
        self.assertEqual(
            self.gateway.store.records[
                (self.gateway.site, self.actor, review_id)
            ]["state"],
            "dispatched",
        )
        self.gateway.framework_rollback()
        self.assertEqual(
            self.gateway.store.records[
                (self.gateway.site, self.actor, review_id)
            ]["state"],
            "pending",
        )
        self.assertEqual(self.gateway.doc.role_names(), ["Clinic Admin"])

    def test_a_native_permission_denial_before_mutation_is_a_denial(self):
        review_id = self.issue()
        receipt = self.receipt(review_id)
        self.gateway.target_error = NativeDenied("native denial")
        with self.assertRaises(NativeDenied):
            self.save(review_id, receipt=receipt)
        self.assertEqual(self.gateway.rollbacks, 0)
        self.assertEqual(self.gateway.store.claims, 0)
        self.assertEqual(self.gateway.doc.save_calls, [])

    def test_a_second_confirmation_of_one_review_is_stale(self):
        review_id = self.issue()
        first = self.save(review_id)
        self.assertEqual(first["added"], ["Clinic Clinical Master Maintainer"])
        second = self.save(review_id)
        self.assertEqual(second, (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(len(self.gateway.doc.save_calls), 1)
        self.assertEqual(self.gateway.store.claims, 1)
        self.assertEqual(self.gateway.commits, 1)
        self.assertEqual(self.gateway.rollbacks, 0)

    def test_a_lost_response_after_commit_is_reconciled_read_only(self):
        review_id = self.issue()
        self.save(review_id)
        self.gateway.framework_commit()
        entry = self.gateway.store.records[
            (self.gateway.site, self.actor, review_id)
        ]
        self.assertEqual(entry["state"], "applied")
        writes = self.gateway.store.writes
        reconciled = self.reconcile(review_id)
        self.assert_applied_evidence(reconciled, review_id)
        self.assertEqual(reconciled["status"], "applied")
        self.assertEqual(reconciled["beforeRoles"], ["Clinic Admin"])
        self.assertEqual(self.gateway.store.writes, writes)
        self.assertEqual(self.gateway.store.claims, 1)
        consumed_receipt = self.receipt(review_id)
        self.assertEqual(
            consumed_receipt["requestedAdditions"],
            ["CLINICAL_MASTER_MAINTAINER"],
        )
        self.assertEqual(
            writer.RoleAssignmentRequest(
                site=self.gateway.site, actor=self.actor, review_id=review_id,
                target_user=self.target, target_version="v1",
                catalog_digest=entry["record"].catalog_digest,
                additions=tuple(consumed_receipt["requestedAdditions"]),
            ).digest,
            entry["digest"],
        )

    def test_endpoint_and_facade_complete_preview_confirm_and_reconcile(self):
        from unittest.mock import patch
        from clinic_ui.endpoints import owner_staff

        with patch.object(
            owner_staff, "_assignment_gate",
            return_value=(None, SimpleNamespace(user=self.actor), {}, dict(CATALOG)),
        ):
            self.set_rpc_context(
                "POST", "clinic_ui.api.owner_staff.role_assignment_options",
            )
            preview = owner_staff.role_assignment_options(
                self.gateway, {"user_id": self.target}, "csrf",
            )
            self.assertEqual(preview["reviewId"], "a" * 64)
            self.assertEqual(preview["currentRoles"], ["Clinic Admin"])
            receipt = self.receipt(preview["reviewId"])
            self.assertEqual(receipt["requestedAdditions"], [])
            self.set_rpc_context(
                "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
            )
            confirmed = owner_staff.confirm_role_assignment(
                self.gateway,
                {
                    "userId": self.target,
                    "version": "v1",
                    "reviewId": preview["reviewId"],
                    "additions": ["CLINICAL_MASTER_MAINTAINER"],
                },
                "csrf",
            )
            self.assertTrue(confirmed["profilePreserved"])
            self.assert_applied_evidence(confirmed, preview["reviewId"])
            consumed = self.receipt(preview["reviewId"])
            self.assertEqual(
                consumed["requestedAdditions"],
                ["CLINICAL_MASTER_MAINTAINER"],
            )
            self.set_rpc_context(
                "GET", "clinic_ui.api.owner_staff.reconcile_role_assignment",
            )
            reconciled = owner_staff.reconcile_role_assignment(
                self.gateway, preview["reviewId"],
            )
            self.assertEqual(reconciled["status"], "applied")
            self.assert_applied_evidence(reconciled, preview["reviewId"])

    def test_endpoint_reconciles_a_lost_response_after_facade_commit(self):
        from unittest.mock import patch
        from clinic_ui.endpoints import owner_staff

        with patch.object(
            owner_staff, "_assignment_gate",
            return_value=(None, SimpleNamespace(user=self.actor), {}, dict(CATALOG)),
        ):
            self.set_rpc_context(
                "POST", "clinic_ui.api.owner_staff.role_assignment_options",
            )
            preview = owner_staff.role_assignment_options(
                self.gateway, {"user_id": self.target}, "csrf",
            )
            self.set_rpc_context(
                "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
            )
            confirmation = owner_staff.confirm_role_assignment(
                self.gateway,
                {
                    "userId": self.target,
                    "version": "v1",
                    "reviewId": preview["reviewId"],
                    "additions": ["CLINICAL_MASTER_MAINTAINER"],
                },
                "csrf",
            )
            self.assertEqual(confirmation["status"], "applied")
            self.gateway.framework_commit()
            consumed = self.receipt(preview["reviewId"])
            self.assertEqual(
                consumed["requestedAdditions"],
                ["CLINICAL_MASTER_MAINTAINER"],
            )
            self.set_rpc_context(
                "GET", "clinic_ui.api.owner_staff.reconcile_role_assignment",
            )
            reconciled = owner_staff.reconcile_role_assignment(
                self.gateway, preview["reviewId"],
            )
            self.assertEqual(reconciled["status"], "applied")
            self.assert_applied_evidence(reconciled, preview["reviewId"])

    def test_expired_unused_review_closes_without_user_write_and_reconciles_not_applied(self):
        from unittest.mock import patch
        from clinic_ui.endpoints import owner_staff

        review_id = self.issue()
        review = self.gateway.store.read_review(
            site=self.gateway.site, actor=self.actor, review_id=review_id,
        )
        writes = self.gateway.store.writes
        self.set_rpc_context(
            "POST", "clinic_ui.api.owner_staff.close_unused_role_assignment",
        )
        self.assertIsNone(self.gateway.owner_role_assignment_close_unused(
            self.actor, review_id, csrf="csrf",
        ))
        self.assertEqual(self.gateway.store.writes, writes)

        self.gateway.store.now = review.expires_at
        closed = self.gateway.owner_role_assignment_close_unused(
            self.actor, review_id, csrf="csrf",
        )
        self.assertEqual(closed, {
            "status": "closed", "reviewId": review_id, "proof": "closed",
        })
        receipt = self.receipt(review_id)
        self.assertEqual(receipt["state"], "closed")
        self.assertEqual(receipt["requestedAdditions"], [])
        self.assertEqual(self.gateway.doc.save_calls, [])

        # The exact same review cannot cross the claim fence after terminal close.
        self.set_rpc_context(
            "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
        )
        result = self.gateway.owner_role_assignment_additive_save(
            self.actor, review_id, self.target, "v1",
            ["CLINICAL_MASTER_MAINTAINER"], receipt, csrf="csrf",
        )
        self.assertEqual(result, (409, {"code": "STALE_REVIEW"}))
        self.assertEqual(self.gateway.doc.save_calls, [])

        self.set_rpc_context(
            "GET", "clinic_ui.api.owner_staff.reconcile_role_assignment",
        )
        with patch.object(
            owner_staff, "_assignment_gate",
            return_value=(None, SimpleNamespace(user=self.actor), {}, dict(CATALOG)),
        ):
            self.assertEqual(
                owner_staff.reconcile_role_assignment(self.gateway, review_id),
                {"status": "not_applied", "reviewId": review_id},
            )

    def test_postwrite_failure_escapes_and_caller_rollback_discards_request_work(self):
        review_id = self.issue()
        self.gateway.frappe.db.pending_work.append("unrelated pending write")
        self.gateway.doc.on_save = lambda doc: setattr(doc, "enabled", 0)
        with self.assertRaises(RuntimeError):
            self.save(review_id)
        self.assertEqual(self.gateway.frappe.db.pending_work,
                         ["unrelated pending write"])
        self.assertEqual(self.gateway.rollbacks, 0)
        self.gateway.framework_rollback()
        self.assertEqual(self.gateway.frappe.db.pending_work, [])
        self.assertEqual(self.gateway.rollbacks, 1)
        self.assertEqual(self.gateway.doc.enabled, 1)
        self.assertEqual(self.gateway.doc.role_names(), ["Clinic Admin"])
        self.assertEqual(
            self.gateway.store.records[
                (self.gateway.site, self.actor, review_id)
            ]["state"],
            "pending",
        )

    # -- reconciling -----------------------------------------------------

    def test_reconcile_maps_the_three_states_and_never_writes(self):
        # Construct each persisted state through the store API, never by
        # injecting a contradictory impossible row.
        for terminal, expected in (
            (None, "unknown"),
            ("unknown", "unknown"),
            ("applied", "applied"),
        ):
            with self.subTest(terminal=terminal):
                self.setUp()
                review_id = self.issue()
                review = self.gateway.store.read_review(
                    site=self.gateway.site, actor=self.actor,
                    review_id=review_id,
                )
                request = writer.RoleAssignmentRequest(
                    site=review.site, actor=review.actor,
                    review_id=review.review_id,
                    target_user=review.target_user,
                    target_version=review.target_version,
                    catalog_digest=review.catalog_digest,
                    additions=("CLINICAL_MASTER_MAINTAINER",),
                )
                self.assertTrue(self.gateway.store.claim(
                    review, request, now=self.gateway.now,
                ))
                if terminal == "unknown":
                    self.assertTrue(self.gateway.store.finalize_unknown(
                        review, request, now=self.gateway.now,
                    ))
                elif terminal == "applied":
                    self.assertTrue(self.gateway.store.finalize_applied(
                        review, request, self.outcome(review_id),
                        now=self.gateway.now,
                    ))
                writes = self.gateway.store.writes
                result = self.reconcile(review_id)
                if expected == "applied":
                    self.assert_applied_evidence(result, review_id)
                else:
                    self.assertEqual(
                        result, {"status": "unknown", "reviewId": review_id}
                    )
                self.assertEqual(self.gateway.store.writes, writes)
                self.assertEqual(self.gateway.commits, 1)
                self.assertEqual(self.gateway.rollbacks, 0)

    def test_reconcile_is_unavailable_without_the_reviewed_store(self):
        review_id = self.issue()
        self.gateway.store.ready = False
        self.assertIsNone(
            self.reconcile(review_id)
        )
        self.setUp()
        self.assertIsNone(self.reconcile("b" * 64))
        for review in ("short", None, 42):
            with self.subTest(review=review):
                self.assertIsNone(
                    self.reconcile(review)
                )
        with self.assertRaises(Denied):
            self.gateway.owner_role_assignment_reconcile(
                "other@example.test", "b" * 64
            )

    # -- shared helpers ---------------------------------------------------
    def assert_applied_evidence(self, evidence, review_id):
        from clinic_ui.endpoints import owner_staff

        receipt = self.receipt(review_id)
        additions = ["CLINICAL_MASTER_MAINTAINER"]
        self.assertTrue(owner_staff._assignment_evidence_matches(
            evidence, status="applied", review_id=review_id,
            target_id=self.target,
            additions=additions,
            receipt=receipt, catalog=receipt["catalog"],
        ), evidence)
        self.assertEqual(receipt["requestedAdditions"], additions)
        self.assertEqual(evidence["requestedAdditions"], additions)
        self.assertEqual(evidence["version"], "v2")


    def outcome(self, review_id):
        return {
            "reviewId": review_id,
            "userId": self.target,
            "requestedAdditions": ["CLINICAL_MASTER_MAINTAINER"],
            "beforeRoles": ["Clinic Admin"],
            "afterRoles": ["Clinic Admin", "Clinic Clinical Master Maintainer"],
            "added": ["Clinic Clinical Master Maintainer"],
            "removed": [],
            "beforeProfile": {"role_profile_name": None,
                              "role_profiles": []},
            "afterProfile": {"role_profile_name": None,
                             "role_profiles": []},
            "version": "v2",
        }


class GatewayCompositionTests(unittest.TestCase):
    def test_selector_uses_dedicated_cashier_not_another_workspace_or_accounts_user(self):
        from clinic_ui.runtime.frappe_gateway import Gateway

        gateway = Gateway()
        mapping = {"CAS": ["Accounts User", "Clinic Cashier"]}
        settings = {
            "clinic_ui_production_role_map": mapping,
            "clinic_ui_owner_assignable_roles": {"CAS": ["Clinic Cashier"]},
        }
        gateway.setting = settings.get
        keys = {"CAS_CUSTOMER_SELECTOR"}
        self.assertTrue(gateway._owner_assignment_target_mapped(keys, mapping))
        self.assertFalse(gateway._owner_assignment_target_mapped(
            keys | {"CAS_ITEM_READER"}, mapping | {"PHA": ["Clinic Cashier Item Reader"]}
        ))
        for invalid in ({"CAS": ["Accounts User"]}, mapping | {"REC": ["Clinic Cashier"]},
                        mapping | {"PHA": ["Clinic Cashier Customer Selector"]}):
            self.assertFalse(gateway._owner_assignment_target_mapped(keys, invalid))

    def test_medication_catalog_mapping_requires_exact_physician_and_pharmacy_lanes(self):
        from clinic_ui.runtime.frappe_gateway import Gateway

        def gateway(production, assignable):
            instance = Gateway()
            values = {
                "clinic_ui_production_role_map": production,
                "clinic_ui_owner_assignable_roles": assignable,
            }
            instance.setting = values.get
            return instance

        doctor_keys = set(assignment.DOCTOR_MEDICATION_SUPPLEMENT_KEYS)
        pharmacy_keys = set(assignment.PHARMACY_MEDICATION_SUPPLEMENT_KEYS)
        doctor_map = {"DOC": ["Physician"]}
        pharmacy_map = {"PHA": ["Stock Manager"]}
        production = doctor_map | pharmacy_map
        assignable = dict(pharmacy_map)
        self.assertTrue(gateway(production, assignable)._owner_assignment_target_mapped(
            doctor_keys, {"DOC": ["Physician"]},
        ))
        self.assertTrue(gateway(production, assignable)._owner_assignment_target_mapped(
            pharmacy_keys, {"PHA": ["Stock Manager"]},
        ))
        for production, assignable in (
            (pharmacy_map, dict(pharmacy_map)),
            ({"DOC": ["Physician", "Nurse"], **pharmacy_map}, dict(pharmacy_map)),
            ({"DOC": ["physician"], **pharmacy_map}, dict(pharmacy_map)),
            ({"DOC": ["Physician"], "REC": ["Clinic Doctor Medication Reader"], **pharmacy_map},
             dict(pharmacy_map)),
            ({"DOC": ["Physician"], "PHA": ["Clinic Doctor Item Reader"]}, dict(pharmacy_map)),
            ({"DOC": ["Physician"], **pharmacy_map},
             {"PHA": ["Stock Manager"], "DOC": ["Physician"]}),
            ({"DOC": ["Physician"], **pharmacy_map}, {"PHA": ["Stock Manager"], "DOC": []}),
        ):
            with self.subTest(doctor=True, production=production, assignable=assignable):
                self.assertFalse(gateway(production, assignable)._owner_assignment_target_mapped(
                    doctor_keys, {"DOC": ["Physician"]},
                ))
        for production, assignable in (
            (doctor_map, dict(pharmacy_map)),
            (doctor_map, {"PHA": ["Stock Manager"], "DOC": ["Physician"]}),
            ({"PHA": ["Pharmacist"], **doctor_map}, dict(pharmacy_map)),
            ({"PHA": ["Stock Manager", "Clinic Pharmacy Medication Creator"], **doctor_map},
             dict(pharmacy_map)),
            ({"PHA": ["Stock Manager"], "DOC": ["Clinic Doctor Item Reader"]}, dict(pharmacy_map)),
            (production, {"PHA": ["Stock Manager", "Clinic Pharmacy Purchasing"]}),
            (production, {"PHA": ["Stock Manager"], "DOC": ["Clinic Pharmacy Medication Creator"]}),
        ):
            with self.subTest(doctor=False, production=production, assignable=assignable):
                self.assertFalse(gateway(production, assignable)._owner_assignment_target_mapped(
                    pharmacy_keys, {"PHA": ["Stock Manager"]},
                ))

    def test_store_and_directory_require_positive_site_policy_attestation(self):
        from unittest.mock import patch

        gateway = AssignmentGateway()
        for value in (False, None, "enabled", True):
            with (
                self.subTest(value=value),
                patch.object(gateway, "_assignment_site_policy_ready", return_value=value, create=True),
                patch("clinic_ui.runtime.owner_assignment_gateway.eligible_role", return_value=True),
            ):
                self.assertEqual(
                    gateway.owner_assignment_catalog_ready(),
                    value is True,
                )
                self.assertEqual(
                    OwnerAssignmentGatewayMixin._assignment_ready(gateway) is not None,
                    value is True,
                )

    def test_default_store_requires_the_request_connection(self):
        gateway = AssignmentGateway()
        self.assertIsInstance(
            OwnerAssignmentGatewayMixin._assignment_store(gateway),
            writer.RoleAssignmentReviewStore,
        )
        gateway.frappe.db._conn = None
        gateway._assignment_store = (
            lambda: OwnerAssignmentGatewayMixin._assignment_store(gateway)
        )
        self.assertIsNone(gateway._assignment_store())

    def test_the_gateway_composes_the_private_mixin_and_exposes_no_route(self):
        import importlib
        import sys
        import types
        from unittest.mock import patch

        from clinic_ui.runtime import frappe_gateway, owner_assignment_gateway
        from clinic_ui.endpoints import owner_staff as endpoint
        mixin = owner_assignment_gateway.OwnerAssignmentGatewayMixin
        self.assertTrue(issubclass(frappe_gateway.Gateway, mixin))
        for name in (
            "owner_role_assignment_receipt_issue",
            "owner_role_assignment_receipt_read",
            "owner_role_assignment_additive_save",
            "owner_role_assignment_reconcile",
        ):
            self.assertTrue(hasattr(frappe_gateway.Gateway, name), name)
            self.assertFalse(hasattr(endpoint, name), name)
        frappe = types.ModuleType("frappe")
        frappe.whitelist = lambda **options: (lambda function: function)
        patients = types.ModuleType("clinic_ui.api.patients")
        patients._body = lambda form: {}
        patients._csrf_token = lambda form: None
        with patch.dict(sys.modules, {
            "frappe": frappe,
            "clinic_ui.api.patients": patients,
        }):
            sys.modules.pop("clinic_ui.api.owner_staff", None)
            api = importlib.import_module("clinic_ui.api.owner_staff")
        self.addCleanup(sys.modules.pop, "clinic_ui.api.owner_staff", None)
        for name in (
            "owner_role_assignment_receipt_issue",
            "owner_role_assignment_receipt_read",
            "owner_role_assignment_additive_save",
            "owner_role_assignment_reconcile",
        ):
            self.assertFalse(hasattr(api, name), name)

    def test_composed_production_facade_is_unreachable_even_with_ready_fake_store(self):
        from unittest.mock import patch

        offline = AssignmentGateway()
        self.assertTrue(offline.store.schema_ready())
        offline.frappe.db.pending_work.append("unrelated preexisting write")
        with patch.object(
            AssignmentGateway,
            "_assignment_ready",
            OwnerAssignmentGatewayMixin._assignment_ready,
        ):
            # Exercise production's fail-closed readiness implementation,
            # not the explicit test-only store readiness override.
            self.assertIsNone(offline._assignment_ready())
            offline.frappe.local.request.method = "POST"
            offline.frappe.local.request.path = (
                "/api/method/clinic_ui.api.owner_staff.role_assignment_options"
            )
            offline.frappe.local.form_dict.cmd = (
                "clinic_ui.api.owner_staff.role_assignment_options"
            )
            self.assertIsNone(offline.owner_role_assignment_receipt_issue(
                "owner@example.test", "staff@example.test", "v1", dict(CATALOG),
                ["Clinic Admin"], None, csrf="csrf",
            ))
            offline.frappe.local.request.path = (
                "/api/method/clinic_ui.api.owner_staff.confirm_role_assignment"
            )
            offline.frappe.local.form_dict.cmd = (
                "clinic_ui.api.owner_staff.confirm_role_assignment"
            )
            self.assertEqual(
                offline.owner_role_assignment_additive_save(
                    "owner@example.test", "a" * 64, "staff@example.test", "v1",
                    ["CLINICAL_MASTER_MAINTAINER"], None, csrf="csrf",
                ),
                (503, {"code": "UNAVAILABLE"}),
            )
        self.assertEqual(offline.commits, 0)
        self.assertEqual(offline.rollbacks, 0)
        self.assertEqual(offline.frappe.db.pending_work,
                         ["unrelated preexisting write"])
        self.assertEqual(offline.doc.save_calls, [])
        self.assertEqual(offline.target_calls, [])

    def test_native_user_save_is_confined_to_the_runtime_adapter(self):
        from clinic_ui.runtime.frappe_gateway import Gateway

        class CheckedUser:
            doctype = "User"

            def __init__(self):
                self.roles = []
                self.saved = 0

            def append(self, fieldname, value):
                self.roles.append(SimpleNamespace(**value))

            def save(self, *args, **kwargs):
                self.saved += 1

        user = CheckedUser()
        gateway = Gateway.__new__(Gateway)
        gateway.owner_assignment_save_user_roles(
            user, ["Clinic Reception Patient Reader"],
        )
        self.assertEqual(
            [row.role for row in user.roles],
            ["Clinic Reception Patient Reader"],
        )
        self.assertEqual(user.saved, 1)


if __name__ == "__main__":
    unittest.main()

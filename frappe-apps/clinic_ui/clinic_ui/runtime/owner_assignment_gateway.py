"""Private gateway capabilities for the Owner clinic role-assignment endpoint.

Consumed only through ``Gateway`` composition by
``clinic_ui.endpoints.owner_staff``. Nothing here advertises a capability,
installs DDL, or touches a site unless the endpoint has already
passed its enrolled-production gate; every method rechecks current staff
authority, the site-bound catalog and the reviewed receipt table.

The confirmation path locks the native target, rechecks authority, version,
catalog and both profile representations, consumes the receipt exactly once,
performs the additive native ``User.save()`` without ``ignore_permissions``,
verifies the exact readback, finalizes the receipt in the same transaction and
only then commits. Any failure after mutation rolls back both. A duplicate
grant never invokes native hooks. An uncertain commit is reconciled read-only
from the receipt's exact stored request binding.

Native Frappe proof is still outstanding (``user.py:238-247, 275-290,
433-459, 777-781`` profile/user-type/disabled-role rewrites and
``document.py:1690-1721`` post-save effects); these capabilities refuse what
they cannot prove rather than claiming it.
"""

from datetime import datetime, timedelta
from uuid import uuid4

from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.core.policy import SUPPORTED_ROLE_CODES
from clinic_ui.endpoints import production_read
from clinic_ui.runtime.staff_access import eligible_role
from clinic_ui.runtime.owner_assignment_writer import (
    CLOSED,
    PENDING,
    REVIEW_ID_RE,
    RoleAssignmentRequest,
    RoleAssignmentReviewStore,
    RoleAssignmentReviewUnavailable,
)


REVIEW_LIFETIME = timedelta(minutes=10)


class OwnerAssignmentGatewayMixin:
    """Gateway methods behind the private assignment capability contract."""

    # -- resolution ------------------------------------------------------

    def _assignment_selection(self):
        return production_read.authorize_if_selected(
            self, SUPPORTED_ROLE_CODES, strict_selection=True,
        )

    def _assignment_capability(self, actor, *, write=False, csrf=None):
        """Current browser/staff authority and the separate live site catalog.

        Raises the framework denial for any identity or authority failure.
        Returns ``None`` only when the reviewed catalog itself is unusable,
        which the callers surface as unavailable or stale instead of a denial.
        """
        if not isinstance(actor, str) or actor != self.frappe.session.user:
            self.deny()
        selected = self._assignment_selection()
        if selected is None:
            self.deny()
        settings, view, workspace = selected
        if (
            view.user != actor
            or (write and not self.csrf_token_valid(csrf))
        ):
            self.deny()
        company = self.owner_assignment_actor_authorized(view)
        if not company:
            self.deny()
        catalog = self.owner_assignment_role_choices()
        if not isinstance(catalog, dict):
            return None
        return settings.as_role_map(), catalog, (view.user, view.sid, workspace, company)

    def _assignment_store(self):
        try:
            connection = getattr(self.frappe.db, "_conn", None)
        except Exception:
            return None
        if connection is None:
            return None
        return RoleAssignmentReviewStore(connection)

    def _assignment_rpc_context(self, method, command):
        try:
            local = self.frappe.local
            request = local.request
            return (
                request.method == method
                and local.form_dict.cmd == command
                and request.path == f"/api/method/{command}"
            )
        except Exception:
            return False

    def _assignment_site_policy_ready(self):
        """Verify the installed release and schema on this request's connection."""
        try:
            from clinic_ui.runtime.owner_assignment_site_policy import attest_site_policy

            self.refresh_site_config()
            return attest_site_policy(
                self.frappe, self.site, self._configuration(), self.frappe.db._conn
            ) is True
        except Exception:
            return False

    def _assignment_ready(self):
        if self._assignment_site_policy_ready() is not True:
            return None
        return self._assignment_store()

    def _assignment_user_automation_safe(self):
        try:
            from clinic_ui.runtime.owner_assignment_automation import configured_user_automation_safe

            return configured_user_automation_safe(self.frappe, self.frappe.db._conn) is True
        except Exception:
            return False

    def _assignment_directory_request(self):
        """Recognize only the read-only Owner staff directory RPC."""
        return self._assignment_rpc_context(
            "GET", "clinic_ui.api.owner_staff.list_staff",
        )

    def owner_assignment_catalog_ready(self, catalog=None):
        """Prove target-independent reviewed deployment/catalog readiness."""
        return (
            self.owner_assignment_catalog_deployment_ready(catalog)
            and self._assignment_user_automation_safe() is True
        )

    def owner_assignment_catalog_deployment_ready(self, catalog=None):
        """Attest the complete reviewed catalog and deployment, without automation."""
        if catalog is None:
            catalog = self.owner_assignment_role_choices()
        if not isinstance(catalog, dict):
            return False
        legacy_keys = assignment.OWNER_ASSIGNMENT_VERIFIED_KEYS
        keys = frozenset(catalog)
        if keys not in (legacy_keys, legacy_keys | {"REC_PATIENT_CREATOR"}):
            return False
        approved = {
            key: (assignment.REVIEWED_CATALOG[key]["role"],)
            for key in keys
        }
        return (
            all(isinstance(roles, (list, tuple)) and tuple(roles) == approved[key]
                for key, roles in catalog.items())
            and self._assignment_site_policy_ready() is True
            and all(eligible_role(role) for bundle in approved.values() for role in bundle)
        )

    def owner_role_assignment_directory_capable(self, actor, workspace, role_map):
        """Read-only readiness on the exact directory RPC, never target authority."""
        try:
            if not self._assignment_directory_request():
                return False
            capability = self._assignment_capability(actor)
            if capability is None:
                return False
            live_role_map, catalog, selection = capability
            return (
                selection[2] == workspace
                and isinstance(role_map, dict)
                and {code: tuple(roles) for code, roles in role_map.items()} == live_role_map
                and self.owner_assignment_catalog_ready(catalog)
            )
        except Exception:
            return False

    def _assignment_now(self):
        return datetime.utcnow()

    # -- wire views ------------------------------------------------------

    @staticmethod
    def _assignment_profile_name(profile):
        return profile["role_profile_name"]

    def _assignment_receipt(self, review):
        return {
            "reviewId": review.review_id,
            "state": review.state,
            "actor": review.actor,
            "userId": review.target_user,
            "version": review.target_version,
            "catalog": dict(review.catalog),
            "roles": list(review.roles),
            "allowedKeys": list(review.allowed_keys),
            "profile": self._assignment_profile_name(review.profile),
            # A pending preview is inert. Once claimed, expose the exact
            # ordered delta persisted with the digest for reconciliation.
            "requestedAdditions": list(review.requested_additions),
        }

    @staticmethod
    def _assignment_evidence(outcome):
        """Map the stored exact outcome to the endpoint's evidence shape."""
        value = outcome.as_result() if hasattr(outcome, "as_result") else outcome
        return {
            "status": "applied",
            "reviewId": value["reviewId"],
            "userId": value["userId"],
            "requestedAdditions": list(value["requestedAdditions"]),
            "beforeRoles": list(value["beforeRoles"]),
            "afterRoles": list(value["afterRoles"]),
            "added": list(value["added"]),
            "removed": list(value["removed"]),
            "beforeProfile": value["beforeProfile"]["role_profile_name"],
            "afterProfile": value["afterProfile"]["role_profile_name"],
            "version": value["version"],
        }

    def _assignment_requested(self, receipt, actor, review):
        """A write only proceeds for a receipt bound to this exact review."""
        if not isinstance(receipt, dict):
            return False
        snapshot = receipt.get("catalog")
        requested = receipt.get("allowedKeys")
        return (
            receipt.get("actor") == actor
            and receipt.get("userId") == review.target_user
            and receipt.get("version") == review.target_version
            and isinstance(snapshot, dict)
            and dict(review.catalog) == snapshot
            and isinstance(receipt.get("roles"), (list, tuple))
            and set(receipt["roles"]) == set(review.roles)
            and isinstance(requested, (list, tuple, set, frozenset))
            and all(isinstance(key, str) for key in requested)
            and frozenset(requested) == frozenset(review.allowed_keys)
            and receipt.get("profile")
            == self._assignment_profile_name(review.profile)
        )

    @staticmethod
    def _assignment_outcome(review, additions, native, before, version):
        profile = {
            "role_profile_name": review.profile["role_profile_name"],
            "role_profiles": list(review.profile["role_profiles"]),
        }
        return {
            "reviewId": review.review_id,
            "userId": review.target_user,
            "requestedAdditions": list(additions),
            "beforeRoles": list(review.roles),
            "afterRoles": sorted(before | native),
            "added": sorted(native - before),
            "removed": [],
            "beforeProfile": dict(profile),
            "afterProfile": dict(profile),
            "version": version,
        }

    # -- capabilities ----------------------------------------------------

    def owner_role_assignment_receipt_issue(self, actor, target, version,
                                            catalog, roles, profile, *, csrf):
        """Issue one durable, expiring, actor-bound review or return None."""
        if not self._assignment_rpc_context(
            "POST", "clinic_ui.api.owner_staff.role_assignment_options",
        ):
            self.deny()
        capability = self._assignment_capability(actor, write=True, csrf=csrf)
        if capability is None:
            return None
        role_map, live_catalog, selection = capability
        if (
            not isinstance(catalog, dict) or dict(catalog) != live_catalog
            or not isinstance(roles, (list, tuple)) or not roles
            or any(not isinstance(role, str) or not role for role in roles)
            or len(set(roles)) != len(roles)
        ):
            return None
        if profile is not None and not isinstance(profile, str):
            self.deny()
        connection = getattr(self.frappe.db, "_conn", None)
        store = self._assignment_ready()
        if store is None or connection is None or self.frappe.db._conn is not connection:
            return None
        if not self.owner_assignment_receipt_actor_current(connection, actor, selection[3]):
            self.deny()
        try:
            doc, current = self.owner_assignment_target(target, actor, role_map, lock=True)
        except Exception as exc:
            if self.is_native_permission_denial(exc):
                raise
            self.deny()
        if (
            doc.name != target
            or str(doc.modified) != version
            or set(current) != set(roles)
        ):
            return None
        allowed_keys = assignment.assignment_allowed_keys(current, live_catalog)
        if not allowed_keys:
            return None
        catalog_roles = {role for bundle in live_catalog.values() for role in bundle}
        proposed_roles = {role for key in allowed_keys for role in live_catalog[key]}
        native_profile = getattr(doc, "role_profile_name", None) or None
        if (
            native_profile != (profile or None)
            or list(getattr(doc, "role_profiles", None) or ())
            or not self.owner_assignment_receipt_roles_current(
                connection, actor, set(current) | catalog_roles,
            )
            or not self.owner_assignment_proposal_allowed(doc, actor, proposed_roles, lock=True)
        ):
            self.deny()
        if (
            self._assignment_capability(actor, write=True, csrf=csrf) != capability
            or self.frappe.db._conn is not connection
        ):
            self.deny()
        now = self._assignment_now()
        review = store.issue_review(
            site=self.site,
            actor=actor,
            target_user=doc.name,
            target_version=version,
            catalog=live_catalog,
            roles=list(current),
            profile={"role_profile_name": native_profile,
                     "role_profiles": ()},
            allowed_keys=tuple(sorted(allowed_keys)),
            created_at=now,
            expires_at=now + REVIEW_LIFETIME,
        )
        if (
            self.frappe.db._conn is not connection
            or (self.frappe.session.user, self.frappe.session.sid) != selection[:2]
        ):
            raise RuntimeError("assignment receipt session changed")
        return review.review_id

    def owner_role_assignment_receipt_read(self, actor, review_id):
        """Read only the exact actor-bound receipt; unavailable raises."""
        capability = self._assignment_capability(actor)
        if capability is None:
            return None
        store = self._assignment_ready()
        if store is None:
            raise RoleAssignmentReviewUnavailable(
                "role assignment review store unavailable"
            )
        try:
            review = store.read_review(
                site=self.site, actor=actor, review_id=review_id
            )
            if review is None:
                return None
            self.owner_assignment_target(review.target_user, actor, capability[0])
            if self._assignment_capability(actor) != capability:
                return None
        except Exception:
            return None
        return self._assignment_receipt(review)

    def _assignment_confirmation_unavailable(self, stage):
        try:
            # Explicit module and no context filter: never include form data.
            self.frappe.logger(
                "clinic_ui_owner_assignment", with_more_info=False, allow_site=False,
            ).error("stage=%s correlation=%s", stage, uuid4().hex)
        except Exception:
            pass
        return (503, {"code": "UNAVAILABLE"})

    def owner_role_assignment_additive_save(self, actor, review_id, target,
                                            version, additions, receipt, *, csrf):
        """Confirm one exact review through the native additive lifecycle."""
        if not self._assignment_rpc_context(
            "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
        ):
            self.deny()
        capability = self._assignment_capability(actor, write=True, csrf=csrf)
        if capability is None:
            return self._assignment_confirmation_unavailable("confirm.capability_unavailable")
        role_map, live_catalog, selection = capability
        _, sid, _, company = selection
        requested = (
            list(additions) if isinstance(additions, (list, tuple)) else None
        )
        if (
            not requested
            or any(
                not isinstance(key, str) or key not in live_catalog
                for key in requested
            )
            or len(set(requested)) != len(requested)
        ):
            return (422, {"code": "VALIDATION"})
        connection = getattr(self.frappe.db, "_conn", None)
        store = self._assignment_ready()
        if store is None or connection is None or self.frappe.db._conn is not connection:
            return self._assignment_confirmation_unavailable("confirm.store_unavailable")
        try:
            review = store.lock_review(
                site=self.site, actor=actor, review_id=review_id
            )
        except Exception:
            return (409, {"code": "WRITE_UNCERTAIN"})
        if (
            review is None
            or review.state != PENDING
            or review.target_user != target
            or review.target_version != version
            or review.catalog != live_catalog
            or not set(requested).issubset(review.allowed_keys)
            or not self._assignment_requested(receipt, actor, review)
        ):
            return (409, {"code": "STALE_REVIEW"})
        try:
            self.frappe.db.savepoint("clinic_staff_assignment")
            database_facts = self.owner_assignment_lock_database_facts(
                actor=actor,
                target=target,
                target_version=version,
                site_catalog=self.setting("clinic_ui_owner_role_assignment_catalog"),
                company=company,
            )
        except Exception:
            return self._assignment_confirmation_unavailable("confirm.database_facts_error")
        if not isinstance(database_facts, dict):
            return self._assignment_confirmation_unavailable("confirm.database_facts_shape")
        if not database_facts.get("database_facts_match"):
            return (409, {"code": "STALE_REVIEW"})
        if self._assignment_ready() is None or self.frappe.db._conn is not connection:
            return self._assignment_confirmation_unavailable("confirm.deployment_drift")
        # This is intentionally distinct from native ACL checks below. The
        # current Frappe permission caches/policy sources are not all
        # transaction-attested, so DB facts alone may never authorize a save.
        if not self.owner_assignment_native_policy_attested(
            database_facts, actor=actor, target=target
        ):
            return self._assignment_confirmation_unavailable("confirm.native_policy_denied")
        if self._assignment_capability(actor, write=True, csrf=csrf) != capability:
            return (409, {"code": "STALE_REVIEW"})
        try:
            doc, before = self.owner_assignment_target(
                target, actor, role_map, lock=True
            )
        except Exception as exc:
            if self.is_native_permission_denial(exc):
                raise
            return (409, {"code": "STALE_REVIEW"})
        before_roles = set(before)
        allowed_keys = assignment.assignment_allowed_keys(before, live_catalog)
        profile_name = self._assignment_profile_name(review.profile)
        if (
            doc.name != target
            or str(doc.modified) != version
            or before_roles != set(review.roles)
            or frozenset(review.allowed_keys) != allowed_keys
            or not frozenset(requested) <= allowed_keys
            or list(getattr(doc, "role_profiles", None) or ())
            or (getattr(doc, "role_profile_name", None) or None) != profile_name
            or review.profile["role_profiles"]
            or doc.enabled != 1
            or doc.user_type != "System User"
        ):
            return (409, {"code": "STALE_REVIEW"})
        native = {role for key in requested for role in live_catalog[key]}
        added = native - before_roles
        if added and not self._assignment_user_automation_safe():
            return self._assignment_confirmation_unavailable("confirm.user_automation_unavailable")
        other_fields = self._staff_role_other_fields(doc)
        if (
            not self.owner_assignment_proposal_allowed(doc, actor, native, lock=True)
            or self.frappe.db._conn is not connection
            or (self.frappe.session.user, self.frappe.session.sid) != (actor, sid)
        ):
            return (409, {"code": "STALE_REVIEW"})
        request = RoleAssignmentRequest(
            site=review.site, actor=actor, review_id=review.review_id,
            target_user=target, target_version=version,
            catalog_digest=review.catalog_digest,
            additions=tuple(requested),
        )
        self.frappe.db.sql("RELEASE SAVEPOINT clinic_staff_assignment")
        self.frappe.db.savepoint("clinic_staff_assignment")
        if self.frappe.db._conn is not connection:
            return (409, {"code": "STALE_REVIEW"})
        now = self._assignment_now()
        if not store.claim(review, request, now=now):
            return (409, {"code": "STALE_REVIEW"})
        if (
            self.frappe.db._conn is not connection
            or (self.frappe.session.user, self.frappe.session.sid) != (actor, sid)
        ):
            raise RuntimeError("assignment writer session changed")
        self.frappe.db.sql("RELEASE SAVEPOINT clinic_staff_assignment")
        self.frappe.db.savepoint("clinic_staff_assignment")
        if (
            self.frappe.db._conn is not connection
            or (self.frappe.session.user, self.frappe.session.sid) != (actor, sid)
        ):
            raise RuntimeError("assignment writer connection changed")
        if not added:
            # Duplicate grant: nothing to save, so no native hook may run.
            outcome = self._assignment_outcome(
                review, requested, native, before_roles, version
            )
            if not store.finalize_applied(
                review, request, outcome, now=self._assignment_now()
            ):
                raise RuntimeError("assignment receipt finalization failed")
            self.frappe.db.sql("RELEASE SAVEPOINT clinic_staff_assignment")
            if (
                self.frappe.db._conn is not connection
                or (self.frappe.session.user, self.frappe.session.sid) != (actor, sid)
            ):
                raise RuntimeError("assignment writer session changed")
            return self._assignment_evidence(outcome)
        self.owner_assignment_save_user_roles(doc, sorted(added))
        after_doc = self.frappe.get_doc("User", target)
        after_roles = {row.role for row in after_doc.roles}
        after_version = str(after_doc.modified)
        expected = before_roles | native
        if (
            after_doc.name != target
            or after_roles != expected
            or len(after_doc.roles) != len(expected)
            or list(getattr(after_doc, "role_profiles", None) or ())
            or (getattr(after_doc, "role_profile_name", None) or None)
            != profile_name
            or after_doc.enabled != 1
            or after_doc.user_type != "System User"
            or after_version == version
            or after_doc.modified_by != actor
            or self._staff_role_other_fields(after_doc) != other_fields
            or not self._staff_role_proposal_allowed(after_doc, actor)
            or self.frappe.db._conn is not connection
            or (self.frappe.session.user, self.frappe.session.sid) != (actor, sid)
        ):
            raise RuntimeError("native User save readback was not exact")
        outcome = self._assignment_outcome(
            review, requested, native, before_roles, after_version
        )
        self.frappe.db.sql("RELEASE SAVEPOINT clinic_staff_assignment")
        self.frappe.db.savepoint("clinic_staff_assignment")
        if (
            self.frappe.db._conn is not connection
            or (self.frappe.session.user, self.frappe.session.sid) != (actor, sid)
        ):
            raise RuntimeError("assignment writer session changed")
        if not store.finalize_applied(
            review, request, outcome, now=self._assignment_now()
        ):
            raise RuntimeError("assignment receipt finalization failed")
        self.frappe.db.sql("RELEASE SAVEPOINT clinic_staff_assignment")
        if (
            self.frappe.db._conn is not connection
            or (self.frappe.session.user, self.frappe.session.sid) != (actor, sid)
        ):
            raise RuntimeError("assignment writer session changed")
        return self._assignment_evidence(outcome)

    def owner_role_assignment_reconcile(self, actor, review_id):
        """Read the exact consumed outcome again without replaying anything."""
        if not self._assignment_rpc_context(
            "GET", "clinic_ui.api.owner_staff.reconcile_role_assignment",
        ):
            self.deny()
        capability = self._assignment_capability(actor)
        if capability is None:
            return None
        if (
            not isinstance(review_id, str)
            or REVIEW_ID_RE.fullmatch(review_id) is None
        ):
            return None
        store = self._assignment_ready()
        if store is None:
            return None
        try:
            review = store.read_review(site=self.site, actor=actor, review_id=review_id)
            if review is None:
                return None
            self.owner_assignment_target(review.target_user, actor, capability[0])
            if self._assignment_capability(actor) != capability:
                return None
            progress = store.read_outcome(
                site=self.site, actor=actor, review_id=review_id
            )
        except Exception:
            return None
        # ``pending`` is deliberately reported as unknown: the endpoint only
        # accepts evidence for a receipt that already carries its consumed
        # ordered additions, which a pending review cannot prove.
        if progress is None or progress.outcome is None:
            if progress is not None and progress.state == CLOSED:
                return {
                    "status": "closed",
                    "reviewId": review_id,
                    "proof": "closed",
                }
            return {"status": "unknown", "reviewId": review_id}
        return self._assignment_evidence(progress.outcome)

    def owner_role_assignment_close_unused(self, actor, review_id, *, csrf):
        """Explicitly close one actor-bound, expired pending review only."""
        if not self._assignment_rpc_context(
            "POST", "clinic_ui.api.owner_staff.close_unused_role_assignment",
        ):
            self.deny()
        capability = self._assignment_capability(actor, write=True, csrf=csrf)
        if capability is None:
            return None
        connection = getattr(self.frappe.db, "_conn", None)
        store = self._assignment_ready()
        if store is None:
            return None
        try:
            review = store.lock_review(site=self.site, actor=actor, review_id=review_id)
            if review is None:
                return None
            if (
                connection is None or self.frappe.db._conn is not connection
                or not self.owner_assignment_receipt_actor_current(connection, actor, capability[2][3])
            ):
                return None
            _, current = self.owner_assignment_target(review.target_user, actor, capability[0], lock=True)
            catalog_roles = {role for bundle in capability[1].values() for role in bundle}
            if (
                not self.owner_assignment_receipt_roles_current(connection, actor, set(current) | catalog_roles)
                or self._assignment_capability(actor, write=True, csrf=csrf) != capability
                or connection is None or self.frappe.db._conn is not connection
            ):
                return None
        except Exception:
            return None
        try:
            review = store.close_unused_review(
                site=self.site, actor=actor, review_id=review_id,
            )
            if (
                self.frappe.db._conn is not connection
                or (self.frappe.session.user, self.frappe.session.sid) != capability[2][:2]
            ):
                raise RuntimeError("assignment receipt session changed")
        except Exception as exc:
            # A failure may follow the receipt UPDATE. Force request rollback.
            from clinic_ui.endpoints.owner_staff import RoleAssignmentWriteUncertain

            raise RoleAssignmentWriteUncertain() from exc
        if review is not None and review.state == CLOSED:
            return {
                "status": "closed",
                "reviewId": review_id,
                "proof": "closed",
            }
        return None

"""Private gateway capabilities for the Owner clinic role-assignment endpoint.

Consumed only through ``Gateway`` composition by
``clinic_ui.endpoints.owner_staff``. Nothing here advertises a capability,
installs DDL, or touches a site unless the endpoint has already
passed its enrolled-production gate; every method rechecks the named Owner,
the pinned MGR lane, the site-bound catalog and the reviewed receipt table.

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

from clinic_ui.core import config
from clinic_ui.core import owner_clinic_role_assignment as assignment
from clinic_ui.runtime.owner_assignment_writer import (
    CLOSED,
    PENDING,
    REVIEW_ID_RE,
    RoleAssignmentRequest,
    RoleAssignmentReviewStore,
    RoleAssignmentReviewUnavailable,
)


REVIEW_LIFETIME = timedelta(minutes=10)
# The single enrolled Owner staff lane; anything else is a denial.
OWNER_WORKSPACE = "MGR"


class OwnerAssignmentGatewayMixin:
    """Gateway methods behind the private assignment capability contract."""

    # -- resolution ------------------------------------------------------

    def _assignment_role_map(self):
        """Rebuild the production role map exactly as the endpoint sees it."""
        try:
            parsed = config._role_map(
                self.setting("clinic_ui_production_role_map")
            )
        except Exception:
            return None
        if not isinstance(parsed, tuple):
            return None
        return {code: tuple(names) for code, names in parsed}

    def _assignment_capability(self, actor):
        """Named Owner authority and the live site catalog.

        Raises the framework denial for any identity or authority failure.
        Returns ``None`` only when the reviewed catalog itself is unusable,
        which the callers surface as unavailable or stale instead of a denial.
        """
        if not isinstance(actor, str) or actor != self.frappe.session.user:
            self.deny()
        if (
            self.setting("clinic_ui_owner_role_assignment_enabled") is not True
            or not assignment.site_owner_identity_matches(
                actor,
                self.setting("clinic_ui_owner_role_assignment_owner_user"),
                self.site,
                self.setting("clinic_ui_owner_role_assignment_site"),
            )
        ):
            self.deny()
        role_map = self._assignment_role_map()
        if role_map is None or not self.owner_assignment_actor_authorized(
            actor, OWNER_WORKSPACE, role_map
        ):
            self.deny()
        catalog = self.owner_assignment_role_choices()
        if not isinstance(catalog, dict):
            return None
        return role_map, catalog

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

    def _assignment_directory_ready(self):
        """Prove readiness independent of a target or write transaction."""
        return self._assignment_site_policy_ready() is True

    def owner_role_assignment_directory_capable(self, actor, workspace, role_map):
        """Return read-only directory readiness, never a write authorization.

        Deliberately does not issue a review or inspect a target. Current
        runtime readiness is fail-closed because DDL alone cannot attest
        triggers, native User/Employee/portal hooks, or serialized fresh
        authorization/catalog state.
        """
        try:
            if (
                not self._assignment_directory_request()
                or not isinstance(actor, str)
                or actor != self.frappe.session.user
                or workspace != OWNER_WORKSPACE
                or not assignment.site_owner_identity_matches(
                    actor,
                    self.setting("clinic_ui_owner_role_assignment_owner_user"),
                    self.site,
                    self.setting("clinic_ui_owner_role_assignment_site"),
                )
                or self.setting("clinic_ui_owner_role_assignment_enabled") is not True
                or not isinstance(role_map, dict)
            ):
                return False

            live_role_map = self._assignment_role_map()
            normalized_map = {
                code: tuple(names)
                for code, names in role_map.items()
                if isinstance(code, str) and isinstance(names, (list, tuple))
            }
            if live_role_map is None or normalized_map != live_role_map:
                return False
            if not self.owner_assignment_actor_authorized(
                actor, OWNER_WORKSPACE, live_role_map
            ):
                return False

            catalog = self.owner_assignment_role_choices()
            if not isinstance(catalog, dict) or not catalog:
                return False
            approved = {
                key: (assignment.REVIEWED_CATALOG[key]["role"],)
                for key in assignment.OWNER_ASSIGNMENT_VERIFIED_KEYS
            }
            if (
                not set(catalog).issubset(approved)
                or any(
                    not isinstance(roles, (list, tuple))
                    or tuple(roles) != approved[key]
                    for key, roles in catalog.items()
                )
            ):
                return False

            return self._assignment_directory_ready() is True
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
            and set(requested) == set(review.allowed_keys)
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
                                            catalog, roles, profile):
        """Issue one durable, expiring, actor-bound review or return None."""
        if not self._assignment_rpc_context(
            "POST", "clinic_ui.api.owner_staff.role_assignment_options",
        ):
            self.deny()
        capability = self._assignment_capability(actor)
        if capability is None:
            return None
        role_map, live_catalog = capability
        if (
            not isinstance(catalog, dict) or dict(catalog) != live_catalog
            or not isinstance(roles, (list, tuple)) or not roles
            or len(set(roles)) != len(roles)
            or any(not isinstance(role, str) or not role for role in roles)
        ):
            return None
        if profile is not None and not isinstance(profile, str):
            self.deny()
        store = self._assignment_ready()
        if store is None:
            return None
        try:
            doc, current = self.owner_assignment_target(target, actor, role_map)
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
        native_profile = getattr(doc, "role_profile_name", None) or None
        if (
            native_profile != (profile or None)
            or list(getattr(doc, "role_profiles", None) or ())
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
            allowed_keys=tuple(live_catalog),
            created_at=now,
            expires_at=now + REVIEW_LIFETIME,
        )
        return review.review_id

    def owner_role_assignment_receipt_read(self, actor, review_id):
        """Read only the exact actor-bound receipt; unavailable raises."""
        if self._assignment_capability(actor) is None:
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
        except Exception:
            return None
        if review is None:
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
                                            version, additions, receipt):
        """Confirm one exact review through the native additive lifecycle."""
        if not self._assignment_rpc_context(
            "POST", "clinic_ui.api.owner_staff.confirm_role_assignment",
        ):
            self.deny()
        capability = self._assignment_capability(actor)
        if capability is None:
            return self._assignment_confirmation_unavailable("confirm.capability_unavailable")
        role_map, live_catalog = capability
        requested = (
            list(additions) if isinstance(additions, (list, tuple)) else None
        )
        if (
            not requested
            or len(set(requested)) != len(requested)
            or any(
                not isinstance(key, str) or key not in live_catalog
                for key in requested
            )
        ):
            return (422, {"code": "VALIDATION"})
        store = self._assignment_ready()
        if store is None:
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
            database_facts = self.owner_assignment_lock_database_facts(
                actor=actor,
                target=target,
                target_version=version,
                manager_roles=tuple(role_map.get(OWNER_WORKSPACE, ())),
                site_catalog=self.setting("clinic_ui_owner_role_assignment_catalog"),
            )
        except Exception:
            return self._assignment_confirmation_unavailable("confirm.database_facts_error")
        if not isinstance(database_facts, dict):
            return self._assignment_confirmation_unavailable("confirm.database_facts_shape")
        if not database_facts.get("database_facts_match"):
            return (409, {"code": "STALE_REVIEW"})
        # This is intentionally distinct from native ACL checks below. The
        # current Frappe permission caches/policy sources are not all
        # transaction-attested, so DB facts alone may never authorize a save.
        if not self.owner_assignment_native_policy_attested(
            database_facts, actor=actor, target=target
        ):
            return self._assignment_confirmation_unavailable("confirm.native_policy_denied")
        try:
            doc, before = self.owner_assignment_target(
                target, actor, role_map, lock=True
            )
        except Exception as exc:
            if self.is_native_permission_denial(exc):
                raise
            return (409, {"code": "STALE_REVIEW"})
        before_roles = set(before)
        profile_name = self._assignment_profile_name(review.profile)
        if (
            doc.name != target
            or str(doc.modified) != version
            or before_roles != set(review.roles)
            or list(getattr(doc, "role_profiles", None) or ())
            or (getattr(doc, "role_profile_name", None) or None) != profile_name
            or review.profile["role_profiles"]
            or doc.enabled != 1
            or doc.user_type != "System User"
        ):
            return (409, {"code": "STALE_REVIEW"})
        native = {
            role for key in requested for role in review.catalog.get(key, ())
        }
        added = native - before_roles
        if added and not self._assignment_user_automation_safe():
            return self._assignment_confirmation_unavailable("confirm.user_automation_unavailable")
        request = RoleAssignmentRequest(
            site=review.site, actor=actor, review_id=review.review_id,
            target_user=target, target_version=version,
            catalog_digest=review.catalog_digest,
            additions=tuple(requested),
        )
        now = self._assignment_now()
        if not store.claim(review, request, now=now):
            return (409, {"code": "STALE_REVIEW"})
        if not added:
            # Duplicate grant: nothing to save, so no native hook may run.
            outcome = self._assignment_outcome(
                review, requested, native, before_roles, version
            )
            if not store.finalize_applied(
                review, request, outcome, now=self._assignment_now()
            ):
                raise RuntimeError("assignment receipt finalization failed")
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
        ):
            raise RuntimeError("native User save readback was not exact")
        outcome = self._assignment_outcome(
            review, requested, native, before_roles, after_version
        )
        if not store.finalize_applied(
            review, request, outcome, now=self._assignment_now()
        ):
            raise RuntimeError("assignment receipt finalization failed")
        return self._assignment_evidence(outcome)

    def owner_role_assignment_reconcile(self, actor, review_id):
        """Read the exact consumed outcome again without replaying anything."""
        if not self._assignment_rpc_context(
            "GET", "clinic_ui.api.owner_staff.reconcile_role_assignment",
        ):
            self.deny()
        if self._assignment_capability(actor) is None:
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

    def owner_role_assignment_close_unused(self, actor, review_id):
        """Explicitly close one actor-bound, expired pending review only."""
        if not self._assignment_rpc_context(
            "POST", "clinic_ui.api.owner_staff.close_unused_role_assignment",
        ):
            self.deny()
        if self._assignment_capability(actor) is None:
            return None
        store = self._assignment_ready()
        if store is None:
            return None
        try:
            review = store.close_unused_review(
                site=self.site, actor=actor, review_id=review_id,
            )
        except Exception:
            return None
        if review is not None and review.state == CLOSED:
            return {
                "status": "closed",
                "reviewId": review_id,
                "proof": "closed",
            }
        return None

from dataclasses import replace

import pytest

_METHOD = "frappe.core.doctype.user.user.create_contact"
_USER = "worker-target"
_EMAIL = "target@example.test"
_CONTACT = "contact-target"
_ACTOR = "actor@example.test"
_USER_CREATION = "2026-12-14 08:00:00.000001"
_CONTACT_CREATION = "2026-12-14 08:01:00.000002"
_OLD_REVISION = "2026-12-14 08:00:00.000003"
_CURRENT_REVISION = "2026-12-15 09:05:00.000004"


def _core():
    from clinic_ui.core import staff_contact_sync

    return staff_contact_sync


def _scope_inputs(core, **overrides):
    binding = core._Binding(_USER, _USER_CREATION, _CONTACT, _CONTACT_CREATION)
    return {
        "method": _METHOD,
        "native_job": True,
        "protection": core._Protection.PROTECTED,
        "serialized_membership": True,
        "queued_name": _USER,
        "queued_email": _EMAIL,
        "candidate_name": _CONTACT,
        "candidate_creation": _CONTACT_CREATION,
        "is_insert": False,
        "name_hit": binding,
        "email_hit": binding,
        "reverse_hit": binding,
        **overrides,
    }


@pytest.mark.parametrize(
    ("method", "native_job"),
    [
        ("other.create_contact", True),
        ("create_contact", True),
        (_METHOD + ".wrapper", True),
        (_METHOD, False),
    ],
)
def test_other_methods_and_non_job_paths_bypass(method, native_job):
    core = _core()
    assert core._classify_scope(method=method, native_job=native_job).scope is core._Scope.BYPASS


def test_site_with_trusted_never_enrolled_evidence_bypasses():
    core = _core()
    result = core._classify_scope(
        method=_METHOD, native_job=True, protection=core._Protection.NEVER_ENROLLED,
    )
    assert result.scope is core._Scope.BYPASS


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("native_job", None),
        ("native_job", 1),
        ("method", None),
        ("protection", None),
        ("protection", "never_enrolled"),
        ("serialized_membership", None),
        ("serialized_membership", 1),
        ("serialized_membership", False),
        ("queued_name", None),
        ("queued_email", None),
        ("queued_name", "another-user"),
        ("candidate_name", "another-contact"),
        ("candidate_creation", "another-creation"),
        ("candidate_creation", None),
        ("is_insert", None),
        ("is_insert", 0),
        ("name_hit", None),
        ("email_hit", None),
        ("reverse_hit", None),
        ("email_hit", "miss"),
        ("reverse_hit", False),
    ],
)
def test_incomplete_or_inconsistent_scope_blocks(field, value):
    core = _core()
    assert core._classify_scope(**_scope_inputs(core, **{field: value})).scope is core._Scope.BLOCKED


def test_never_enrolled_conflicts_with_membership_evidence():
    core = _core()
    inputs = _scope_inputs(core, protection=core._Protection.NEVER_ENROLLED)
    assert core._classify_scope(**inputs).scope is core._Scope.BLOCKED


@pytest.mark.parametrize("field", ["name_hit", "email_hit", "reverse_hit"])
@pytest.mark.parametrize("evidence", ["miss", "foreign", "corrupt"])
def test_partial_conflicting_and_corrupt_hits_block(field, evidence):
    core = _core()
    inputs = _scope_inputs(core)
    inputs[field] = {
        "miss": core._Lookup.MISS,
        "foreign": replace(inputs[field], user_creation="foreign-creation"),
        "corrupt": replace(inputs[field], user_creation=None),
    }[evidence]
    assert core._classify_scope(**inputs).scope is core._Scope.BLOCKED


def test_identical_malformed_hits_block():
    core = _core()
    inputs = _scope_inputs(core)
    malformed = replace(inputs["name_hit"], user_creation=None)
    inputs.update(name_hit=malformed, email_hit=malformed, reverse_hit=malformed)
    assert core._classify_scope(**inputs).scope is core._Scope.BLOCKED


@pytest.mark.parametrize("unknown", [None, "tombstone", "ambiguous", "unavailable"])
def test_nonmembership_is_not_inferred_from_missing_or_unresolved_reverse_evidence(unknown):
    core = _core()
    inputs = _scope_inputs(core, name_hit=core._Lookup.MISS, email_hit=core._Lookup.MISS, reverse_hit=unknown)
    assert core._classify_scope(**inputs).scope is core._Scope.BLOCKED


@pytest.mark.parametrize(
    ("is_insert", "candidate_creation"),
    [(False, _CONTACT_CREATION), (True, None), (True, _CONTACT_CREATION)],
)
def test_healthy_serialized_misses_bypass(is_insert, candidate_creation):
    core = _core()
    inputs = _scope_inputs(
        core, name_hit=core._Lookup.MISS, email_hit=core._Lookup.MISS, reverse_hit=core._Lookup.MISS,
        is_insert=is_insert, candidate_creation=candidate_creation,
    )
    assert core._classify_scope(**inputs).scope is core._Scope.BYPASS


def test_protected_binding_without_existing_candidate_blocks():
    core = _core()
    inputs = _scope_inputs(core, is_insert=True)
    assert core._classify_scope(**inputs).scope is core._Scope.BLOCKED


@pytest.mark.parametrize("missing", ["candidate_name", "reverse_hit"])
def test_insert_cannot_bypass_without_explicit_reverse_key_miss(missing):
    core = _core()
    inputs = _scope_inputs(
        core, is_insert=True, name_hit=core._Lookup.MISS, email_hit=core._Lookup.MISS,
        reverse_hit=core._Lookup.MISS,
    )
    inputs[missing] = None
    assert core._classify_scope(**inputs).scope is core._Scope.BLOCKED


def _snapshot_inputs(core, **overrides):
    user = core._UserSnapshot(
        name=_USER, email=_EMAIL, creation=_USER_CREATION, modified=_CURRENT_REVISION,
        first_name="Sample", last_name=None, gender=None, phone="", mobile_no="0000000000",
    )
    return {
        "scope": core._classify_scope(**_scope_inputs(core)),
        "queued": user,
        "current": replace(user),
        "execution_actor": _ACTOR,
        "live_actor": _ACTOR,
        "is_insert": False,
        "contact_name": _CONTACT,
        "contact_creation": _CONTACT_CREATION,
        **overrides,
    }


def test_matching_current_revision_only_corroborates_snapshot():
    core = _core()
    inputs = _snapshot_inputs(core)
    assert inputs["scope"].scope is core._Scope.PROTECTED
    assert core._corroborate_snapshot(**inputs) is True


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "old-user-name"),
        ("email", "TARGET@example.test"),
        ("creation", "other-user-creation"),
        ("modified", _OLD_REVISION),
        ("first_name", "Earlier"),
        ("last_name", ""),
        ("gender", "Earlier"),
        ("phone", None),
        ("mobile_no", "1111111111"),
    ],
)
def test_any_queued_scalar_drift_vetoes_snapshot(field, value):
    core = _core()
    inputs = _snapshot_inputs(core)
    inputs["queued"] = replace(inputs["queued"], **{field: value})
    assert core._corroborate_snapshot(**inputs) is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "another-user"),
        ("creation", "recreated-user"),
        ("email", "another@example.test"),
        ("modified", None),
        ("first_name", None),
        ("phone", 123),
    ],
)
def test_equal_snapshots_must_still_be_well_formed_and_bound(field, value):
    core = _core()
    inputs = _snapshot_inputs(core)
    for key in ("queued", "current"):
        inputs[key] = replace(inputs[key], **{field: value})
    assert core._corroborate_snapshot(**inputs) is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("contact_name", "other-contact"),
        ("contact_creation", "recreated-contact"),
        ("is_insert", True),
        ("is_insert", None),
        ("is_insert", 0),
        ("execution_actor", "other-actor"),
        ("live_actor", None),
        ("live_actor", ""),
        ("queued", None),
        ("current", None),
    ],
)
def test_snapshot_requires_existing_bound_contact_update_and_live_actor(field, value):
    core = _core()
    assert core._corroborate_snapshot(**_snapshot_inputs(core, **{field: value})) is False


def test_retry_without_execution_identity_cannot_inherit_administrator():
    core = _core()
    inputs = _snapshot_inputs(core, execution_actor=None, live_actor="Administrator")
    assert core._corroborate_snapshot(**inputs) is False


@pytest.mark.parametrize("method", [_METHOD, "other.create_contact"])
def test_snapshot_cannot_promote_blocked_or_bypassed_scope(method):
    core = _core()
    scope = core._classify_scope(method=method, native_job=True)
    assert core._corroborate_snapshot(**_snapshot_inputs(core, scope=scope)) is False


def test_evidence_and_decision_repr_hide_personal_fields():
    core = _core()
    inputs = _snapshot_inputs(core)
    binding = _scope_inputs(core)["name_hit"]
    for evidence in (binding, inputs["scope"], inputs["queued"]):
        assert all(value not in repr(evidence) for value in (_USER, _EMAIL, _CONTACT, "Sample", "0000000000"))

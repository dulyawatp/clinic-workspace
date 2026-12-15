"""Synthetic offline fixtures for the private Contact membership boundary."""

import hmac
import struct
from dataclasses import replace

import pytest

from clinic_ui.core import staff_contact_sync as sync

_KEY = b"k" * 32
_SITE = b"s" * 32
_MAX_GENERATION = 2**64 - 1
_DOMAIN = b"clinic_ui.staff_contact_membership.v2/"
_OLD_DOMAIN = b"clinic_ui.staff_contact_membership.v1/"


@pytest.fixture
def core():
    try:
        from clinic_ui.core import staff_contact_membership
    except ImportError as error:
        if "staff_contact_membership" not in str(error):
            raise

        class MissingCore:
            def __getattr__(self, name):
                pytest.fail("private Contact membership core not implemented", pytrace=False)

        return MissingCore()
    return staff_contact_membership


def _mac(domain, data, *, version_domain=_DOMAIN):
    return hmac.digest(_KEY, version_domain + domain + b"\x00" + data, "sha256")


def _exact(domain, *fields, version_domain=_DOMAIN):
    framed = b"".join(struct.pack(">Q", len(part)) + part for part in map(str.encode, fields))
    return _mac(domain, _SITE + struct.pack(">Q", 7) + framed, version_domain=version_domain)


def _keys(core, value):
    return core._Keys(*(bytes((prefix,)) * 30 + struct.pack(">H", value)
                        for prefix in (1, 2, 3)))


def _candidate(core, value=1):
    return core._Evidence(
        sync._Binding(f"user-{value}", "user-created", f"contact-{value}", "contact-created"),
        f"Exact-{value}@example.invalid", f"Exact-{value}@example.invalid",
        f"child-{value}", "child-created",
    )


def _row(core, value=1, *, evidence=None):
    exact = evidence if evidence is not None else _candidate(core, value)
    binding = exact.binding
    return core._Row(
        _keys(core, value), core._State.BOUND,
        _exact(b"user", binding.user_name, binding.user_creation),
        _exact(b"contact", binding.contact_name, binding.contact_creation),
        _exact(b"email-child", exact.child_name, exact.child_creation),
        _exact(b"email-spelling", exact.child_email),
    )


def _witness(core, rows, *, scope=_SITE, schema=2, key_version=7, generation=9, count=None):
    if count is None:
        count = len(rows)
    data = scope + struct.pack(">BQQQ", schema, key_version, generation, count)
    for row in rows:
        data += (
            row.keys.user + row.keys.email + row.keys.contact + b"\x01" +
            row.user_exact + row.contact_exact + row.child_exact + row.email_exact
        )
    return core._Witness(scope, schema, key_version, generation, count, _mac(b"witness", data))


def _inputs(core, rows=None, **overrides):
    if rows is None:
        rows = (_row(core),)
    return {
        "rows": rows, "witness": _witness(core, rows), "scope": _SITE, "key_version": 7,
        "key": _KEY, "continuity": True, **overrides,
    }


def _decision(hits, exact, *, is_insert=False):
    return sync._classify_scope(
        method=sync._METHOD, native_job=True, protection=sync._Protection.PROTECTED,
        serialized_membership=all(hit is not None for hit in hits),
        queued_name=exact.binding.user_name, queued_email=exact.email,
        candidate_name=exact.binding.contact_name,
        candidate_creation=None if is_insert else exact.binding.contact_creation,
        is_insert=is_insert, name_hit=hits[0], email_hit=hits[1], reverse_hit=hits[2],
    )


def test_authenticated_triple_hit_hands_exact_binding_to_c1(core):
    exact = _candidate(core)
    decision = _decision(core._resolve(**_inputs(core), keys=_keys(core, 1), evidence=exact), exact)
    assert decision == sync._ScopeDecision(sync._Scope.PROTECTED, exact.binding, exact.email)


@pytest.mark.parametrize("is_insert", [False, True])
def test_authenticated_negatives_allow_unrelated_native_job(core, is_insert):
    hits = core._resolve(**_inputs(core), keys=_keys(core, 3))
    assert hits == (sync._Lookup.MISS,) * 3
    assert _decision(hits, _candidate(core, 3), is_insert=is_insert).scope is sync._Scope.BYPASS


@pytest.mark.parametrize("missing", ["witness", "key", "continuity", "keys"])
def test_missing_or_untrusted_input_never_yields_misses(core, missing):
    inputs = {**_inputs(core), "keys": _keys(core, 3), missing: None}
    assert core._resolve(**inputs) == (None,) * 3


def test_only_independently_authenticated_empty_set_yields_negatives(core):
    keys = _keys(core, 3)
    empty = _inputs(core, rows=())
    assert core._resolve(**empty, keys=keys) == (sync._Lookup.MISS,) * 3
    assert core._resolve(**{**empty, "rows": None}, keys=keys) == (None,) * 3
    assert core._resolve(**{**_inputs(core), "rows": ()}, keys=keys) == (None,) * 3


@pytest.mark.parametrize("damage", [
    "partial", "substitution", "reordered", "fingerprint", "spelling", "identity",
    "generation", "count", "mac",
])
def test_authenticated_snapshot_cannot_be_partially_restored_or_modified(core, damage):
    first, second = _row(core), _row(core, 2)
    inputs = _inputs(core, rows=(first, second))
    witness = inputs["witness"]
    if damage == "partial":
        inputs["rows"] = (first,)
    elif damage == "substitution":
        inputs["rows"] = (first, _row(core, 3))
    elif damage == "reordered":
        inputs["rows"] = (second, first)
    elif damage == "fingerprint":
        inputs["rows"] = (first, replace(second, child_exact=b"x" * 32))
    elif damage == "spelling":
        inputs["rows"] = (first, replace(second, email_exact=b"x" * 32))
    elif damage == "identity":
        inputs["rows"] = (first, replace(second, keys=replace(second.keys, email=b"x" * 32)))
    elif damage == "generation":
        inputs["witness"] = replace(witness, generation=witness.generation + 1)
    elif damage == "count":
        inputs["witness"] = replace(witness, count=1)
    else:
        inputs["witness"] = replace(witness, mac=b"x" * 32)
    assert core._resolve(**inputs, keys=_keys(core, 4)) == (None,) * 3


@pytest.mark.parametrize("override", ["scope", "schema", "key_version", "generation", "count"])
def test_even_signed_witness_must_match_scope_schema_versions_and_bounds(core, override):
    rows = (_row(core),)
    wrong = {"scope": b"t" * 32, "schema": 3, "key_version": 8, "generation": 0, "count": 2}
    witness = _witness(core, rows, **{override: wrong[override]})
    assert core._resolve(**_inputs(core, rows, witness=witness), keys=_keys(core, 3)) == (None,) * 3


@pytest.mark.parametrize("field,value", [
    ("scope", b"short"), ("key_version", True), ("generation", -1),
    ("generation", 2**64), ("generation", True), ("count", True), ("mac", b"short"),
])
def test_malformed_witness_is_unavailable(core, field, value):
    inputs = _inputs(core)
    inputs["witness"] = replace(inputs["witness"], **{field: value})
    assert core._resolve(**inputs, keys=_keys(core, 3)) == (None,) * 3


@pytest.mark.parametrize("field", ["user", "email", "contact"])
def test_signed_set_still_rejects_duplicate_identity_per_key_domain(core, field):
    first, second = _row(core), _row(core, 2)
    second = replace(second, keys=replace(second.keys, **{field: getattr(first.keys, field)}))
    assert core._resolve(**_inputs(core, (first, second)), keys=_keys(core, 3)) == (None,) * 3


def test_signed_set_still_rejects_reordered_rows(core):
    rows = (_row(core, 2), _row(core))
    assert core._resolve(**_inputs(core, rows), keys=_keys(core, 3)) == (None,) * 3


@pytest.mark.parametrize("field,value", [
    ("state", 1), ("user_exact", b"short"), ("contact_exact", bytearray(32)),
    ("child_exact", None), ("email_exact", b"short"), ("keys", None),
])
def test_malformed_row_is_unavailable(core, field, value):
    inputs = _inputs(core)
    inputs["rows"] = (replace(inputs["rows"][0], **{field: value}),)
    assert core._resolve(**inputs, keys=_keys(core, 3)) == (None,) * 3


@pytest.mark.parametrize("change", [
    "absent", "user_name", "user_creation", "contact_name", "contact_creation", "child_name",
    "child_creation", "queued_spelling", "both_spellings", "invalid_encoding",
])
def test_matching_tokens_do_not_prove_incarnations_or_exact_spelling(core, change):
    exact = _candidate(core)
    if change == "absent":
        evidence = None
    elif change in ("queued_spelling", "both_spellings"):
        email = exact.email.lower()
        evidence = replace(exact, email=email)
        if change == "both_spellings":
            evidence = replace(evidence, child_email=email)
    elif change == "invalid_encoding":
        evidence = replace(exact, child_name="\ud800")
    elif change.startswith("child_"):
        evidence = replace(exact, **{change: "changed"})
    else:
        evidence = replace(exact, binding=replace(exact.binding, **{change: "changed"}))
    hits = core._resolve(**_inputs(core), keys=_keys(core, 1), evidence=evidence)
    assert hits == (None,) * 3
    assert _decision(hits, evidence or exact).scope is sync._Scope.BLOCKED


@pytest.mark.parametrize("indices", [(1, 3, 3), (3, 1, 3), (3, 3, 1), (1, 1, 3), (1, 2, 1)])
def test_single_and_mixed_hits_never_degrade_to_three_misses(core, indices):
    user, email, contact = (_keys(core, i) for i in indices)
    keys = core._Keys(user.user, email.email, contact.contact)
    inputs = _inputs(core, rows=(_row(core), _row(core, 2)))
    for evidence in (None, _candidate(core), _candidate(core, 2)):
        hits = core._resolve(**inputs, keys=keys, evidence=evidence)
        assert hits == (None,) * 3
        assert _decision(hits, _candidate(core)).scope is sync._Scope.BLOCKED


def test_token_unavailable_or_wrong_width_is_not_absence(core):
    keys = _keys(core, 3)
    for value in (None, "unqualified", b"short", bytearray(32)):
        assert core._resolve(**_inputs(core), keys=replace(keys, email=value)) == (None,) * 3


def test_one_add_advances_witness_retains_rows_and_resolves_both_bindings(core):
    rows = (_row(core, 2),)
    inputs = _inputs(core, rows)
    new_rows, successor = core._add(**inputs, keys=_keys(core, 1), evidence=_candidate(core))
    assert new_rows == (_row(core), *rows)
    assert successor == _witness(core, new_rows, generation=10, count=2)
    updated = {**inputs, "rows": new_rows, "witness": successor}
    for i in (1, 2):
        exact = _candidate(core, i)
        assert core._resolve(**updated, keys=_keys(core, i), evidence=exact) == (exact.binding,) * 3
    assert core._resolve(**{**updated, "witness": inputs["witness"]}, keys=_keys(core, 3)) == (None,) * 3


def test_authenticated_empty_accepts_first_add_but_missing_witness_does_not(core):
    inputs = _inputs(core, rows=(), witness=_witness(core, (), generation=1))
    keys, exact = _keys(core, 1), _candidate(core)
    assert core._add(**inputs, keys=keys, evidence=exact) == (
        (_row(core),), _witness(core, (_row(core),), generation=2),
    )
    assert core._add(**{**inputs, "witness": None}, keys=keys, evidence=exact) is None
    assert core._add(**{**inputs, "continuity": False}, keys=keys, evidence=exact) is None
    assert core._add(**inputs, keys=keys, evidence=None) is None


@pytest.mark.parametrize("field", ["user", "email", "contact", "all"])
def test_add_cannot_overwrite_or_rebind_any_existing_key(core, field):
    keys = _keys(core, 2)
    old = _keys(core, 1)
    keys = old if field == "all" else replace(keys, **{field: getattr(old, field)})
    assert core._add(**_inputs(core), keys=keys, evidence=_candidate(core, 2)) is None


@pytest.mark.parametrize("field", ["user_exact", "contact_exact", "child_exact"])
def test_conflicting_exact_incarnation_cannot_be_bound_to_fresh_keys(core, field):
    known, other = _candidate(core), _candidate(core, 2)
    if field == "user_exact":
        exact = replace(other, binding=replace(other.binding, user_name=known.binding.user_name))
    elif field == "contact_exact":
        exact = replace(other, binding=replace(other.binding, contact_name=known.binding.contact_name))
    else:
        exact = replace(known, binding=other.binding)
    assert core._add(**_inputs(core), keys=_keys(core, 2), evidence=exact) is None
    duplicate = replace(_row(core, 2), **{field: getattr(_row(core), field)})
    assert core._resolve(**_inputs(core, (_row(core), duplicate)), keys=_keys(core, 3)) == (None,) * 3


def _reparented_child_with_changed_email(core):
    old, new = _candidate(core), _candidate(core, 2)
    return replace(new, child_name=old.child_name, child_creation=old.child_creation)


def test_add_rejects_same_child_even_after_reparenting_and_email_change(core):
    exact = _reparented_child_with_changed_email(core)
    added = core._add(**_inputs(core), keys=_keys(core, 2), evidence=exact)
    assert added is None, "must not enroll an already-bound child with new keys and email"


def test_authenticated_duplicate_child_is_unavailable_even_with_distinct_spellings(core):
    exact = _reparented_child_with_changed_email(core)
    rows = (_row(core), _row(core, 2, evidence=exact))
    hits = core._resolve(**_inputs(core, rows), keys=_keys(core, 3))
    assert all(hit is None for hit in hits), "duplicate child must not produce authenticated misses"


@pytest.mark.parametrize("schema,nonempty", [(1, False), (1, True), (2, False), (2, True)])
def test_old_authenticated_format_is_unavailable(core, schema, nonempty):
    row_bytes = b""
    version_domain = _DOMAIN if schema == 2 and nonempty else _OLD_DOMAIN
    if nonempty:
        keys, evidence = _keys(core, 1), _candidate(core)
        binding = evidence.binding
        row_bytes = (
            keys.user + keys.email + keys.contact + b"\x01"
            + _exact(b"user", binding.user_name, binding.user_creation, version_domain=version_domain)
            + _exact(b"contact", binding.contact_name, binding.contact_creation, version_domain=version_domain)
            + _exact(b"email-child", evidence.child_name, evidence.child_creation, evidence.child_email,
                     version_domain=version_domain)
        )
    payload = _SITE + struct.pack(">BQQQ", schema, 7, 9, int(nonempty)) + row_bytes
    witness = core._Witness(
        _SITE, schema, 7, 9, int(nonempty), _mac(b"witness", payload, version_domain=version_domain),
    )
    inputs = _inputs(core, (_row(core),) if nonempty else (), witness=witness)
    hits = core._resolve(**inputs, keys=_keys(core, 3))
    assert all(hit is None for hit in hits), "legacy authentication must never prove v2 membership"
    assert core._add(**inputs, keys=_keys(core, 3), evidence=_candidate(core, 3)) is None


def test_same_child_name_with_distinct_creation_is_a_different_incarnation(core):
    keys = _keys(core, 2)
    evidence = replace(_reparented_child_with_changed_email(core), child_creation="other-creation")
    rows, witness = core._add(**_inputs(core), keys=keys, evidence=evidence)
    assert rows == (_row(core), _row(core, 2, evidence=evidence))
    assert core._resolve(**_inputs(core, rows, witness=witness), keys=keys, evidence=evidence) == (
        evidence.binding,
    ) * 3


def test_full_set_verifies_but_cannot_grow_and_over_cap_set_is_unavailable(core):
    rows = tuple(_row(core, i) for i in range(1, 1025))
    keys = _keys(core, 1025)
    inputs = _inputs(core, rows, witness=_witness(core, rows, generation=1024))
    assert core._resolve(**inputs, keys=keys) == (sync._Lookup.MISS,) * 3
    assert core._add(**inputs, keys=keys, evidence=_candidate(core, 1025)) is None
    over_cap = (*rows, _row(core, 1025))
    assert core._resolve(**_inputs(core, over_cap, witness=_witness(
        core, over_cap, generation=1025,
    )), keys=_keys(core, 1026)) == (None,) * 3


def test_max_generation_verifies_but_add_does_not_overflow(core):
    witness = _witness(core, (_row(core),), generation=_MAX_GENERATION)
    inputs = _inputs(core, witness=witness)
    assert core._resolve(**inputs, keys=_keys(core, 2)) == (sync._Lookup.MISS,) * 3
    assert core._add(**inputs, keys=_keys(core, 2), evidence=_candidate(core, 2)) is None


def test_evidence_and_membership_reprs_redact_sensitive_values(core):
    inputs = _inputs(core)
    values = (*inputs["rows"], inputs["rows"][0].keys, inputs["witness"], _candidate(core))
    for value in values:
        assert repr(value) == object.__repr__(value)

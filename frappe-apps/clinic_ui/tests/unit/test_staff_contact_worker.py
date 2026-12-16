from copy import deepcopy
from dataclasses import replace
from importlib.util import find_spec

import pytest

from clinic_ui.core.staff_contact_membership import _Evidence, _Keys
from clinic_ui.core.staff_contact_sync import _METHOD, _Binding, _Protection, _Scope, _UserSnapshot
from .test_staff_contact_store import (
    _KEY, _KEY_VERSION, _KEYS, _SCOPE, _Connection, _raw_row, _reads, _signed,
)


_EMAIL = "worker@example.invalid"
_USER = _UserSnapshot("u", _EMAIL, "created-u", "user-revision", "New", "Name", None, None, None)
_EVIDENCE = _Evidence(_Binding("u", "created-u", "c", "created-c"), _EMAIL, _EMAIL, "child", "then")
_ROW = _raw_row(_KEYS, _EVIDENCE)
_ACTOR = "actor-not-user"
_NATIVE_DEFAULT = "Administrator"
_UNRELATED_KEYS = _Keys(b"x" * 32, b"y" * 32, b"z" * 32)
# Distinct identity whose reviewed tokens differ from the protected binding's.
_UNRELATED = _UserSnapshot(
    "unrelated-user", "unrelated@example.invalid", "created-other", "other-revision", "Other", "Person",
    None, None, None,
)
_STAMP = "save-stamp"


class _NativeStatus(int):
    pass


@pytest.fixture
def worker():
    assert find_spec("clinic_ui.runtime.staff_contact_worker") is not None, "private Contact worker missing"
    from clinic_ui.runtime import staff_contact_worker

    return staff_contact_worker


class _Fixture:
    def __init__(self, worker, *, phones=False, lazy=False, rows=(_ROW,), keys=_KEYS, evidence=_EVIDENCE,
                 queued=None):
        self.worker = worker
        self.doc = object()
        self.db = _Connection(_reads([_signed(rows)], list(rows)))
        self.calls = []
        self.current = replace(_USER, phone="202", mobile_no="303") if phones else _USER
        self.frame = worker._Frame(
            True, _METHOD, _Protection.PROTECTED, object(), self.doc, "synthetic.invalid", self.db,
            object(), object(), 1, _ACTOR, _ACTOR, "lazy" if lazy else "ordinary", self.current if queued is None else queued,
        )
        self.candidate = worker._Candidate("c", "created-c", False)
        self.registry = (_SCOPE, _KEY_VERSION, _KEY, keys, evidence, True)
        self.base = worker._Contact(
            dict(name="c", creation="created-c", modified="contact-revision", owner="owner",
                 modified_by="old-actor", docstatus=0, user="u", email_id=_EMAIL,
                 first_name="Old" if phones else "New", middle_name=" M ", last_name="Name", gender=None,
                 full_name="Old M Name" if phones else "New M Name", company_name=None, phone="101",
                 mobile_no="", is_primary_contact=0, pulled_from_google_contacts=0,
                 sync_with_google_contacts=0, google_contacts=None, google_contacts_id=None,
                 custom_marker="unchanged"),
            (self.child("child", "email_ids", 1, "then", email_id=_EMAIL, is_primary=1),
             self.child("secondary", "email_ids", 2, "then", email_id="secondary@example.invalid", is_primary=0)),
            (self.child("phone-1", "phone_nos", 1, "then", phone="101",
                        is_primary_phone=1, is_primary_mobile_no=0),),
            (),
        )
        draft = deepcopy(self.base)
        draft.parent.update(first_name="New", modified=_STAMP, modified_by=_ACTOR)
        for row in (draft.parent, *draft.emails, *draft.phones):
            row.update(docstatus=_NativeStatus(0), modified=_STAMP, modified_by=_ACTOR)
        if phones:
            draft = replace(draft, phones=(*draft.phones,
                self.child("phone-2", "phone_nos", 2, "created-c", phone="202",
                           owner=_ACTOR, is_primary_phone=False, is_primary_mobile_no=0),
                self.child("phone-3", "phone_nos", 3, "created-c", phone="303",
                           owner=_ACTOR, is_primary_phone=0, is_primary_mobile_no=True),
            ))
            for row in draft.phones[1:]:
                row.update(docstatus=_NativeStatus(0), modified=_STAMP, modified_by=_ACTOR)
        self.draft = worker._Draft(draft, "contact-revision", _STAMP, ("phone-2", "phone-3") if phones else (), "save")
        self.validated = deepcopy(self.draft)
        self.validated.contact.parent.update(full_name="New M Name", mobile_no="303" if phones else "")
        self.persisted = deepcopy(self.validated.contact)
        for row in (self.persisted.parent, *self.persisted.emails, *self.persisted.phones):
            row["docstatus"] = 0
        if phones:
            self.persisted.phones[1]["is_primary_phone"] = 0
            self.persisted.phones[2]["is_primary_mobile_no"] = 1
        self.live_draft = self.draft
        self.gate = worker._WorkerAttempt(
            frame=lambda: self.frame, candidate=lambda doc: self.read("candidate", self.candidate),
            registry=lambda identities: self.read(("registry", identities), self.registry),
            baseline=lambda binding: self.read("baseline", self.base),
            current_user=lambda name: self.read(("user", name), self.current),
            draft=lambda doc: self.read("draft", self.live_draft),
            readback=lambda binding: self.read("readback", self.persisted),
            native_status_type=_NativeStatus,
        )

    @staticmethod
    def child(name, field, idx, creation, *, owner="owner", **fields):
        return dict(name=name, parent="c", parentfield=field, parenttype="Contact", idx=idx, docstatus=0,
                    owner=owner, creation=creation, modified="old-stamp", modified_by="old-actor", **fields)

    def read(self, name, result):
        if name in ("baseline", ("user", "u")):
            assert "LOCK IN SHARE MODE" in self.db.calls[1][0]
            assert len(self.db.calls) == 4
        self.calls.append(name)
        return result

    def pre(self):
        return self.gate._before_validate(self.doc)

    def save(self):
        self.live_draft = self.validated
        return self.gate._before_save(self.doc)

    def post(self):
        return self.gate._on_update(self.doc)


def _denied(worker, operation):
    with pytest.raises(worker._ContactWorkerDenied, match="^staff Contact sync denied$") as error:
        operation()
    assert error.value.__cause__ is error.value.__context__ is None


@pytest.mark.parametrize("lazy,phones", [(False, False), (True, False), (False, True), (True, True)])
def test_exact_pending_sync_passes_three_checkpoints(worker, lazy, phones):
    f = _Fixture(worker, lazy=lazy, phones=phones)
    assert f.pre() is _Scope.PROTECTED
    assert f.save() is _Scope.PROTECTED
    assert f.post() is _Scope.PROTECTED
    assert f.calls == ["candidate", ("registry", ("u", _EMAIL, "c")), "baseline",
                       ("user", "u"), "draft", "draft", "readback"]
    assert f.db.pending == [] and f.db.rollbacks == 0
    _denied(worker, f.post)
    _denied(worker, f.pre)
    assert f.calls.count("readback") == 1


@pytest.mark.parametrize("skip_save", [False, True])
@pytest.mark.parametrize("changes", [
    dict(native_job=False, method="synthetic.unrelated", actor=None, queued=None),
    dict(protection=_Protection.NEVER_ENROLLED),
])
def test_independent_unrelated_or_never_enrolled_bypasses_without_registry(worker, changes, skip_save):
    f = _Fixture(worker)
    f.frame = replace(f.frame, **changes)
    f.registry = None
    assert f.pre() is _Scope.BYPASS
    if not skip_save:
        assert f.save() is _Scope.BYPASS
    assert f.post() is _Scope.BYPASS
    assert f.calls == f.db.calls == []


@pytest.mark.parametrize("skip_save", [False, True])
def test_insert_with_actual_reverse_key_and_signed_triple_miss_bypasses(worker, skip_save):
    f = _Fixture(worker, rows=(), evidence=None)
    f.candidate = worker._Candidate("new-contact", None, True)
    f.base = f.live_draft = f.current = None
    assert f.pre() is _Scope.BYPASS
    if not skip_save:
        assert f.save() is _Scope.BYPASS
    f.candidate = worker._Candidate("new-contact", "newly-persisted", False)
    assert f.post() is _Scope.BYPASS
    assert f.calls == ["candidate", ("registry", ("u", _EMAIL, "new-contact"))] + ["candidate"] * (1 if skip_save else 2)
    assert len(f.db.calls) == 4


def test_native_retry_never_enrolled_bypasses_without_registry_or_actor_fallback(worker):
    f = _Fixture(worker)
    f.frame = replace(f.frame, actor=None, live_actor=_NATIVE_DEFAULT, protection=_Protection.NEVER_ENROLLED)
    f.registry = None
    assert f.pre() is _Scope.BYPASS
    assert f.post() is _Scope.BYPASS
    assert f.calls == f.db.calls == []


@pytest.mark.parametrize("insert", [False, True])
@pytest.mark.parametrize("skip_save", [False, True])
def test_native_retry_can_bypass_signed_unrelated_insert_or_update(worker, insert, skip_save):
    f = _Fixture(worker, keys=_UNRELATED_KEYS, evidence=None, queued=_UNRELATED)
    f.frame = replace(f.frame, actor=None, live_actor=_NATIVE_DEFAULT)
    f.candidate = worker._Candidate("unrelated-contact", None if insert else "existing", insert)
    assert f.pre() is _Scope.BYPASS
    if not skip_save:
        assert f.save() is _Scope.BYPASS
    f.candidate = replace(f.candidate, is_insert=False, creation="persisted" if insert else "existing")
    assert f.post() is _Scope.BYPASS
    assert f.calls == (
        ["candidate", ("registry", (_UNRELATED.name, _UNRELATED.email, "unrelated-contact"))]
        + ["candidate"] * (1 if skip_save else 2)
    )
    assert len(f.db.calls) == 4


def test_native_retry_with_exact_protected_hit_denies_before_baseline_or_user_read(worker):
    f = _Fixture(worker)
    f.frame = replace(f.frame, actor=None, live_actor=_NATIVE_DEFAULT)
    _denied(worker, f.pre)
    assert f.calls == ["candidate", ("registry", ("u", _EMAIL, "c"))]
    assert len(f.db.calls) == 4
    assert "LOCK IN SHARE MODE" in f.db.calls[1][0]


@pytest.mark.parametrize("phase", ["save", "post"])
@pytest.mark.parametrize("changes", [dict(actor=_NATIVE_DEFAULT), dict(live_actor="another-live-actor")])
def test_native_retry_bypass_rejects_actor_drift(worker, phase, changes):
    f = _Fixture(worker, keys=_UNRELATED_KEYS, evidence=None, queued=_UNRELATED)
    f.frame = replace(f.frame, actor=None, live_actor=_NATIVE_DEFAULT)
    f.candidate = replace(f.candidate, name="unrelated-contact")
    assert f.pre() is _Scope.BYPASS
    f.frame = replace(f.frame, **changes)
    _denied(worker, f.save if phase == "save" else f.post)
    assert f.calls == ["candidate", ("registry", (_UNRELATED.name, _UNRELATED.email, "unrelated-contact"))]
    assert len(f.db.calls) == 4


@pytest.mark.parametrize("phase", ["save", "post", "post-without-save"])
@pytest.mark.parametrize("name", ["different-contact", None])
def test_triply_absent_candidate_name_cannot_change_on_same_document(worker, phase, name):
    f = _Fixture(worker, rows=(), evidence=None)
    assert f.pre() is _Scope.BYPASS
    if phase == "post":
        assert f.save() is _Scope.BYPASS
    f.candidate = replace(f.candidate, name=name)
    _denied(worker, f.save if phase == "save" else f.post)
    # Failed fence poisons attempt, not a second membership read or retry.
    f.candidate = replace(f.candidate, name="c")
    _denied(worker, f.post)
    assert f.calls.count(("registry", ("u", _EMAIL, "c"))) == 1
    assert len(f.db.calls) == 4


@pytest.mark.parametrize("rows", [(), (_ROW,)], ids=["signed-empty", "signed-protected"])
@pytest.mark.parametrize("proof", [(), (None,), (False,), (1,), ("true",), (object(),)],
                         ids=["absent", "none", "false", "integer", "string", "object"])
def test_restore_continuity_is_required_before_any_registry_sql(worker, rows, proof):
    f = _Fixture(worker, rows=rows, evidence=_EVIDENCE if rows else None)
    if not rows:
        f.candidate = worker._Candidate("new-contact", None, True)
    scope, version, key, keys, evidence = f.registry[:5]
    f.registry = (scope, version, key, keys, evidence, *proof)
    _denied(worker, f.pre)
    assert f.db.calls == []
    assert f.calls == ["candidate", ("registry", ("u", _EMAIL, f.candidate.name))]


@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("case", [
    "reverse", "mixed", "insert-hit", "missing-key", "bad-mac", "no-evidence", "missing-registry",
])
def test_membership_uncertainty_never_becomes_miss(worker, case, retry):
    f = _Fixture(worker)
    if retry:
        f.frame = replace(f.frame, actor=None, live_actor=_NATIVE_DEFAULT)
    queued = _USER
    if case == "reverse":
        # Only the actual reverse Contact token hits; queued identity is distinct.
        queued = _UNRELATED
        f.frame = replace(f.frame, queued=queued)
        f.registry = (*f.registry[:3], _Keys(b"x" * 32, b"y" * 32, _KEYS.contact), None, True)
        f.candidate = worker._Candidate("c", None, True)
    elif case == "mixed":
        # Preserve the original queued account; user/email tokens hit, reverse does not.
        f.registry = (*f.registry[:3], _Keys(_KEYS.user, _KEYS.email, b"z" * 32), None, True)
        f.candidate = replace(f.candidate, name="unrelated-contact")
    elif case == "insert-hit":
        f.candidate = worker._Candidate("c", None, True)
    elif case == "missing-key":
        f.candidate = worker._Candidate(None, None, True)
    elif case == "bad-mac":
        f.db.responses = iter(_reads([(*_signed((_ROW,))[:-1], b"!" * 32)], [_ROW]))
    elif case == "no-evidence":
        f.registry = (*f.registry[:4], None, True)
    else:
        f.registry = None
    _denied(worker, f.pre)
    if case == "missing-key":
        assert f.calls == ["candidate"]
    else:
        expected_name = "unrelated-contact" if case == "mixed" else "c"
        assert f.calls[:2] == ["candidate", ("registry", (queued.name, queued.email, expected_name))]
    assert "baseline" not in f.calls
    assert not any(type(call) is tuple and call[0] == "user" for call in f.calls)
    if case not in ("missing-key", "missing-registry"):
        assert len(f.db.calls) == 4


@pytest.mark.parametrize("changes", [
    dict(native_job=False), dict(native_job=None), dict(method=None), dict(method="synthetic.other"),
    dict(protection=None), dict(actor=""), dict(actor="  "), dict(actor=False), dict(actor=1),
    dict(actor=None, live_actor=None), dict(actor=None, live_actor=""), dict(actor=None, live_actor=False),
    dict(live_actor=_NATIVE_DEFAULT), dict(job=None), dict(queued=None),
    dict(snapshot_kind=None), dict(epoch=None), dict(depth=0), dict(depth=True), dict(depth=2),
])
def test_conflicting_or_absent_native_context_denies_before_evidence(worker, changes):
    f = _Fixture(worker)
    f.frame = replace(f.frame, **changes)
    _denied(worker, f.pre)
    assert f.calls == f.db.calls == []


def test_default_trust_unavailable_and_no_replay(worker):
    gate = worker._WorkerAttempt()
    _denied(worker, lambda: gate._before_validate(object()))
    _denied(worker, lambda: gate._before_validate(object()))


@pytest.mark.parametrize("field,value", [
    ("name", "different"), ("email", "Worker@example.invalid"), ("creation", "another"), ("modified", "newer"),
    ("first_name", "Else"), ("last_name", ""), ("gender", ""), ("phone", ""), ("mobile_no", ""),
])
def test_any_stale_current_user_scalar_denies(worker, field, value):
    f = _Fixture(worker)
    f.current = replace(f.current, **{field: value})
    _denied(worker, f.pre)
    assert "draft" not in f.calls


@pytest.mark.parametrize("phase", ["baseline", "readback"])
@pytest.mark.parametrize("table", ["parent", "emails", "phones"])
@pytest.mark.parametrize("status", [False, 0.0, "0", None, 1, 2, _NativeStatus(0)])
def test_persisted_draft_requires_exact_integer_zero(worker, phase, table, status):
    f = _Fixture(worker)
    state = f.base if phase == "baseline" else f.persisted
    target = getattr(state, table)
    (target if table == "parent" else target[-1])["docstatus"] = status
    if phase == "baseline":
        _denied(worker, f.pre)
    else:
        f.pre()
        f.save()
        _denied(worker, f.post)


@pytest.mark.parametrize("phase", ["draft", "validated", "persisted"])
@pytest.mark.parametrize("fault", [
    "gender", "custom", "foreign-child", "delete", "reorder", "substitute", "flag", "audit", "phone-owner",
])
def test_only_pinned_phone_and_name_delta_is_allowed(worker, phase, fault):
    f = _Fixture(worker, phones=True)
    state = f.persisted if phase == "persisted" else getattr(f, phase).contact
    if fault in ("delete", "reorder"):
        emails = state.emails[:-1] if fault == "delete" else state.emails[::-1]
        state = replace(state, emails=emails)
        if phase == "persisted":
            f.persisted = state
        else:
            setattr(f, phase, replace(getattr(f, phase), contact=state))
            f.live_draft = f.draft
    elif fault == "phone-owner":
        for row in state.phones[1:]:
            row["owner"] = state.parent["owner"]
    else:
        row, field, value = {
            "gender": (state.parent, "gender", "unsupported"),
            "custom": (state.parent, "custom_marker", "tampered"),
            "foreign-child": (state.emails[1], "parenttype", "Other"),
            "substitute": (state.phones[0], "name", "other-phone"),
            "flag": (state.phones[-1], "is_primary_mobile_no", 0),
            "audit": (state.phones[-1], "creation", "other-time"),
        }[fault]
        row[field] = value
    if phase == "draft":
        _denied(worker, f.pre)
    elif phase == "validated":
        f.pre()
        _denied(worker, f.save)
    else:
        f.pre()
        f.save()
        _denied(worker, f.post)


@pytest.mark.parametrize("changes", [
    dict(job=object()), dict(document=object()), dict(site="other.invalid"),
    dict(connection=object()), dict(cursor=object()), dict(epoch=object()), dict(depth=2),
    dict(actor="other", live_actor="other"), dict(snapshot_kind="lazy"),
])
def test_checkpoint_rejects_replacement_or_nesting_and_poisons_attempt(worker, changes):
    f = _Fixture(worker)
    f.pre()
    frame, f.frame = f.frame, replace(f.frame, **changes)
    _denied(worker, f.save)
    f.frame = frame
    _denied(worker, f.save)


@pytest.mark.parametrize("sequence", [("save",), ("post",), ("pre", "pre"), ("pre", "post"), ("pre", "save", "save")])
def test_checkpoint_order_is_single_use(worker, sequence):
    f = _Fixture(worker)
    for step in sequence[:-1]:
        getattr(f, step)()
    _denied(worker, getattr(f, sequence[-1]))


@pytest.mark.parametrize("status", [0, False, "0", _NativeStatus(1), _NativeStatus(2)])
def test_controller_status_must_be_the_reviewed_native_draft_type(worker, status):
    f = _Fixture(worker)
    f.draft.contact.phones[0]["docstatus"] = status
    _denied(worker, f.pre)


def test_noop_with_unchanged_audit_stamp_cannot_prove_write(worker):
    f = _Fixture(worker)
    f.base.parent["modified"] = _STAMP
    f.draft = replace(f.draft, original_modified=_STAMP)
    f.live_draft = f.draft
    _denied(worker, f.pre)


def test_native_validation_cannot_strip_a_protected_email_and_keep_mapping(worker):
    f = _Fixture(worker)
    email = f.current.email + " "
    evidence = replace(_EVIDENCE, email=email, child_email=email)
    row = _raw_row(_KEYS, evidence)
    f.db.responses = iter(_reads([_signed((row,))], [row]))
    f.registry = (*f.registry[:4], evidence, True)
    f.current = replace(f.current, email=email)
    f.frame = replace(f.frame, queued=f.current)
    for state in (f.base, f.draft.contact):
        state.parent["email_id"] = state.emails[0]["email_id"] = email
    _denied(worker, f.pre)


def test_missing_overwritten_parent_scalar_is_still_missing_baseline_evidence(worker):
    f = _Fixture(worker)
    del f.base.parent["gender"]
    _denied(worker, f.pre)


@pytest.mark.parametrize("phase", ["draft", "validated"])
def test_protected_checkpoint_requires_native_save_action(worker, phase):
    f = _Fixture(worker)
    if phase == "draft":
        f.live_draft = replace(f.draft, action="submit")
        _denied(worker, f.pre)
    else:
        f.pre()
        f.validated = replace(f.validated, action="update_after_submit")
        _denied(worker, f.save)


def test_nested_call_from_reader_poisons_outer_attempt_even_if_caught(worker):
    f = _Fixture(worker)

    def reenter(_):
        _denied(worker, f.pre)
        return f.draft

    f.gate._draft = reenter
    _denied(worker, f.pre)
    _denied(worker, f.pre)
    assert f.calls.count(("user", "u")) == 1


def test_lost_writer_epoch_inside_registry_input_reader_prevents_membership_sql(worker):
    f = _Fixture(worker)

    def lose_epoch(_):
        f.frame = replace(f.frame, epoch=object())
        return f.registry

    f.gate._registry = lose_epoch
    _denied(worker, f.pre)
    assert f.db.calls == []


def test_readback_is_fresh_and_failed_readback_cannot_replay(worker):
    f = _Fixture(worker)
    f.pre()
    # Reader-owned baseline can change after first checkpoint without altering expectations.
    f.base.parent["custom_marker"] = "later"
    f.save()
    persisted, f.persisted = f.persisted, None
    _denied(worker, f.post)
    f.persisted = persisted
    _denied(worker, f.post)
    assert f.calls.count("readback") == 1

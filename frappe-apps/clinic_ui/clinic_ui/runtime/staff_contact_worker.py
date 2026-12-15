"""Offline checkpoints for one native Contact save. No live readers or registration."""

from dataclasses import dataclass

from clinic_ui.core.staff_contact_membership import _Evidence
from clinic_ui.core.staff_contact_sync import (
    _METHOD,
    _Protection,
    _Scope,
    _UserSnapshot,
    _classify_scope,
    _corroborate_snapshot,
    _present_text,
)
from clinic_ui.runtime.staff_contact_store import _ContactStore


class _ContactWorkerDenied(RuntimeError):
    pass


@dataclass(frozen=True, repr=False)
class _Frame:
    # Independently observed execution; method text alone is not classification.
    native_job: bool
    method: str | None
    protection: _Protection | None
    job: object
    document: object
    site: str
    connection: object
    cursor: object
    epoch: object
    depth: int
    actor: str | None
    live_actor: str
    snapshot_kind: str
    queued: _UserSnapshot


@dataclass(frozen=True, repr=False)
class _Candidate:
    name: str
    creation: str | None
    is_insert: bool


@dataclass(frozen=True, repr=False)
class _Contact:
    parent: dict
    emails: tuple
    phones: tuple
    links: tuple


@dataclass(frozen=True, repr=False)
class _Draft:
    contact: _Contact
    original_modified: str
    stamp: str
    new_phones: tuple
    action: str


def _require(condition):
    if not condition:
        raise ValueError


def _integer(value, *allowed):
    return type(value) is int and value in allowed


def _copy_contact(state, status_type):
    """Detach complete scalar projections; never coerce a stored status."""
    _require(type(state) is _Contact)

    def row(fields):
        _require(type(fields) is dict and type(fields.get("docstatus")) is status_type
                 and fields["docstatus"] == 0)
        _require(all(type(k) is str and (k == "docstatus" or type(v) in (str, int, bool, float, type(None)))
                     for k, v in fields.items()))
        return {**fields, "docstatus": 0}

    tables = (state.emails, state.phones, state.links)
    _require(all(type(table) is tuple for table in tables))
    return _Contact(row(state.parent), *(tuple(map(row, table)) for table in tables))


def _same_contact(left, right):
    for a, b in (
        ((left.parent,), (right.parent,)), (left.emails, right.emails),
        (left.phones, right.phones), (left.links, right.links),
    ):
        if len(a) != len(b):
            return False
        for x, y in zip(a, b):
            if x.keys() != y.keys() or any(type(x[k]) is not type(y[k]) or x[k] != y[k] for k in x):
                return False
    return True


def _baseline(raw, scope, evidence):
    state = _copy_contact(raw, int)
    parent = state.parent
    binding, email = scope.binding, scope.queued_email
    _require(
        type(evidence) is _Evidence and evidence.binding == binding
        and evidence.email == evidence.child_email == email and email.strip() == email
        and (parent["name"], parent["creation"], parent["user"], parent["email_id"])
        == (binding.contact_name, binding.contact_creation, binding.user_name, email)
        and all(_present_text(parent[key]) for key in ("owner", "modified", "modified_by"))
        and all(type(parent[key]) in (str, type(None)) for key in (
            "first_name", "middle_name", "last_name", "gender", "full_name", "company_name", "phone", "mobile_no",
        ))
        and all(_integer(parent[key], 0) for key in (
            "is_primary_contact", "pulled_from_google_contacts", "sync_with_google_contacts",
        ))
        and all(parent[key] is None or (type(parent[key]) is str and not parent[key])
                for key in ("google_contacts", "google_contacts_id"))
        and not state.links
    )
    for field, rows in (("email_ids", state.emails), ("phone_nos", state.phones)):
        _require(len({row["name"] for row in rows}) == len(rows))
        for idx, row in enumerate(rows, 1):
            _require(
                (row["parent"], row["parenttype"], row["parentfield"]) == (parent["name"], "Contact", field)
                and _integer(row["idx"], idx)
                and all(_present_text(row[key]) for key in ("name", "creation", "modified", "modified_by"))
                and type(row["owner"]) in (str, type(None))
            )
    _require(all(_present_text(row["email_id"]) and _integer(row["is_primary"], 0, 1) for row in state.emails))
    _require(tuple(
        (row["name"], row["creation"], row["email_id"], row["is_primary"])
        for row in state.emails if row["is_primary"] or row["email_id"] == email
    ) == ((evidence.child_name, evidence.child_creation, email, 1),))
    _require(all(_present_text(row["phone"]) and all(_integer(row[key], 0, 1)
                 for key in ("is_primary_phone", "is_primary_mobile_no")) for row in state.phones))
    _require(all(sum(row[key] for row in state.phones) <= 1 for key in ("is_primary_phone", "is_primary_mobile_no")))
    return state


def _draft_audit(draft):
    _require(
        type(draft) is _Draft and type(draft.action) is str and draft.action == "save"
        and _present_text(draft.original_modified) and _present_text(draft.stamp)
        and type(draft.new_phones) is tuple and all(_present_text(name) for name in draft.new_phones)
    )
    return draft.original_modified, draft.stamp, draft.new_phones


def _expected(base, queued, actor, trace):
    parent = base.parent
    original, stamp, new_phones = trace
    _require(original == parent["modified"] and stamp != original)
    audit = dict(modified=stamp, modified_by=actor)
    proposed = dict(parent, **audit, first_name=queued.first_name, last_name=queued.last_name, gender=queued.gender)
    emails = tuple(dict(row, **audit, owner=row["owner"] or parent["owner"]) for row in base.emails)
    phones = [dict(row, **audit, owner=row["owner"] or parent["owner"]) for row in base.phones]
    names = iter(new_phones)
    added = {row["name"] for row in phones}
    for number, flag in ((queued.phone, "is_primary_phone"), (queued.mobile_no, "is_primary_mobile_no")):
        if not number or any(row["phone"] == number for row in phones):
            continue
        name = next(names)
        _require(name not in added)
        added.add(name)
        # Native _set_defaults supplies the session owner before audit fallback.
        row = dict(
            name=name, parent=parent["name"], parenttype="Contact", parentfield="phone_nos", idx=len(phones) + 1,
            owner=actor, creation=parent["creation"], docstatus=0, phone=number,
            is_primary_phone=0, is_primary_mobile_no=0, **audit,
        )
        row[flag] = not any(previous[flag] == 1 for previous in phones)
        phones.append(row)
    _require(next(names, None) is None)

    # No link, owner discovery, primary-party or Google transformations admitted.
    validated = dict(proposed, full_name=" ".join(filter(None, (
        (value or "").strip() for value in (queued.first_name, parent["middle_name"], queued.last_name)
    ))))
    for field in ("phone", "mobile_no"):
        validated[field] = next((row["phone"] for row in phones if row["is_primary_" + field] == 1), "")
    stored_phones = tuple(
        dict(row, is_primary_phone=int(row["is_primary_phone"]), is_primary_mobile_no=int(row["is_primary_mobile_no"]))
        for row in phones
    )
    return (
        _Contact(proposed, emails, tuple(phones), ()),
        _Contact(validated, emails, tuple(phones), ()),
        _Contact(validated, emails, stored_phones, ()),
    )


class _WorkerAttempt:
    """Single-use gate; injected readers are private, synchronous offline proofs.

    Frame must originate from a trusted per-execution slot, not job data. The
    epoch identifies uninterrupted active writer transaction/lock continuity,
    not merely a session transaction flag. The slot must route nested callbacks
    through this same gate. No default path supplies any of these proofs.

    Candidate reader observes the actual Contact name on the supplied document
    at each enrolled miss checkpoint, including after an insert becomes stored.
    Registry trust reader derives all three DB-equivalent tokens from supplied
    exact identities and returns scope/version/key/keys/locked C2 evidence and
    independent registry restore continuity. Baseline
    reader supplies the complete locked and uniquely mapped Contact; readback
    supplies a fresh complete current read on the same writer. Draft reader
    supplies detached controller fields, native save action/original revision/
    audit time, and ordered names proven to be the only local child rows
    (new native phone rows; no reclassified existing rows).
    All projections must include every persisted field/table and preserve
    scalar types, except lossless timestamps and the separate native status.
    """

    def __init__(
        self, *, frame=None, candidate=None, registry=None, baseline=None,
        current_user=None, draft=None, readback=None, native_status_type=None,
    ):
        self._frame = frame
        self._candidate = candidate
        self._registry = registry
        self._baseline = baseline
        self._current_user = current_user
        self._draft = draft
        self._readback = readback
        self._native_status_type = native_status_type
        self._phase = 0
        self._busy = False
        self._pinned = self._decision = self._miss_name = self._write = self._audit = None

    def _before_validate(self, document):
        return self._step(0, document)

    def _before_save(self, document):
        return self._step(1, document)

    def _on_update(self, document):
        return self._step(2, document)

    def _context(self, document):
        frame = self._frame()
        _require(type(frame) is _Frame and frame.document is document and document is not None)
        if frame.native_job is False:
            _require(frame.method is None or (_present_text(frame.method) and frame.method != _METHOD))
            return frame
        _require(
            frame.native_job is True and type(frame.method) is str and frame.method == _METHOD
            and frame.job is not None and frame.connection is not None and frame.cursor is not None
            and frame.epoch is not None and _integer(frame.depth, 1)
            and _present_text(frame.site) and _present_text(frame.live_actor)
            and (frame.actor is None or (_present_text(frame.actor) and frame.actor == frame.live_actor))
            and type(frame.snapshot_kind) is str and frame.snapshot_kind in ("ordinary", "lazy")
            and type(frame.queued) is _UserSnapshot and _present_text(frame.queued.name)
            and _present_text(frame.queued.email)
        )
        return frame

    def _fence(self, document):
        now, prior = self._context(document), self._pinned
        _require(all(getattr(now, attr) is getattr(prior, attr) for attr in (
            "native_job", "protection", "job", "document", "connection", "cursor", "epoch",
        )))
        _require(all(getattr(now, attr) == getattr(prior, attr) for attr in (
            "method", "site", "depth", "actor", "live_actor", "snapshot_kind", "queued",
        )))

    def _start(self, document):
        frame = self._pinned = self._context(document)
        inputs = dict(method=frame.method, native_job=frame.native_job, protection=frame.protection)
        if frame.native_job is False or frame.protection is _Protection.NEVER_ENROLLED:
            return _classify_scope(**inputs)
        _require(frame.protection is _Protection.PROTECTED)
        candidate = self._candidate(document)
        _require(type(candidate) is _Candidate and _present_text(candidate.name) and type(candidate.is_insert) is bool)
        queued = frame.queued
        self._fence(document)
        trust = self._registry((queued.name, queued.email, candidate.name))
        _require(type(trust) is tuple and len(trust) == 6)
        scope, version, key, keys, evidence, continuity = trust
        _require(continuity is True)
        self._fence(document)
        store = _ContactStore(frame.connection, scope=scope, key_version=version, key=key, continuity=continuity)
        name_hit, email_hit, reverse_hit = store._resolve_worker(keys=keys, evidence=evidence)
        self._fence(document)
        decision = _classify_scope(
            **inputs, serialized_membership=True, queued_name=queued.name, queued_email=queued.email,
            candidate_name=candidate.name, candidate_creation=candidate.creation, is_insert=candidate.is_insert,
            name_hit=name_hit, email_hit=email_hit, reverse_hit=reverse_hit,
        )
        if decision.scope is _Scope.BYPASS:
            self._miss_name = candidate.name
        if decision.scope is not _Scope.PROTECTED:
            return decision
        # Native recursion can omit job.user. A live session is not its replacement.
        _require(frame.actor is not None)
        base = _baseline(self._baseline(decision.binding), decision, evidence)
        self._fence(document)
        current = self._current_user(queued.name)
        _require(_corroborate_snapshot(
            scope=decision, queued=queued, current=current, execution_actor=frame.actor, live_actor=frame.live_actor,
            is_insert=candidate.is_insert, contact_name=candidate.name, contact_creation=candidate.creation,
        ))
        self._fence(document)
        draft = self._draft(document)
        trace = _draft_audit(draft)
        before, validated, persisted = _expected(base, queued, frame.actor, trace)
        status = self._native_status_type
        _require(isinstance(status, type) and issubclass(status, int) and status not in (int, bool))
        _require(_same_contact(_copy_contact(draft.contact, status), before))
        self._audit = trace
        self._write = validated, persisted
        return decision

    def _step(self, phase, document):
        previous = self._phase
        # Native ignore_validate can skip before_save; admit that only for bypasses.
        skip_save = phase == 2 and previous == 1 and self._decision.scope is _Scope.BYPASS
        if not self._busy and (previous == phase or skip_save):
            self._busy = True
            try:
                if phase == 0:
                    self._decision = self._start(document)
                    _require(self._decision.scope in (_Scope.BYPASS, _Scope.PROTECTED))
                else:
                    self._fence(document)
                    if self._decision.scope is _Scope.PROTECTED:
                        if phase == 1:
                            draft = self._draft(document)
                            _require(_draft_audit(draft) == self._audit)
                            _require(_same_contact(
                                _copy_contact(draft.contact, self._native_status_type), self._write[0],
                            ))
                        else:
                            persisted = self._readback(self._decision.binding)
                            _require(_same_contact(_copy_contact(persisted, int), self._write[1]))
                    elif self._miss_name is not None:
                        candidate = self._candidate(document)
                        _require(type(candidate) is _Candidate and _present_text(candidate.name)
                                 and candidate.name == self._miss_name and type(candidate.is_insert) is bool)
                self._fence(document)
                _require(self._phase == previous)
                scope = self._decision.scope
                self._phase = phase + 1
                self._busy = False
                if phase == 2:
                    self._clear()
                return scope
            except Exception:
                pass
        self._clear()
        # Never carry ordinary provider/SQL diagnostics or request/job data.
        raise _ContactWorkerDenied("staff Contact sync denied") from None

    def _clear(self):
        self._phase = -1
        self._pinned = self._decision = self._miss_name = self._write = self._audit = None

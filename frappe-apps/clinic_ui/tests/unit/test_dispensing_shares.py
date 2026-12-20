import sys
from types import ModuleType, SimpleNamespace

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError


REQUEST = "MR-B"
FIRST = "pharmacy-a@example.test"
LAST = "pharmacy-z@example.test"
OTHER = "unrelated@example.test"


def share(name, user, **overrides):
    return {
        "name": name, "user": user, "share_doctype": "Medication Request", "share_name": REQUEST,
        "read": 1, "write": 0, "submit": 0, "share": 0, "everyone": 0,
        "notify_by_email": 1, **overrides,
    }


@pytest.fixture
def native(monkeypatch):
    state = SimpleNamespace(
        snapshot=[share("other", OTHER, write=1)], current=[share("other", OTHER, write=1)],
        fresh={FIRST: 0, LAST: 0}, cached={FIRST: 0, LAST: 0},
        reads=[], adds=[], denied=False, lose_response=False, compete=None,
    )

    def sql(query, params, *, as_dict):
        assert as_dict
        locked = query.endswith(" FOR UPDATE")
        if "FROM `tabUser`" in query:
            user, = params
            assert locked
            state.reads.append(("fresh", user))
            return [{"name": user, "follow_shared_documents": state.fresh[user]}] if user in state.fresh else []
        assert "FROM `tabDocShare`" in query
        assert "(user IN (" in query and "AS reviewed_user" in query
        assert "WHERE share_doctype = %s AND share_name = %s" in query
        *recipients, doctype, request = params
        assert (doctype, request) == ("Medication Request", REQUEST)
        state.reads.append("current" if locked else "snapshot")
        rows = state.current if locked else state.snapshot
        return [
            dict(row, reviewed_user=int(any(
                (row["user"] or "").lower() == recipient.lower() for recipient in recipients
            )))
            for row in rows
            if (row["share_doctype"], row["share_name"]) == (doctype, request)
        ]

    def cached_value(doctype, user, field):
        assert (doctype, field) == ("User", "follow_shared_documents")
        state.reads.append(("cached", user))
        return state.cached[user]

    def add_docshare(doctype, request, **kwargs):
        state.adds.append((doctype, request, kwargs, list(state.reads)))
        if state.denied:
            raise PermissionError("private native permission detail")
        name = f"added-{len(state.adds)}"
        row = share(name, kwargs["user"], share_doctype=doctype, share_name=request, **{
            flag: kwargs[flag] for flag in ("read", "write", "submit", "share", "everyone")
        })
        state.current.append(row)
        if state.compete is not None:
            state.compete(state.current, row)
        if state.lose_response:
            raise TimeoutError("private native failure detail")
        return SimpleNamespace(name=name)

    module = ModuleType("frappe.share")
    module.add_docshare = add_docshare
    monkeypatch.setitem(sys.modules, "frappe.share", module)
    state.gateway = SimpleNamespace(frappe=SimpleNamespace(
        db=SimpleNamespace(sql=sql), get_cached_value=cached_value,
    ))
    return state


def add(native, recipients=None):
    from clinic_ui.runtime.dispensing_shares import add_reviewed_shares

    return add_reviewed_shares(native.gateway, REQUEST, recipients if recipients is not None else [FIRST, LAST])


@pytest.mark.parametrize("collection", [list, tuple])
def test_native_named_read_only_adds_after_all_preflight_and_independent_readback(native, collection):
    unrelated = share("unrelated-request", LAST, share_name="MR-A", write=1)
    native.current.append(unrelated)
    native.snapshot.append(unrelated.copy())

    assert add(native, collection([LAST, FIRST])) == ("added-1", "added-2")

    assert len(native.adds) == 2
    for (doctype, request, kwargs, reads), recipient in zip(native.adds, [LAST, FIRST]):
        assert (doctype, request) == ("Medication Request", REQUEST)
        assert kwargs == {
            "user": recipient, "read": 1, "write": 0, "submit": 0,
            "share": 0, "everyone": 0, "notify": 0,
        }
        assert set(reads) == {
            "snapshot", "current", ("fresh", FIRST), ("cached", FIRST), ("fresh", LAST), ("cached", LAST),
        }
    assert native.reads.count("current") == 2
    assert native.reads[-1] == "current"
    assert native.current == [
        share("other", OTHER, write=1), unrelated, share("added-1", LAST), share("added-2", FIRST),
    ]


@pytest.mark.parametrize("views", [("snapshot",), ("current",), ("snapshot", "current")])
@pytest.mark.parametrize("user,overrides", [
    (LAST, {}), (LAST, {"write": 1}), (LAST.upper(), {"submit": 1}), (None, {"everyone": 1}),
])
def test_prior_grant_in_either_view_blocks_every_add(native, views, user, overrides):
    for view in views:
        getattr(native, view).append(share("existing", user, **overrides))
    before = ([row.copy() for row in native.snapshot], [row.copy() for row in native.current])

    with pytest.raises(LinkedEncounterError):
        add(native)

    assert native.adds == []
    assert (native.snapshot, native.current) == before


@pytest.mark.parametrize("problem", ["fresh", "cached", "missing"])
def test_last_recipient_follower_risk_blocks_every_add(native, problem):
    if problem == "missing":
        del native.fresh[LAST]
    else:
        getattr(native, problem)[LAST] = 1

    with pytest.raises(LinkedEncounterError):
        add(native)

    assert native.adds == []


@pytest.mark.parametrize("recipients", [[], [FIRST, FIRST], [FIRST, ""], [FIRST, "Guest"]])
def test_unsafe_recipient_list_never_calls_native_add(native, recipients):
    with pytest.raises(LinkedEncounterError):
        add(native, recipients)
    assert native.adds == []


@pytest.mark.parametrize("recipients", ["a", {FIRST: True}, {FIRST}])
def test_disallowed_recipient_collection_fails_before_sql(native, recipients):
    native.fresh["a"] = native.cached["a"] = 0
    with pytest.raises(LinkedEncounterError):
        add(native, recipients)
    assert native.reads == native.adds == []


def test_recipient_iterator_fails_before_sql_without_consuming_it(native):
    recipients = iter([FIRST, LAST])
    with pytest.raises(LinkedEncounterError):
        add(native, recipients)
    assert native.reads == native.adds == []
    assert tuple(recipients) == (FIRST, LAST)


@pytest.mark.parametrize("write", [0, 1])
def test_competing_duplicate_requires_manual_review_without_cleanup(native, write):
    competitor = share("independent", FIRST, write=write)
    native.compete = lambda rows, row: rows.append(competitor)

    with pytest.raises(LinkedEncounterError, match="manual review"):
        add(native, [FIRST])

    assert len(native.adds) == 1
    assert native.current == [share("other", OTHER, write=1), share("added-1", FIRST), competitor]


@pytest.mark.parametrize("change", [
    {"name": "other-id"}, {"user": FIRST.upper()}, {"write": 1}, {"everyone": 1},
    {"impersonate": 1}, {"impersonate": None},
])
def test_writer_acknowledgment_without_exact_persisted_row_requires_manual_review(native, change):
    native.compete = lambda rows, row: rows.__setitem__(-1, dict(row, **change))

    with pytest.raises(LinkedEncounterError, match="manual review"):
        add(native, [FIRST])

    assert len(native.adds) == 1


def test_readback_accepts_explicitly_disabled_impersonation(native):
    native.compete = lambda rows, row: row.update(impersonate=0)
    assert add(native, [FIRST]) == ("added-1",)


@pytest.mark.parametrize("denied", [False, True])
def test_native_failure_is_not_retried_or_cleaned_up(native, denied):
    native.denied = denied
    native.lose_response = not denied

    with pytest.raises(LinkedEncounterError, match="manual review") as failure:
        add(native)

    assert failure.value.__suppress_context__
    assert len(native.adds) == 1
    assert native.current == [share("other", OTHER, write=1)] + ([] if denied else [share("added-1", FIRST)])

import importlib
import json
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing, dispensing_history
from clinic_ui.runtime.frappe_gateway import Gateway


@pytest.fixture
def rpc(monkeypatch):
    state = SimpleNamespace(
        response={}, response_headers={}, message_log=[],
        flags=SimpleNamespace(disable_traceback=False, error_message=None),
    )
    frappe = SimpleNamespace(
        whitelist=lambda **options: lambda fn: fn,
        session=SimpleNamespace(user="doc@example.test", data={"csrf_token": "same-session"}),
        local=state,
        PermissionError=PermissionError,
        get_request_header=lambda name: None,
        request=SimpleNamespace(get_json=lambda **options: {}),
    )
    with patch.dict(sys.modules, {"frappe": frappe}):
        sys.modules.pop("clinic_ui.api.patients", None)
        sys.modules.pop("clinic_ui.api.dispensing", None)
        api = importlib.import_module("clinic_ui.api.dispensing")

    payload = {
        "appointment_number": "APT-A",
        "request": "MR-A",
        "version": "2026-12-20 12:00:00",
        "medication": "MED-A",
        "item_code": "ITEM-A",
        "recipients": ("pharmacy@example.test",),
    }
    calls = []

    def native_review(gateway, appointment_number, request_name):
        calls.append((appointment_number, request_name))
        assert state.response_headers["Cache-Control"] == "no-store"
        assert state.flags.disable_traceback
        state.message_log.append("private patient contact")
        state.response.update(_server_messages="private prescription", errors=["private details"])
        if state.failure is not None:
            raise state.failure
        return {
            **payload, "recipients": tuple(payload["recipients"]),
            "comment": "private comment", "phone": "private phone",
        }

    state.failure = None
    monkeypatch.setattr(api, "Gateway", lambda: Gateway(frappe))
    monkeypatch.setattr(dispensing, "review_release", native_review)
    return SimpleNamespace(api=api, frappe=frappe, calls=calls, payload=payload, state=state)


def test_ready_response_projects_only_requested_fields(rpc):
    rpc.frappe.get_request_header = lambda name: "same-session" if name == "X-Frappe-CSRF-Token" else None
    result = rpc.api.review_release(appointment_number="APT-A", request="MR-A")
    assert result == {"state": "ready", **rpc.payload}
    assert rpc.calls == [("APT-A", "MR-A")]
    assert rpc.state.message_log == []
    assert rpc.state.response == {}


@pytest.mark.parametrize("body", [
    {"appointment_number": "APT-A", "request": "MR-A", "recipients": ["other@example.test"]},
    {"appointment_number": "APT-A", "request": "MR-A", "extra": True},
    {"appointment_number": "APT-A"},
    {"appointment_number": 1, "request": "MR-A"},
    {"appointment_number": "APT-A", "request": ["MR-A"]},
])
def test_non_exact_body_refused_before_review(rpc, body):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.api.review_release(**body, csrf_token="same-session")
    assert rpc.calls == []
    assert rpc.state.response_headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("token", [None, "other-session"])
def test_requires_same_session_native_csrf_before_review(rpc, token):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        rpc.api.review_release(appointment_number="APT-A", request="MR-A", csrf_token=token)
    assert rpc.calls == []
    assert rpc.state.response_headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("failure", [
    LinkedEncounterError("unconfigured private company roster"),
    PermissionError("permission denied on private order"),
    RuntimeError("private native database message"),
])
def test_native_failures_and_message_channels_are_sanitized(rpc, failure):
    rpc.state.failure = failure
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        rpc.api.review_release(appointment_number="APT-A", request="MR-A", csrf_token="same-session")
    assert denied.value.__context__ is None
    assert rpc.calls == [("APT-A", "MR-A")]
    assert rpc.state.message_log == []
    assert rpc.state.response == {}
    assert rpc.state.response_headers["Cache-Control"] == "no-store"


@pytest.fixture
def release(rpc, monkeypatch):
    rpc.payload["recipients"] = ["pha-a@example.test", "pha-b@example.test"]
    rpc.frappe.get_request_header = lambda name: "same-session" if name == "X-Frappe-CSRF-Token" else None
    calls = []
    rollbacks = []

    def confirm(gateway, evidence):
        calls.append(evidence)
        assert rpc.state.response_headers["Cache-Control"] == "no-store"
        assert rpc.state.flags.disable_traceback
        rpc.state.message_log.append("private prescription")
        rpc.state.response.update(_server_messages="private native error")
        if rpc.state.failure is not None:
            raise rpc.state.failure
        return ("SHARE-A", "SHARE-B")

    native_confirm = dispensing.confirm_release
    rpc.frappe.db = SimpleNamespace(rollback=lambda: rollbacks.append(True))
    monkeypatch.setattr(dispensing, "confirm_release", confirm)

    def invoke(rpc_method, body=None, *, raw=None, dispatched=None, **request):
        body = rpc.payload if body is None else body
        data = json.dumps(body).encode() if raw is None else raw
        rpc.frappe.request = SimpleNamespace(
            **{"method": "POST", "args": {}, "form": {}, "is_json": True, **request},
            get_json=lambda **options: json.loads(data),
            get_data=lambda: data,
        )
        return getattr(rpc.api, rpc_method)(**(body if dispatched is None else dispatched))

    return SimpleNamespace(
        rpc=rpc, invoke=invoke, calls=calls, rollbacks=rollbacks, native_confirm=native_confirm,
    )


def test_confirmation_acknowledges_once_without_readback_or_commit(release):
    form = {"cmd": "clinic_ui.api.dispensing.confirm_release", **release.rpc.payload}
    assert release.invoke("confirm_release", dispatched=form) == {
        "state": "submitted", "appointment_number": "APT-A", "request": "MR-A",
        "version": "2026-12-20 12:00:00",
    }
    assert release.calls == [release.rpc.payload]
    assert release.rpc.calls == release.rollbacks == []
    assert release.rpc.state.message_log == []
    assert release.rpc.state.response == {}


@pytest.mark.parametrize("failure", [PermissionError("private native denial"), RuntimeError("private write")])
def test_confirmation_failure_rolls_back_without_retry_and_sanitizes(release, failure):
    release.rpc.state.failure = failure
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        release.invoke("confirm_release")
    assert denied.value.__context__ is None
    assert release.calls == [release.rpc.payload]
    assert release.rollbacks == [True]
    assert release.rpc.calls == release.rpc.state.message_log == []
    assert release.rpc.state.response == {}


@pytest.mark.parametrize("method", ["confirm_release", "release_status"])
@pytest.mark.parametrize("request_options", [
    {"method": "GET"}, {"is_json": False}, {"form": {"request": "MR-A"}},
    {"args": {"request": "MR-A"}}, {"dispatched": {"request": "MR-B"}},
    {"raw": b"{"}, {"raw": b"[]"},
    {"raw": b'{"appointment_number":"APT-A","request":"MR-B","request":"MR-A",'
            b'"version":"2026-12-20 12:00:00","medication":"MED-A","item_code":"ITEM-A",'
            b'"recipients":["pha-a@example.test","pha-b@example.test"]}'},
])
def test_release_requires_exact_json_post(release, method, request_options):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        release.invoke(method, **request_options)
    assert release.rpc.state.response_headers["Cache-Control"] == "no-store"
    assert release.calls == release.rpc.calls == release.rollbacks == []


@pytest.mark.parametrize("method", ["confirm_release", "release_status"])
@pytest.mark.parametrize("overrides", [
    {"state": "ready"}, {"user": "doc@example.test"}, {"notify_by_email": 1},
    {"share_names": ["SHARE-A"]}, {"recipients": "pha-a@example.test"},
    {"recipients": []}, {"recipients": ["pha-a@example.test"] * 2},
    {"recipients": ["pha-a@example.test", 1]}, {"version": 1}, {"item_code": ""},
    {"csrf_token": "same-session"}, {"cmd": "clinic_ui.api.dispensing.confirm_release"},
])
def test_release_rejects_invalid_evidence_before_native_dispatch(release, method, overrides):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        release.invoke(method, {**release.rpc.payload, **overrides})
    assert release.calls == release.rpc.calls == release.rollbacks == []


@pytest.mark.parametrize("method", ["confirm_release", "release_status"])
@pytest.mark.parametrize("token", [None, "other-session"])
def test_release_requires_native_csrf_header(release, method, token):
    release.rpc.frappe.get_request_header = lambda name: token
    with pytest.raises(PermissionError, match="^Not permitted$"):
        release.invoke(method)
    assert release.calls == release.rpc.calls == release.rollbacks == []


@pytest.fixture
def history_rpc(release, monkeypatch):
    calls = []
    result = {
        "items": [{
            "request": "MR-B", "version": "v1", "company": "A",
            "medication": "MED-B", "item_code": "ITEM-A", "status": "on hold",
        }],
        "has_more": True, "manual_review": True,
    }

    def read(gateway, offset):
        calls.append(offset)
        state = release.rpc.state
        assert state.response_headers["Cache-Control"] == "no-store"
        assert state.flags.disable_traceback
        state.message_log.append("private patient contact")
        state.response.update(_server_messages="private prescription", errors=["private details"])
        if state.failure is not None:
            raise state.failure
        return result

    monkeypatch.setattr(dispensing_history, "shared_history", read, raising=False)
    return SimpleNamespace(
        invoke=lambda body, **options: release.invoke("shared_history", body, **options),
        calls=calls, result=result, rpc=release.rpc, rollbacks=release.rollbacks,
    )


def test_shared_history_returns_page_without_native_message_channels(history_rpc):
    assert history_rpc.invoke({"offset": 20}, dispatched={
        "cmd": "clinic_ui.api.dispensing.shared_history", "offset": 20,
    }) == history_rpc.result
    assert history_rpc.calls == [20]
    assert history_rpc.rpc.state.message_log == history_rpc.rollbacks == []
    assert history_rpc.rpc.state.response == {}


@pytest.mark.parametrize("body", [
    {}, {"offset": -1}, {"offset": True}, {"offset": False}, {"offset": 2.0}, {"offset": "0"},
    {"offset": None}, {"offset": []}, {"offset": 0, "user": "other@example.test"},
    {"offset": 0, "cmd": "clinic_ui.api.dispensing.shared_history"},
    {"offset": 0, "csrf_token": "same-session"},
])
def test_shared_history_requires_exact_nonnegative_json_integer(history_rpc, body):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        history_rpc.invoke(body)
    assert history_rpc.calls == []
    assert history_rpc.rpc.state.response_headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("options", [
    {"method": "GET"}, {"is_json": False}, {"args": {"offset": 0}}, {"form": {"offset": 0}},
    {"raw": b"{"}, {"raw": b"[]"}, {"raw": b'{"offset":1,"offset":0}'},
    {"dispatched": {"offset": 20}},
])
def test_shared_history_requires_unambiguous_json_post(history_rpc, options):
    with pytest.raises(PermissionError, match="^Not permitted$"):
        history_rpc.invoke({"offset": 0}, **options)
    assert history_rpc.calls == []


@pytest.mark.parametrize("token", [None, "other-session"])
def test_shared_history_requires_native_csrf_header(history_rpc, token):
    history_rpc.rpc.frappe.get_request_header = lambda name: token
    with pytest.raises(PermissionError, match="^Not permitted$"):
        history_rpc.invoke({"offset": 0})
    assert history_rpc.calls == []
    assert history_rpc.rpc.state.response_headers["Cache-Control"] == "no-store"


def test_shared_history_outer_failure_is_sanitized_not_empty(history_rpc):
    history_rpc.rpc.state.failure = RuntimeError("private native database message")
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        history_rpc.invoke({"offset": 0})
    assert denied.value.__context__ is None
    assert history_rpc.calls == [0]
    assert history_rpc.rpc.state.message_log == history_rpc.rollbacks == []
    assert history_rpc.rpc.state.response == {}
    assert history_rpc.rpc.state.response_headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("method", ["confirm_release", "release_status"])
def test_release_denies_native_impersonation_with_valid_csrf_before_dispatch(release, method):
    release.rpc.frappe.session.data["impersonated_by"] = "private-operator@example.test"
    release.rpc.state.message_log.append("private session origin")
    release.rpc.state.response.update(_server_messages="private session origin")
    queries = []

    def sql(*args, **kwargs):
        queries.append(args)
        return []

    release.rpc.frappe.db.sql = sql
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        release.invoke(method)
    assert denied.value.__context__ is None
    assert release.calls == release.rpc.calls == queries == release.rollbacks == []
    assert release.rpc.state.message_log == []
    assert release.rpc.state.response == {}
    assert release.rpc.state.response_headers["Cache-Control"] == "no-store"
    assert release.rpc.state.flags.disable_traceback


@pytest.mark.parametrize("method", ["confirm_release", "release_status"])
@pytest.mark.parametrize("recipients", [
    ["pha-b@example.test", "pha-a@example.test"],
    ["pha-a@example.test", "pha-new@example.test"],
])
def test_release_rejects_changed_reviewed_order_or_membership(release, monkeypatch, method, recipients):
    if method == "confirm_release":
        monkeypatch.setattr(dispensing, "confirm_release", release.native_confirm)
        monkeypatch.setattr(dispensing, "_reviewed_release", lambda *args, **kwargs: {
            **release.rpc.payload, "recipients": tuple(release.rpc.payload["recipients"]),
        })
        monkeypatch.setattr(dispensing, "add_reviewed_shares", lambda *args: pytest.fail("unexpected share"))
    with pytest.raises(PermissionError, match="^Not permitted$"):
        release.invoke(method, {**release.rpc.payload, "recipients": recipients})
    assert not release.calls
    assert release.rollbacks == ([True] if method == "confirm_release" else [])


def test_status_preserves_native_denial_without_querying_shares(release):
    release.rpc.state.failure = PermissionError("private request")
    with pytest.raises(PermissionError, match="^Not permitted$") as denied:
        release.invoke("release_status")
    assert denied.value.__context__ is None
    assert release.rpc.state.message_log == []
    assert release.rpc.state.response == {}
    assert release.calls == release.rollbacks == []


@pytest.fixture
def shares(release):
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE `tabDocShare` (share_doctype TEXT COLLATE NOCASE, "
            "share_name TEXT COLLATE NOCASE, user TEXT COLLATE NOCASE, owner TEXT, "
            "read INTEGER, write INTEGER, submit INTEGER, share INTEGER, everyone INTEGER, "
            "impersonate INTEGER, notify_by_email INTEGER)"
        )

        def add(user, **overrides):
            record = {
                "share_doctype": "Medication Request", "share_name": "MR-A", "user": user,
                "owner": "doc@example.test", "read": 1, "write": 0, "submit": 0, "share": 0,
                "everyone": 0, "impersonate": 0, "notify_by_email": 0, **overrides,
            }
            db.execute("INSERT INTO `tabDocShare` VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", tuple(record.values()))

        def sql(query, params, *, as_dict):
            assert as_dict and params
            db.execute("PRAGMA query_only = ON")
            try:
                return [dict(row) for row in db.execute(query.replace("%s", "?"), params)]
            finally:
                db.execute("PRAGMA query_only = OFF")

        release.rpc.frappe.db.sql = sql
        yield add


def test_status_reads_separately_after_uncertain_response_without_replaying(release, shares):
    release.invoke("confirm_release")  # Response is not supplied to the later status request.
    shares("pha-a@example.test", notify_by_email=1)
    shares("pha-b@example.test")
    shares("unreviewed@example.test")
    shares("pha-a@example.test", share_name="MR-B")
    expected = {"appointment_number": "APT-A", "request": "MR-A", "version": "2026-12-20 12:00:00"}
    assert release.invoke("release_status") == {"state": "access_present", **expected}
    shares("PHA-A@example.test")  # Later independent writer, native-collation duplicate.
    assert release.invoke("release_status") == {"state": "manual_review", **expected}
    assert release.calls == [release.rpc.payload]
    assert release.rpc.calls == [("APT-A", "MR-A")] * 2
    assert release.rollbacks == []
    assert release.rpc.state.message_log == []
    assert release.rpc.state.response == {}


@pytest.mark.parametrize("second_rows", [
    [], [("pha-b@example.test", {}), ("pha-b@example.test", {})],
    [("PHA-B@example.test", {})], [("pha-b@example.test", {"share_name": "mr-a"})],
    [("pha-b@example.test", {"share_doctype": "medication request"})],
    [("pha-b@example.test", {"owner": "DOC@example.test"})],
    [("pha-b@example.test", {"owner": "other@example.test"})],
    [("pha-b@example.test", {"read": 0})], [("pha-b@example.test", {"write": 1})],
    [("pha-b@example.test", {"submit": 1})], [("pha-b@example.test", {"share": 1})],
    [("pha-b@example.test", {"impersonate": 1})],
    [("pha-b@example.test", {}), (None, {"everyone": 1})],
])
def test_status_requires_one_exact_doctor_owned_read_only_share_per_recipient(release, shares, second_rows):
    shares("pha-a@example.test")
    for user, overrides in second_rows:
        shares(user, **overrides)
    assert release.invoke("release_status") == {
        "state": "manual_review", "appointment_number": "APT-A", "request": "MR-A",
        "version": "2026-12-20 12:00:00",
    }
    assert release.calls == release.rollbacks == []

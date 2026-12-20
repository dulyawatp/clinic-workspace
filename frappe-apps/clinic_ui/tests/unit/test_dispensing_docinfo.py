import sys
from types import ModuleType, SimpleNamespace

import pytest


DOCTYPE = "Medication Request"
NAME = "MR-TEST"
PRIVATE = "synthetic private native detail"


class AttrDict(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


class FrappeStub:
    _dict = AttrDict

    def __init__(self):
        self.local = SimpleNamespace(
            response=AttrDict(message={"keep": True}, http_status_code=202),
            response_headers={"X-Caller": "keep"},
            message_log=["caller message"],
            error_log=[{"exc": "caller error"}],
            debug_log=["caller debug"],
            flags=AttrDict(error_message="caller error message"),
        )
        self.session = SimpleNamespace(user="pharmacy@example.test")
        self.readers = {self.session.user}

    @property
    def response(self):
        return self.local.response

    def has_permission(self, doctype, *, ptype, doc):
        assert doctype == DOCTYPE and ptype == "read" and doc.name == NAME
        allowed = self.session.user in self.readers
        logs = self.local.flags.has_permission_check_logs
        if not allowed and logs is not None:
            logs.append(PRIVATE)
        return allowed


@pytest.fixture
def native(monkeypatch):
    frappe = FrappeStub()
    state = SimpleNamespace(
        frappe=frappe,
        request=SimpleNamespace(doctype=DOCTYPE, name=NAME, docstatus=1, owner="doctor@example.test"),
        calls=[],
        failure=False,
    )
    state.docinfo = AttrDict(
        doctype=DOCTYPE, name=NAME, comments=[{"content": PRIVATE}],
        shared=[AttrDict(share_doctype=DOCTYPE, share_name=NAME, name="SHARE-TEST", read=1)],
        versions=[AttrDict(name="VERSION-TEST", owner="doctor@example.test",
                           creation="2026-12-20 12:00:00.000000", data='{"changed":[]}')],
    )

    def get_docinfo(*, doctype, name):
        state.calls.append((doctype, name))
        frappe.response.update(docinfo=state.docinfo, docs=[PRIVATE], http_status_code=403)
        frappe.local.response_headers["X-Native"] = PRIVATE
        frappe.local.message_log.append(PRIVATE)
        frappe.local.error_log.append({"exc": PRIVATE})
        frappe.local.debug_log.append(PRIVATE)
        frappe.local.flags.error_message = PRIVATE
        if state.failure:
            raise PermissionError(PRIVATE)

    state.load = ModuleType("frappe.desk.form.load")
    state.load.get_docinfo = get_docinfo
    monkeypatch.setitem(sys.modules, state.load.__name__, state.load)
    return state


def release(native):
    from clinic_ui.runtime.dispensing_docinfo import release_docinfo

    return release_docinfo(native.frappe, native.request)


def assert_restored(local, original):
    for key, value in original.items():
        assert getattr(local, key) is value
        assert PRIVATE not in repr(value)
    assert local.response == {"message": {"keep": True}, "http_status_code": 202}


def test_returns_only_native_evidence_and_restores_concrete_response(native):
    local = native.frappe.local
    original = vars(local).copy()
    shares, versions = release(native)
    assert native.calls == [(DOCTYPE, NAME)]
    assert isinstance(shares, list) and shares[0] is native.docinfo.shared[0]
    assert isinstance(versions, list) and versions[0] is native.docinfo.versions[0]
    assert PRIVATE not in repr((shares, versions))
    assert_restored(local, original)


def test_empty_native_collections_are_valid(native):
    native.docinfo.update(shared=[], versions=[])
    assert release(native) == ([], [])


def test_owner_without_current_session_read_cannot_get_docinfo(native):
    native.frappe.session.user = native.request.owner
    with pytest.raises(ValueError, match="unavailable"):
        release(native)
    assert native.calls == []


def test_denied_read_cannot_mutate_caller_permission_logs(native):
    local = native.frappe.local
    caller_logs = ["caller permission check"]
    local.flags.has_permission_check_logs = caller_logs
    native.frappe.readers.clear()

    with pytest.raises(ValueError, match="unavailable"):
        release(native)

    assert native.calls == []
    assert local.flags.has_permission_check_logs is caller_logs
    assert caller_logs == ["caller permission check"]


@pytest.mark.parametrize(("field", "value"), [
    ("doctype", "Patient"), ("docstatus", 0), ("docstatus", 2), ("docstatus", True),
    ("docstatus", 1.0), ("name", None), ("name", " "), ("name", " MR-TEST"), ("name", 1),
])
def test_invalid_request_never_reaches_native_loader(native, field, value):
    setattr(native.request, field, value)
    with pytest.raises(ValueError, match="unavailable"):
        release(native)
    assert native.calls == []


@pytest.mark.parametrize(("field", "replacement"), [
    ("doctype", "medication request"), ("name", "mr-test"), ("shared", None),
    ("shared", {}), ("shared", [None]), ("shared", [{"share_doctype": DOCTYPE}]),
    ("shared", [{"share_doctype": DOCTYPE, "share_name": "mr-test"}]),
    ("shared", [{"share_doctype": "Patient", "share_name": NAME}]),
    ("versions", None), ("versions", ()), ("versions", [PRIVATE]),
])
def test_malformed_native_response_fails_closed_and_restores(native, field, replacement):
    original = vars(native.frappe.local).copy()
    native.docinfo[field] = replacement
    with pytest.raises(ValueError, match="unavailable"):
        release(native)
    assert_restored(native.frappe.local, original)


def test_missing_docinfo_fails_closed_without_reusing_outer_value(native):
    outer = native.frappe.local.response
    outer["docinfo"] = native.docinfo
    native.load.get_docinfo = lambda **_: None
    with pytest.raises(ValueError, match="unavailable"):
        release(native)
    assert native.frappe.response is outer
    assert outer["docinfo"] is native.docinfo


def test_native_failure_does_not_expose_message_or_retained_exception(native):
    original = vars(native.frappe.local).copy()
    native.failure = True
    with pytest.raises(ValueError, match="unavailable") as error:
        release(native)
    assert PRIVATE not in str(error.value)
    assert error.value.__context__ is None
    assert error.value.__cause__ is None
    assert_restored(native.frappe.local, original)


def test_nested_native_read_restores_innermost_then_original_response(native):
    local = native.frappe.local
    original = vars(local).copy()
    load = native.load.get_docinfo

    def nested_load(**kwargs):
        scope = vars(local).copy()
        local.response["before_inner"] = True
        native.load.get_docinfo = load
        release(native)
        for key, value in scope.items():
            assert getattr(local, key) is value
        assert local.response == {"before_inner": True}
        load(**kwargs)

    native.load.get_docinfo = nested_load
    release(native)
    assert native.calls == [(DOCTYPE, NAME), (DOCTYPE, NAME)]
    assert_restored(local, original)

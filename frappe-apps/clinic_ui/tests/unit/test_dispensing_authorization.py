import json
import re
from copy import deepcopy

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_authorization as authorization

from .test_dispensing import visit


FIELD = "custom_dispensing_release"
EVIDENCE = ("appointment_number", "request", "version", "medication", "item_code", "recipients", "review_token")
REVIEW_ERROR = "^dispensing authorization review unavailable$"
CONFIRM_ERROR = "^dispensing authorization confirmation unavailable$"


def version(owner, changes, name="VER-1"):
    return {
        "name": name, "owner": owner, "creation": "2026-12-20 12:00:02",
        "data": json.dumps({
            "changed": changes, "added": [], "removed": [], "row_changed": [],
            "data_import": None, "updater_reference": None,
        }),
    }


@pytest.fixture
def order(visit, monkeypatch):
    actor = visit.gateway.frappe.session.user
    visit.gateway.frappe.session.data = {}
    current = visit.current_docs["Medication Request", "MR-B"]
    for request in (visit.request, current):
        request.owner = request.modified_by = actor
        request.practitioner = visit.appointment.practitioner
        request.quantity, request.qty_invoiced = 4, 0.0
        request.dosage, request.dosage_form, request.period = "DOS-A", "FORM-A", "PER-A"
        request.custom_dispensing_release = None

    visit.current_request = current
    visit.saves, visit.share_queries, visit.versions = [], [], []
    visit.native_shares = [
        {
            "name": f"SH-{i}", "owner": actor, "user": user,
            "share_doctype": "Medication Request", "share_name": "MR-B",
            "creation": "2026-12-20 11:59:58", "modified": "2026-12-20 11:59:59",
            "read": 1, "write": 0, "share": 0, "submit": 0, "everyone": 0,
        }
        for i, user in enumerate(visit.current_roster)
    ]
    visit.snapshot_shares = deepcopy(visit.native_shares)
    visit.current_shares = deepcopy(visit.native_shares)
    visit.docinfo_available = True
    visit.fail_save = False
    visit.denied_writes = set()

    def save():
        assert visit.locked_docs and visit.share_queries[-1] is True
        visit.saves.append(current.custom_dispensing_release)
        if visit.fail_save:
            raise RuntimeError("private native save error")
        current.modified = "2026-12-20 12:00:01"

    current.save = save
    read_fields = visit.gateway._linked_fields

    def linked_fields(doctype, fields, ptype="read"):
        if ptype == "write":
            assert doctype == "Medication Request" and tuple(fields) == (FIELD,)
            if set(fields) & visit.denied_writes:
                raise PermissionError("private write field")
        return read_fields(doctype, fields)

    visit.gateway._linked_fields = linked_fields
    other_sql = visit.gateway.frappe.db.sql

    def sql(query, params, *, as_dict=False):
        if "`tabDocShare`" not in query:
            return other_sql(query, params)
        assert as_dict and query.startswith("SELECT *, (user IN ")
        assert params == (*visit.current_roster, "Medication Request", "MR-B")
        assert "WHERE share_doctype = %s AND share_name = %s" in query
        assert " AND (user" not in query
        locked = query.endswith(" FOR UPDATE")
        visit.share_queries.append(locked)
        rows = visit.current_shares if locked else visit.snapshot_shares
        return [
            dict(row, reviewed_user=int(row["user"].casefold() in visit.current_roster))
            for row in rows
        ]

    visit.gateway.frappe.db.sql = sql

    def docinfo(frappe, request):
        assert frappe is visit.gateway.frappe
        assert request is visit.current_docs["Medication Request", "MR-B"] or request is visit.request
        if not visit.docinfo_available:
            raise ValueError("private native docinfo")
        return deepcopy(visit.native_shares), deepcopy(visit.versions)

    monkeypatch.setattr(authorization, "release_docinfo", docinfo)
    return visit


def review(order):
    return authorization.review_authorization(order.gateway, "APT-A", "MR-B")


def ready_evidence(order):
    ready = review(order)
    assert ready["state"] == "ready"
    return {key: ready[key] for key in EVIDENCE}


def test_review_projects_only_authorized_prescription_and_opaque_token(order):
    view = review(order)
    assert view == {
        "state": "ready", "appointment_number": "APT-A", "request": "MR-B",
        "version": "2026-12-20 12:00:00", "medication": "MED-B", "item_code": "ITEM-A",
        "recipients": ["pha-a@example.test", "pha-b@example.test"], "quantity": 4,
        "dosage": "DOS-A", "dosage_form": "FORM-A", "period": "PER-A",
        "comment": "private comment", "review_token": view["review_token"],
    }
    assert re.fullmatch(r"[0-9a-f]{64}", view["review_token"])
    assert order.share_queries == [False]
    assert not order.saves and not order.writes and not order.locked_docs


@pytest.mark.parametrize("access", [
    "wrong-owner", "different-prescriber", "read", "write", "submit", "quantity-field",
    "marker-field-read", "marker-field-write", "impersonated", "wrong-workspace",
])
def test_review_denies_without_exact_native_owner_and_field_rights(order, access):
    if access == "wrong-owner":
        order.request.owner = "other@example.test"
    elif access == "different-prescriber":
        order.request.practitioner = "DOC-other"
    elif access in {"read", "write", "submit"}:
        order.denied.add(("Medication Request", access))
    elif access in {"quantity-field", "marker-field-read"}:
        order.inaccessible_fields.add(("Medication Request", "quantity" if access == "quantity-field" else FIELD))
    elif access == "marker-field-write":
        order.denied_writes.add(FIELD)
    elif access == "impersonated":
        order.gateway.frappe.session.data["impersonated_by"] = "other@example.test"
    else:
        order.selected = "PHA"
    with pytest.raises(LinkedEncounterError, match=REVIEW_ERROR):
        review(order)
    assert not order.saves and not order.share_queries


@pytest.mark.parametrize("field", ["patient", "company"])
def test_review_denies_request_that_no_longer_matches_visit_when_reloaded(order, monkeypatch, field):
    fresh = deepcopy(order.request)
    setattr(fresh, field, "another-identity")
    order.current_docs["Medication Request", "MR-B"] = fresh
    get_doc = order.gateway.frappe.get_doc
    requests = iter([order.request, fresh])

    def reload_request(doctype, name, *, for_update=False):
        if (doctype, name) == ("Medication Request", "MR-B"):
            return next(requests)
        return get_doc(doctype, name, for_update=for_update)

    monkeypatch.setattr(order.gateway.frappe, "get_doc", reload_request)
    with pytest.raises(LinkedEncounterError, match=REVIEW_ERROR):
        review(order)
    assert not order.saves and not order.share_queries


def test_confirmation_mutates_only_locked_request_and_never_replays(order):
    expected = ready_evidence(order)
    before = vars(order.current_request).copy()
    assert authorization.confirm_authorization(order.gateway, expected) is None
    assert len(order.saves) == 1 and order.saves[0].startswith("v1:2026-12-20T12:00:00.000000:")
    assert order.saves[0] != expected["review_token"]
    assert vars(order.current_request) == {
        **before, FIELD: order.saves[0], "modified": "2026-12-20 12:00:01",
    }
    assert order.request.custom_dispensing_release is None
    assert order.share_queries == [False, False, True] and not order.writes
    order.locked_docs.clear()
    with pytest.raises(LinkedEncounterError, match=CONFIRM_ERROR):
        authorization.confirm_authorization(order.gateway, expected)
    assert len(order.saves) == 1


@pytest.mark.parametrize("drift", [
    "quantity", "comment", "prior-version", "marker", "owner", "submit-right",
    "current-share-drift", "current-duplicate", "snapshot-only-drift",
    "extra-field", "raw-marker-token", "roster",
])
def test_confirmation_refuses_drift_and_unreviewed_fields(order, drift):
    expected = ready_evidence(order)
    if drift == "quantity":
        order.current_request.quantity += 1
    elif drift == "comment":
        order.current_request.comment += " "
    elif drift == "prior-version":
        order.current_request.modified = "2026-12-20 12:00:01"
    elif drift == "marker":
        order.current_request.custom_dispensing_release = "unknown"
    elif drift == "owner":
        order.current_request.owner = "other@example.test"
    elif drift == "submit-right":
        order.denied.add(("Medication Request", "submit"))
    elif drift == "current-share-drift":
        order.current_shares[0]["modified"] = "2026-12-20 12:00:02"
    elif drift == "current-duplicate":
        order.current_shares.append(dict(order.current_shares[0], name="SH-duplicate"))
    elif drift == "snapshot-only-drift":
        order.snapshot_shares[0]["modified"] = "2026-12-20 12:00:02"
    elif drift == "extra-field":
        expected["quantity"] = 4
    elif drift == "raw-marker-token":
        expected["review_token"] = "v1:2026-12-20T12:00:00.000000:" + "0" * 64
    else:
        order.current_roster = order.current_roster[:1]
    with pytest.raises(LinkedEncounterError, match=CONFIRM_ERROR):
        authorization.confirm_authorization(order.gateway, expected)
    assert not order.saves and not order.writes


@pytest.mark.parametrize("defect", [
    "duplicate-collated-user", "collated-request", "missing-recipient", "unreviewed-recipient",
    "native-extra-row", "native-unavailable", "historical-marker", "malformed-history", "invalid-dosage",
])
def test_ambiguous_evidence_returns_only_manual_review(order, defect):
    if defect == "duplicate-collated-user":
        order.snapshot_shares.append(dict(order.snapshot_shares[0], name="SH-extra", user="PHA-A@example.test"))
    elif defect == "collated-request":
        order.snapshot_shares[0]["share_name"] = "mr-b"
    elif defect == "missing-recipient":
        order.snapshot_shares.pop()
    elif defect == "unreviewed-recipient":
        order.snapshot_shares.append(dict(order.snapshot_shares[0], name="SH-extra", user="out@example.test"))
    elif defect == "native-extra-row":
        order.native_shares.append(dict(order.native_shares[0], name="SH-extra"))
    elif defect == "native-unavailable":
        order.docinfo_available = False
    elif defect == "historical-marker":
        order.versions.append(version(order.request.owner, [[FIELD, "prev marker", None]]))
    elif defect == "invalid-dosage":
        order.request.dosage = " not-an-exact-dosage "
    else:
        bad = version(order.request.owner, [["comment", None, "older"]])
        bad["data"] = "private malformed data"
        order.versions.append(bad)
    assert review(order) == {
        "state": "manual_review", "appointment_number": "APT-A", "request": "MR-B",
        "version": "2026-12-20 12:00:00",
    }
    assert not order.saves and not order.writes


def test_ready_accepts_ordinary_older_history_and_null_comment(order):
    order.versions.append(version(order.request.owner, [["comment", "older", None]]))
    order.request.comment = None
    view = review(order)
    assert view["state"] == "ready" and view["comment"] is None


@pytest.mark.parametrize(("defect", "state"), [
    (None, "recorded"), ("missing-native-version", "manual_review"), ("share-changed", "manual_review"),
])
def test_fresh_read_reports_recorded_only_after_exact_native_verification(order, defect, state):
    expected = ready_evidence(order)
    authorization.confirm_authorization(order.gateway, expected)
    order.request.custom_dispensing_release = order.saves[0]
    order.request.modified = order.current_request.modified
    if defect != "missing-native-version":
        order.versions.append(version(order.request.owner, [[FIELD, None, order.saves[0]]]))
    if defect == "share-changed":
        order.native_shares[0]["modified"] = order.snapshot_shares[0]["modified"] = "2026-12-20 12:00:03"
    assert review(order) == {
        "state": state, "appointment_number": "APT-A", "request": "MR-B",
        "version": "2026-12-20 12:00:01",
    }
    assert len(order.saves) == 1 and not order.writes


def test_uncertain_native_save_is_generic_and_not_retried(order):
    expected = ready_evidence(order)
    order.fail_save = True
    with pytest.raises(LinkedEncounterError, match=CONFIRM_ERROR):
        authorization.confirm_authorization(order.gateway, expected)
    assert len(order.saves) == 1 and not order.writes

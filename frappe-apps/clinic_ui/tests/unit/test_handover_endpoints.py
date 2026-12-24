import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from clinic_ui.endpoints import dispensing


REVIEW = {"invoice": "INV-1"}
STATUS = {**REVIEW, "request": "MR-1"}
CONFIRM = {**STATUS, "review_token": "a" * 64}
ROW = dict(request="MR-1", patient_name="Test", medication="Medicine", item_code="ITEM",
           quantity=1, stock_uom="Nos", warehouse="Stores", review_token="a" * 64)


@pytest.fixture
def context(monkeypatch):
    gateway = Mock()
    gateway.frappe.session.data = {}
    gateway.deny.side_effect = PermissionError
    gateway.csrf_token_valid.side_effect = lambda token: token == "csrf"
    monkeypatch.setattr(dispensing.dispensing_history, "_require_pharmacy_actor", Mock(return_value="staff"))
    review = Mock(return_value=[ROW])
    submit = Mock(return_value="DN-1")
    status = Mock(return_value="DN-1")
    monkeypatch.setitem(sys.modules, "clinic_ui.runtime.dispensing_handover",
                        SimpleNamespace(review_handover=review))
    monkeypatch.setitem(sys.modules, "clinic_ui.runtime.dispensing_delivery",
                        SimpleNamespace(submit_handover=submit, handover_status=status,
                                        submit_handovers=submit, handovers_status=status))
    return gateway, review, submit, status


SELECTIONS = [{"request": "MR-2", "review_token": "b" * 64},
              {"request": "MR-1", "review_token": "a" * 64}]


def test_group_confirm_once_and_reconcile_exact_set(context):
    gateway, _, submit, status = context
    lookup = dict(REVIEW, requests=["MR-2", "MR-1"])
    expected = dict(lookup, state="delivered", delivery_note="DN-1")
    assert dispensing.confirm_handover(gateway, dict(REVIEW, selections=SELECTIONS), "csrf") == expected
    assert dispensing.handover_status(gateway, lookup, "csrf") == expected
    status.assert_called_once_with(gateway, "INV-1", lookup["requests"])
    status.return_value = None
    assert dispensing.handover_status(gateway, lookup, "csrf") == {"state": "unavailable"}
    submit.assert_called_once_with(gateway, "INV-1", SELECTIONS)
    gateway.reset_native_read_snapshot.assert_called_once()


@pytest.mark.parametrize("body", [
    dict(REVIEW, selections=[]), dict(CONFIRM, selections=SELECTIONS),
    dict(REVIEW, selections=[*SELECTIONS, SELECTIONS[0]]),
    dict(REVIEW, selections=[SELECTIONS[0], dict(SELECTIONS[1], qty=2)]),
    dict(REVIEW, selections=[SELECTIONS[0], dict(SELECTIONS[1], batch_no="LOT-A")]),
    dict(REVIEW, selections=[SELECTIONS[0], dict(SELECTIONS[1], expiry_date=None)]),
    dict(REVIEW, selections=[SELECTIONS[0], dict(SELECTIONS[1], review_token="")]),
    dict(REVIEW, requests=["MR-1", "MR-1"]), dict(REVIEW, requests=["MR-1", None]),
])
def test_invalid_group_never_dispatches(context, body):
    gateway, _, submit, status = context
    method = dispensing.handover_status if "requests" in body else dispensing.confirm_handover
    with pytest.raises(PermissionError):
        method(gateway, body, "csrf")
    submit.assert_not_called()
    status.assert_not_called()


def test_group_failure_rolls_back_all_lines(context):
    gateway, _, submit, _ = context
    submit.side_effect = ValueError
    with pytest.raises(PermissionError):
        dispensing.confirm_handover(gateway, dict(REVIEW, selections=SELECTIONS), "csrf")
    gateway.rollback.assert_called_once()


@pytest.mark.parametrize("lot", [{}, {"batch_no": "LOT-A", "expiry_date": "2028-02-29"},
                                 {"batch_no": "LOT-A", "expiry_date": None}])
def test_review_then_confirm_exact_whole_line(context, lot):
    gateway, review, submit, status = context
    row = {**ROW, **lot}
    review.return_value = [row]
    assert dispensing.review_handover(gateway, REVIEW, "csrf") == dict(
        REVIEW, state="ready", rows=[row])
    review.assert_called_once_with(gateway, "INV-1")
    submit.assert_not_called()
    assert dispensing.confirm_handover(gateway, CONFIRM, "csrf") == dict(
        STATUS, state="delivered", delivery_note="DN-1")
    submit.assert_called_once_with(gateway, "INV-1", "MR-1", CONFIRM["review_token"])
    gateway.reset_native_read_snapshot.assert_called_once()
    gateway.commit.assert_not_called()
    status.assert_not_called()


def test_reconciliation_cannot_create_delivery(context):
    gateway, _, submit, status = context
    assert dispensing.handover_status(gateway, STATUS, "csrf") == dict(
        STATUS, state="delivered", delivery_note="DN-1")
    status.return_value = None
    assert dispensing.handover_status(gateway, STATUS, "csrf") == {"state": "unavailable"}
    submit.assert_not_called()


@pytest.mark.parametrize("problem", ["csrf", "audit_user", "impersonated_by", "workspace", "extra", "empty"])
def test_handover_requires_current_pharmacy_employee(context, problem):
    gateway, review, submit, status = context
    if problem in ("audit_user", "impersonated_by"):
        gateway.frappe.session.data[problem] = "someone"
    if problem == "workspace":
        dispensing.dispensing_history._require_pharmacy_actor.side_effect = ValueError
    for method, body in [(dispensing.review_handover, REVIEW), (dispensing.confirm_handover, CONFIRM),
                         (dispensing.handover_status, STATUS)]:
        if problem == "extra":
            body = dict(body, quantity=2)
        if problem == "empty":
            body = dict(body, invoice=" ")
        with pytest.raises(PermissionError):
            method(gateway, body, "bad" if problem == "csrf" else "csrf")
    for operation in (review, submit, status):
        operation.assert_not_called()


@pytest.mark.parametrize("rows", [
    [dict(ROW, amount=1)], [dict(ROW, quantity=True)], [ROW, ROW],
    [dict(ROW, review_token="bad")], [dict(ROW, quantity=0)],
    [dict(ROW, batch_no="LOT-A")], [dict(ROW, expiry_date=None)],
    [dict(ROW, batch_no=" LOT-A", expiry_date=None)],
    [dict(ROW, batch_no="LOT-A", expiry_date="2027-02-29")],
    [dict(ROW, batch_no="LOT-A", expiry_date=None, amount=1)],
])
def test_review_denies_unverified_or_private_fields(context, rows):
    gateway, review, _, _ = context
    review.return_value = rows
    with pytest.raises(PermissionError):
        dispensing.review_handover(gateway, REVIEW, "csrf")


@pytest.mark.parametrize("body", [dict(CONFIRM, review_token="bad"),
                                  dict(CONFIRM, batch_no="LOT-A"), dict(CONFIRM, expiry_date=None)])
def test_confirmation_rejects_invalid_evidence_before_submit(context, body):
    gateway, _, submit, _ = context
    with pytest.raises(PermissionError):
        dispensing.confirm_handover(gateway, body, "csrf")
    submit.assert_not_called()


def test_confirmation_rolls_back_on_ambiguous_result(context):
    gateway, _, submit, _ = context
    submit.side_effect = RuntimeError("sensitive")
    with pytest.raises(PermissionError):
        dispensing.confirm_handover(gateway, CONFIRM, "csrf")
    gateway.rollback.assert_called_once()
    gateway.strip_message_channels.assert_called()
    submit.assert_called_once()


def test_changed_pharmacy_actor_after_snapshot_reset_cannot_dispatch(context):
    gateway, _, submit, _ = context
    dispensing.dispensing_history._require_pharmacy_actor.side_effect = ["staff", "other"]
    with pytest.raises(PermissionError):
        dispensing.confirm_handover(gateway, CONFIRM, "csrf")
    gateway.reset_native_read_snapshot.assert_called_once()
    submit.assert_not_called()
    gateway.rollback.assert_called_once()


def test_missing_native_delivery_name_rolls_back_without_replay(context):
    gateway, _, submit, _ = context
    submit.return_value = None
    with pytest.raises(PermissionError):
        dispensing.confirm_handover(gateway, CONFIRM, "csrf")
    submit.assert_called_once()
    gateway.rollback.assert_called_once()

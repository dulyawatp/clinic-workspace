import json
import re
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from clinic_ui.runtime.dispensing_release_facts import release_marker, verify_release_marker


PRIOR = "2026-12-20 08:04:03.001"
FIELD = "custom_dispensing_release"


@pytest.fixture
def facts():
    request = SimpleNamespace(
        doctype="Medication Request", docstatus=1, status="active-Medication Request Status",
        name="MR-synthetic", owner="doctor@example.test", company="Synthetic Clinic",
        order_group="ENC-synthetic", patient="PAT-synthetic", practitioner="PR-synthetic",
        medication="MED-synthetic", medication_item="ITEM-synthetic", quantity=4,
        dosage="DOSE-synthetic", dosage_form="FORM-synthetic", period="PERIOD-synthetic",
        comment="  synthetic clinical note \u0e01\n", qty_invoiced=0.0,
        modified=datetime(2026, 12, 20, 8, 5), modified_by="doctor@example.test",
    )
    share = {
        "name": "SH-1", "owner": request.owner, "modified_by": request.owner,
        "creation": "2026-12-20 08:04:10", "modified": "2026-12-20 08:04:10",
        "user": "pha-z@example.test", "share_doctype": request.doctype,
        "share_name": request.name, "read": 1, "write": 0, "share": 0,
        "submit": 0, "everyone": 0, "impersonate": 0,
    }
    return request, [share, dict(share, name="SH-2", user="pha-a@example.test")]


def native_diff(changed):
    return {
        "changed": changed, "added": [], "removed": [], "row_changed": [],
        "data_import": None, "updater_reference": None,
    }


@pytest.fixture
def evidence(facts):
    request, shares = facts
    request.custom_dispensing_release = release_marker(request, shares, PRIOR)
    versions = [
        {
            "name": "VER-new", "creation": "2026-12-20 08:05:00", "owner": request.owner,
            "data": json.dumps(native_diff([[FIELD, None, request.custom_dispensing_release]])),
        },
        {
            "name": "VER-old", "creation": "2026-12-20 08:04:03", "owner": request.owner,
            "data": json.dumps(native_diff([["comment", "", request.comment]])),
        },
    ]
    return request, shares, versions


def test_marker_is_opaque_and_canonical_across_native_time_types(facts):
    request, shares = facts
    marker = release_marker(request, shares, PRIOR)
    assert re.fullmatch(r"v1:2026-12-20T08:04:03\.001000:[0-9a-f]{64}", marker)
    assert len(marker) <= 140
    assert all(value not in marker for value in (request.patient, request.comment, request.owner, shares[0]["user"]))
    reversed_shares = [
        dict(reversed(dict(share, creation=datetime(2026, 12, 20, 8, 4, 10)).items()))
        for share in reversed(shares)
    ]
    assert marker == release_marker(request, reversed_shares, datetime(2026, 12, 20, 8, 4, 3, 1000))


@pytest.mark.parametrize("blank", [None, ""])
def test_verifies_exact_native_version_with_ordinary_older_changes(evidence, blank):
    request, shares, versions = evidence
    versions[0]["data"] = json.dumps(native_diff([[FIELD, blank, request.custom_dispensing_release]]))
    assert verify_release_marker(request, shares, versions) is True


@pytest.mark.parametrize(("key", "change"), [
    ("added", [{"name": "ROW-1"}]),
    ("removed", [{"name": "ROW-1"}]),
    ("row_changed", [0, "ROW-1", [[FIELD, None, "child value"]]]),
])
@pytest.mark.parametrize("parent_field", [FIELD, "unrelated_child_table"])
def test_older_version_distinguishes_marker_from_child_table(evidence, key, change, parent_field):
    request, shares, versions = evidence
    diff = native_diff([])
    diff[key] = [[parent_field, *change]]
    versions[1]["data"] = json.dumps(diff)
    if parent_field == FIELD:
        with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
            verify_release_marker(request, shares, versions)
    else:
        assert verify_release_marker(request, shares, versions) is True


@pytest.mark.parametrize(("field", "value"), [
    ("name", "other-request"), ("owner", "someone@example.test"), ("company", "Other Clinic"),
    ("order_group", "another-encounter"), ("patient", "another-patient"),
    ("practitioner", "another-practitioner"), ("medication", "another-medication"),
    ("medication_item", "another-item"), ("dosage", "different-dose"),
    ("dosage_form", "different-form"), ("period", "different-period"), ("quantity", 5),
    ("comment", None), ("comment", "synthetic clinical note \u0e01"), ("modified_by", "other"),
    ("modified", PRIOR), ("modified", "2026-12-20 08:06:00"),
    (FIELD, "v1:2026-12-20T08:04:03.001000:" + "0" * 64),
])
def test_rejects_request_drift(evidence, field, value):
    request, shares, versions = evidence
    setattr(request, field, value)
    with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
        verify_release_marker(request, shares, versions)


@pytest.mark.parametrize(("field", "value"), [
    ("doctype", "Medication"), ("docstatus", 0), ("docstatus", True), ("docstatus", 2),
    ("status", "on-hold-Medication Request Status"), ("qty_invoiced", 0.01),
    ("qty_invoiced", None), ("qty_invoiced", False), ("quantity", 0), ("quantity", -1),
    ("quantity", 4.0), ("quantity", True), ("quantity", "4"), ("patient", ""),
    ("dosage_form", None), ("comment", 0),
])
def test_will_not_make_marker_for_invalid_request(facts, field, value):
    request, shares = facts
    setattr(request, field, value)
    with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
        release_marker(request, shares, PRIOR)


@pytest.mark.parametrize(("field", "value"), [
    ("name", "SH-new"), ("user", "pha-z@example.test "), ("owner", "not-doctor"),
    ("creation", "2026-12-20 08:04:11"), ("modified", "2026-12-20 08:04:11"),
    ("modified_by", "other"), ("share_doctype", "Medication"), ("share_name", "other-request"),
    ("read", 0), ("write", 1), ("share", 1), ("submit", 1), ("everyone", 1),
    ("impersonate", 1), ("read", True),
])
def test_rejects_share_row_drift(evidence, field, value):
    request, shares, versions = evidence
    shares[0][field] = value
    with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
        verify_release_marker(request, shares, versions)


@pytest.mark.parametrize("key", ["name", "user"])
def test_will_not_make_marker_for_duplicate_share_identity(facts, key):
    request, shares = facts
    shares[1][key] = shares[0][key]
    with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
        release_marker(request, shares, PRIOR)


def test_will_not_make_marker_without_named_shares(facts):
    request, _ = facts
    with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
        release_marker(request, [], PRIOR)


def test_accepts_native_share_without_impersonate(facts):
    request, shares = facts
    del shares[0]["impersonate"]
    assert release_marker(request, shares, PRIOR).startswith("v1:")


@pytest.mark.parametrize("value", [
    "2026-12-20", "2026-12-20 08:04:03Z", "2026-12-20 08:04:03.0000001",
    "2026-12-20 08:04:03+00:00", datetime(2026, 12, 20, 8, 4, tzinfo=timezone.utc),
])
def test_will_not_make_marker_for_ambiguous_timestamp(facts, value):
    request, shares = facts
    with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
        release_marker(request, shares, value)


@pytest.mark.parametrize(("key", "value"), [
    ("owner", "not-doctor"), ("name", ""), ("creation", "2026-12-20 08:04:59"),
    ("data", "{}"), ("data", None), ("data", "synthetic disclosure bait"),
])
def test_rejects_invalid_latest_version(evidence, key, value):
    request, shares, versions = evidence
    versions[0][key] = value
    with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
        verify_release_marker(request, shares, versions)


@pytest.mark.parametrize("nested", [False, True])
def test_rejects_duplicate_json_keys_even_when_last_value_would_verify(evidence, nested):
    request, shares, versions = evidence
    if nested:
        versions[1]["data"] = json.dumps(
            native_diff([["comment", None, "replace-me"]])
        ).replace('"replace-me"', '{"nested":1,"nested":2}')
    else:
        versions[0]["data"] = '{"changed":[],' + versions[0]["data"][1:]
    with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
        verify_release_marker(request, shares, versions)


@pytest.mark.parametrize(("key", "value"), [
    ("impersonated_by", "another-user"), ("audit_user", "another-user"),
    ("data_import", True), ("updater_reference", {"doctype": "Data Import"}),
    ("added", [["drug", {}]]), ("removed", [["drug", {}]]),
    ("row_changed", [["drug", 0, "ROW-1", [["quantity", 2, 3]]]]),
    ("changed", [[FIELD, " ", "not-the-marker"]]), ("changed", [["comment", "", "changed"]]),
])
def test_rejects_latest_version_with_any_nonrelease_change(evidence, key, value):
    request, shares, versions = evidence
    diff = json.loads(versions[0]["data"])
    diff[key] = value
    versions[0]["data"] = json.dumps(diff)
    with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
        verify_release_marker(request, shares, versions)


@pytest.mark.parametrize("defect", [
    "older-marker-change", "older-malformed-change", "latest-extra-change", "tie",
    "duplicate-name", "unsorted", "empty", "oversize",
])
def test_rejects_ambiguous_or_malformed_history(evidence, defect):
    request, shares, versions = evidence
    if defect == "older-marker-change":
        versions[1]["data"] = json.dumps(native_diff([[FIELD, "old", None]]))
    elif defect == "older-malformed-change":
        versions[1]["data"] = json.dumps(native_diff([["comment", "missing new value"]]))
    elif defect == "latest-extra-change":
        diff = json.loads(versions[0]["data"])
        diff["changed"].append(["comment", None, "changed"])
        versions[0]["data"] = json.dumps(diff)
    elif defect == "tie":
        versions[1]["creation"] = versions[0]["creation"]
    elif defect == "duplicate-name":
        versions[1]["name"] = versions[0]["name"]
    elif defect == "unsorted":
        versions.reverse()
    elif defect == "empty":
        versions.clear()
    else:
        versions *= 6
    with pytest.raises(ValueError, match="^Invalid dispensing release evidence$"):
        verify_release_marker(request, shares, versions)

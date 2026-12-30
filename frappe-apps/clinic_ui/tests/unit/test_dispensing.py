from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing, production_linked
from clinic_ui.runtime.dispensing_recipients import pharmacy_recipients
from clinic_ui.endpoints import appointments, production_read


@pytest.fixture
def visit(monkeypatch):
    actor = "doc@example.test"
    context = {"appointment": "APT-A", "patient": "PAT-A", "practitioner": "DOC-A", "status": "Closed"}
    appointment = SimpleNamespace(
        doctype="Patient Appointment", name="APT-A", patient="PAT-A", practitioner="DOC-A",
        status="Closed", company="A",
    )
    encounter = SimpleNamespace(
        doctype="Patient Encounter", name="ENC-A", appointment="APT-A", patient="PAT-A",
        practitioner="DOC-A", company="A", docstatus=1, creation="created", drug_prescription=[],
    )
    docs = {(doc.doctype, doc.name): doc for doc in (appointment, encounter)}
    for name in ("MR-A", "MR-B"):
        medication = "MED-" + name[-1]
        request = SimpleNamespace(
            doctype="Medication Request", name=name, patient="PAT-A", company="A",
            order_group="ENC-A", modified="2026-12-20 12:00:00", docstatus=1,
            status="active-Medication Request Status", medication=medication,
            medication_item="ITEM-A", phone="private phone", comment="private comment",
        )
        docs[request.doctype, name] = request
        encounter.drug_prescription.append(SimpleNamespace(
            doctype="Drug Prescription", parent="ENC-A", parenttype="Patient Encounter",
            parentfield="drug_prescription", docstatus=1, medication_request=name,
            medication=medication, drug_code="ITEM-A",
        ))

    state = SimpleNamespace(
        docs=docs, appointment=appointment, encounter=encounter, context=context,
        request=docs["Medication Request", "MR-B"], encounters=["ENC-A"],
        selected="DOC", denied=set(), inaccessible_fields=set(), roster_available=True,
        child_masked_without_parent=set(), witness=True, current_role="DOC",
        writes=[], locked_docs=[], locked_encounters=["ENC-A"],
        actor_roles=("Physician",), cached_actor_roles=("Desk User", "Physician"),
        actor_account={"name": actor, "enabled": 1, "user_type": "System User"},
    )
    appointment.check_permission = encounter.check_permission = lambda ptype: None
    state.current_docs = deepcopy(docs)

    def approve(gateway, allowed_codes, *, strict_selection):
        assert strict_selection is True and allowed_codes == {"DOC"}
        if state.selected is None:
            return None
        if state.selected not in allowed_codes:
            raise PermissionError("private actor")
        return None, SimpleNamespace(user=actor), state.selected

    def require_current_role(gateway, expected):
        assert expected == "DOC" and not state.locked_docs
        if state.current_role != expected:
            raise PermissionError("private current role")
        return (
            None, SimpleNamespace(user=actor, roles=state.cached_actor_roles),
            state.current_role, state.actor_roles,
        )

    def get_value(doctype, name, fields, *, as_dict, cache, for_update):
        assert (doctype, name, fields) == ("User", actor, ["name", "enabled", "user_type"])
        assert as_dict and not cache and for_update and not state.locked_docs
        return state.actor_account

    def read_context(gateway, number, user, *, locked_appointment=None):
        assert number == "APT-A" and user == actor
        if locked_appointment is not None:
            assert locked_appointment is state.current_docs["Patient Appointment", number]
            if not state.witness:
                raise LinkedEncounterError("private witness")
            return {**context, "status": locked_appointment.status}, "opaque-private-patient-reference"
        return context, "opaque-private-patient-reference"

    def get_list(doctype, *, filters, fields, limit_page_length):
        assert doctype == "Patient Encounter"
        assert filters == {"appointment": "APT-A", "docstatus": 1}
        assert fields == ["name"] and limit_page_length == 2
        return [{"name": name} for name in state.encounters]

    def has_permission(doctype, *, ptype, doc, user, print_logs):
        assert user == actor and print_logs is False
        return (
            any(doc is source[doctype, doc.name] for source in (docs, state.current_docs))
            and (doctype, ptype) not in state.denied
        )

    def linked_fields(doctype, fields, *, parent_meta=None):
        if doctype == "Drug Prescription":
            assert parent_meta == "Patient Encounter"
            if state.child_masked_without_parent.intersection(fields):
                raise PermissionError("child masked without parent context")
        if any((doctype, field) in state.inaccessible_fields for field in fields):
            raise PermissionError("private field")
        return doctype

    def fields_readable(meta, fields, *, parenttype):
        assert meta == "Drug Prescription" and parenttype == "Patient Encounter"
        return not any((meta, field) in state.inaccessible_fields for field in fields)

    def recipients(gateway, company, *, for_update=False):
        assert company == "A"
        if not state.roster_available:
            raise LinkedEncounterError("private roster")
        if for_update:
            return state.current_roster
        return ("pha-a@example.test", "pha-b@example.test")

    def get_doc(doctype, name, *, for_update=False):
        if for_update:
            state.locked_docs.append(doctype)
            return state.current_docs[doctype, name]
        return docs[doctype, name]

    def get_values(doctype, filters, fieldname, *, order_by, cache, for_update, limit):
        assert doctype == "Patient Encounter"
        assert filters == {"appointment": "APT-A", "docstatus": ["!=", 2]}
        assert fieldname == "name" and order_by == "name asc" and limit == 2
        assert cache is False and for_update is True
        return [(name,) for name in state.locked_encounters]

    def add_reviewed_shares(gateway, request, recipients):
        state.writes.append((request, recipients))
        if state.writer_uncertain:
            raise LinkedEncounterError("dispensing shares require manual review")
        return ("new-share-a", "new-share-b")

    state.current_roster = tuple(["pha-a@example.test", "pha-b@example.test"])
    state.writer_uncertain = False
    state.gateway = SimpleNamespace(
        frappe=SimpleNamespace(
            session=SimpleNamespace(user=actor),
            get_doc=get_doc,
            db=SimpleNamespace(get_values=get_values, get_value=get_value),
            get_list=get_list,
            get_meta=lambda doctype: doctype,
            permissions=SimpleNamespace(has_permission=has_permission),
        ),
        _linked_fields=linked_fields,
        _fields_readable=fields_readable,
    )
    monkeypatch.setattr(production_read, "authorize_if_selected", approve)
    monkeypatch.setattr(appointments, "require_current_production_role", require_current_role)
    monkeypatch.setattr(production_linked, "read_context", read_context)
    monkeypatch.setattr(dispensing, "pharmacy_recipients", recipients)
    monkeypatch.setattr(dispensing, "add_reviewed_shares", add_reviewed_shares)
    return state


def test_exact_request(visit):
    assert dispensing.review_release(visit.gateway, "APT-A", "MR-B") == {
        "appointment_number": "APT-A",
        "request": "MR-B",
        "version": "2026-12-20 12:00:00",
        "medication": "MED-B",
        "item_code": "ITEM-A",
        "recipients": ("pha-a@example.test", "pha-b@example.test"),
    }


def test_review_uses_current_request_version(visit):
    first = dispensing.review_release(visit.gateway, "APT-A", "MR-B")
    visit.request.modified = "2026-12-20 12:05:00"
    current = dispensing.review_release(visit.gateway, "APT-A", "MR-B")
    assert first["version"] != current["version"] == "2026-12-20 12:05:00"


@pytest.mark.parametrize("field,value", [
    ("modified", None),
    ("docstatus", 0),
    ("status", "on-hold-Medication Request Status"),
    ("status", "unknown-Medication Request Status"),
    ("status", "Active"),
    ("patient", "PAT-B"),
    ("company", "B"),
    ("order_group", "ENC-B"),
    ("medication", "MED-A"),
    ("medication_item", "ITEM-B"),
])
def test_unavailable_request(visit, field, value):
    setattr(visit.request, field, value)
    assert_unavailable(visit)


def assert_unavailable(visit):
    with pytest.raises(LinkedEncounterError) as failure:
        dispensing.review_release(visit.gateway, "APT-A", "MR-B")
    assert str(failure.value) == "dispensing release review unavailable"
    assert failure.value.__suppress_context__


def test_stale_closed_context_does_not_override_current_appointment(visit):
    visit.appointment.status = "Checked In"
    assert_unavailable(visit)


@pytest.mark.parametrize("field,value", [
    ("docstatus", 0), ("appointment", "APT-B"), ("patient", "PAT-B"),
    ("practitioner", "DOC-B"), ("company", "B"),
])
def test_encounter_must_still_match_submitted_visit(visit, field, value):
    setattr(visit.encounter, field, value)
    assert_unavailable(visit)


@pytest.mark.parametrize("names", [[], ["ENC-A", "ENC-B"]])
def test_requires_one_visible_submitted_encounter(visit, names):
    visit.encounters = names
    assert_unavailable(visit)


def test_same_item_without_exact_request_link_is_unavailable(visit):
    visit.encounter.drug_prescription.pop()
    assert_unavailable(visit)


def test_duplicate_exact_request_link_is_unavailable(visit):
    visit.encounter.drug_prescription[0].medication_request = "MR-B"
    assert_unavailable(visit)


def test_linked_child_must_belong_to_exact_encounter(visit):
    visit.encounter.drug_prescription[1].parent = "ENC-B"
    assert_unavailable(visit)


@pytest.mark.parametrize("docstatus", [0, 2, None], ids=["draft", "cancelled", "missing"])
def test_linked_child_must_be_submitted(visit, docstatus):
    row = visit.encounter.drug_prescription[1]
    if docstatus is None:
        del row.docstatus
    else:
        row.docstatus = docstatus
    assert_unavailable(visit)


def test_child_field_unmasked_under_patient_encounter_is_readable(visit):
    visit.child_masked_without_parent.add("medication_request")
    assert dispensing.review_release(visit.gateway, "APT-A", "MR-B")["request"] == "MR-B"


@pytest.mark.parametrize("doctype,ptype", [
    ("Patient Appointment", "read"),
    ("Patient Encounter", "read"),
    ("Medication Request", "read"),
    ("Medication Request", "share"),
])
def test_native_document_permission_is_required(visit, doctype, ptype):
    visit.denied.add((doctype, ptype))
    assert_unavailable(visit)


@pytest.mark.parametrize("doctype,field", [
    ("Patient Appointment", "company"),
    ("Patient Encounter", "drug_prescription"),
    ("Drug Prescription", "medication_request"),
    ("Medication Request", "medication_item"),
])
def test_native_field_permission_is_required(visit, doctype, field):
    visit.inaccessible_fields.add((doctype, field))
    assert_unavailable(visit)


@pytest.mark.parametrize("selected", [None, "PHA"])
def test_requires_strict_production_doctor(visit, selected):
    visit.selected = selected
    assert_unavailable(visit)


def test_no_review_without_current_roster(visit):
    visit.roster_available = False
    assert_unavailable(visit)


@pytest.fixture
def expected(visit):
    preview = dispensing.review_release(visit.gateway, "APT-A", "MR-B")
    preview["recipients"] = list(preview["recipients"])
    return preview


def test_confirm_uses_locked_exact_request_and_authoritative_roster(visit, expected):
    assert dispensing.confirm_release(visit.gateway, expected) == ("new-share-a", "new-share-b")
    assert visit.locked_docs == ["Patient Encounter", "Patient Appointment", "Medication Request"]
    assert visit.writes == [("MR-B", ("pha-a@example.test", "pha-b@example.test"))]
    assert visit.writes[0][1] is visit.current_roster


@pytest.mark.parametrize("field", [
    "appointment_number", "request", "version", "medication", "item_code", "recipients",
])
def test_confirm_rejects_missing_field(visit, expected, field):
    del expected[field]
    assert_confirmation_unavailable(visit, expected)


@pytest.mark.parametrize("field,value", [
    ("state", "ready"),
    ("version", "2026-12-20 12:10:00"),
    ("medication", "MED-A"),
    ("item_code", "ITEM-B"),
    ("recipients", []),
    ("recipients", "pha-a@example.test"),
    ("recipients", ["pha-b@example.test", "pha-a@example.test"]),
    ("recipients", ["pha-a@example.test", "pha-a@example.test"]),
    ("recipients", ["pha-a@example.test"]),
    ("recipients", ["pha-a@example.test", "pha-b@example.test", "pha-c@example.test"]),
])
def test_confirm_rejects_extra_stale_or_malformed_evidence(visit, expected, field, value):
    expected[field] = value
    assert_confirmation_unavailable(visit, expected)


def assert_confirmation_unavailable(visit, expected):
    with pytest.raises(LinkedEncounterError):
        dispensing.confirm_release(visit.gateway, expected)
    assert visit.writes == []


@pytest.mark.parametrize("field,value", [
    ("selected", None),
    ("selected", "PHA"),
    ("current_role", "PHA"),
])
def test_confirm_rejects_wrong_actor_workspace_before_visit_locks(visit, expected, field, value):
    setattr(visit, field, value)
    assert_confirmation_unavailable(visit, expected)
    assert visit.locked_docs == []


@pytest.mark.parametrize("field,value", [
    ("name", "DOC@example.test"), ("enabled", 0), ("user_type", "Website User"),
])
def test_confirm_rejects_nonmatching_locked_actor_account_before_visit_locks(visit, expected, field, value):
    visit.actor_account[field] = value
    assert_confirmation_unavailable(visit, expected)
    assert visit.locked_docs == []


def test_confirm_rejects_cached_share_role_revoked_while_doc_role_survives(visit, expected):
    visit.cached_actor_roles += ("Supplemental Share",)
    assert_confirmation_unavailable(visit, expected)
    assert visit.locked_docs == []


def test_confirm_accepts_matching_actor_role_sets_with_automatic_roles(visit, expected):
    visit.actor_roles = ("Physician", "Stock Manager")
    visit.cached_actor_roles = ("All", "Stock Manager", "Physician", "Desk User")
    assert dispensing.confirm_release(visit.gateway, expected) == ("new-share-a", "new-share-b")
    assert len(visit.writes) == 1


def test_confirm_rejects_cached_company_role_revoked_while_pha_role_survives(visit, expected, monkeypatch):
    # Keep native Select green, as it can be when it uses a stale role cache.
    gateway = visit.gateway
    frappe = gateway.frappe
    member = "pha-b@example.test"
    roster_docs = {
        ("User Group", "Pharmacy A"): SimpleNamespace(
            name="Pharmacy A",
            user_group_members=[SimpleNamespace(user=user) for user in visit.current_roster],
        ),
        ("Company", "A"): SimpleNamespace(name="A"),
        **{
            ("User", user): SimpleNamespace(name=user, enabled=1, user_type="System User")
            for user in visit.current_roster
        },
    }
    settings = {
        "clinic_ui_dispensing_pharmacy_groups": {"A": "Pharmacy A"},
        "clinic_ui_production_role_map": {"PHA": ["Stock Manager"]},
    }
    get_doc = frappe.get_doc
    has_permission, fields_readable = frappe.permissions.has_permission, gateway._fields_readable
    frappe.get_doc = lambda dt, name, **kwargs: (
        roster_docs[dt, name] if (dt, name) in roster_docs else get_doc(dt, name, **kwargs)
    )
    get_values = frappe.db.get_values
    frappe.db.get_values = Mock(side_effect=lambda dt, *args, **kwargs: (
        [("Stock Manager",)] if dt == "Has Role" else get_values(dt, *args, **kwargs)
    ))
    frappe.get_roles = lambda user: (
        ["Stock Manager", "Company Selector"] if user == member else ["Stock Manager"]
    )
    frappe.permissions.has_permission = lambda dt, **kwargs: (
        True if dt in ("User Group", "Company", "User") else has_permission(dt, **kwargs)
    )
    gateway._fields_readable = lambda meta, *args, **kwargs: (
        True if meta in ("User Group", "User Group Member") else fields_readable(meta, *args, **kwargs)
    )
    gateway.setting = settings.get
    monkeypatch.setattr(dispensing, "pharmacy_recipients", pharmacy_recipients)
    assert_confirmation_unavailable(visit, expected)
    assert frappe.db.get_values.call_args_list == [
        call(
            "Patient Encounter", {"appointment": "APT-A", "docstatus": ["!=", 2]},
            "name", order_by="name asc", cache=False, for_update=True, limit=2,
        ),
        *[
            call(
                "Has Role", {"parent": user, "parenttype": "User", "parentfield": "roles"},
                "role", order_by="name asc", for_update=True, cache=False,
            )
            for user in ("pha-a@example.test", member)
        ],
    ]


@pytest.mark.parametrize("field,value", [
    ("witness", False),
    ("locked_encounters", []),
    ("locked_encounters", ["ENC-A", "ENC-B"]),
    ("roster_available", False),
    ("current_roster", ("pha-a@example.test", "pha-c@example.test")),
])
def test_confirm_requires_current_witness_unique_encounter_and_exact_roster(visit, expected, field, value):
    setattr(visit, field, value)
    assert_confirmation_unavailable(visit, expected)


@pytest.mark.parametrize("doctype,name,field,value", [
    ("Patient Appointment", "APT-A", "status", "Checked In"),
    ("Patient Appointment", "APT-A", "company", "B"),
    ("Patient Encounter", "ENC-A", "docstatus", 0),
    ("Patient Encounter", "ENC-A", "practitioner", "DOC-B"),
    ("Patient Encounter", "ENC-A", "company", "B"),
    ("Medication Request", "MR-B", "status", "on-hold-Medication Request Status"),
    ("Medication Request", "MR-B", "docstatus", 0),
    ("Medication Request", "MR-B", "modified", "2026-12-20 12:05:00"),
    ("Medication Request", "MR-B", "patient", "PAT-B"),
    ("Medication Request", "MR-B", "order_group", "ENC-B"),
    ("Medication Request", "MR-B", "medication", "MED-A"),
    ("Medication Request", "MR-B", "medication_item", "ITEM-B"),
])
def test_confirm_rejects_changed_current_records_with_unchanged_snapshot(visit, expected, doctype, name, field, value):
    setattr(visit.current_docs[doctype, name], field, value)
    assert_confirmation_unavailable(visit, expected)


@pytest.mark.parametrize("field,value", [
    ("medication_request", "MR-A"), ("docstatus", 0), ("parent", "ENC-B"),
    ("medication", "MED-A"), ("drug_code", "ITEM-B"),
])
def test_confirm_requires_current_exact_submitted_child(visit, expected, field, value):
    setattr(visit.current_docs["Patient Encounter", "ENC-A"].drug_prescription[1], field, value)
    assert_confirmation_unavailable(visit, expected)


@pytest.mark.parametrize("doctype,right", [
    ("Patient Appointment", "read"), ("Patient Encounter", "read"),
    ("Medication Request", "read"), ("Medication Request", "share"),
])
def test_confirm_rechecks_native_document_permissions(visit, expected, doctype, right):
    visit.denied.add((doctype, right))
    assert_confirmation_unavailable(visit, expected)


@pytest.mark.parametrize("doctype,field", [
    ("Patient Appointment", "company"), ("Patient Encounter", "drug_prescription"),
    ("Drug Prescription", "medication_request"), ("Medication Request", "medication_item"),
])
def test_confirm_rechecks_native_field_permissions(visit, expected, doctype, field):
    visit.inaccessible_fields.add((doctype, field))
    assert_confirmation_unavailable(visit, expected)


def test_confirm_propagates_manual_review_without_replay(visit, expected):
    visit.writer_uncertain = True
    with pytest.raises(LinkedEncounterError, match="dispensing shares require manual review"):
        dispensing.confirm_release(visit.gateway, expected)
    assert len(visit.writes) == 1

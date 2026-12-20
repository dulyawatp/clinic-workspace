import sqlite3
from types import SimpleNamespace

import pytest

from clinic_ui.core.epoch import session_epoch
from clinic_ui.core.policy import SessionView
from clinic_ui.endpoints import production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import dispensing_history
from clinic_ui.runtime.dispensing_history import read_shared_request


ACTOR = "pha@example.test"
OTHER = "other@example.test"
SITE = "site.local"
SID = "sid-1"
SECRET = "s" * 40


def share(user, name="MR-B", **overrides):
    return {
        "user": user, "share_doctype": "Medication Request", "share_name": name,
        "read": 1, "write": 0, "submit": 0, "share": 0, "everyone": 0,
        "notify_by_email": 1, **overrides,
    }


@pytest.fixture
def history(monkeypatch):
    docs = {
        ("Medication Request", name): SimpleNamespace(
            name=name, docstatus=1, company="A", modified=f"version-{name}",
            medication=f"MED-{name[-1]}", medication_item="ITEM-A",
            status="on-hold-Medication Request Status", patient="PAT-PRIVATE",
            dosage="PRIVATE", price=800,
        )
        for name in ("MR-A", "MR-B")
    }
    docs["Company", "A"] = SimpleNamespace(name="A")
    shares = {"MR-A": [share(OTHER, "MR-A")], "MR-B": [share(ACTOR), share(OTHER, write=1)]}
    settings = {
        production_read.ENABLED: True,
        "clinic_ui_production_role_map": {"PHA": ["Pharmacy"], "DOC": ["Doctor"]},
        "clinic_ui_production_epoch_secret": SECRET,
        "clinic_ui_dispensing_pharmacy_groups": {"A": "PHA A"},
    }
    headers = {"X-Clinic-Workspace": "PHA", "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), SITE, SID)}
    state = SimpleNamespace(
        request=docs["Medication Request", "MR-B"], company=docs["Company", "A"],
        shares=shares["MR-B"], denied=set(), masked=[], settings=settings,
        permitted={"company", "medication", "medication_item", "status"},
        roles=("Pharmacy", "Doctor"), headers=headers, share_reads=[], readable_request=None,
        docs=docs, loaded_names=[], denied_names=set(), enrollment_checks=[],
    )
    loaded_docs = {}

    def get_doc(doctype, name):
        state.loaded_names.append((doctype, name))
        doc = docs[doctype, name]
        loaded_docs[doctype] = doc
        return doc

    def has_permission(doctype, *, ptype, doc, user, print_logs):
        assert user == ACTOR and print_logs is False
        assert (doctype, ptype) in {("Medication Request", "read"), ("Company", "select")}
        assert doc is loaded_docs[doctype]
        allowed = (doctype, ptype) not in state.denied and doc.name not in state.denied_names
        if doctype == "Medication Request" and allowed:
            state.readable_request = doc.name
        return allowed

    def sql(query, params, *, as_dict):
        state.share_reads.append(params)
        doctype, name, actor = params
        assert as_dict and (doctype, actor) == ("Medication Request", ACTOR)
        assert name == state.readable_request
        assert "FROM `tabDocShare` WHERE share_doctype = %s AND share_name = %s" in query
        assert "AND (user = %s OR everyone != 0) LIMIT 2" in query
        return [
            row for row in shares[name]
            if row["share_doctype"] == doctype and row["share_name"] == name
            and ((row["user"] or "").lower() == actor.lower() or row["everyone"] != 0)
        ][:2]

    def permitted_fieldnames(*, user, permission_type):
        assert user == ACTOR and permission_type == "read"
        return list(state.permitted)

    def deny():
        raise PermissionError("private permission detail")

    def verify_enrollment(site, *args):
        state.enrollment_checks.append(site)
        return True

    monkeypatch.setattr(production_read.production_enrollment, "verify_production_enrollment", verify_enrollment)
    monkeypatch.setattr(production_read, "patient_ref_key", lambda gateway: b"key")
    meta = SimpleNamespace(
        get_permlevel_access=lambda *args, **kwargs: [],
        get_permitted_fieldnames=permitted_fieldnames,
        get_masked_fields=lambda: [SimpleNamespace(fieldname=field) for field in state.masked],
    )
    state.gateway = SimpleNamespace(
        site=SITE, current_session=SessionView(SID, ACTOR, "Pharmacy", True, state.roles),
        setting=settings.get, fresh_user_roles=lambda user: state.roles, deny=deny,
        suppress_traceback=lambda: None, mark_no_store=lambda: None,
        frappe=SimpleNamespace(
            local=SimpleNamespace(site=SITE, request=SimpleNamespace(headers=headers, cookies={"sid": SID})),
            session=SimpleNamespace(user=ACTOR, data={}),
            get_site_path=lambda name: name,
            get_doc=get_doc,
            get_meta={"Medication Request": meta}.__getitem__,
            permissions=SimpleNamespace(has_permission=has_permission),
            db=SimpleNamespace(sql=sql),
        ),
    )
    return state


def assert_unavailable(history, name="MR-B"):
    with pytest.raises(LinkedEncounterError) as failure:
        read_shared_request(history.gateway, name)
    assert str(failure.value) == "dispensing history unavailable"
    assert failure.value.__suppress_context__


def test_retained_share_projects_only_exact_request_without_current_roster_or_ordinary_levels(history):
    assert read_shared_request(history.gateway, "MR-B") == {
        "request": "MR-B", "version": "version-MR-B", "company": "A",
        "medication": "MED-B", "item_code": "ITEM-A", "status": "on-hold-Medication Request Status",
    }
    assert history.enrollment_checks == [SITE]


def test_same_item_with_only_an_unrelated_share_is_unavailable(history):
    assert_unavailable(history, "MR-A")


@pytest.mark.parametrize("name", [None, "", " MR-B", {"name": "MR-B"}, "MR-missing"])
def test_requires_exact_request_identity(history, name):
    assert_unavailable(history, name)


@pytest.mark.parametrize("field,value", [("name", "MR-A"), ("docstatus", 0), ("docstatus", 2), ("modified", None)])
def test_requires_current_submitted_version(history, field, value):
    setattr(history.request, field, value)
    assert_unavailable(history)


@pytest.mark.parametrize("permission", [("Medication Request", "read"), ("Company", "select")])
def test_requires_actor_record_access(history, permission):
    history.denied.add(permission)
    assert_unavailable(history)
    if permission == ("Medication Request", "read"):
        assert history.share_reads == []


def test_requires_exact_company(history):
    history.company.name = "B"
    assert_unavailable(history)


@pytest.mark.parametrize("bindings", [None, {"B": "PHA A"}, {"A": " "}, {"A": "PHA A", "B": "PHA A"}])
def test_requires_configured_unique_company_binding(history, bindings):
    history.settings["clinic_ui_dispensing_pharmacy_groups"] = bindings
    assert_unavailable(history)


@pytest.mark.parametrize("field", ["company", "medication", "medication_item", "status"])
@pytest.mark.parametrize("problem", ["missing", "masked"])
def test_requires_permitted_unmasked_fields(history, field, problem):
    if problem == "missing":
        history.permitted.remove(field)
    else:
        history.masked.append(field)
    assert_unavailable(history)


@pytest.mark.parametrize("overrides", [
    {"read": 0}, {"read": "1"}, {"write": 1}, {"submit": 1}, {"share": 1}, {"everyone": 1},
    {"impersonate": 1}, {"impersonate": None},
    {"write": None}, {"share_doctype": "Patient"}, {"share_name": "MR-A"}, {"user": ACTOR.upper()},
])
def test_requires_exact_named_read_only_share(history, overrides):
    history.shares[0].update(overrides)
    assert_unavailable(history)


def test_history_accepts_explicitly_disabled_impersonation(history):
    history.shares[0]["impersonate"] = 0
    assert read_shared_request(history.gateway, "MR-B")["request"] == "MR-B"


@pytest.mark.parametrize("write", [0, 1])
@pytest.mark.parametrize("first", [False, True])
def test_duplicate_actor_share_is_unavailable(history, write, first):
    history.shares.insert(0 if first else len(history.shares), share(ACTOR, write=write))
    before = [row.copy() for row in history.shares]
    assert_unavailable(history)
    assert history.shares == before


@pytest.mark.parametrize("first", [False, True])
def test_collation_equivalent_stronger_duplicate_is_unavailable(history, first):
    history.shares.insert(0 if first else len(history.shares), share(ACTOR.upper(), write=1))
    before = [row.copy() for row in history.shares]
    assert_unavailable(history)
    assert history.shares == before


def test_everyone_share_conflicting_with_named_share_is_unavailable(history):
    history.shares.append(share(None, everyone=1))
    before = [row.copy() for row in history.shares]
    assert_unavailable(history)
    assert history.shares == before


@pytest.mark.parametrize("workspace", [None, "DOC"])
def test_multiple_roles_do_not_replace_explicit_pharmacy_selection(history, workspace):
    history.headers["X-Clinic-Workspace"] = workspace
    assert_unavailable(history)


def test_even_sole_pharmacy_role_requires_browser_selection(history):
    history.roles = ("Pharmacy",)
    history.headers.clear()
    assert_unavailable(history)


@pytest.mark.parametrize("problem", ["stale-epoch", "wrong-cookie", "different-native-user", "lost-role"])
def test_requires_current_native_pharmacy_session(history, problem):
    if problem == "stale-epoch":
        history.headers["X-Clinic-Session-Epoch"] = "stale"
    elif problem == "wrong-cookie":
        history.gateway.frappe.local.request.cookies["sid"] = "other"
    elif problem == "different-native-user":
        history.gateway.frappe.session.user = OTHER
    else:
        history.roles = ("Doctor",)
    assert_unavailable(history)


@pytest.fixture
def page(history):
    # Execute real emitted SQL under native-like case-insensitive comparisons.
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE `tabDocShare` (user TEXT COLLATE NOCASE, "
            "share_doctype TEXT COLLATE NOCASE, share_name TEXT COLLATE NOCASE, "
            "read INTEGER, write INTEGER, submit INTEGER, share INTEGER, everyone INTEGER, "
            "notify_by_email INTEGER)"
        )

        def add(user=ACTOR, name="MR-B", **overrides):
            db.execute("PRAGMA query_only = OFF")
            row = share(user, name, **overrides)
            db.execute("INSERT INTO `tabDocShare` VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", tuple(row.values()))
            db.execute("PRAGMA query_only = ON")

        def sql(query, params, *, as_dict):
            assert as_dict and isinstance(params, tuple)
            history.share_reads.append(params)
            assert all(private not in query for private in (ACTOR, "Medication Request", "MR-"))
            return [dict(row) for row in db.execute(query.replace("%s", "?"), params)]

        history.gateway.frappe.db.sql = sql
        db.execute("PRAGMA query_only = ON")
        yield SimpleNamespace(
            add=add, history=history, gateway=history.gateway,
            snapshot=lambda: [tuple(row) for row in db.execute("SELECT * FROM `tabDocShare`")],
        )


def test_history_page_excludes_unrelated_same_item_and_not_named_shares(page):
    page.add(OTHER, "MR-A")
    page.add(None, "MR-A", everyone=1)
    page.add(ACTOR, "MR-A", share_doctype="Patient")
    page.add(ACTOR, "MR-A", everyone=1)
    page.add()
    before = page.snapshot()
    assert dispensing_history.shared_history(page.gateway, 0) == {
        "items": [{
            "request": "MR-B", "version": "version-MR-B", "company": "A",
            "medication": "MED-B", "item_code": "ITEM-A", "status": "on-hold-Medication Request Status",
        }],
        "has_more": False,
        "manual_review": False,
    }
    assert page.history.loaded_names == [("Medication Request", "MR-B"), ("Company", "A")]
    assert page.snapshot() == before


def test_authorized_empty_page(page):
    assert dispensing_history.shared_history(page.gateway, 0) == {
        "items": [], "has_more": False, "manual_review": False,
    }


@pytest.mark.parametrize("problem", ["selection", "epoch", "cookie", "role", "actor", "impersonation"])
def test_history_denies_before_querying_even_if_empty(page, problem):
    if problem == "selection":
        page.history.headers["X-Clinic-Workspace"] = "DOC"
    elif problem == "epoch":
        page.history.headers["X-Clinic-Session-Epoch"] = "stale"
    elif problem == "cookie":
        page.gateway.frappe.local.request.cookies.clear()
    elif problem == "role":
        page.history.roles = ("Doctor",)
    elif problem == "actor":
        page.gateway.frappe.session.user = OTHER
    else:
        page.gateway.frappe.session.data["impersonated_by"] = OTHER
    with pytest.raises(LinkedEncounterError, match="^dispensing history unavailable$"):
        dispensing_history.shared_history(page.gateway, 0)
    assert page.history.share_reads == page.history.loaded_names == []


@pytest.mark.parametrize("overrides", [
    {}, {"write": 1}, {"user": ACTOR.upper()}, {"name": "mr-b"},
    {"share_doctype": "medication request"},
])
@pytest.mark.parametrize("first", [False, True])
def test_duplicate_candidate_is_never_selected(page, overrides, first):
    for values in ([overrides, {}] if first else [{}, overrides]):
        page.add(**values)
    before = page.snapshot()
    assert dispensing_history.shared_history(page.gateway, 0) == {
        "items": [], "has_more": False, "manual_review": True,
    }
    assert len(page.history.loaded_names) == 1
    assert page.snapshot() == before


@pytest.mark.parametrize("problem", ["wrong company", "inaccessible company", "inaccessible", "draft", "deleted"])
def test_history_authorizes_once_and_skips_only_the_unavailable_candidate(page, problem):
    page.add(name="MR-A")
    page.add()
    request = page.history.docs["Medication Request", "MR-A"]
    if problem == "wrong company":
        request.company = "B"
    elif problem == "inaccessible company":
        request.company = "B"
        page.history.docs["Company", "B"] = SimpleNamespace(name="B")
        page.history.settings["clinic_ui_dispensing_pharmacy_groups"]["B"] = "PHA B"
        page.history.denied_names.add("B")
    elif problem == "inaccessible":
        page.history.denied_names.add("MR-A")
    elif problem == "draft":
        request.docstatus = 0
    else:
        del page.history.docs["Medication Request", "MR-A"]
    result = dispensing_history.shared_history(page.gateway, 0)
    assert result["manual_review"] is True
    assert result["has_more"] is False
    assert [row["request"] for row in result["items"]] == ["MR-B"]
    assert page.history.enrollment_checks == [SITE]


@pytest.mark.parametrize("field,value", [("medication", ""), ("medication_item", None), ("status", 2)])
def test_invalid_projection_requires_manual_review(page, field, value):
    page.add()
    setattr(page.history.request, field, value)
    assert dispensing_history.shared_history(page.gateway, 0) == {
        "items": [], "has_more": False, "manual_review": True,
    }


def test_pagination_counts_distinct_candidates_not_successful_projections(page):
    for number in range(20, -1, -1):
        name = f"MR-{number:02}"
        page.add(name=name)
        page.history.docs["Medication Request", name] = SimpleNamespace(
            **{**vars(page.history.request), "name": name},
        )
    page.add(name="MR-00")
    for offset, numbers, has_more, manual_review in [
        (0, range(1, 20), True, True), (20, [20], False, False), (40, [], False, False),
    ]:
        page.history.loaded_names.clear()
        result = dispensing_history.shared_history(page.gateway, offset)
        assert [row["request"] for row in result["items"]] == [f"MR-{n:02}" for n in numbers]
        assert result["has_more"] is has_more
        assert result["manual_review"] is manual_review
        assert (("Medication Request", "MR-20") in page.history.loaded_names) is (offset == 20)

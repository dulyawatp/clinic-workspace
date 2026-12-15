import inspect
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from clinic_ui.core import doctor_hours
from clinic_ui.endpoints import owner_doctor_hours, session
from clinic_ui.runtime import staff_creation_freshness as finish_evidence
from clinic_ui.runtime.staff_access import staff_allowed

from .test_staff_access import CurrentStaffEvidence, Meta, grant
from .test_staff_practitioner_native import enrolled_practitioner


@pytest.mark.parametrize("failure", [
    None, "source share", "permission ACL", "availability ACL", "actor cache", "permission cache", "sid",
])
def test_doctor_finish_fences_current_source_and_finish_only_permissions(enrolled_schedule, failure):
    f = enrolled_schedule.frappe
    for doctype in ("User", "Role", "Practitioner Availability", "User Permission"):
        if doctype not in f.meta:
            f.meta[doctype] = Meta({}, {})
        _with_table_fields(f.meta[doctype])
        row = {**f.evidence.standard[COMPANY][0], "parent": doctype}
        f.evidence.standard[doctype] = [row]
        f.meta[doctype].permissions = [dict(row)]
    sid = f.session.sid
    if failure == "source share":
        f.evidence.snapshot_shares = [_share(f.session.user, SCHEDULE, "Selected", read=1)]
    elif failure in ("permission ACL", "availability ACL"):
        doctype = "User Permission" if failure == "permission ACL" else "Practitioner Availability"
        f.evidence.standard[doctype][0]["create"] ^= 1
    elif failure == "actor cache":
        f.evidence.grants[f.session.user] = []
    elif failure == "permission cache":
        f.cached_user_permissions = _cached_key("User Permission", "old-grant")
    elif failure == "sid":
        sid = "other"
    assert finish_evidence.doctor_finish_current(
        enrolled_schedule, f.db._conn, f.session.user, sid, practitioner="Draft-1",
        department="Medicine", service_unit="Unit-1", schedule="Selected", company="Clinic",
    ) is (failure is None)

PRACTITIONER = "Healthcare Practitioner"
DEPARTMENT = "Medical Department"
UNIT = "Healthcare Service Unit"
SCHEDULE = "Practitioner Schedule"
COMPANY = "Company"
BODY = {"practitioner": "Draft-1", "version": "v1", "serviceUnit": "Unit-1", "slots": [
    {"day": "Monday", "from_time": "09:00", "to_time": "10:00",
     "duration": 15, "maximum_appointments": 4},
]}


class ScheduleEvidence(CurrentStaffEvidence):
    """Writer evidence plus shares, user permissions and the company topology."""

    def execute(self, sql, params=()):
        if "information_schema.tables" in sql:
            self.statements.append(sql)
            self.description = (("ENGINE",),)
            self.rows = [(self.table_engines.get(params[0], self.engine),)]
            return
        if sql.startswith("SHOW INDEX"):
            table = sql.split("`")[1]
            listing = {
                "tabDocShare": self.docshare_indexes,
                "tabUser Permission": self.user_permission_indexes,
                "tabCompany": self.company_indexes,
            }.get(table, self.tree_indexes.get(table))
            if listing is not None:
                self.statements.append(sql)
                self.description = ()
                self.rows = [dict(row) for row in listing]
                return
        table = re.search(r"FROM `([^`]+)`", sql)
        if table and table[1] in self.tree_tables:
            assert "FORCE INDEX" in sql
            self.statements.append(sql)
            source = self.tree_tables[table[1]]["live" if "LOCK IN SHARE MODE" in sql else "snapshot"]
            if "WHERE name = %s" in sql:
                rows = [dict(row) for row in source if row["name"] == params[0]][:2]
                columns = ("name", "lft", "rgt")
            else:
                # Mirror a real ``lft`` index range scan: only the lft bounds
                # restrict the scan, so production must validate rgt itself.
                lower, upper = params
                rows = sorted(
                    (dict(row) for row in source if lower < row["lft"] < upper),
                    key=lambda row: row["lft"], reverse=True,
                )
                columns = ("name", "lft", "rgt")
            self.description = tuple((column,) for column in columns)
            self.rows = [tuple(row[column] for column in columns) for row in rows][
                :int(re.search(r"LIMIT (\d+)", sql)[1])
            ]
            return
        if table and table[1] in ("tabDocShare", "tabUser Permission", "tabCompany"):
            assert "FORCE INDEX" in sql
            self.statements.append(sql)
            locked = "LOCK IN SHARE MODE" in sql
            columns = ()
            if table[1] == "tabDocShare":
                actor, doctype, name = params
                columns = ("name", "user", "everyone", "is_actor",
                           "read", "write", "share", "submit")
                rows = []
                for row in (self.live_shares if locked else self.snapshot_shares):
                    if (row["share_doctype"], row["share_name"]) != (doctype, name):
                        continue
                    user = row["user"]
                    rows.append({
                        **{column: row[column] for column in columns if column != "is_actor"},
                        "is_actor": None if user is None else int(
                            user.casefold() == actor.casefold()
                        ),
                    })
            elif table[1] == "tabUser Permission":
                columns = ("name", "allow", "for_value", "applicable_for",
                           "is_default", "hide_descendants")
                rows = [dict(row) for row in (
                    self.live_user_permissions if locked else self.snapshot_user_permissions
                ) if row["user"] == params[0]]
            else:
                columns = ("name", "is_group")
                rows = [dict(row) for row in self.companies] if locked else []
                if "WHERE is_group = 0" in sql:
                    rows = [row for row in rows if row["is_group"] == 0]
            self.description = tuple((column,) for column in columns)
            self.rows = [tuple(row[column] for column in columns) for row in rows][
                :int(re.search(r"LIMIT (\d+)", sql)[1])
            ]
            return
        return super().execute(sql, params)


def _index(key, column, seq, **overrides):
    row = {"Key_name": key, "Column_name": column, "Seq_in_index": seq,
           "Non_unique": int(key != "PRIMARY"), "Sub_part": None,
           "Index_type": "BTREE", "Ignored": "NO"}
    row.update(overrides)
    return row


DOCSHARE_INDEXES = [
    _index("share_doctype", "share_doctype", 1),
    _index("share_doctype_share_name", "share_doctype", 1),
    _index("share_doctype_share_name", "share_name", 2),
]
USER_PERMISSION_INDEXES = [_index("user", "user", 1), _index("PRIMARY", "name", 1)]
COMPANY_INDEXES = [_index("PRIMARY", "name", 1)]



def _with_table_fields(meta):
    """Fake the native ``Meta.get_table_fields(include_computed=...)`` API.

    Pinned ``meta.py:244-245,525-528`` hides virtual (computed) tables unless
    ``include_computed`` is set, so the fake must hide them too.
    """
    def get_table_fields(include_computed=False):
        values = meta.fields.values() if isinstance(meta.fields, dict) else meta.fields
        children = []
        for field in values:
            if isinstance(field, tuple):
                fieldtype, options, virtual = field[0], field[1], 0
            else:
                fieldtype, options = getattr(field, "fieldtype", None), getattr(field, "options", None)
                virtual = getattr(field, "is_virtual", 0)
            if fieldtype != "Table" or (virtual and not include_computed):
                continue
            children.append(SimpleNamespace(options=options))
        return children

    meta.get_table_fields = get_table_fields
    return meta


def _share(user, doctype, name, **rights):
    row = {"name": "share-1", "user": user, "everyone": 0, "share_doctype": doctype,
           "share_name": name, "read": 0, "write": 0, "share": 0, "submit": 0}
    row.update(rights)
    return row


def _user_permission(**values):
    row = {"name": "up-1", "user": "delegate@example.test", "allow": COMPANY,
           "for_value": "Clinic", "applicable_for": None, "is_default": 0,
           "hide_descendants": 0}
    row.update(values)
    return row



@pytest.fixture
def enrolled_schedule(enrolled_practitioner):
    value = enrolled_practitioner
    f = value.frappe
    f.DoesNotExistError = KeyError
    f.permission_rows.remove((PRACTITIONER, "create", None, None))
    f.meta[PRACTITIONER].access[("write", None)] = (0,)
    f.meta[SCHEDULE].access[("write", None)] = ()
    f.meta["Healthcare Schedule Time Slot"].access[("write", SCHEDULE)] = ()
    f.meta["Healthcare Schedule Time Slot"].parent_metas[SCHEDULE] = f.meta[SCHEDULE]
    f.evidence = f.db._conn
    f.evidence.__class__ = ScheduleEvidence
    f.evidence.snapshot_shares, f.evidence.live_shares = [], []
    f.evidence.snapshot_user_permissions, f.evidence.live_user_permissions = [], []
    f.evidence.companies = [{"name": "Clinic", "is_group": 0}]
    f.evidence.docshare_indexes = [dict(row) for row in DOCSHARE_INDEXES]
    f.evidence.user_permission_indexes = [dict(row) for row in USER_PERMISSION_INDEXES]
    f.evidence.company_indexes = [dict(row) for row in COMPANY_INDEXES]
    f.evidence.table_engines = {}
    f.evidence.tree_tables = {}
    f.evidence.tree_indexes = {}
    f.cached_user_permissions = None
    f.cache = SimpleNamespace(hget=lambda doctype, user: f.cached_user_permissions)
    for meta in f.meta.values():
        _with_table_fields(meta)
    for doctype in (COMPANY, PRACTITIONER, DEPARTMENT, UNIT):
        f.meta[doctype].is_nested_set = lambda: False
    for doctype, create, write in (
        ("Company", 0, 0), (PRACTITIONER, 0, 1), (UNIT, 0, 0), (SCHEDULE, 1, 0)
    ):
        row = {**f.evidence.standard["Company"][0], "parent": doctype,
               "create": create, "write": write}
        f.evidence.standard[doctype] = [row]
        f.meta[doctype].permissions = [dict(row)]
    f.documents[(PRACTITIONER, "Draft-1")]["practitioner_schedules"] = []
    f.documents[(UNIT, "Unit-1")] = {
        "name": "Unit-1", "company": "Clinic", "is_group": 0, "allow_appointments": 1,
    }
    for doctype, ptype, doc in (
        (PRACTITIONER, "write", None), (PRACTITIONER, "write", "Draft-1"),
        (UNIT, "read", None), (UNIT, "read", "Unit-1"),
        (SCHEDULE, "read", None), (SCHEDULE, "create", None),
        (SCHEDULE, "read", "schedule-1"),
    ):
        grant(f, doctype, ptype, doc=doc)
    get_doc = f.get_doc
    f.doc_loads = []

    def native_doc(doctype, name, **kwargs):
        f.doc_loads.append((doctype, name, kwargs.get("for_update", False)))
        doc = get_doc(doctype, name)
        doc.check_permission = lambda ptype: (
            None if f.has_permission(doctype, ptype, doc=doc.name) else value.deny()
        )
        return doc

    f.get_doc = native_doc

    def native_list(doctype, filters=None, fields=None, start=0, page_length=100, **kwargs):
        assert doctype != "User"
        f.lists.append(doctype)
        names = sorted(name for (dt, name), row in f.documents.items()
                       if dt == doctype and all(row.get(k) == v for k, v in (filters or {}).items()))
        return [SimpleNamespace(name=name) for name in names[start:start + page_length]]

    f.get_list = native_list

    def persist(practitioner, unit, slots):
        f.documents[(SCHEDULE, "schedule-1")] = {
            "name": "schedule-1", "schedule_name": "schedule-1", "disabled": 1,
            "allow_video_conferencing": 0, "time_slots": [SimpleNamespace(**s) for s in slots],
        }
        f.documents[(PRACTITIONER, practitioner.name)].update(
            modified="v2", practitioner_schedules=[
                SimpleNamespace(schedule="schedule-1", service_unit=unit.name),
            ],
        )
        return SimpleNamespace(name="schedule-1")

    value.owner_doctor_stage_schedule = Mock(side_effect=persist)
    return value


def test_schedule_only_actor_has_silent_bootstrap_and_can_stage(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    payload = session.bootstrap(value, workspace="REC")
    assert payload["staffActions"] == ["schedule"]
    assert "Draft-1" not in repr(payload) and "Unit-1" not in repr(payload)
    assert PRACTITIONER not in f.lists and UNIT not in f.lists
    assert owner_doctor_hours.lookup(value) == {
        "practitioners": [{"name": "Draft-1", "version": "v1"}],
        "serviceUnits": [{"name": "Unit-1"}],
    }
    assert owner_doctor_hours.stage(value, BODY, "csrf") == {
        "practitioner": "Draft-1", "version": "v2", "schedule": "schedule-1",
    }
    assert (PRACTITIONER, "Draft-1", True) in f.doc_loads
    assert (UNIT, "Unit-1", True) in f.doc_loads
    assert (SCHEDULE, "schedule-1", True) in f.doc_loads
    assert f.documents[(PRACTITIONER, "Draft-1")]["status"] == "Disabled"
    assert not any("FROM `tabDocPerm`" in sql and "AS requested" in sql
                   for sql in f.evidence.statements)
    value.owner_doctor_stage_schedule.assert_called_once()
    f.db.rollback.assert_not_called()


def test_schedule_fence_rejects_share_revoked_while_waiting(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    share = _share(f.session.user, DEPARTMENT, "Dept-1", read=1)
    f.evidence.snapshot_shares = [share]
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    assert f.evidence.snapshot_shares == [share]
    assert (DEPARTMENT, "read", "Dept-1", None) in f.permission_rows
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == [] and f.evidence.custom == {}
    f.db.rollback.assert_called_once_with()


def test_schedule_fence_rejects_current_user_permission_restriction(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    f.evidence.live_user_permissions = [
        _user_permission(allow=COMPANY, for_value="Other clinic"),
    ]
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []
    f.db.rollback.assert_called_once_with()


def test_schedule_fence_rejects_stale_user_permission_cache(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    f.cached_user_permissions = {DEPARTMENT: [
        {"doc": "Dept-1", "applicable_for": None, "is_default": 0, "hide_descendants": 0},
    ]}
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []


def test_schedule_fence_rejects_unreadable_user_permission_cache(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    f.cache.hget = Mock(side_effect=RuntimeError("cache unavailable"))
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()


@pytest.mark.parametrize("companies", [
    [{"name": "Clinic", "is_group": 0}, {"name": "Second clinic", "is_group": 0}],
    [{"name": "Renamed clinic", "is_group": 0}],
    [{"name": "Group", "is_group": 1}],
    [{"name": f"Clinic {index:04d}", "is_group": 0} for index in range(257)],
])
def test_schedule_fence_rejects_changed_company_topology(enrolled_schedule, companies):
    value = enrolled_schedule
    f = value.frappe
    assert session.bootstrap(value, workspace="REC")["staffActions"] == ["schedule"]
    f.evidence.companies = companies
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []


@pytest.mark.parametrize("evidence", ["shares", "user permissions"])
def test_schedule_fence_rejects_unbounded_evidence_ranges(enrolled_schedule, evidence):
    value = enrolled_schedule
    f = value.frappe
    if evidence == "shares":
        rows = [_share(f.session.user, DEPARTMENT, "Dept-1", read=1) for _ in range(65)]
        f.evidence.snapshot_shares = f.evidence.live_shares = rows
    else:
        rows = [_user_permission(name=f"up-{index}") for index in range(129)]
        f.evidence.snapshot_user_permissions = f.evidence.live_user_permissions = rows
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()


def test_schedule_fence_allows_stable_share_only_department_access(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    share = _share(f.session.user, DEPARTMENT, "Dept-1", read=1)
    f.evidence.snapshot_shares = f.evidence.live_shares = [share]
    f.permission_rows.discard((DEPARTMENT, "read", "Dept-1", None))
    f.permission_rows.discard((DEPARTMENT, "read", None, None))
    has_permission = f.has_permission

    def shared_read(doctype, ptype="read", doc=None, **kwargs):
        if doctype == DEPARTMENT and ptype == "read":
            return bool(f.evidence.live_shares)
        return has_permission(doctype, ptype, doc, **kwargs)

    f.has_permission = shared_read
    assert session.bootstrap(value, workspace="REC")["staffActions"] == ["schedule"]
    assert owner_doctor_hours.stage(value, BODY, "csrf") == {
        "practitioner": "Draft-1", "version": "v2", "schedule": "schedule-1",
    }
    assert any("FROM `tabDocShare` FORCE INDEX" in sql for sql in f.evidence.statements)
    assert any("FROM `tabUser Permission` FORCE INDEX" in sql for sql in f.evidence.statements)
    f.db.rollback.assert_not_called()


def test_schedule_fence_accepts_stock_everyone_and_mixed_shares(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    everyone = _share(None, DEPARTMENT, "Dept-1", everyone=1, read=1)
    individual = _share(f.session.user, PRACTITIONER, "Draft-1", write=1)
    f.evidence.snapshot_shares = f.evidence.live_shares = [everyone, individual]
    assert owner_doctor_hours.stage(value, BODY, "csrf") == {
        "practitioner": "Draft-1", "version": "v2", "schedule": "schedule-1",
    }
    f.db.rollback.assert_not_called()


def test_schedule_fence_rejects_stale_everyone_share_withdrawal(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    f.evidence.snapshot_shares = [
        _share(None, DEPARTMENT, "Dept-1", everyone=1, read=1),
    ]
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []
    f.db.rollback.assert_called_once_with()


def test_schedule_fence_rejects_null_individual_share(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    f.evidence.snapshot_shares = f.evidence.live_shares = [
        _share(None, DEPARTMENT, "Dept-1", read=1),
    ]
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()


def test_schedule_fence_matches_actor_by_database_collation(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    spelled = _share("Delegate@Example.Test", DEPARTMENT, "Dept-1", read=1)
    f.evidence.snapshot_shares = [spelled]
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    f.evidence.live_shares = [spelled]
    assert owner_doctor_hours.stage(value, BODY, "csrf")["schedule"] == "schedule-1"


@pytest.mark.parametrize("indexes, usable", [
    (DOCSHARE_INDEXES, True),
    ([_index("share_doctype", "share_doctype", 1)], False),
    ([_index("share_doctype", "share_doctype", 1), _index("share_name", "share_name", 1)], False),
    ([_index("share_doctype_share_name", "share_name", 1),
      _index("share_doctype_share_name", "share_doctype", 2)], False),
    ([_index("share_doctype_share_name", "share_doctype", 1),
      _index("share_doctype_share_name", "share_name", 2, Sub_part=20)], False),
    ([_index("share_doctype_share_name", "share_doctype", 1),
      _index("share_doctype_share_name", "share_name", 2, Ignored="YES")], False),
    ([_index("share_doctype_share_name", "share_doctype", 1, Index_type="HASH"),
      _index("share_doctype_share_name", "share_name", 2, Index_type="HASH")], False),
])
def test_share_evidence_requires_verified_compound_index(enrolled_schedule, indexes, usable):
    value = enrolled_schedule
    f = value.frappe
    f.evidence.docshare_indexes = [dict(row) for row in indexes]
    if usable:
        assert owner_doctor_hours.stage(value, BODY, "csrf")["schedule"] == "schedule-1"
        return
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []


@pytest.mark.parametrize("engines, indexes, companies, staged", [
    ({}, COMPANY_INDEXES, [{"name": "Clinic", "is_group": 0}], True),
    ({}, COMPANY_INDEXES + [_index("is_group", "is_group", 1)],
     [{"name": "Clinic", "is_group": 0}, {"name": "Group", "is_group": 1}], True),
    ({}, COMPANY_INDEXES + [_index("is_group", "is_group", 1, Sub_part=10)],
     [{"name": "Clinic", "is_group": 0}, {"name": "Group", "is_group": 1}], True),
    ({"tabCompany": "MyISAM"}, COMPANY_INDEXES, [{"name": "Clinic", "is_group": 0}], False),
    ({}, [_index("idx", "name", 1)], [{"name": "Clinic", "is_group": 0}], False),
    ({"tabCompany": "MyISAM"}, COMPANY_INDEXES + [_index("is_group", "is_group", 1)],
     [{"name": "Clinic", "is_group": 0}], False),
    ({}, COMPANY_INDEXES + [_index("is_group", "is_group", 1)],
     [{"name": "Clinic", "is_group": 0}, {"name": "Second", "is_group": 0}], False),
])
def test_company_evidence_requires_innodb_and_indexed_scope(
    enrolled_schedule, engines, indexes, companies, staged,
):
    value = enrolled_schedule
    f = value.frappe
    assert session.bootstrap(value, workspace="REC")["staffActions"] == ["schedule"]
    f.evidence.table_engines = dict(engines)
    f.evidence.company_indexes = [dict(row) for row in indexes]
    f.evidence.companies = companies
    if staged:
        assert owner_doctor_hours.stage(value, BODY, "csrf")["schedule"] == "schedule-1"
        return
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []


def test_schedule_department_exact_read_and_pagination(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    f.permission_rows.remove((DEPARTMENT, "read", None, None))
    f.meta[DEPARTMENT].access[("read", None)] = ()
    f.meta[DEPARTMENT].permissions = [
        {**f.meta[DEPARTMENT].permissions[0], "role": "Department Reader"},
    ]
    f.evidence.standard[DEPARTMENT] = f.meta[DEPARTMENT].permissions
    for index in range(101):
        name = f"A-hidden-{index:03d}"
        f.documents[(PRACTITIONER, name)] = {
            **f.documents[(PRACTITIONER, "Draft-1")], "name": name, "department": "private",
        }
        grant(f, PRACTITIONER, "read", doc=name)
        grant(f, PRACTITIONER, "write", doc=name)
    f.documents[(DEPARTMENT, "private")] = {"name": "private"}
    assert owner_doctor_hours.lookup(value)["practitioners"] == [{"name": "Draft-1", "version": "v1"}]
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, {**BODY, "practitioner": "A-hidden-000"}, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert owner_doctor_hours.stage(value, BODY, "csrf")["schedule"] == "schedule-1"


def test_target_policy_requires_exact_scope_and_create_not_write(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    target = {"practitioner": "Draft-1", "service_unit": "Unit-1"}
    assert staff_allowed(value, "schedule", target=target)
    f.permission_rows.remove((UNIT, "read", "Unit-1", None))
    assert not staff_allowed(value, "schedule", target=target)
    grant(f, UNIT, "read", doc="Unit-1")
    f.permission_rows.remove((SCHEDULE, "create", None, None))
    grant(f, SCHEDULE, "write")
    assert not staff_allowed(value, "schedule", target=target)


@pytest.mark.parametrize("failure", [
    "company count", "wrong epoch", "wrong sid", "csrf", "department mask", "department elevated",
    "not writable", "no create", "no schedule read", "membership revoked", "changed ACL",
    "locked practitioner denied", "locked unit denied", "locked department denied", "wrong unit name",
    "sid changes during target check", "connection changes during target check",
])
def test_direct_schedule_denials_do_not_write(enrolled_schedule, failure):
    value = enrolled_schedule
    f = value.frappe
    if failure == "company count":
        f.db.count = lambda *args: 2
    elif failure == "wrong epoch":
        f.local.request.headers["X-Clinic-Session-Epoch"] = "stale"
    elif failure == "wrong sid":
        f.local.request.cookies["sid"] = "stale"
    elif failure == "csrf":
        value.csrf_token_valid = lambda _: False
    elif failure == "department mask":
        f.meta[PRACTITIONER].masked.add("department")
    elif failure == "department elevated":
        f.meta[PRACTITIONER].fields["department"].permlevel = 1
    elif failure == "not writable":
        f.permission_rows.remove((PRACTITIONER, "write", "Draft-1", None))
    elif failure == "no create":
        f.permission_rows.remove((SCHEDULE, "create", None, None))
    elif failure == "no schedule read":
        f.permission_rows.remove((SCHEDULE, "read", None, None))
    elif failure == "membership revoked":
        f.evidence.grants[f.session.user] = []
    elif failure == "changed ACL":
        f.evidence.custom[UNIT] = [{**f.evidence.standard[UNIT][0], "read": 0}]
    elif failure == "wrong unit name":
        f.documents[(UNIT, "Unit-1")]["name"] = "unit-1"
    elif failure.endswith("during target check"):
        has_permission = f.has_permission

        def switch_context(doctype, ptype="read", doc=None, **kwargs):
            if doctype == DEPARTMENT and getattr(doc, "name", None) == "Dept-1":
                if failure.startswith("sid"):
                    f.session.sid = "new-session"
                else:
                    f.db._conn = object()
            return has_permission(doctype, ptype, doc, **kwargs)

        f.has_permission = switch_context
    else:
        doctype, name, ptype = {
            "locked practitioner denied": (PRACTITIONER, "Draft-1", "write"),
            "locked unit denied": (UNIT, "Unit-1", "read"),
            "locked department denied": (DEPARTMENT, "Dept-1", "read"),
        }[failure]
        get_doc = f.get_doc

        def revoke_on_lock(dt, key, **kwargs):
            if dt == doctype and key == name and kwargs.get("for_update"):
                f.permission_rows.discard((dt, ptype, key, None))
            return get_doc(dt, key, **kwargs)

        f.get_doc = revoke_on_lock
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()


def test_schedule_create_requires_elevated_write_but_existing_consumer_still_needs_all_write(
    enrolled_schedule,
):
    value = enrolled_schedule
    f = value.frappe
    meta = f.meta[SCHEDULE]
    field = meta.fields["disabled"]
    field.permlevel = 2
    meta.access[("read", None)] = (0, 2)
    meta.access[("write", None)] = (1,)
    assert not staff_allowed(value, "schedule")
    meta.access[("write", None)] = (2,)
    assert staff_allowed(value, "schedule")
    with pytest.raises(PermissionError):
        doctor_hours.check_field_authority(f, write=True)
    f.meta["Practitioner Service Unit Schedule"].access[("write", PRACTITIONER)] = ()
    assert not staff_allowed(value, "schedule")


@pytest.mark.parametrize("failure, status, code", [
    ("stale version", 409, "STALE_VERSION"), ("wrong company", 422, "VALIDATION"),
    ("bad slots", 422, "VALIDATION"), ("readback mismatch", 409, "WRITE_UNCERTAIN"),
    ("native save failure", 409, "WRITE_UNCERTAIN"),
])
def test_schedule_preserves_conflict_and_uncertain_write_contract(enrolled_schedule, failure, status, code):
    value = enrolled_schedule
    f = value.frappe
    body = BODY
    persist = value.owner_doctor_stage_schedule.side_effect
    if failure == "stale version":
        body = {**BODY, "version": "stale"}
    elif failure == "wrong company":
        f.documents[(UNIT, "Unit-1")]["company"] = "Other"
    elif failure == "bad slots":
        body = {**BODY, "slots": []}
    else:
        def failed_write(*args):
            result = persist(*args)
            if failure == "native save failure":
                raise RuntimeError("attachment save failed")
            f.documents[(SCHEDULE, result.name)]["disabled"] = 0
            return result

        value.owner_doctor_stage_schedule.side_effect = failed_write
    assert owner_doctor_hours.stage(value, body, "csrf") == {"code": code}
    assert f.local.response["http_status_code"] == status
    assert value.owner_doctor_stage_schedule.call_count == int(failure in {
        "readback mismatch", "native save failure",
    })
    assert f.db.rollback.call_count == int(failure != "bad slots")


def test_staged_schedule_requires_exact_native_read_permission(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    f.permission_rows.remove((SCHEDULE, "read", "schedule-1", None))
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_called_once()
    f.db.rollback.assert_called_once()


def _pinned_public_has_permission(frappe, calls):
    """Mirror Frappe 16's public wrapper exactly: silent, no ``print_logs``."""
    def has_permission(
        doctype=None, ptype="read", doc=None, user=None, throw=False, *,
        parent_doctype=None, debug=False, ignore_share_permissions=False,
    ):
        calls.append((doctype, ptype, getattr(doc, "name", doc)))
        return frappe.permissions.has_permission(
            doctype, ptype, doc=doc, user=user, print_logs=throw,
            parent_doctype=parent_doctype, debug=debug,
            ignore_share_permissions=ignore_share_permissions,
        )

    return has_permission


def test_schedule_calls_only_the_pinned_public_permission_wrapper(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    calls = []
    has_permission = _pinned_public_has_permission(f, calls)
    parameters = inspect.signature(has_permission).parameters
    assert list(parameters) == [
        "doctype", "ptype", "doc", "user", "throw",
        "parent_doctype", "debug", "ignore_share_permissions",
    ]
    assert not any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
    )
    f.has_permission = has_permission
    assert session.bootstrap(value, workspace="REC")["staffActions"] == ["schedule"]
    assert owner_doctor_hours.lookup(value)["practitioners"] == [
        {"name": "Draft-1", "version": "v1"},
    ]
    assert owner_doctor_hours.stage(value, BODY, "csrf") == {
        "practitioner": "Draft-1", "version": "v2", "schedule": "schedule-1",
    }
    assert (SCHEDULE, "create", None) in calls
    assert (PRACTITIONER, "write", "Draft-1") in calls
    assert (UNIT, "read", "Unit-1") in calls
    assert (DEPARTMENT, "read", "Dept-1") in calls
    assert (SCHEDULE, "read", "schedule-1") in calls


def _conditional_write_fixture(value, *, write=1, if_owner=1):
    """Native if_owner-only Write: generic Write false, exact owned draft true."""
    f = value.frappe
    actor = f.session.user
    row = {**f.meta[PRACTITIONER].permissions[0], "write": write, "if_owner": if_owner}
    f.meta[PRACTITIONER].permissions = [row]
    f.evidence.standard[PRACTITIONER] = [dict(row)]
    f.permission_rows.discard((PRACTITIONER, "write", None, None))
    f.permission_rows.discard((PRACTITIONER, "write", "Draft-1", None))
    f.documents[(PRACTITIONER, "Draft-1")]["owner"] = actor
    f.documents[(PRACTITIONER, "Other-1")] = {
        **f.documents[(PRACTITIONER, "Draft-1")], "name": "Other-1", "owner": "peer@example.test",
    }
    grant(f, PRACTITIONER, "read", doc="Other-1")
    has_permission = f.has_permission

    def conditional(doctype, ptype="read", doc=None, **kwargs):
        if doctype == PRACTITIONER and ptype == "write" and doc is not None:
            name = getattr(doc, "name", doc)
            return f.documents[(PRACTITIONER, name)].get("owner") == actor
        return has_permission(doctype, ptype, doc, **kwargs)

    f.has_permission = conditional
    return actor


def test_schedule_own_draft_uses_level_zero_conditional_write_only_for_discovery(
    enrolled_schedule,
):
    value = enrolled_schedule
    f = value.frappe
    actor = _conditional_write_fixture(value)
    assert f.has_permission(PRACTITIONER, "write") is False
    assert f.has_permission(PRACTITIONER, "write", doc="Draft-1") is True
    assert f.has_permission(PRACTITIONER, "write", doc="Other-1") is False
    assert session.bootstrap(value, workspace="REC")["staffActions"] == ["schedule"]
    assert owner_doctor_hours.lookup(value)["practitioners"] == [
        {"name": "Draft-1", "version": "v1"},
    ]
    assert owner_doctor_hours.stage(value, BODY, "csrf") == {
        "practitioner": "Draft-1", "version": "v2", "schedule": "schedule-1",
    }
    assert (PRACTITIONER, "write", None, None) not in f.permission_rows
    assert (PRACTITIONER, "write", "Draft-1", None) not in f.permission_rows
    assert f.documents[(PRACTITIONER, "Draft-1")]["owner"] == actor
    f.db.rollback.assert_not_called()


def test_schedule_non_owned_draft_is_hidden_and_denied_without_grant(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    _conditional_write_fixture(value)
    result = owner_doctor_hours.lookup(value)
    assert result["practitioners"] == [{"name": "Draft-1", "version": "v1"}]
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, {**BODY, "practitioner": "Other-1"}, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []
    f.db.rollback.assert_called_once_with()


def test_schedule_without_conditional_or_plain_write_still_denies(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    _conditional_write_fixture(value, write=0)
    assert f.has_permission(PRACTITIONER, "write") is False
    assert session.bootstrap(value, workspace="REC")["staffActions"] == []
    with pytest.raises(PermissionError):
        owner_doctor_hours.lookup(value)
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    assert f.inserts == []


class NativePermissionRow:
    """Pinned Meta custom rows are Documents, exposing ``as_dict`` on the class."""

    def __init__(self, **values):
        self.values = values

    @classmethod
    def as_dict(cls, row):
        return dict(row.values)


def test_conditional_write_accepts_native_document_permission_rows(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    actor = _conditional_write_fixture(value)
    f.meta[PRACTITIONER].permissions = [NativePermissionRow(
        role="Custom Staff Clerk", permlevel=0, read=1, create=0, write=1,
        select=0, mask=0, if_owner=1,
    )]
    assert not isinstance(f.meta[PRACTITIONER].permissions[0], dict)
    assert session.bootstrap(value, workspace="REC")["staffActions"] == ["schedule"]
    assert owner_doctor_hours.lookup(value)["practitioners"] == [
        {"name": "Draft-1", "version": "v1"},
    ]
    assert owner_doctor_hours.stage(value, BODY, "csrf") == {
        "practitioner": "Draft-1", "version": "v2", "schedule": "schedule-1",
    }
    assert (PRACTITIONER, "write", None, None) not in f.permission_rows
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, {**BODY, "practitioner": "Other-1"}, "csrf")
    assert f.documents[(PRACTITIONER, "Draft-1")]["owner"] == actor
    assert f.inserts == []


@pytest.mark.parametrize("values", [
    {"write": 0, "if_owner": 1},
    {"write": 2, "if_owner": 1},
    {"write": 1, "if_owner": 2},
    {"write": 1, "if_owner": 1, "permlevel": 1},
    {"write": 1, "if_owner": 1, "permlevel": None},
    {"write": 1, "if_owner": 1, "role": ""},
])
def test_conditional_write_rejects_malformed_native_rows(enrolled_schedule, values):
    value = enrolled_schedule
    f = value.frappe
    _conditional_write_fixture(value)
    row = {
        "role": "Custom Staff Clerk", "permlevel": 0, "read": 1, "create": 0,
        "write": 0, "select": 0, "mask": 0, "if_owner": 0, **values,
    }
    f.meta[PRACTITIONER].permissions = [NativePermissionRow(**row)]
    assert session.bootstrap(value, workspace="REC")["staffActions"] == []
    with pytest.raises(PermissionError):
        owner_doctor_hours.lookup(value)
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    assert f.inserts == []


def _nested_department(value, snapshot, live=None):
    f = value.frappe
    f.meta[DEPARTMENT].is_nested_set = lambda: True
    f.evidence.tree_indexes["tabMedical Department"] = [
        _index("PRIMARY", "name", 1), _index("lft", "lft", 1),
    ]
    f.evidence.tree_tables["tabMedical Department"] = {
        "snapshot": list(snapshot), "live": list(live if live is not None else snapshot),
    }


def _tree_row(name, lft, rgt):
    return {"name": name, "lft": lft, "rgt": rgt}


def _cached_department(*names):
    return {DEPARTMENT: [
        {"doc": name, "applicable_for": None, "is_default": 0, "hide_descendants": 0}
        for name in names
    ]}


def test_schedule_fence_accepts_stable_tree_permission_evidence(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    _nested_department(value, [
        _tree_row("Dept-1", 1, 6), _tree_row("Child-A", 2, 3), _tree_row("Child-B", 4, 5),
    ])
    f.evidence.snapshot_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.evidence.live_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.cached_user_permissions = _cached_department("Dept-1", "Child-A", "Child-B")
    assert owner_doctor_hours.stage(value, BODY, "csrf")["schedule"] == "schedule-1"
    assert any("FROM `tabMedical Department` FORCE INDEX (`lft`)" in sql
               for sql in f.evidence.statements)
    f.db.rollback.assert_not_called()


def test_schedule_fence_accepts_stable_leaf_permission(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    _nested_department(value, [_tree_row("Dept-1", 1, 2)])
    f.evidence.snapshot_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.evidence.live_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.cached_user_permissions = _cached_department("Dept-1")
    assert owner_doctor_hours.stage(value, BODY, "csrf")["schedule"] == "schedule-1"


def test_schedule_fence_rejects_stale_tree_despite_matching_old_cache(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    _nested_department(value, [
        _tree_row("Dept-1", 1, 6), _tree_row("Child-C", 2, 3),
    ])
    f.evidence.snapshot_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.evidence.live_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.cached_user_permissions = _cached_department("Dept-1", "Child-A", "Child-B")
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []


@pytest.mark.parametrize("cache", [
    {"Practitioner Schedule": [
        {"doc": "schedule-1", "applicable_for": None, "is_default": 0, "hide_descendants": 0},
    ]},
    {"Medical Department": [
        {"doc": "Old dept", "applicable_for": None, "is_default": 0, "hide_descendants": 0},
    ]},
    {"Practitioner Service Unit Schedule": [
        {"doc": "attach-1", "applicable_for": None, "is_default": 0, "hide_descendants": 0},
    ]},
])
def test_schedule_fence_rejects_stale_linked_or_schedule_cache(enrolled_schedule, cache):
    value = enrolled_schedule
    f = value.frappe
    _nested_department(value, [_tree_row("Dept-1", 1, 2)])
    f.cached_user_permissions = cache
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []


@pytest.mark.parametrize("snapshot, live", [
    ([_tree_row("Dept-1", 1, 6)], [_tree_row("Dept-1", 1, 8)]),
    ([], []),
    ([_tree_row("Dept-1", 1, 6), _tree_row("Dept-1", 1, 6)], [_tree_row("Dept-1", 1, 6)]),
    ([_tree_row("Dept-1", 0, 6)], [_tree_row("Dept-1", 0, 6)]),
])
def test_schedule_fence_rejects_unproven_tree_boundaries(enrolled_schedule, snapshot, live):
    value = enrolled_schedule
    f = value.frappe
    _nested_department(value, snapshot, live)
    f.evidence.snapshot_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.evidence.live_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.cached_user_permissions = _cached_department("Dept-1")
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()


def test_schedule_fence_rejects_unindexed_or_oversized_tree_range(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    _nested_department(value, [_tree_row("Dept-1", 1, len(range(260)) + 2)] + [
        _tree_row(f"Child-{index:03d}", index + 2, index + 3) for index in range(257)
    ])
    f.evidence.snapshot_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.evidence.live_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.cached_user_permissions = _cached_department("Dept-1")
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    f.evidence.tree_indexes["tabMedical Department"] = [_index("PRIMARY", "name", 1)]
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()


def test_schedule_fence_tree_range_uses_bounded_lft_window(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    _nested_department(value, [
        _tree_row("Dept-1", 1, 6), _tree_row("Child-A", 2, 3), _tree_row("Child-B", 4, 5),
        _tree_row("Other branch", 7, 10), _tree_row("Other child", 8, 9),
    ])
    f.evidence.snapshot_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.evidence.live_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.cached_user_permissions = _cached_department("Dept-1", "Child-A", "Child-B")
    assert owner_doctor_hours.stage(value, BODY, "csrf")["schedule"] == "schedule-1"
    ranges = [sql for sql in f.evidence.statements
              if "FROM `tabMedical Department` FORCE INDEX (`lft`)" in sql]
    assert len(ranges) == 2
    for sql in ranges:
        assert "`lft` > %s AND `lft` < %s" in sql
        assert "`rgt`" not in sql.split("WHERE")[1]
        assert "ORDER BY `lft` DESC" in sql
        assert sql.endswith("LIMIT 257 LOCK IN SHARE MODE") or sql.endswith("LIMIT 257")


@pytest.mark.parametrize("descendants, cached", [
    ([_tree_row("Overlap", 2, 7)], ("Dept-1", "Overlap")),
    ([_tree_row("Inverted", 2, 2)], ("Dept-1", "Inverted")),
    ([_tree_row("Twin", 2, 3), _tree_row("Twin", 4, 5)], ("Dept-1", "Twin")),
    ([{"name": "Odd", "lft": 2, "rgt": "3"}], ("Dept-1", "Odd")),
    ([{"name": "Odd", "lft": 2, "rgt": True}], ("Dept-1", "Odd")),
    ([_tree_row("Edge", 2, 6)], ("Dept-1", "Edge")),
])
def test_schedule_fence_rejects_descendants_that_do_not_fit_parent(
    enrolled_schedule, descendants, cached,
):
    value = enrolled_schedule
    f = value.frappe
    _nested_department(value, [_tree_row("Dept-1", 1, 6)] + descendants)
    f.evidence.snapshot_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.evidence.live_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.cached_user_permissions = _cached_department(*cached)
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []
    f.db.rollback.assert_called_once_with()


def test_schedule_fence_rejects_overflow_before_validating_range_rows(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    rows = [_tree_row("Dept-1", 1, 260)] + [
        _tree_row(f"Child-{index:03d}", index + 2, index + 3) for index in range(257)
    ]
    rows.append({"name": "Malformed", "lft": 259, "rgt": "bad"})
    _nested_department(value, rows)
    f.evidence.snapshot_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.evidence.live_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.cached_user_permissions = _cached_department("Dept-1")
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()


@pytest.mark.parametrize("engine", ["MyISAM", None])
def test_share_evidence_requires_innodb_before_reading(enrolled_schedule, engine):
    value = enrolled_schedule
    f = value.frappe
    f.evidence.docshare_indexes = [dict(row) for row in DOCSHARE_INDEXES]
    f.evidence.table_engines = {"tabDocShare": engine}
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []
    f.db.rollback.assert_called_once_with()
    assert not any("SHOW INDEX FROM `tabDocShare`" in sql for sql in f.evidence.statements)
    assert not any("FROM `tabDocShare` FORCE INDEX" in sql for sql in f.evidence.statements)


def _cached_key(doctype, *names):
    return {doctype: [
        {"doc": name, "applicable_for": None, "is_default": 0, "hide_descendants": 0}
        for name in names
    ]}


def test_schedule_fence_includes_custom_schedule_link_cache(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    f.meta[SCHEDULE].fields["clinic_location"] = SimpleNamespace(
        fieldname="clinic_location", fieldtype="Link", options="Clinic Location",
        permlevel=0, read_only=False,
    )
    assert owner_doctor_hours.stage(value, BODY, "csrf")["schedule"] == "schedule-1"
    f.cached_user_permissions = _cached_key("Clinic Location", "loc-1")
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_called_once()
    assert f.inserts == []


def test_schedule_fence_includes_additional_child_link_cache(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    f.meta[SCHEDULE].fields["custom_slots"] = SimpleNamespace(
        fieldname="custom_slots", fieldtype="Table", options="Custom Slot Extension",
        permlevel=0, read_only=False,
    )
    f.meta["Custom Slot Extension"] = _with_table_fields(Meta({
        "clinic_location": SimpleNamespace(
            fieldname="clinic_location", fieldtype="Link", options="Clinic Location",
            permlevel=0, read_only=False,
        ),
    }, {("read", "Practitioner Schedule"): (0,)}))
    assert owner_doctor_hours.stage(value, BODY, "csrf")["schedule"] == "schedule-1"
    f.cached_user_permissions = _cached_key("Clinic Location", "loc-1")
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_called_once()
    f.db.rollback.assert_called_once_with()
    assert f.inserts == []


def test_schedule_fence_rejects_equal_root_expansion_drift(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    _nested_department(
        value,
        [_tree_row("Dept-1", 1, 6), _tree_row("Child-A", 2, 3)],
        [_tree_row("Dept-1", 1, 6), _tree_row("Child-B", 2, 3)],
    )
    f.evidence.snapshot_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.evidence.live_user_permissions = [_user_permission(allow=DEPARTMENT, for_value="Dept-1")]
    f.cached_user_permissions = _cached_department("Dept-1", "Child-A")
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_not_called()
    assert f.inserts == []
    ranges = [sql for sql in f.evidence.statements
              if "FROM `tabMedical Department` FORCE INDEX (`lft`)" in sql]
    assert ranges
    for sql in ranges:
        assert "`lft` > %s AND `lft` < %s" in sql


def test_schedule_fence_detects_computed_only_child_link(enrolled_schedule):
    value = enrolled_schedule
    f = value.frappe
    f.meta[SCHEDULE].fields["computed_slots"] = SimpleNamespace(
        fieldname="computed_slots", fieldtype="Table", options="Computed Slot Extension",
        permlevel=0, read_only=False, is_virtual=1,
    )
    f.meta["Computed Slot Extension"] = _with_table_fields(Meta({
        "computed_location": SimpleNamespace(
            fieldname="computed_location", fieldtype="Link", options="Computed Location",
            permlevel=0, read_only=False,
        ),
    }, {("read", "Practitioner Schedule"): (0,)}))
    assert "Computed Slot Extension" not in [
        field.options for field in f.meta[SCHEDULE].get_table_fields()
    ]
    assert "Computed Slot Extension" in [
        field.options for field in f.meta[SCHEDULE].get_table_fields(include_computed=True)
    ]
    assert owner_doctor_hours.stage(value, BODY, "csrf")["schedule"] == "schedule-1"
    f.cached_user_permissions = _cached_key("Computed Location", "loc-9")
    with pytest.raises(PermissionError):
        owner_doctor_hours.stage(value, BODY, "csrf")
    value.owner_doctor_stage_schedule.assert_called_once()
    f.db.rollback.assert_called_once_with()
    assert f.inserts == []

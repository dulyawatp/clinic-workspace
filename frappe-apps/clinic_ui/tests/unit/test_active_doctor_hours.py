"""Active doctor weekly hours: authority, opaque revision and in-place append.

Framework-free endpoint tests. The fake exposes only native-shaped document,
list and permission calls; it raises for raw database helpers so the tests
also prove this lane never reaches SQL, row locks or Patient records.
"""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from clinic_ui.endpoints import active_doctor_hours as endpoint
from clinic_ui.endpoints import session


class Denied(Exception):
    pass


class DoesNotExist(Exception):
    pass


def field(fieldtype, options=None, permlevel=0):
    return SimpleNamespace(
        fieldtype=fieldtype, options=options, permlevel=permlevel
    )


class Meta:
    def __init__(self, fields, *, istable=0):
        self.fields = {
            name: SimpleNamespace(
                fieldname=name, fieldtype=definition[0],
                options=definition[1], permlevel=0,
            )
            for name, definition in fields.items()
        }
        self.istable = istable
        self.masked = set()

    def get_field(self, name):
        return self.fields.get(name)

    def get_permlevel_access(self, permission_type="read", user=None, parenttype=None):
        return [0]

    def get_masked_fields(self, parenttype=None):
        return [SimpleNamespace(fieldname=name) for name in sorted(self.masked)]


def child(name, **values):
    row = SimpleNamespace(
        name=name, parent=None, parenttype=None, parentfield=None, idx=0,
        **values,
    )
    return row


class Doc:
    def __init__(self, frappe, doctype, name, **values):
        self._frappe = frappe
        self.doctype = doctype
        self.name = name
        self.__dict__.update(values)

    def check_permission(self, ptype, *args):
        if not self._frappe.has_permission(
            self.doctype, ptype, doc=self.name, user=self._frappe.session.user
        ):
            raise Denied("denied")

    def get(self, key, default=None):
        return getattr(self, key, default)

    def save(self):
        self._frappe.save_calls.append((self.doctype, self.name))
        if self._frappe.on_save is not None:
            self._frappe.on_save(self)
        self._frappe.modified_serial += 1
        self.modified = f"m{self._frappe.modified_serial}"
        return self

    def append(self, fieldname, row):
        rows = getattr(self, fieldname)
        values = dict(row)
        child_row = SimpleNamespace(**values)
        child_row.idx = len(rows) + 1
        child_row.name = f"{self.name}-slot-{child_row.idx}"
        child_row.parent = self.name
        child_row.parenttype = self.doctype
        child_row.parentfield = fieldname
        rows.append(child_row)
        return child_row


class FakeFrappe:
    PermissionError = Denied
    DoesNotExistError = DoesNotExist
    ValidationError = type("ValidationError", (Exception,), {})
    TimestampMismatchError = type("TimestampMismatchError", (Exception,), {})

    def __init__(self, actor="admin@example.test", sid="sid-1"):
        self.session = SimpleNamespace(user=actor, sid=sid)
        self.local = SimpleNamespace(
            request=SimpleNamespace(
                headers={
                    "X-Clinic-Workspace": "ADM",
                    "X-Clinic-Session-Epoch": "epoch",
                },
                cookies={"sid": sid},
            ),
            response={},
            flags=SimpleNamespace(),
        )
        self.meta = {
            "Healthcare Practitioner": Meta({
                "practitioner_name": ("Data", None),
                "status": ("Select", None),
                "practitioner_schedules": (
                    "Table", "Practitioner Service Unit Schedule"
                ),
            }),
            "Practitioner Service Unit Schedule": Meta({
                "schedule": ("Link", "Practitioner Schedule"),
                "service_unit": ("Link", "Healthcare Service Unit"),
            }, istable=1),
            "Practitioner Schedule": Meta({
                "schedule_name": ("Data", None),
                "disabled": ("Check", None),
                "allow_video_conferencing": ("Check", None),
                "time_slots": ("Table", "Healthcare Schedule Time Slot"),
            }),
            "Healthcare Schedule Time Slot": Meta({
                "day": ("Select", None),
                "from_time": ("Time", None),
                "to_time": ("Time", None),
                "duration": ("Float", None),
                "maximum_appointments": ("Int", None),
            }, istable=1),
            "Healthcare Service Unit": Meta({
                "company": ("Link", "Company"),
                "is_group": ("Check", None),
                "allow_appointments": ("Check", None),
            }),
            "Company": Meta({"is_group": ("Check", None)}),
            "Patient": Meta({
                "patient_name": ("Data", None),
                "status": ("Select", None),
            }),
        }
        self.documents = {}
        self.granted = set()
        self.denied_docs = set()
        self.calls = []
        self.save_calls = []
        self.modified_serial = 10
        self.on_save = None
        self.companies = [SimpleNamespace(name="Clinic", is_group=0)]
        self.patient_reads = []
        self.permissions = SimpleNamespace(
            has_permission=self._permissions_has_permission
        )
        self.db = SimpleNamespace(
            count=self._count,
            get_value=self._get_value,
            get_all=self._get_all,
            rollback=self._rollback,
            get_values=self._forbidden,
            sql=self._forbidden,
            exists=self._forbidden,
        )

    def _forbidden(self, *args, **kwargs):
        raise AssertionError("raw database access is forbidden")

    def _rollback(self):
        self.calls.append(("rollback",))

    def _count(self, doctype, filters=None):
        self.calls.append(("db_count", doctype))
        if doctype == "Company":
            return sum(
                1 for company in self.companies
                if not filters or all(getattr(company, k) == v for k, v in filters.items())
            )
        if doctype == "Practitioner Service Unit Schedule":
            return sum(
                1 for (dt, _), doc in self.documents.items()
                if dt == "Healthcare Practitioner"
                for row in doc.practitioner_schedules
                if _matches(row, filters)
            )
        raise AssertionError("unexpected count")

    def _get_value(self, doctype, name, fields, **kwargs):
        self.calls.append(("db_get_value", doctype))
        row = self.documents.get((doctype, name))
        if row is None:
            return None
        if isinstance(fields, (list, tuple)):
            values = tuple(getattr(row, key, None) for key in fields)
            if kwargs.get("as_dict"):
                return dict(zip(fields, values))
            return values
        return getattr(row, fields, None)

    def _get_all(self, doctype, **kwargs):
        self.calls.append(("db_get_all", doctype))
        return []

    def _permissions_has_permission(
        self, doctype, ptype="read", doc=None, user=None, print_logs=False,
    ):
        return self.has_permission(doctype, ptype, doc=doc, user=user)

    def has_permission(
        self, doctype, ptype="read", doc=None, user=None, throw=False, *,
        parent_doctype=None, **kwargs,
    ):
        name = getattr(doc, "name", doc)
        key = (doctype, ptype, name, parent_doctype)
        self.calls.append(("permission", key))
        if (doctype, ptype, name, None) in self.denied_docs:
            return False
        if (doctype, ptype, None, None) in self.denied_docs:
            return False
        if (doctype, ptype, name, parent_doctype) in self.granted:
            return True
        return (doctype, ptype, None, parent_doctype) in self.granted

    def get_meta(self, doctype):
        self.calls.append(("get_meta", doctype))
        return self.meta[doctype]

    def get_doc(self, doctype, name=None, **kwargs):
        if isinstance(doctype, dict):
            raise AssertionError("document construction is not used")
        self.calls.append(("get_doc", (doctype, name)))
        key = (doctype, name)
        if key not in self.documents:
            raise DoesNotExist(doctype, name)
        if doctype == "Patient":
            self.patient_reads.append(name)
        return self.documents[key]

    def get_list(self, doctype, **kwargs):
        self.calls.append(("get_list", doctype))
        parent_doctype = kwargs.get("parent_doctype")
        if not self.has_permission(
            doctype, "read", user=self.session.user, parent_doctype=parent_doctype
        ):
            raise Denied("list denied")
        filters = kwargs.get("filters") or {}
        or_filters = list(kwargs.get("or_filters") or ())
        fields = list(kwargs.get("fields") or ["name"])
        start = kwargs.get("limit_start", kwargs.get("start", 0)) or 0
        length = kwargs.get(
            "limit_page_length", kwargs.get("page_length", 20)
        )
        if doctype == "Healthcare Practitioner":
            rows = [
                doc for (dt, _), doc in self.documents.items()
                if dt == doctype
            ]
            rows = [doc for doc in rows if _matches(doc, filters)]
            if or_filters:
                rows = [
                    doc for doc in rows
                    if any(_matches(doc, {field: (op, cond)}) for field, op, cond in or_filters)
                ]
            rows.sort(key=lambda doc: (
                getattr(doc, "practitioner_name", "") or "",
                getattr(doc, "name", "") or "",
            ))
            rows = [
                {key: getattr(doc, key, None) for key in fields}
                for doc in rows
            ]
        elif doctype == "Practitioner Service Unit Schedule":
            rows = []
            for (dt, _), doc in self.documents.items():
                if dt != "Healthcare Practitioner":
                    continue
                for row in getattr(doc, "practitioner_schedules", ()):
                    values = {
                        "name": getattr(row, "name", None),
                        "parent": getattr(row, "parent", doc.name),
                        "parenttype": getattr(row, "parenttype", "Healthcare Practitioner"),
                        "parentfield": getattr(row, "parentfield", "practitioner_schedules"),
                        "idx": getattr(row, "idx", 1),
                        "schedule": getattr(row, "schedule", None),
                        "service_unit": getattr(row, "service_unit", None),
                    }
                    rows.append(values)
            rows = [
                row for row in rows
                if all(row.get(key) == value for key, value in filters.items())
            ]
            rows.sort(key=lambda row: (row.get("parent") or "", row.get("idx") or 0))
            rows = [
                {key: row.get(key) for key in fields}
                for row in rows
            ]
        elif doctype == "Company":
            rows = [
                SimpleNamespace(name=company.name)
                for company in self.companies
                if all(getattr(company, k) == v for k, v in filters.items())
            ]
        else:
            raise AssertionError(f"unexpected list doctype {doctype}")
        if length is not None:
            return rows[start:start + length]
        return rows[start:]


def _matches(doc, filters):
    for key, condition in filters.items():
        value = getattr(doc, key, None)
        if isinstance(condition, tuple):
            operator, operand = condition
            if operator == "like":
                needle = str(operand).strip("%").casefold()
                if needle not in str(value or "").casefold():
                    return False
            elif operator == "in":
                if value not in operand:
                    return False
            else:
                return False
        elif value != condition:
            return False
    return True


class FakeGateway:
    def __init__(self, *, role="ADM", actor="admin@example.test", sid="sid-1"):
        self.frappe = FakeFrappe(actor=actor, sid=sid)
        self.role = role
        self.active_actor = True
        self.denials = []
        self.responses = []
        self.rollbacks = 0
        self.strips = 0
        self.no_store = 0
        self.traceback_suppressed = 0
        self.csrf = "csrf"
        self.view = SimpleNamespace(
            user=actor, sid=sid, full_name="Clinic Admin", enabled=True,
            roles=("System Manager", "Item Manager", "Healthcare Administrator",
                   "Clinic Clinical Master Maintainer"),
        )
        self.settings = SimpleNamespace(epoch_secret=b"0" * 32)

    def setting(self, key):
        return None

    def deny(self):
        self.denials.append(True)
        raise Denied("denied")

    def csrf_token_valid(self, token):
        return token == self.csrf

    def _staff_active_actor(self):
        return self.active_actor

    def _fields_readable(self, meta, fields, parenttype=None, *, masked_fieldnames=None):
        try:
            user = self.frappe.session.user
            accessible = set(meta.get_permlevel_access(
                "read", user=user, parenttype=parenttype
            ))
            if masked_fieldnames is None:
                masked_fields = (
                    meta.get_masked_fields(parenttype=parenttype)
                    if parenttype is not None else meta.get_masked_fields()
                )
                masked_fieldnames = {
                    getattr(item, "fieldname", None) for item in masked_fields
                }
            for name in fields:
                if name in masked_fieldnames:
                    return False
                definition = meta.get_field(name)
                if definition is None or definition.permlevel not in accessible:
                    return False
            return True
        except Exception:
            return False

    def fresh_user_roles(self, user):
        return self.view.roles

    def suppress_traceback(self):
        self.traceback_suppressed += 1

    def mark_no_store(self):
        self.no_store += 1

    def respond_write(self, status, payload):
        self.frappe.local.response["http_status_code"] = status
        self.responses.append((status, payload))
        return payload

    def rollback(self):
        self.rollbacks += 1
        self.frappe.db.rollback()

    def strip_message_channels(self):
        self.strips += 1


def grant_default_permissions(frappe, *, write=True):
    for entry in (
        ("Healthcare Practitioner", "read", None, None),
        ("Healthcare Service Unit", "read", None, None),
        ("Practitioner Schedule", "read", None, None),
        ("Company", "read", None, None),
        ("Practitioner Service Unit Schedule", "read", None,
         "Healthcare Practitioner"),
        ("Healthcare Schedule Time Slot", "read", None,
         "Practitioner Schedule"),
    ):
        frappe.granted.add(entry)
    if write:
        frappe.granted.add(
            ("Practitioner Schedule", "write", None, None)
        )
        frappe.granted.add(
            ("Healthcare Schedule Time Slot", "write", None,
             "Practitioner Schedule")
        )


def slot_row(name, day, from_time, to_time, duration=30, maximum=2):
    return SimpleNamespace(
        name=name, day=day, from_time=from_time, to_time=to_time,
        duration=duration, maximum_appointments=maximum,
    )


def timed_row(name, day, from_time, to_time, **values):
    return SimpleNamespace(
        name=name, day=day, from_time=from_time, to_time=to_time, **values
    )


class Harness:
    def __init__(self, *, role="ADM"):
        self.gateway = FakeGateway(role=role)
        self.frappe = self.gateway.frappe
        grant_default_permissions(self.frappe)
        self.frappe.documents[("Company", "Clinic")] = Doc(
            self.frappe, "Company", "Clinic", is_group=0
        )
        self.view = self.gateway.view
        self.auth_patch = pytest.MonkeyPatch()
        self.auth_patch.setattr(
            endpoint.production_read, "authorize_if_selected",
            lambda *args, **kwargs: (self.gateway.settings, self.view, self.gateway.role),
        )

    def close(self):
        self.auth_patch.undo()

    def add_unit(self, name="unit-1", *, company="Clinic", is_group=0, allow=1):
        self.frappe.documents[("Healthcare Service Unit", name)] = Doc(
            self.frappe, "Healthcare Service Unit", name,
            company=company, is_group=is_group, allow_appointments=allow,
        )

    def add_schedule(self, name, slots, *, disabled=0, video=0):
        doc = Doc(
            self.frappe, "Practitioner Schedule", name,
            schedule_name=name, disabled=disabled,
            allow_video_conferencing=video, time_slots=list(slots),
            modified=f"m-{name}",
        )
        self.frappe.documents[("Practitioner Schedule", name)] = doc
        return doc

    def add_practitioner(self, name, display_name, *, status="Active", attachments=()):
        rows = []
        for idx, (schedule, unit) in enumerate(attachments, 1):
            rows.append(SimpleNamespace(
                name=f"{name}-att-{idx}", idx=idx, parent=name,
                parenttype="Healthcare Practitioner",
                parentfield="practitioner_schedules",
                schedule=schedule, service_unit=unit,
            ))
        doc = Doc(
            self.frappe, "Healthcare Practitioner", name,
            practitioner_name=display_name, status=status,
            practitioner_schedules=rows, modified=f"m-{name}",
        )
        self.frappe.documents[("Healthcare Practitioner", name)] = doc
        return doc

    def friday_schedule(self, name="sched-1"):
        self.add_unit()
        self.add_schedule(name, [
            slot_row(f"{name}-slot-1", "Friday", "17:00:00", "18:00:00", 30, 2)
        ])
        self.add_practitioner("doc-1", "Dr Same Name", attachments=[(name, "unit-1")])
        return name

    def call(self, fn, *args, **kwargs):
        return fn(self.gateway, *args, **kwargs)

    def add_slot(self, body, csrf="csrf"):
        return endpoint.add_slot(self.gateway, body, csrf)

    def detail(self, practitioner="doc-1", csrf="csrf"):
        return endpoint.detail(self.gateway, {"practitioner": practitioner}, csrf)

    def search(self, body, csrf="csrf"):
        return endpoint.search(self.gateway, body, csrf)


@pytest.fixture
def harness():
    value = Harness()
    yield value
    value.close()


def test_search_requires_selected_admin_or_manager_csrf_and_native_read(harness):
    h = harness
    h.friday_schedule()
    h.gateway.role = "REC"
    with pytest.raises(Denied):
        h.search({"page": 1})
    h.gateway.role = "ADM"
    with pytest.raises(Denied):
        h.search({"page": 1}, csrf="wrong")
    h.gateway.csrf = "csrf"
    h.frappe.granted.discard(("Healthcare Practitioner", "read", None, None))
    before = len(h.frappe.calls)
    with pytest.raises(Denied):
        h.search({"page": 1})
    calls = h.frappe.calls[before:]
    assert ("get_list", "Healthcare Practitioner") not in calls
    assert ("permission", ("Healthcare Practitioner", "read", None, None)) in calls
    # The permission check precedes the list query once restored.
    grant_default_permissions(h.frappe)
    h.frappe.calls.clear()
    result = h.search({"page": 1})
    kinds = [call[0] for call in h.frappe.calls]
    assert kinds.index("permission") < kinds.index("get_list")
    assert result == {"page": 1, "items": [
        {"id": "doc-1", "name": "Dr Same Name"}
    ], "hasNext": False}


def test_search_pages_twenty_active_readable_choices_and_matches_name_or_id(harness):
    h = harness
    h.add_unit()
    h.friday_schedule()
    # Same display name intentionally stays two distinct explicit choices.
    h.add_practitioner("doc-2", "Dr Same Name", attachments=[("sched-1", "unit-1")])
    # Remove second attachment sharing sched-1 so detail uniqueness is not this test.
    h.frappe.documents[("Healthcare Practitioner", "doc-2")].practitioner_schedules = []
    for index in range(25):
        name = f"doc-{index + 10:02d}"
        h.add_practitioner(name, f"Doctor {index + 10:02d}")
    h.add_practitioner("doc-disabled", "Disabled Doctor", status="Disabled")
    h.add_practitioner("doc-hidden", "Hidden Doctor")
    h.frappe.denied_docs.add(
        ("Healthcare Practitioner", "read", "doc-hidden", None)
    )
    first = h.search({"page": 1})
    assert first["page"] == 1
    assert len(first["items"]) == 20
    assert first["hasNext"] is True
    assert all(set(item) == {"id", "name"} for item in first["items"])
    ids = {item["id"] for item in first["items"]}
    assert "doc-disabled" not in ids and "doc-hidden" not in ids
    second = h.search({"page": 2})
    assert second["page"] == 2
    assert second["hasNext"] is False
    all_ids = ids | {item["id"] for item in second["items"]}
    assert {"doc-1", "doc-2"} <= all_ids
    assert "doc-disabled" not in all_ids and "doc-hidden" not in all_ids
    by_name = h.search({"page": 1, "query": "Same Name"})
    assert {item["id"] for item in by_name["items"]} == {"doc-1", "doc-2"}
    by_id = h.search({"page": 1, "query": "doc-24"})
    assert [item["id"] for item in by_id["items"]] == ["doc-24"]
    for body in ({"page": 0}, {"page": True}, {"page": 1, "query": 3},
                 {"page": 1, "extra": 1}):
        assert h.search(body) == {"code": "VALIDATION"}
        assert h.gateway.frappe.local.response["http_status_code"] == 422


def test_detail_returns_native_minutes_unit_string_and_opaque_all_attachment_revision(harness):
    h = harness
    h.friday_schedule()
    h.add_unit("unit-2")
    h.add_schedule("sched-2", [
        slot_row("s2-slot-1", "Monday", "09:00:00", "10:00:00", 15, 4)
    ])
    practitioner = h.frappe.documents[("Healthcare Practitioner", "doc-1")]
    practitioner.practitioner_schedules.append(SimpleNamespace(
        name="doc-1-att-2", idx=2, parent="doc-1",
        parenttype="Healthcare Practitioner", parentfield="practitioner_schedules",
        schedule="sched-2", service_unit="unit-2",
    ))
    result = h.detail()
    assert result["practitioner"] == "doc-1"
    assert result["name"] == "Dr Same Name"
    assert [item["schedule"] for item in result["schedules"]] == [
        "sched-1", "sched-2"
    ]
    first = result["schedules"][0]
    assert first["unit"] == "unit-1"
    assert first["slots"] == [{
        "day": "Friday", "from_time": "17:00", "to_time": "18:00",
        "duration": 30, "maximum_appointments": 2,
    }]
    assert isinstance(first["version"], str)
    assert "sched-1" not in first["version"]
    second = result["schedules"][1]
    assert second["slots"][0]["from_time"] == "09:00"
    assert second["slots"][0]["to_time"] == "10:00"
    # The opaque revision covers every attachment: changing the unrelated
    # second schedule or moving its attachment invalidates schedule one too.
    old_version = first["version"]
    h.frappe.documents[("Practitioner Schedule", "sched-2")].time_slots[0].from_time = "08:00:00"
    changed = h.detail()
    assert changed["schedules"][0]["version"] != old_version
    h.frappe.documents[("Practitioner Schedule", "sched-2")].time_slots[0].from_time = "09:00:00"
    practitioner.practitioner_schedules[1].service_unit = "unit-1"
    assert h.detail()["schedules"][0]["version"] != old_version


def test_detail_omits_shared_disabled_unreadable_and_ineligible_attachments(harness):
    h = harness
    h.friday_schedule()
    h.add_unit("unit-2")
    h.add_schedule("shared", [
        slot_row("shared-slot", "Friday", "17:00:00", "18:00:00", 30, 2)
    ])
    h.add_practitioner("doc-other", "Other Doctor", attachments=[("shared", "unit-2")])
    h.add_schedule("disabled", [
        slot_row("disabled-slot", "Friday", "17:00:00", "18:00:00", 30, 2)
    ], disabled=1)
    h.add_schedule("unreadable", [
        slot_row("unreadable-slot", "Friday", "17:00:00", "18:00:00", 30, 2)
    ])
    h.frappe.denied_docs.add(
        ("Practitioner Schedule", "read", "unreadable", None)
    )
    practitioner = h.frappe.documents[("Healthcare Practitioner", "doc-1")]
    for idx, (schedule, unit) in enumerate(
        (("shared", "unit-2"), ("disabled", "unit-1"), ("unreadable", "unit-1")), 2
    ):
        practitioner.practitioner_schedules.append(SimpleNamespace(
            name=f"extra-{idx}", idx=idx, parent="doc-1",
            parenttype="Healthcare Practitioner",
            parentfield="practitioner_schedules",
            schedule=schedule, service_unit=unit,
        ))
    result = h.detail()
    assert [item["schedule"] for item in result["schedules"]] == ["sched-1"]
    h.frappe.denied_docs.add(("Healthcare Service Unit", "read", "unit-1", None))
    assert h.detail()["schedules"] == []


def test_add_slot_preserves_friday_and_adds_positive_checkin_wednesday(harness):
    h = harness
    schedule_name = h.friday_schedule()
    before = h.detail()
    version = before["schedules"][0]["version"]
    result = h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version,
        "slot": {
            "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
            "duration": 30, "maximum_appointments": 2,
        },
    })
    assert h.frappe.save_calls == [("Practitioner Schedule", "sched-1")]
    schedule = h.frappe.documents[("Practitioner Schedule", "sched-1")]
    assert [(row.day, _text(row.from_time), _text(row.to_time),
             row.duration, row.maximum_appointments)
            for row in schedule.time_slots] == [
        ("Friday", "17:00", "18:00", 30, 2),
        ("Wednesday", "09:00", "10:00", 30, 2),
    ]
    assert result["practitioner"] == "doc-1"
    assert result["name"] == "Dr Same Name"
    saved = result["schedules"][0]
    assert saved["version"] != version
    assert saved["unit"] == "unit-1"
    assert saved["slots"][0] == {
        "day": "Friday", "from_time": "17:00", "to_time": "18:00",
        "duration": 30, "maximum_appointments": 2,
    }
    assert saved["slots"][1] == {
        "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
        "duration": 30, "maximum_appointments": 2,
    }
    assert saved["slots"][1]["maximum_appointments"] > 0
    assert result == h.detail()


def _many_slot_schedule(harness, count):
    harness.add_unit()
    schedule = harness.add_schedule("sched-1", [
        slot_row(
            f"existing-{i + 1}", "Monday",
            f"{i // 3:02d}:{i % 3 * 20:02d}:00",
            f"{i // 3:02d}:{i % 3 * 20 + 10:02d}:00", 10, 1,
        )
        for i in range(count)
    ])
    harness.add_practitioner("doc-1", "Dr Same Name", attachments=[("sched-1", "unit-1")])
    return schedule


def test_detail_reads_more_than_56_slots(harness):
    schedule = _many_slot_schedule(harness, 58)

    schedules = harness.detail()["schedules"]

    assert len(schedules) == 1
    slots = schedules[0]["slots"]
    assert [(slot["from_time"], slot["to_time"]) for slot in slots] == [
        (row.from_time[:5], row.to_time[:5]) for row in schedule.time_slots
    ]


def test_add_slot_appends_57th_row_and_confirms_receipt(harness):
    schedule = _many_slot_schedule(harness, 56)
    before = harness.detail()["schedules"][0]
    names = [row.name for row in schedule.time_slots]
    slot = {
        "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
        "duration": 30, "maximum_appointments": 2,
    }

    result = harness.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
        "version": before["version"], "slot": slot,
    })

    assert "code" not in result, result
    assert harness.frappe.save_calls == [("Practitioner Schedule", "sched-1")]
    assert [row.name for row in schedule.time_slots] == [*names, "sched-1-slot-57"]
    saved = result["schedules"][0]
    assert saved["version"] != before["version"]
    assert saved["slots"] == [*before["slots"], slot]
    assert result == harness.detail()


def test_add_slot_rejects_overlap_with_final_row_beyond_56_without_save(harness):
    schedule = _many_slot_schedule(harness, 58)
    before = harness.detail()
    last = schedule.time_slots[-1]

    assert len(before["schedules"]) == 1
    assert harness.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
        "version": before["schedules"][0]["version"],
        "slot": {
            "day": last.day, "from_time": last.from_time[:5], "to_time": last.to_time[:5],
            "duration": 10, "maximum_appointments": 1,
        },
    }) == {"code": "VALIDATION"}
    assert harness.frappe.save_calls == []
    assert harness.detail() == before


def test_detail_includes_native_timed_rows_and_historical_positive_duration(harness):
    h = harness
    h.add_unit()
    h.add_schedule("timed", [
        timed_row("native-timed", "Monday", "09:00:00", "10:00:00"),
        timed_row(
            "none-timed", "Tuesday", "09:00:00", "10:00:00",
            duration=None, maximum_appointments=None,
        ),
        timed_row(
            "zero-timed", "Thursday", "09:00:00", "10:00:00",
            duration=0.0, maximum_appointments=0,
        ),
        slot_row("history-timed", "Wednesday", "09:00:00", "10:00:00", 45, 0),
    ])
    h.add_practitioner("doc-1", "Dr Same Name", attachments=[("timed", "unit-1")])

    schedules = h.detail()["schedules"]

    assert [item["schedule"] for item in schedules] == ["timed"]
    assert schedules[0]["slots"] == [
        {"day": "Monday", "from_time": "09:00", "to_time": "10:00",
         "duration": 0, "maximum_appointments": 0},
        {"day": "Tuesday", "from_time": "09:00", "to_time": "10:00",
         "duration": 0, "maximum_appointments": 0},
        {"day": "Thursday", "from_time": "09:00", "to_time": "10:00",
         "duration": 0, "maximum_appointments": 0},
        {"day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
         "duration": 45, "maximum_appointments": 0},
    ]


def test_add_slot_appends_timed_rows_to_zero_maximum_schedule_preserving_existing(harness):
    h = harness
    h.add_unit()
    native = timed_row("native-timed", "Monday", "09:00:00", "10:00:00")
    historical = slot_row("history-timed", "Tuesday", "09:00:00", "10:00:00", 45, 0)
    schedule = h.add_schedule("timed", [native, historical])
    h.add_practitioner("doc-1", "Dr Same Name", attachments=[("timed", "unit-1")])
    before = h.detail()
    version = before["schedules"][0]["version"]

    result = h.add_slot({
        "practitioner": "doc-1", "schedule": "timed", "unit": "unit-1",
        "version": version,
        "slots": [{
            "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
            "duration": 0, "maximum_appointments": 0,
        }],
    })

    assert "code" not in result, result
    assert h.frappe.save_calls == [("Practitioner Schedule", "timed")]
    assert [row.name for row in schedule.time_slots] == [
        "native-timed", "history-timed", "timed-slot-3",
    ]
    assert getattr(native, "duration", None) is None
    assert getattr(native, "maximum_appointments", None) is None
    assert historical.duration == 45 and historical.maximum_appointments == 0
    added = schedule.time_slots[-1]
    assert getattr(added, "duration", None) is None
    assert getattr(added, "maximum_appointments", None) is None
    assert result["schedules"][0]["slots"] == [
        *before["schedules"][0]["slots"],
        {"day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
         "duration": 0, "maximum_appointments": 0},
    ]
    assert result == h.detail()


def test_add_slot_legacy_slot_is_queue_only_and_rejects_timed(harness):
    h = harness
    schedule_name = h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]

    assert h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version,
        "slot": {
            "day": "Monday", "from_time": "09:00", "to_time": "10:00",
            "duration": 0, "maximum_appointments": 0,
        },
    }) == {"code": "VALIDATION"}
    assert h.frappe.save_calls == []


def test_add_slot_appends_multi_day_timed_batch_in_input_order(harness):
    h = harness
    schedule_name = h.friday_schedule()
    before = h.detail()
    version = before["schedules"][0]["version"]
    schedule = h.frappe.documents[("Practitioner Schedule", schedule_name)]
    prior = schedule.time_slots[0]
    slots = [
        {"day": "Tuesday", "from_time": "09:00", "to_time": "09:30",
         "duration": 0, "maximum_appointments": 0},
        {"day": "Monday", "from_time": "09:00", "to_time": "09:15",
         "duration": 0, "maximum_appointments": 0},
        {"day": "Monday", "from_time": "09:15", "to_time": "09:30",
         "duration": 0, "maximum_appointments": 0},
    ]

    result = h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version, "slots": slots,
    })

    assert "code" not in result, result
    assert h.frappe.save_calls == [("Practitioner Schedule", "sched-1")]
    assert [row.name for row in schedule.time_slots] == [
        "sched-1-slot-1", "sched-1-slot-2", "sched-1-slot-3", "sched-1-slot-4",
    ]
    assert schedule.time_slots[0] is prior
    assert prior.duration == 30 and prior.maximum_appointments == 2
    for row, expected in zip(schedule.time_slots[1:], slots, strict=True):
        assert row.day == expected["day"]
        assert _text(row.from_time) == expected["from_time"]
        assert _text(row.to_time) == expected["to_time"]
        assert getattr(row, "duration", None) is None
        assert getattr(row, "maximum_appointments", None) is None
    assert result["schedules"][0]["slots"] == [
        *before["schedules"][0]["slots"], *slots,
    ]
    assert result["schedules"][0]["version"] != version
    assert result == h.detail()


def test_add_slot_appends_multi_day_queue_batch_in_input_order(harness):
    h = harness
    schedule_name = h.friday_schedule()
    before = h.detail()
    version = before["schedules"][0]["version"]
    schedule = h.frappe.documents[("Practitioner Schedule", schedule_name)]
    slots = [
        {"day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
         "duration": 30, "maximum_appointments": 2},
        {"day": "Monday", "from_time": "09:00", "to_time": "10:00",
         "duration": 15, "maximum_appointments": 4},
        {"day": "Tuesday", "from_time": "09:00", "to_time": "09:30",
         "duration": 30, "maximum_appointments": 1},
    ]

    result = h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version, "slots": slots,
    })

    assert "code" not in result, result
    assert h.frappe.save_calls == [("Practitioner Schedule", "sched-1")]
    for row, expected in zip(schedule.time_slots[1:], slots, strict=True):
        assert (row.day, _text(row.from_time), _text(row.to_time),
                row.duration, row.maximum_appointments) == (
            expected["day"], expected["from_time"], expected["to_time"],
            expected["duration"], expected["maximum_appointments"],
        )
    assert result["schedules"][0]["slots"] == [
        *before["schedules"][0]["slots"], *slots,
    ]
    assert result == h.detail()


def test_add_slot_accepts_mixed_existing_schedule_but_rejects_mixed_batch(harness):
    h = harness
    h.add_unit()
    schedule = h.add_schedule("mixed", [
        timed_row("timed-existing", "Monday", "09:00:00", "09:30:00"),
        slot_row("queue-existing", "Tuesday", "09:00:00", "10:00:00", 30, 2),
    ])
    h.add_practitioner("doc-1", "Dr Same Name", attachments=[("mixed", "unit-1")])
    before = h.detail()
    assert [slot["maximum_appointments"] for slot in before["schedules"][0]["slots"]] == [0, 2]
    version = before["schedules"][0]["version"]

    assert h.add_slot({
        "practitioner": "doc-1", "schedule": "mixed", "unit": "unit-1",
        "version": version,
        "slots": [
            {"day": "Wednesday", "from_time": "09:00", "to_time": "09:30",
             "duration": 0, "maximum_appointments": 0},
            {"day": "Thursday", "from_time": "09:00", "to_time": "10:00",
             "duration": 30, "maximum_appointments": 2},
        ],
    }) == {"code": "VALIDATION"}
    assert h.frappe.save_calls == []

    result = h.add_slot({
        "practitioner": "doc-1", "schedule": "mixed", "unit": "unit-1",
        "version": version,
        "slots": [
            {"day": "Wednesday", "from_time": "09:00", "to_time": "09:30",
             "duration": 0, "maximum_appointments": 0},
        ],
    })
    assert "code" not in result, result
    assert len(schedule.time_slots) == 3
    assert result == h.detail()


def _timed_slot(day="Monday", from_time="09:00", to_time="09:30"):
    return {"day": day, "from_time": from_time, "to_time": to_time,
            "duration": 0, "maximum_appointments": 0}


def _queue_slot(day="Monday", from_time="09:00", to_time="10:00",
                duration=30, maximum=2):
    return {"day": day, "from_time": from_time, "to_time": to_time,
            "duration": duration, "maximum_appointments": maximum}


def test_add_slot_requires_exactly_one_of_slot_or_nonempty_slots(harness):
    h = harness
    schedule_name = h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    base = {
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version,
    }
    queue = _queue_slot()
    bodies = [
        base,
        {**base, "slot": queue, "slots": [queue]},
        {**base, "slots": []},
        {**base, "slots": {}},
        {**base, "slots": "not-a-list"},
        {**base, "slot": queue, "extra": 1},
        {**base, "slots": [queue], "extra": 1},
    ]
    before = len(h.frappe.calls)
    for body in bodies:
        assert h.add_slot(body) == {"code": "VALIDATION"}
        assert h.frappe.local.response["http_status_code"] == 422
    assert h.frappe.save_calls == []
    assert not any(
        call[0] in ("get_doc", "get_list") for call in h.frappe.calls[before:]
    )


@pytest.mark.parametrize("slots", [
    ["not-an-object"],
    [{"day": "Monday", "from_time": "09:00", "to_time": "10:00"}],
    [{"day": "Monday", "from_time": "09:00", "to_time": "10:00",
      "duration": 0, "maximum_appointments": 0, "extra": 1}],
    [{**_timed_slot(), "day": "Funday"}],
    [{**_timed_slot(), "from_time": "09:00:30"}],
    [{**_timed_slot(), "from_time": "24:00"}],
    [{"day": "Monday", "from_time": "10:00", "to_time": "09:00",
      "duration": 0, "maximum_appointments": 0}],
    [{**_timed_slot(), "duration": True}],
    [{**_timed_slot(), "duration": None}],
    [{**_timed_slot(), "duration": -1}],
    [{**_timed_slot(), "duration": float("nan")}],
    [{**_timed_slot(), "maximum_appointments": True}],
    [{**_timed_slot(), "maximum_appointments": -1}],
    [{"day": "Monday", "from_time": "09:00", "to_time": "10:00",
      "duration": 0, "maximum_appointments": 2}],
    [{"day": "Monday", "from_time": "09:00", "to_time": "10:00",
      "duration": 30, "maximum_appointments": 0}],
    [_queue_slot(maximum=3)],
    [_queue_slot(), {"day": "Tuesday", "from_time": "09:00", "to_time": "10:00"}],
    [_timed_slot(), _queue_slot(day="Tuesday")],
])
def test_add_slot_rejects_malformed_or_mixed_batch_before_save(harness, slots):
    h = harness
    schedule_name = h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    schedule = h.frappe.documents[("Practitioner Schedule", schedule_name)]
    original = list(schedule.time_slots)

    assert h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version, "slots": slots,
    }) == {"code": "VALIDATION"}
    assert h.frappe.local.response["http_status_code"] == 422
    assert h.frappe.save_calls == []
    assert schedule.time_slots == original


@pytest.mark.parametrize("slots", [
    [_timed_slot(), _timed_slot()],
    [_timed_slot(), _timed_slot(from_time="09:15", to_time="09:45")],
    [_timed_slot(from_time="09:15", to_time="09:45"), _timed_slot()],
    [_timed_slot(), _timed_slot(from_time="09:10", to_time="09:20")],
    [_queue_slot(), _queue_slot()],
    [_queue_slot(), _queue_slot(from_time="09:30", to_time="10:30")],
])
def test_add_slot_rejects_duplicate_or_overlapping_batch_without_save(harness, slots):
    h = harness
    schedule_name = h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    schedule = h.frappe.documents[("Practitioner Schedule", schedule_name)]
    original = list(schedule.time_slots)

    assert h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version, "slots": slots,
    }) == {"code": "VALIDATION"}
    assert h.frappe.save_calls == []
    assert schedule.time_slots == original


def test_add_slot_rejects_batch_prior_conflicts_without_partial_append(harness):
    h = harness
    schedule_name = h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    schedule = h.frappe.documents[("Practitioner Schedule", schedule_name)]
    original = list(schedule.time_slots)
    before = h.detail()

    assert h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version,
        "slots": [
            _timed_slot("Monday", "09:00", "09:30"),
            _timed_slot("Friday", "17:30", "18:30"),
        ],
    }) == {"code": "VALIDATION"}
    assert h.frappe.save_calls == []
    assert schedule.time_slots == original
    assert h.detail() == before


def test_add_slot_rejects_batch_conflict_with_other_attachment_and_existing_timed(harness):
    h = harness
    schedule_name = h.friday_schedule()
    h.add_unit("unit-2")
    h.add_schedule("sched-2", [
        timed_row("timed-existing", "Tuesday", "09:00:00", "10:00:00")
    ])
    practitioner = h.frappe.documents[("Healthcare Practitioner", "doc-1")]
    practitioner.practitioner_schedules.append(SimpleNamespace(
        name="doc-1-att-2", idx=2, parent="doc-1",
        parenttype="Healthcare Practitioner", parentfield="practitioner_schedules",
        schedule="sched-2", service_unit="unit-2",
    ))
    version = h.detail()["schedules"][0]["version"]

    assert h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version,
        "slots": [_timed_slot("Tuesday", "09:30", "10:30")],
    }) == {"code": "VALIDATION"}
    assert h.frappe.save_calls == []


def test_add_slot_batch_stale_version_scope_and_recheck_rejected_as_unit(harness):
    h = harness
    schedule_name = h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    batch = [_timed_slot("Monday", "09:00", "09:30"), _timed_slot("Monday", "09:30", "10:00")]
    h.add_unit("unit-2")
    h.add_schedule("sched-2", [
        slot_row("s2-slot", "Sunday", "09:00:00", "10:00:00", 30, 2)
    ])
    practitioner = h.frappe.documents[("Healthcare Practitioner", "doc-1")]
    practitioner.practitioner_schedules.append(SimpleNamespace(
        name="doc-1-att-2", idx=2, parent="doc-1",
        parenttype="Healthcare Practitioner", parentfield="practitioner_schedules",
        schedule="sched-2", service_unit="unit-2",
    ))
    assert h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version, "slots": batch,
    }) == {"code": "STALE_VERSION"}
    assert h.frappe.save_calls == []
    assert h.gateway.rollbacks >= 1
    updated_version = h.detail()["schedules"][0]["version"]
    assert h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-2",
        "version": updated_version, "slots": batch,
    }) == {"code": "VALIDATION"}
    original_gate = endpoint._gate
    calls = {"count": 0}

    def second_gate(gateway, csrf):
        calls["count"] += 1
        if calls["count"] >= 2:
            schedule = h.frappe.documents[("Practitioner Schedule", schedule_name)]
            schedule.modified = "external"
            schedule.time_slots[0].duration = 25
        return original_gate(gateway, csrf)

    endpoint._gate = second_gate
    try:
        assert h.add_slot({
            "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
            "version": updated_version, "slots": batch,
        }) == {"code": "STALE_VERSION"}
    finally:
        endpoint._gate = original_gate
    assert h.frappe.save_calls == []


def _corrupt_batch_readback(h, change):
    schedule = h.frappe.documents[("Practitioner Schedule", "sched-1")]
    if change == "missing":
        schedule.time_slots.pop()
    elif change == "extra":
        schedule.append("time_slots", _queue_slot("Sunday", "09:00", "09:30", 15, 1))
    elif change == "reordered":
        schedule.time_slots[-2:] = list(reversed(schedule.time_slots[-2:]))
    elif change == "altered":
        schedule.time_slots[-1].day = "Sunday"
    elif change == "timed_values":
        schedule.time_slots[-1].duration = 15
        schedule.time_slots[-1].maximum_appointments = 1
    elif change == "prior_identity":
        schedule.time_slots[0].name = "replacement"
    elif change == "prior_value":
        schedule.time_slots[0].duration = 10


@pytest.mark.parametrize("change", (
    "missing", "extra", "reordered", "altered", "timed_values",
    "prior_identity", "prior_value",
))
def test_add_slot_batch_readback_mismatch_rolls_back_without_retry(harness, change):
    h = harness
    schedule_name = h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    h.frappe.on_save = lambda schedule: _corrupt_batch_readback(h, change)

    result = h.add_slot({
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version,
        "slots": [
            _timed_slot("Monday", "09:00", "09:30"),
            _timed_slot("Monday", "09:30", "10:00"),
        ],
    })

    assert result == {"code": "WRITE_UNCERTAIN"}
    assert h.frappe.local.response["http_status_code"] == 409
    assert len(h.frappe.save_calls) == 1
    assert h.gateway.rollbacks == 1


def test_unreadable_practitioner_cannot_hide_shared_reference(harness):
    h = harness
    h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    h.add_practitioner("hidden", "Hidden", attachments=[("sched-1", "unit-1")])
    h.frappe.denied_docs.add(("Healthcare Practitioner", "read", "hidden", None))
    assert h.detail()["schedules"] == []
    assert h.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
        "version": version,
        "slot": {
            "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
            "duration": 30, "maximum_appointments": 2,
        },
    }) == {"code": "STALE_VERSION"}
    assert h.frappe.save_calls == []


@pytest.mark.parametrize("slot", [
    {"day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
     "duration": 30, "maximum_appointments": 3},
    {"day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
     "duration": 0, "maximum_appointments": 2},
    {"day": "Wednesday", "from_time": "10:00", "to_time": "09:00",
     "duration": 30, "maximum_appointments": 2},
    {"day": "Wednesday", "from_time": "09:00:30", "to_time": "10:00",
     "duration": 30, "maximum_appointments": 2},
])
def test_add_slot_rejects_invalid_capacity_and_native_minute_input(harness, slot):
    h = harness
    version = h.friday_schedule() and h.detail()["schedules"][0]["version"]
    assert h.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
        "version": version, "slot": slot,
    }) == {"code": "VALIDATION"}
    assert h.frappe.save_calls == []


def test_add_slot_rejects_overlap_with_target_and_other_attachment(harness):
    h = harness
    version = h.friday_schedule() and h.detail()["schedules"][0]["version"]
    first = h.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
        "version": version,
        "slot": {
            "day": "Friday", "from_time": "17:30", "to_time": "18:30",
            "duration": 30, "maximum_appointments": 2,
        },
    })
    assert first == {"code": "VALIDATION"}
    assert h.frappe.save_calls == []
    # Overlap with a different attached schedule is still refused.
    version = h.detail()["schedules"][0]["version"]
    h.add_unit("unit-2")
    h.add_schedule("sched-2", [
        slot_row("sched-2-slot", "Wednesday", "09:30:00", "10:30:00", 30, 2)
    ])
    practitioner = h.frappe.documents[("Healthcare Practitioner", "doc-1")]
    practitioner.practitioner_schedules.append(SimpleNamespace(
        name="doc-1-att-2", idx=2, parent="doc-1",
        parenttype="Healthcare Practitioner", parentfield="practitioner_schedules",
        schedule="sched-2", service_unit="unit-2",
    ))
    updated = h.detail()
    version = updated["schedules"][0]["version"]
    assert h.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
        "version": version,
        "slot": {
            "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
            "duration": 30, "maximum_appointments": 2,
        },
    }) == {"code": "VALIDATION"}
    assert h.frappe.save_calls == []


def test_add_slot_refuses_shared_disabled_wrong_unit_and_non_attached(harness):
    h = harness
    h.friday_schedule()
    h.add_unit("unit-2")
    h.add_schedule("shared", [
        slot_row("shared-slot", "Friday", "17:00:00", "18:00:00", 30, 2)
    ])
    h.add_practitioner("doc-other", "Other Doctor", attachments=[("shared", "unit-2")])
    h.add_schedule("disabled", [
        slot_row("disabled-slot", "Friday", "17:00:00", "18:00:00", 30, 2)
    ], disabled=1)
    practitioner = h.frappe.documents[("Healthcare Practitioner", "doc-1")]
    for idx, (schedule, unit) in enumerate(
        (("shared", "unit-2"), ("disabled", "unit-1")), 2
    ):
        practitioner.practitioner_schedules.append(SimpleNamespace(
            name=f"extra-{idx}", idx=idx, parent="doc-1",
            parenttype="Healthcare Practitioner",
            parentfield="practitioner_schedules",
            schedule=schedule, service_unit=unit,
        ))
    detail = h.detail()
    assert [item["schedule"] for item in detail["schedules"]] == ["sched-1"]
    # Crafted targets cannot escape the eligible attached schedule.
    base_version = detail["schedules"][0]["version"]
    new_slot = {
        "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
        "duration": 30, "maximum_appointments": 2,
    }
    for schedule, unit, version in (
        ("shared", "unit-2", base_version),
        ("disabled", "unit-1", base_version),
        ("sched-1", "unit-2", base_version),
        ("other", "unit-1", base_version),
    ):
        assert h.add_slot({
            "practitioner": "doc-1", "schedule": schedule, "unit": unit,
            "version": version, "slot": new_slot,
        }) == {"code": "VALIDATION"}
    assert h.frappe.save_calls == []


def test_add_slot_stale_revision_when_attachment_or_schedule_changes(harness):
    h = harness
    h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    h.add_unit("unit-2")
    h.add_schedule("sched-2", [
        slot_row("s2", "Monday", "09:00:00", "10:00:00", 30, 2)
    ])
    practitioner = h.frappe.documents[("Healthcare Practitioner", "doc-1")]
    practitioner.practitioner_schedules.append(SimpleNamespace(
        name="doc-1-att-2", idx=2, parent="doc-1",
        parenttype="Healthcare Practitioner", parentfield="practitioner_schedules",
        schedule="sched-2", service_unit="unit-2",
    ))
    stale = h.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
        "version": version,
        "slot": {
            "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
            "duration": 30, "maximum_appointments": 2,
        },
    })
    assert stale == {"code": "STALE_VERSION"}
    assert h.gateway.frappe.local.response["http_status_code"] == 409
    assert h.frappe.save_calls == []
    assert h.gateway.rollbacks >= 1
    current = h.detail()["schedules"][0]["version"]
    h.frappe.documents[("Practitioner Schedule", "sched-1")].time_slots[0].duration = 20
    assert h.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
        "version": current,
        "slot": {
            "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
            "duration": 30, "maximum_appointments": 2,
        },
    }) == {"code": "STALE_VERSION"}


def test_add_slot_rechecks_native_write_fields_and_company_before_save(harness):
    h = harness
    h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    slot = {
        "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
        "duration": 30, "maximum_appointments": 2,
    }
    # A concurrent writer moves the schedule during the endpoint recheck.
    original_on_save = h.frappe.on_save
    state = {"done": False}
    def mutate_after_recheck(_):
        if not state["done"]:
            state["done"] = True
    h.frappe.on_save = mutate_after_recheck
    # Missing field write authority is denied before save.
    h.frappe.meta["Practitioner Schedule"].masked.add("time_slots")
    with pytest.raises(Denied):
        h.add_slot({
            "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
            "version": version, "slot": slot,
        })
    assert h.frappe.save_calls == []
    h.frappe.meta["Practitioner Schedule"].masked.clear()
    # Multi-company scope denies all three endpoints before any query.
    h.frappe.companies.append(SimpleNamespace(name="Other Clinic", is_group=0))
    with pytest.raises(Denied):
        h.detail()
    with pytest.raises(Denied):
        h.add_slot({
            "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
            "version": version, "slot": slot,
        })
    assert h.frappe.save_calls == []
    h.frappe.companies.pop()
    h.frappe.on_save = original_on_save
    # Concurrent modification between preflight and save is stale, not retried.
    def stale_during_recheck():
        h.frappe.documents[("Practitioner Schedule", "sched-1")].modified = "external"
        h.frappe.documents[("Practitioner Schedule", "sched-1")].time_slots[0].duration = 25
    original_gate = endpoint._gate
    calls = {"count": 0}
    def second_gate(gateway, csrf):
        calls["count"] += 1
        if calls["count"] >= 2:
            stale_during_recheck()
        return original_gate(gateway, csrf)
    endpoint._gate = second_gate
    try:
        assert h.add_slot({
            "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
            "version": version, "slot": slot,
        }) == {"code": "STALE_VERSION"}
    finally:
        endpoint._gate = original_gate
    assert h.frappe.save_calls == []


@pytest.mark.parametrize("change", ("capacity", "identity", "order", "link"))
def test_add_slot_readback_mismatch_rolls_back_without_retry(harness, change):
    h = harness
    h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    def corrupt(schedule):
        if change == "capacity":
            schedule.time_slots[0].maximum_appointments = 1
        elif change == "identity":
            schedule.time_slots[0].name = "replacement"
        elif change == "order":
            schedule.time_slots.reverse()
        else:
            practitioner = h.frappe.documents[("Healthcare Practitioner", "doc-1")]
            practitioner.practitioner_schedules[0].service_unit = "different-unit"
    h.frappe.on_save = corrupt
    result = h.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
        "version": version,
        "slot": {
            "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
            "duration": 30, "maximum_appointments": 2,
        },
    })
    assert result == {"code": "WRITE_UNCERTAIN"}
    assert h.frappe.local.response["http_status_code"] == 409
    assert len(h.frappe.save_calls) == 1
    assert h.gateway.rollbacks == 1


def test_native_timestamp_conflict_is_stale_without_retry(harness):
    h = harness
    h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]

    def stale(schedule):
        raise h.frappe.TimestampMismatchError()

    h.frappe.on_save = stale
    assert h.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
        "version": version,
        "slot": {
            "day": "Wednesday", "from_time": "09:00", "to_time": "10:00",
            "duration": 30, "maximum_appointments": 2,
        },
    }) == {"code": "STALE_VERSION"}
    assert len(h.frappe.save_calls) == 1
    assert h.gateway.rollbacks == 1


def test_endpoint_rejects_invalid_bodies_without_native_reads(harness):
    h = harness
    h.friday_schedule()
    before = len(h.frappe.calls)
    assert endpoint.detail(h.gateway, {}, "csrf") == {"code": "VALIDATION"}
    assert endpoint.detail(h.gateway, {"practitioner": ""}, "csrf") == {"code": "VALIDATION"}
    assert h.add_slot({
        "practitioner": "doc-1", "schedule": "sched-1", "unit": "unit-1",
    }) == {"code": "VALIDATION"}
    assert not any(call[0] in ("get_list", "get_doc") for call in h.frappe.calls[before:])
    assert h.frappe.patient_reads == []


@pytest.mark.parametrize("denial", ("role", "csrf"))
def test_add_slot_batch_denied_role_or_csrf_does_not_append_or_save(harness, denial):
    h = harness
    schedule_name = h.friday_schedule()
    version = h.detail()["schedules"][0]["version"]
    schedule = h.frappe.documents[("Practitioner Schedule", schedule_name)]
    original = list(schedule.time_slots)
    body = {
        "practitioner": "doc-1", "schedule": schedule_name, "unit": "unit-1",
        "version": version,
        "slots": [
            _timed_slot("Monday", "09:00", "09:30"),
            _timed_slot("Tuesday", "09:00", "09:30"),
        ],
    }
    if denial == "role":
        h.gateway.role = "REC"
        csrf = "csrf"
    else:
        csrf = "wrong"
    before = len(h.frappe.calls)

    with pytest.raises(Denied):
        h.add_slot(body, csrf=csrf)

    assert h.frappe.save_calls == []
    assert schedule.time_slots == original
    assert not any(
        call[0] in ("get_doc", "get_list") for call in h.frappe.calls[before:]
    )


def test_session_active_schedule_action_requires_selected_adm_or_mgr_native_rights(harness):
    h = harness
    h.friday_schedule()
    assert endpoint.schedule_available(h.gateway, h.view, "ADM") is True
    assert endpoint.schedule_available(h.gateway, h.view, "MGR") is True
    assert endpoint.schedule_available(h.gateway, h.view, "REC") is False
    # Fresh System Manager in the mapped role set is accepted; no Owner-only gate.
    h.view.roles = ("System Manager", "Item Manager", "Healthcare Administrator",
                    "Clinic Clinical Master Maintainer")
    assert endpoint.schedule_available(h.gateway, h.view, "ADM") is True
    # Missing document or field rights fail closed.
    for key in (
        ("Healthcare Practitioner", "read", None, None),
        ("Practitioner Schedule", "read", None, None),
        ("Practitioner Schedule", "write", None, None),
        ("Healthcare Service Unit", "read", None, None),
        ("Practitioner Service Unit Schedule", "read", None, "Healthcare Practitioner"),
    ):
        h.frappe.granted.discard(key)
        assert endpoint.schedule_available(h.gateway, h.view, "ADM") is False
        h.frappe.granted.add(key)
    h.frappe.meta["Practitioner Schedule"].masked.add("disabled")
    assert endpoint.schedule_available(h.gateway, h.view, "MGR") is False
    h.frappe.meta["Practitioner Schedule"].masked.clear()
    h.gateway.active_actor = False
    assert endpoint.schedule_available(h.gateway, h.view, "MGR") is False
    h.gateway.active_actor = True
    h.view.sid = "other"
    assert endpoint.schedule_available(h.gateway, h.view, "MGR") is False
    h.view.sid = h.frappe.session.sid


def test_bootstrap_staff_action_is_separate_from_onboarding_probe():
    from unittest.mock import patch

    from clinic_ui.core.config import Settings

    from .fake_gateway import SECRET, FakeGateway as GatewayFixture, session_view

    fake = GatewayFixture(
        site="marley.test", settings={},
        current_session=session_view(
            sid="sid-1", user="admin@example.test", roles=("Healthcare Administrator",)
        ),
        csrf_token="token",
    )
    enrolled = Settings(role_map=(), allowlist=(), epoch_secret=SECRET.encode())
    with patch(
        "clinic_ui.endpoints.production_read.authorize_if_selected",
        return_value=(enrolled, fake.current_session, "ADM", ["ADM"], fake.current_session.roles),
    ), patch("clinic_ui.endpoints.stock_write.enrolled_transfer_enabled", return_value=False), \
         patch("clinic_ui.endpoints.active_doctor_hours.schedule_available", return_value=True):
        payload = session.bootstrap(fake, workspace="ADM")
    assert "activeSchedule" in payload["staffActions"]
    with patch(
        "clinic_ui.endpoints.production_read.authorize_if_selected",
        return_value=(enrolled, fake.current_session, "ADM", ["ADM"], fake.current_session.roles),
    ), patch("clinic_ui.endpoints.stock_write.enrolled_transfer_enabled", return_value=False), \
         patch("clinic_ui.endpoints.active_doctor_hours.schedule_available", return_value=False):
        payload = session.bootstrap(fake, workspace="ADM")
    assert "activeSchedule" not in payload["staffActions"]


def _text(value):
    if hasattr(value, "hour"):
        return f"{value.hour:02d}:{value.minute:02d}"
    if hasattr(value, "seconds"):
        hours, remainder = divmod(value.seconds, 3600)
        minutes = remainder // 60
        return f"{hours:02d}:{minutes:02d}"
    return str(value)[:5]

from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from clinic_ui.core import production_enrollment
from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import appointments
from clinic_ui.runtime.frappe_gateway import Gateway
from .fake_gateway import Denied, SECRET, session_view
from .test_production_read_adapter import CREATION, gateway, patient_ref


@pytest.fixture
def calendar_site(monkeypatch):
    monkeypatch.setattr(production_enrollment, "verify_production_enrollment", lambda *args: True)
    profile = {
        "site": "client.example", "company": "Clinic", "service_units": ["Room A"],
        "role_bundles": [["Reception"]], "patient_identity_mode": "native",
    }
    fake = gateway(
        clinic_ui_production_role_map={"REC": ["Reception"], "DOC": ["Doctor"], "NUR": ["Nurse"]},
        clinic_ui_production_reception_appointment_read=profile,
    )
    fake.native_reception_appointment_profile_valid = Mock(return_value=True)
    fake.native_appointment_doctor_practitioner = Mock(return_value="DOC-1")
    frappe = fake.frappe
    frappe.session = SimpleNamespace(user="staff@example.test")
    frappe.utils = SimpleNamespace(nowdate=Mock(return_value="2026-12-29"))
    frappe.db.get_value = Mock(return_value={"name": "PAT-1", "creation": CREATION})
    native = Gateway(frappe)
    for method in (
        "site_today", "list_readable_appointments_for_window", "native_calendar_appointment",
        "queue_patient_creation", "strip_message_channels", "is_native_permission_denial",
    ):
        setattr(fake, method, getattr(native, method))

    site = SimpleNamespace(fake=fake, rows={}, moved={}, masks=set(), restricted=set(), denied=set(),
                           patient_authorized=True)

    def select(role="REC", headers=True, **session_changes):
        role_name = {"REC": "Reception", "DOC": "Doctor", "NUR": "Nurse"}[role]
        fake.current_session = session_view(user=frappe.session.user, roles=(role_name,), **session_changes)
        request = frappe.local.request
        request.cookies = {"sid": fake.current_session.sid}
        request.headers = {
            "X-Clinic-Workspace": role,
            "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), fake.site, fake.current_session.sid),
        } if headers else {}

    def add(name, day="2026-12-29", **values):
        site.rows[name] = {
            "name": name, "patient": "PAT-1", "patient_name": "Patient One", "status": "Open",
            "appointment_date": day, "appointment_time": "09:30", "company": "Clinic",
            "service_unit": "Room A", "practitioner": "DOC-1", "practitioner_name": "Doctor One",
            "appointment_type": "Consultation",
            **values,
        }

    def get_list(doctype, *, filters, fields, limit_page_length, order_by=None):
        assert fields == ["name"]
        if doctype == "Patient":
            assert limit_page_length == 2
            return [{"name": "PAT-1"}] if filters == {"name": "PAT-1"} and site.patient_authorized else []
        assert doctype == "Patient Appointment" and limit_page_length == 0
        _, (start, end) = filters["appointment_date"]
        return [{"name": row["name"]} for row in reversed(list(site.rows.values()))
                if start <= row["appointment_date"] <= end
                and all(
                    row[key] in value[1] if isinstance(value, list) else row[key] == value
                    for key, value in filters.items() if key != "appointment_date"
                )]

    def get_doc(doctype, name):
        assert doctype == "Patient Appointment"
        return SimpleNamespace(**(site.rows[name] | site.moved.get(name, {})))

    frappe.get_list = Mock(side_effect=get_list)
    frappe.get_doc = Mock(side_effect=get_doc)
    frappe.has_permission = Mock(side_effect=lambda doctype, *, ptype, doc, user: (
        site.patient_authorized if doctype == "Patient" else doc.name not in site.denied
    ))
    frappe.get_meta = Mock(return_value=SimpleNamespace(
        get_permlevel_access=lambda *args, **kwargs: [0],
        get_masked_fields=lambda: [SimpleNamespace(fieldname=name) for name in site.masks],
        get_field=lambda name: SimpleNamespace(permlevel=int(name in site.restricted)),
    ))
    site.select = select
    site.add = add
    select()
    return site


def test_calendar_complete_window(calendar_site):
    site = calendar_site
    days = [(date(2026, 12, 29) + timedelta(days=i)).isoformat() for i in range(7)]
    for i in range(201):
        site.add(
            f"APT-{i:03}", days[i % 7],
            appointment_time="09:30:01" if i == 7 else "09:30:00" if i % 2 else "09:30",
            status="Cancelled" if i == 0 else "Open",
            practitioner="DOC-2" if i == 7 else "DOC-1",
        )
    site.add("APT-EARLY", "2026-12-28")
    site.add("APT-LATE", "2027-01-05")

    week = appointments.calendar(site.fake, "week")
    assert set(week) == {"view", "site_today", "start_date", "end_date", "items"}
    assert (week["view"], week["site_today"], week["start_date"], week["end_date"]) == (
        "week", "2026-12-29", "2026-12-29", "2027-01-04",
    )
    assert [item["appointment_id"] for item in week["items"]] == [
        name for position, day in enumerate(days)
        for name in ([f"APT-{i:03}" for i in range(position, 201, 7) if i != 7]
                     + (["APT-007"] if day == days[0] else []))
    ]
    assert next(item for item in week["items"] if item["appointment_id"] == "APT-007")["practitioner"] == {
        "id": "DOC-2", "label": "Doctor One",
    }
    assert week["items"][0] == {
        "appointment_id": "APT-000", "appointment_date": "2026-12-29", "appointment_time": "09:30",
        "status": "Cancelled", "patient_number": None, "patient_display_name": "Patient One",
        "practitioner": {"id": "DOC-1", "label": "Doctor One"}, "appointment_type": "Consultation",
    }
    assert site.fake.frappe.get_list.call_args_list[0].kwargs["filters"] == {
        "appointment_date": ["between", [days[0], days[-1]]],
        "company": "Clinic", "service_unit": ["in", ["Room A"]],
    }
    assert appointments.calendar(site.fake, "list", days[0]) == (week | {"view": "list"})
    day = appointments.calendar(site.fake, "day", days[-1])
    assert (day["site_today"], day["start_date"], day["end_date"]) == (days[0], days[-1], days[-1])
    assert day["items"] and {item["appointment_date"] for item in day["items"]} == {days[-1]}


@pytest.mark.parametrize("case", [
    "invalid session", "other role", "legacy", "missing headers", "stale epoch", "wrong cookie",
    "no reception profile", "invalid date", "invalid view", "overflow", "invalid site date",
    "outside unit", "outside company", "moved unit", "moved company", "moved date",
    "different doctor", "reassigned doctor", "no doctor assignment", "appointment revoked",
    "masked patient", "masked doctor assignment", "masked practitioner label", "masked appointment type",
    "masked practitioner link", "restricted practitioner label", "missing practitioner label",
    "absent patient authority", "legacy profile without patient authority", "failed discovery",
    "failed appointment read", "failed patient read",
])
def test_calendar_access(calendar_site, case):
    site = calendar_site
    fake = site.fake
    frappe = fake.frappe
    request = frappe.local.request
    site.add("APT-1")
    view, selected_date = "day", None
    denied = {
        "invalid session", "other role", "legacy", "missing headers", "stale epoch", "wrong cookie",
        "no reception profile", "invalid date", "invalid view", "overflow", "invalid site date",
        "no doctor assignment", "failed discovery", "failed appointment read", "failed patient read",
    }
    if case == "invalid session":
        site.select(enabled=False)
    elif case == "other role":
        site.select("NUR")
    elif case == "legacy":
        monkey = fake.setting
        fake.setting = lambda key: False if key == "clinic_ui_production_read_enabled" else monkey(key)
    elif case == "missing headers":
        site.select(headers=False)
    elif case == "stale epoch":
        request.headers["X-Clinic-Session-Epoch"] = "stale-epoch"
    elif case == "wrong cookie":
        request.cookies["sid"] = "wrong"
    elif case == "no reception profile":
        fake.native_reception_appointment_profile_valid.return_value = False
    elif case == "invalid date":
        selected_date = "20261229"
    elif case == "invalid view":
        view = "month"
    elif case == "overflow":
        view, selected_date = "week", "9999-12-31"
    elif case == "invalid site date":
        frappe.utils.nowdate.return_value = "2026-13-01"
    elif case == "outside unit":
        site.rows["APT-1"]["service_unit"] = "Other Unit"
    elif case == "outside company":
        site.rows["APT-1"]["company"] = "Other Company"
    elif case == "moved unit":
        site.moved["APT-1"] = {"service_unit": "Other Unit"}
    elif case == "moved company":
        site.moved["APT-1"] = {"company": "Other Company"}
    elif case == "moved date":
        site.moved["APT-1"] = {"appointment_date": "2026-12-30"}
    elif case in ("different doctor", "reassigned doctor", "no doctor assignment", "masked doctor assignment"):
        site.select("DOC")
        if case == "different doctor":
            site.rows["APT-1"]["practitioner"] = "DOC-2"
        elif case == "reassigned doctor":
            site.moved["APT-1"] = {"practitioner": "DOC-2"}
        elif case == "no doctor assignment":
            fake.native_appointment_doctor_practitioner.return_value = None
        else:
            site.masks.add("practitioner")
    elif case == "appointment revoked":
        site.denied.add("APT-1")
    elif case == "masked patient":
        site.masks.add("patient_name")
    elif case == "masked practitioner label":
        site.masks.add("practitioner_name")
    elif case == "masked practitioner link":
        site.masks.add("practitioner")
    elif case == "masked appointment type":
        site.masks.add("appointment_type")
    elif case == "restricted practitioner label":
        site.restricted.add("practitioner_name")
    elif case == "missing practitioner label":
        site.rows["APT-1"]["practitioner_name"] = None
    elif case == "absent patient authority":
        site.patient_authorized = False
    elif case == "legacy profile without patient authority":
        profile = fake.setting("clinic_ui_production_reception_appointment_read")
        del profile["patient_identity_mode"]
        profile["patient_naming_series"] = "HLC-PAT-.YYYY.-"
        site.rows["APT-1"]["patient"] = "HLC-PAT-2026-00001"
    elif case == "failed discovery":
        frappe.get_list.side_effect = RuntimeError("discovery failed")
    elif case == "failed appointment read":
        frappe.get_doc.side_effect = RuntimeError("appointment failed")
    elif case == "failed patient read":
        frappe.db.get_value.side_effect = RuntimeError("patient failed")

    if case in denied:
        with pytest.raises(Denied):
            appointments.calendar(fake, view, selected_date)
        if not case.startswith("failed "):
            frappe.get_list.assert_not_called()
    else:
        items = appointments.calendar(fake, view, selected_date)["items"]
        if case in (
            "masked practitioner link", "masked practitioner label", "masked appointment type",
            "restricted practitioner label", "missing practitioner label",
        ):
            item, = items
            if case == "masked appointment type":
                assert item["appointment_type"] is None
                assert item["practitioner"] == {"id": "DOC-1", "label": "Doctor One"}
            else:
                assert item["practitioner"] is None
                assert item["appointment_type"] == "Consultation"
        else:
            assert items == []
    assert fake.no_store_calls == 1


def test_calendar_doctor_projection(calendar_site):
    site = calendar_site
    site.select("DOC")
    site.add("APT-1")
    site.add("APT-2", practitioner="DOC-2", practitioner_name="Doctor Two")
    item, = appointments.calendar(site.fake, "day")["items"]
    assert item == {
        "appointment_id": "APT-1", "appointment_date": "2026-12-29", "appointment_time": "09:30",
        "status": "Open", "workspace_patient_id": patient_ref("PAT-1"),
        "practitioner": {"id": "DOC-1", "label": "Doctor One"}, "appointment_type": "Consultation",
    }
    site.fake.native_appointment_doctor_practitioner.assert_called_once_with("staff@example.test")
    assert site.fake.frappe.get_list.call_args_list[0].kwargs["filters"] == {
        "appointment_date": ["between", ["2026-12-29", "2026-12-29"]], "practitioner": "DOC-1",
    }

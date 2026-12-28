"""Enrolled Reception contact search authorization and response contract."""

from types import MethodType, SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest

from clinic_ui.core import production_enrollment
from clinic_ui.core.epoch import session_epoch
from clinic_ui.endpoints import directory
from clinic_ui.endpoints.patient_registration_gate import U1_SITE
from clinic_ui.runtime.frappe_gateway import Gateway

from .fake_gateway import Denied, SECRET, session_view
from .test_production_read_adapter import gateway, patient_ref


CONTACT_FIELDS = ("mobile", "phone", "email")
LONG_EMAIL = "a" * 64 + "@" + "b" * 63 + ".example.org"


@pytest.fixture(autouse=True)
def enrolled():
    with patch.object(production_enrollment, "verify_production_enrollment", return_value=True):
        yield


def search_gateway(workspace="REC", *, roles=("Reception",), masked=(), restricted=()):
    fake = gateway(clinic_ui_production_role_map={"REC": ["Reception"], "DOC": ["Doctor"]})
    view = fake.current_session = session_view(roles=roles)
    request = fake.frappe.local.request
    request.cookies = {"sid": view.sid}
    if workspace is not None:
        request.headers = {
            "X-Clinic-Workspace": workspace,
            "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), fake.site, view.sid),
        }
    fake.frappe.session = SimpleNamespace(user=view.user)
    fake.frappe.permissions = SimpleNamespace(get_roles=Mock(return_value=roles))
    fake.frappe.get_meta = Mock(return_value=SimpleNamespace(
        get_masked_fields=lambda: [SimpleNamespace(fieldname=field) for field in masked],
        get_permlevel_access=lambda ptype, *, user: [0],
        get_field=lambda field: SimpleNamespace(permlevel=int(field in restricted)),
    ))
    fake._fields_readable = MethodType(Gateway._fields_readable, fake)
    fake.search_readable_patients = Mock(return_value=["PAT-1"])
    fake._production_patient_ref_optional = Mock(side_effect=patient_ref)
    return fake


@pytest.mark.parametrize("query", ("r%_\\+tag@example.test", "+66 (02) 123-4567", LONG_EMAIL))
def test_explicit_reception_passes_exact_query_and_returns_no_contact_fields(query):
    fake = search_gateway()

    result = directory.search_patients(fake, query)

    fake.frappe.permissions.get_roles.assert_called_once_with(
        fake.current_session.user, with_standard=False
    )
    fake.search_readable_patients.assert_called_once_with(query, 100, 0, contact_fields=CONTACT_FIELDS)
    assert result == {
        "items": [{"workspace_patient_id": patient_ref("PAT-1"), "display_name": "Patient One"}],
        "has_more": False,
    }


def test_masked_and_unreadable_contact_fields_never_reach_filters():
    fake = search_gateway(masked=("mobile",), restricted=("phone",))

    directory.search_patients(fake, "reception@example.test")

    fake.search_readable_patients.assert_called_once_with(
        "reception@example.test", 100, 0, contact_fields=("email",)
    )


def test_no_available_contact_fields_uses_original_adapter_call():
    fake = search_gateway(masked=CONTACT_FIELDS)

    directory.search_patients(fake, "Patient")

    fake.search_readable_patients.assert_called_once_with("Patient", 100, 0)


@pytest.mark.parametrize("workspace, roles", (("DOC", ("Reception", "Doctor")), (None, ("Reception",))))
def test_other_or_implicit_workspace_keeps_name_only_and_previous_limit(workspace, roles):
    fake = search_gateway(workspace, roles=roles)

    directory.search_patients(fake, "Patient")
    with pytest.raises(Denied):
        directory.search_patients(fake, "x" * 81)

    fake.search_readable_patients.assert_called_once_with("Patient", 100, 0)


def test_reception_without_native_role_parity_uses_name_only():
    fake = search_gateway()
    fake.frappe.permissions.get_roles.return_value = ("Reception", "Doctor")

    directory.search_patients(fake, "Patient")

    fake.search_readable_patients.assert_called_once_with("Patient", 100, 0)


def test_explicit_u1_reception_keeps_name_only_and_previous_limit():
    fake = search_gateway()
    fake.site = fake.frappe.local.site = U1_SITE
    fake._settings["clinic_ui_production_site"] = U1_SITE
    fake.frappe.local.request.headers["X-Clinic-Session-Epoch"] = session_epoch(
        SECRET.encode(), U1_SITE, fake.current_session.sid
    )

    directory.search_patients(fake, "Patient")
    with pytest.raises(Denied):
        directory.search_patients(fake, LONG_EMAIL)

    fake.search_readable_patients.assert_called_once_with("Patient", 100, 0)


@pytest.mark.parametrize("invalidated", ("cookie", "epoch", "enrollment", "fresh_role"))
def test_reception_with_invalid_selection_never_reaches_search(invalidated):
    fake = search_gateway()
    if invalidated == "cookie":
        fake.frappe.local.request.cookies.clear()
    elif invalidated == "epoch":
        fake.frappe.local.request.headers["X-Clinic-Session-Epoch"] = "stale"
    elif invalidated == "enrollment":
        production_enrollment.verify_production_enrollment.return_value = False
    else:
        fake.fresh_roles = ("Doctor",)

    with pytest.raises(Denied):
        directory.search_patients(fake, "Patient")
    fake.search_readable_patients.assert_not_called()


def test_reception_rejects_above_native_email_length():
    fake = search_gateway()
    assert len(LONG_EMAIL) == 140

    with pytest.raises(Denied):
        directory.search_patients(fake, LONG_EMAIL + "x")
    fake.search_readable_patients.assert_not_called()


def test_contact_search_paginates_only_independently_verified_results():
    fake = search_gateway()
    names = [f"PAT-{index}" for index in range(1, 22)]
    fake.patient_authority = {name: f"Patient {index}" for index, name in enumerate(names, start=1)}
    fake.native_patient_display_name = Mock(side_effect=fake.patient_authority.get)
    fake._production_patient_ref_optional.side_effect = (
        lambda name: None if name == "PAT-0" else patient_ref(name)
    )
    fake.patient_authority["PAT-0"] = "Reference denied"
    rows = ["DENIED"] * 98 + [names[0], "PAT-0", *names[1:]]
    fake.search_readable_patients.side_effect = (
        lambda query, limit, offset, **kwargs: rows[offset : offset + limit]
    )
    query = "reception@example.test"

    first = directory.search_patients(fake, query)
    second = directory.search_patients(fake, query, page=1)

    assert fake.search_readable_patients.call_args_list == [
        call(query, 100, offset, contact_fields=CONTACT_FIELDS)
        for offset in (0, 100, 0, 100)
    ]
    assert first == {
        "items": [
            {"workspace_patient_id": patient_ref(name), "display_name": fake.patient_authority[name]}
            for name in names[:20]
        ],
        "has_more": True,
    }
    assert second == {
        "items": [{"workspace_patient_id": patient_ref("PAT-21"), "display_name": "Patient 21"}],
        "has_more": False,
    }

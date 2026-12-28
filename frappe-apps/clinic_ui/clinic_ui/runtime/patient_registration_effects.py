"""Private same-transaction readback of the approved native registration effects."""

from datetime import date, datetime

from clinic_ui.core.patient_write import MOBILE_DIGITS_RE
from clinic_ui.core.text import is_valid_text
from clinic_ui.runtime.patient_registration_store import RegistrationReceipt
from clinic_ui.runtime.production_read_gateway import exact_readable


_IDENTITY = ("name", "owner", "creation", "modified")
_PATIENT = _IDENTITY + (
    "first_name", "middle_name", "last_name", "patient_name", "sex", "dob",
    "mobile", "email", "custom_nickname", "invite_user", "phone", "user_id", "uid", "customer",
)
_ORDINARY_PATIENT = _PATIENT + ("country",)
_CUSTOMER = _IDENTITY + (
    "customer_name", "customer_type", "lead_name", "customer_primary_contact",
    "customer_primary_address", "primary_address", "email_id", "mobile_no",
)
_CONTACT = _IDENTITY + (
    "mobile_no", "email_id", "is_primary_contact", "address", "user", "phone",
)


def _name(value):
    return is_valid_text(value, 140) and value == value.strip()


def _timestamp(value):
    return isinstance(value, datetime) and value.tzinfo is None and value.year >= 1000


def registration_clock(frappe) -> datetime:
    """Use the ordinary native document clock, without date overrides."""
    try:
        if frappe.flags.current_date:
            raise ValueError
        value = frappe.utils.now_datetime()
    except Exception:
        raise ValueError("registration clock unavailable") from None
    if not _timestamp(value):
        raise ValueError("registration clock unavailable") from None
    return value


def _optional(value, expected):
    return value in (None, "") if expected is None else value == expected


def _exact_value(frappe, doctype, name, fields, *, ordinary=False):
    if ordinary:
        row = frappe.db.get_value(
            doctype, {"name": name}, fields, as_dict=True, cache=False, order_by=None,
        )
    else:
        row = frappe.db.get_value(doctype, name, fields, as_dict=True, cache=False)
    if not isinstance(row, dict) or set(row) != set(fields) or row["name"] != name:
        raise ValueError
    return row


def _rows(frappe, doctype, filters, fields, *, limit):
    rows = frappe.get_all(doctype, filters=filters, fields=fields, limit_page_length=limit)
    if not isinstance(rows, (list, tuple)) or any(
        not isinstance(row, dict) or set(row) != set(fields) for row in rows
    ):
        raise ValueError
    return list(rows)


def _children(frappe, doctype, parent, parenttype, parentfield, fields, *, limit):
    return _rows(frappe, doctype, {
        "parent": parent, "parenttype": parenttype, "parentfield": parentfield,
    }, fields, limit=limit)


def _linked_contact(frappe, doctype, name):
    # Include unexpected parent types (e.g. an Address) to refuse extra links.
    rows = _rows(
        frappe, "Dynamic Link", {"link_doctype": doctype, "link_name": name},
        ("parent", "parenttype", "parentfield"), limit=2,
    )
    if len(rows) != 1 or rows[0]["parenttype"] != "Contact" or rows[0]["parentfield"] != "links":
        raise ValueError
    contact_id = rows[0]["parent"]
    if not _name(contact_id):
        raise ValueError
    return contact_id


def _fresh(row, actor, start, end):
    return (
        row["owner"] == actor and _timestamp(row["creation"]) and _timestamp(row["modified"])
        and start <= row["creation"] <= row["modified"] <= end
    )


def _customer_matches(frappe, customer_id, patient_id, actor, creation, checked, full_name, *, ordinary):
    customer = _exact_value(frappe, "Customer", customer_id, _CUSTOMER, ordinary=ordinary)
    return (
        _fresh(customer, actor, creation, checked)
        and customer["customer_name"] == full_name
        and customer["customer_type"] == "Individual"
        and all(customer[field] in (None, "") for field in _CUSTOMER[6:])
        and _rows(frappe, "Patient", {"customer": customer_id}, ("name",), limit=2)
        == [{"name": patient_id}]
        and not _children(frappe, "Portal User", customer_id, "Customer", "portal_users", ("name",), limit=1)
    )


def _contact_matches(frappe, contact_id, actor, creation, checked, links, mobile, email, phone, *, ordinary):
    contact = _exact_value(frappe, "Contact", contact_id, _CONTACT, ordinary=ordinary)
    if not (
        _fresh(contact, actor, creation, checked)
        and contact["mobile_no"] == mobile
        and _optional(contact["email_id"], email)
        and _optional(contact["phone"], phone)
        and contact["is_primary_contact"] == 1
        and all(contact[field] in (None, "") for field in ("address", "user"))
    ):
        return False
    actual_links = _children(
        frappe, "Dynamic Link", contact_id, "Contact", "links", ("link_doctype", "link_name"), limit=3,
    )
    if len(actual_links) != len(links) or {(row["link_doctype"], row["link_name"]) for row in actual_links} != links:
        return False
    expected_phones = [{"phone": mobile, "is_primary_phone": 0, "is_primary_mobile_no": 1}]
    if phone is not None:
        expected_phones.append({"phone": phone, "is_primary_phone": 1, "is_primary_mobile_no": 0})
    phone_rows = _children(
        frappe, "Contact Phone", contact_id, "Contact", "phone_nos",
        ("phone", "is_primary_phone", "is_primary_mobile_no"), limit=len(expected_phones) + 1,
    )
    return (
        len(phone_rows) == len(expected_phones)
        and all(expected in phone_rows for expected in expected_phones)
        and _children(
            frappe, "Contact Email", contact_id, "Contact", "email_ids",
            ("email_id", "is_primary"), limit=2,
        ) == ([] if email is None else [{"email_id": email, "is_primary": 1}])
    )


def verify_registration_effects(
    gateway, *, actor, native_patient_id, inserted_creation, fields, tx_started_at,
    allow_uat_customer=False, ordinary=False,
) -> RegistrationReceipt | None:
    """Return only a private receipt after exact native read and effect checks.

    Caller owns Tx B, exact authorization, pre-insert guards and mode approval.
    Caller must take tx_started_at from registration_clock immediately before
    native insert in the same Tx B and prove the installed clock basis matches
    native document timestamps. Equality with the start cannot prove freshness.
    This is bounded readback, not proof of unrelated hooks or rollback.
    """
    try:
        if (
            not _name(actor) or not _name(native_patient_id)
            or gateway.frappe.session.user != actor or type(allow_uat_customer) is not bool
            or type(ordinary) is not bool or (ordinary and allow_uat_customer)
            or not _timestamp(tx_started_at) or not _timestamp(inserted_creation)
            or inserted_creation <= tx_started_at
            or not exact_readable(gateway, "Patient", native_patient_id)
            or gateway.native_patient_can_read(native_patient_id) is not True
        ):
            return None
        frappe = gateway.frappe
        checked = registration_clock(frappe)
        patient = _exact_value(
            frappe, "Patient", native_patient_id,
            _ORDINARY_PATIENT if ordinary else _PATIENT, ordinary=ordinary,
        )
        first, last = fields["first_name"], fields.get("last_name")
        full_name = first if last is None else f"{first} {last}"
        dob = date.fromisoformat(fields["dob"]) if fields.get("dob") is not None else None
        mobile, email = fields["mobile"], fields.get("email")
        phone = fields.get("phone") if ordinary else None
        if (
            not _fresh(patient, actor, inserted_creation, checked) or patient["creation"] != inserted_creation
            or patient["first_name"] != first or not _optional(patient["last_name"], last)
            or patient["patient_name"] != full_name or patient["sex"] != fields["sex"]
            or patient["dob"] != dob
            or not isinstance(mobile, str) or MOBILE_DIGITS_RE.fullmatch(mobile) is None
            or patient["mobile"] != mobile or not _optional(patient["email"], email)
            # Marley marks both pending rows primary phone when the values are
            # identical; native set_primary rejects that before Contact save.
            or phone == mobile or not _optional(patient["phone"], phone)
            or not _optional(patient["custom_nickname"], fields.get("nickname"))
            or patient["invite_user"] != 0
            or any(patient[field] not in (None, "") for field in ("middle_name", "user_id", "uid"))
            or (ordinary and patient["country"] not in (None, ""))
        ):
            return None

        customer_id = patient["customer"]
        require_customer = ordinary or allow_uat_customer
        if require_customer:
            if not _name(customer_id) or not _customer_matches(
                frappe, customer_id, native_patient_id, actor, inserted_creation, checked, full_name,
                ordinary=ordinary,
            ):
                return None
        elif customer_id not in (None, ""):
            return None

        links = {("Patient", native_patient_id)}
        contact_id = _linked_contact(frappe, "Patient", native_patient_id)
        if require_customer:
            if _linked_contact(frappe, "Customer", customer_id) != contact_id:
                return None
            links.add(("Customer", customer_id))
        if not _contact_matches(
            frappe, contact_id, actor, inserted_creation, checked, links, mobile, email, phone, ordinary=ordinary,
        ):
            return None
        return RegistrationReceipt(native_patient_id, inserted_creation, patient["modified"])
    except Exception:
        return None

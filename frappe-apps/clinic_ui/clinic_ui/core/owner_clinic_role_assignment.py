"""Closed-world assignment catalog for the enrolled, named Clinic Owner."""

from collections.abc import Mapping
import json

from clinic_ui.core.patient_registration_roles import (
    ORDINARY_RECEPTION_CREATOR_ROLE,
    ORDINARY_RECEPTION_EDITOR_ROLE,
    ORDINARY_RECEPTION_READER_ROLE,
)
from clinic_ui.core.policy import (
    ACCOUNTING_SETUP_ROLE,
    CASHIER_ACCOUNT_SELECTOR_ROLE, CASHIER_CUSTOMER_SELECTOR_ROLE, CASHIER_INVOICE_POSTER_ROLE,
    CASHIER_ITEM_READER_ROLE, CASHIER_OWN_PAYMENT_PRINTER_ROLE, CASHIER_PAYMENT_POSTER_ROLE,
    DOCTOR_ITEM_READER_ROLE, DOCTOR_MEDICATION_READER_ROLE, DOCTOR_OWN_MEDICATION_SUBMITTER_ROLE,
    PHARMACY_ACCOUNT_READER_ROLE,
    PHARMACY_BATCH_CREATOR_ROLE, PHARMACY_BATCH_READER_ROLE, PHARMACY_PURCHASING_ROLE,
    PHARMACY_DISPENSING_LINK_ROLE, PHARMACY_DOSAGE_FORM_READER_ROLE, PHARMACY_ITEM_CREATOR_ROLE,
    PHARMACY_ITEM_PRICE_CREATOR_ROLE, PHARMACY_MEDICATION_CLASS_READER_ROLE,
    PHARMACY_MEDICATION_CREATOR_ROLE, PHARMACY_MEDICATION_READER_ROLE,
    PHARMACY_MEDICATION_WRITER_ROLE, PHARMACY_PAYMENT_METHOD_SELECTOR_ROLE, PHARMACY_PICK_LIST_LINK_ROLE,
    PHARMACY_PRICE_LIST_READER_ROLE,
)

DISPENSING_LINK_KEY = "PHA_DISPENSING_LINK"
OWN_MEDICATION_SUBMITTER_KEY = "DOC_OWN_MEDICATION_SUBMITTER"
PICK_LIST_LINK_KEY = "PHA_PICK_LIST_LINK"
OWN_PAYMENT_PRINTER_KEY = "CAS_OWN_PAYMENT_PRINTER"
RECEPTION_EDITOR_KEY = "REC_PATIENT_EDITOR"

# Native grants and exact effective rights reviewed in the site template.
# Standard workspace roles lack an approved exact effect boundary here and
# therefore remain unavailable for assignment, despite observed UAT mappings.
REVIEWED_CATALOG = {
    "REC": None,
    "DOC": None,
    "NUR": None,
    "PHA": None,
    "CAS": None,
    "MGR": None,
    "ADM": None,
    "CAS_ACCOUNT_SELECTOR": {
        "role": CASHIER_ACCOUNT_SELECTOR_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Account": {"select"}},
    },
    "CAS_CUSTOMER_SELECTOR": {
        "role": CASHIER_CUSTOMER_SELECTOR_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Customer": {"select"}},
    },
    "CAS_INVOICE_POSTER": {
        "role": CASHIER_INVOICE_POSTER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Sales Invoice": {"read", "create", "write", "submit"}},
    },
    "CAS_ITEM_READER": {
        "role": CASHIER_ITEM_READER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Item": {"read"}},
    },
    "CAS_PAYMENT_POSTER": {
        "role": CASHIER_PAYMENT_POSTER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Payment Entry": {"read", "create", "write", "submit"}},
    },
    "PHA_ACCOUNT_READER": {
        "role": PHARMACY_ACCOUNT_READER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Account": {"read"}},
    },
    "PHA_BATCH_CREATOR": {
        "role": PHARMACY_BATCH_CREATOR_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Batch": {"create"}},
    },
    "PHA_BATCH_READER": {
        "role": PHARMACY_BATCH_READER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Batch": {"read"}},
    },
    "PHA_PAYMENT_METHOD_SELECTOR": {
        "role": PHARMACY_PAYMENT_METHOD_SELECTOR_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Mode of Payment": {"select"}},
    },
    "PHA_PURCHASING": {
        "role": PHARMACY_PURCHASING_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {
            "Purchase Order": {"read", "create", "write", "submit"},
            "Purchase Invoice": {"read", "create", "write", "submit"},
            "Payment Entry": {"read", "create", "write", "submit"},
        },
    },
    "CLINICAL_MASTER_MAINTAINER": {
        "role": "Clinic Clinical Master Maintainer",
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {
            "Healthcare Practitioner": {"read", "write"},
            "Lab Test Template": {"read", "create"},
            "Item Price": {"read", "create"},
            "Medical Department": {"read"},
            "Price List": {"read"},
        },
    },
    "ACCOUNTING_SETUP": {
        "role": ACCOUNTING_SETUP_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {
            "Company": {"read"},
            "Account": {"read", "create"},
            "Mode of Payment": {"read", "write"},
            "Bank": {"read", "create"},
            "Bank Account": {"read", "create", "write"},
        },
    },
    "REC_PATIENT_READER": {
        "role": ORDINARY_RECEPTION_READER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Patient": {"read"}},
    },
    "REC_PATIENT_CREATOR": {
        "role": ORDINARY_RECEPTION_CREATOR_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Patient": {"create"}},
    },
    RECEPTION_EDITOR_KEY: {
        "role": ORDINARY_RECEPTION_EDITOR_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Patient": {"write"}},
    },
    "PHA_ITEM_CREATOR": {
        "role": PHARMACY_ITEM_CREATOR_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Item": {"create"}},
    },
    "PHA_ITEM_PRICE_CREATOR": {
        "role": PHARMACY_ITEM_PRICE_CREATOR_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Item Price": {"create"}},
    },
    "PHA_PRICE_LIST_READER": {
        "role": PHARMACY_PRICE_LIST_READER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Price List": {"read"}},
    },
    "PHA_MEDICATION_READER": {
        "role": PHARMACY_MEDICATION_READER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Medication": {"read"}},
    },
    "PHA_MEDICATION_CREATOR": {
        "role": PHARMACY_MEDICATION_CREATOR_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Medication": {"create"}},
    },
    "PHA_MEDICATION_WRITER": {
        "role": PHARMACY_MEDICATION_WRITER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Medication": {"write"}},
    },
    "PHA_MEDICATION_CLASS_READER": {
        "role": PHARMACY_MEDICATION_CLASS_READER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Medication Class": {"read"}},
    },
    "PHA_DOSAGE_FORM_READER": {
        "role": PHARMACY_DOSAGE_FORM_READER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Dosage Form": {"read"}},
    },
    DISPENSING_LINK_KEY: {
        "role": PHARMACY_DISPENSING_LINK_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "if_owner": True,
        "permissions": {"Delivery Note": {"read"}},
        "additional_permissions": [{
            "doctype": "Delivery Note", "permlevel": 2, "if_owner": False,
            "read": True, "write": True,
        }],
    },
    "DOC_MEDICATION_READER": {
        "role": DOCTOR_MEDICATION_READER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Medication": {"read"}},
    },
    "DOC_ITEM_READER": {
        "role": DOCTOR_ITEM_READER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "permissions": {"Item": {"read"}},
    },
    OWN_MEDICATION_SUBMITTER_KEY: {
        "role": DOCTOR_OWN_MEDICATION_SUBMITTER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "if_owner": True,
        "permissions": {"Medication Request": {"read", "write", "submit"}},
    },
    PICK_LIST_LINK_KEY: {
        "role": PHARMACY_PICK_LIST_LINK_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "if_owner": True,
        "permissions": {"Pick List": {"read"}},
        "additional_permissions": [{
            "doctype": "Pick List", "permlevel": 2, "if_owner": False,
            "read": True, "write": True,
        }],
    },
    OWN_PAYMENT_PRINTER_KEY: {
        "role": CASHIER_OWN_PAYMENT_PRINTER_ROLE,
        "desk_access": 0,
        "permlevel": 0,
        "if_owner": True,
        "permissions": {"Payment Entry": {"read", "print"}},
    },
}
_OWNER_SCOPED_ROLES = frozenset(
    definition["role"] for definition in REVIEWED_CATALOG.values()
    if definition and "if_owner" in definition
)
PROTECTED_ROLE_NAMES = frozenset({
    "Owner", "Clinic Owner Practitioner Editor", "Clinic Owner Practitioner Creator",
    "System Manager", "Administrator", "Healthcare Administrator",
})
# Only these native definitions have the additional Owner-assignment UAT
# evidence. Keep the broader reviewed catalog intact for existing clinic role
# intent; a workspace name alone never makes another entry assignable.
OWNER_ASSIGNMENT_VERIFIED_KEYS = frozenset({
    "CLINICAL_MASTER_MAINTAINER",
    "REC_PATIENT_READER",
})
_RECEPTION_SUPPLEMENT_KEYS = frozenset({"REC_PATIENT_READER", "REC_PATIENT_CREATOR"})
_RECEPTION_RELEASE_KEYS = OWNER_ASSIGNMENT_VERIFIED_KEYS | _RECEPTION_SUPPLEMENT_KEYS
PHARMACY_SUPPLEMENT_KEYS = frozenset({"PHA_BATCH_CREATOR", "PHA_PURCHASING"})
PHARMACY_RELEASE_KEYS = _RECEPTION_RELEASE_KEYS | PHARMACY_SUPPLEMENT_KEYS
PHARMACY_READER_SUPPLEMENT_KEYS = PHARMACY_SUPPLEMENT_KEYS | {"PHA_BATCH_READER"}
PHARMACY_READER_RELEASE_KEYS = _RECEPTION_RELEASE_KEYS | PHARMACY_READER_SUPPLEMENT_KEYS
PHARMACY_SELECTOR_SUPPLEMENT_KEYS = PHARMACY_READER_SUPPLEMENT_KEYS | {"PHA_PAYMENT_METHOD_SELECTOR"}
PHARMACY_SELECTOR_RELEASE_KEYS = _RECEPTION_RELEASE_KEYS | PHARMACY_SELECTOR_SUPPLEMENT_KEYS
PHARMACY_ACCOUNT_READER_SUPPLEMENT_KEYS = PHARMACY_SELECTOR_SUPPLEMENT_KEYS | {"PHA_ACCOUNT_READER"}
PHARMACY_ACCOUNT_READER_RELEASE_KEYS = _RECEPTION_RELEASE_KEYS | PHARMACY_ACCOUNT_READER_SUPPLEMENT_KEYS
CASHIER_SELECTOR_SUPPLEMENT_KEYS = frozenset({"CAS_CUSTOMER_SELECTOR"})
CASHIER_SELECTOR_RELEASE_KEYS = PHARMACY_ACCOUNT_READER_RELEASE_KEYS | CASHIER_SELECTOR_SUPPLEMENT_KEYS
CASHIER_ITEM_READER_SUPPLEMENT_KEYS = CASHIER_SELECTOR_SUPPLEMENT_KEYS | {"CAS_ITEM_READER"}
CASHIER_ITEM_READER_RELEASE_KEYS = CASHIER_SELECTOR_RELEASE_KEYS | CASHIER_ITEM_READER_SUPPLEMENT_KEYS
CASHIER_ACCOUNT_SELECTOR_SUPPLEMENT_KEYS = CASHIER_ITEM_READER_SUPPLEMENT_KEYS | {"CAS_ACCOUNT_SELECTOR"}
CASHIER_ACCOUNT_SELECTOR_RELEASE_KEYS = CASHIER_ITEM_READER_RELEASE_KEYS | CASHIER_ACCOUNT_SELECTOR_SUPPLEMENT_KEYS
CASHIER_POSTING_SUPPLEMENT_KEYS = CASHIER_ACCOUNT_SELECTOR_SUPPLEMENT_KEYS | {"CAS_INVOICE_POSTER", "CAS_PAYMENT_POSTER"}
CASHIER_POSTING_RELEASE_KEYS = CASHIER_ACCOUNT_SELECTOR_RELEASE_KEYS | CASHIER_POSTING_SUPPLEMENT_KEYS
PHA_MEDICATION_SUPPLEMENT_KEYS = frozenset({
    "PHA_ITEM_CREATOR", "PHA_ITEM_PRICE_CREATOR", "PHA_PRICE_LIST_READER",
    "PHA_MEDICATION_READER", "PHA_MEDICATION_CREATOR", "PHA_MEDICATION_WRITER",
    "PHA_MEDICATION_CLASS_READER", "PHA_DOSAGE_FORM_READER",
})
DOCTOR_MEDICATION_SUPPLEMENT_KEYS = frozenset({"DOC_MEDICATION_READER", "DOC_ITEM_READER"})
DOCTOR_OWN_MEDICATION_SUBMITTER_SUPPLEMENT_KEYS = DOCTOR_MEDICATION_SUPPLEMENT_KEYS | {
    OWN_MEDICATION_SUBMITTER_KEY,
}
MEDICATION_SUPPLEMENT_KEYS = PHA_MEDICATION_SUPPLEMENT_KEYS | DOCTOR_MEDICATION_SUPPLEMENT_KEYS
PHARMACY_MEDICATION_SUPPLEMENT_KEYS = PHARMACY_ACCOUNT_READER_SUPPLEMENT_KEYS | PHA_MEDICATION_SUPPLEMENT_KEYS
MEDICATION_RELEASE_KEYS = CASHIER_POSTING_RELEASE_KEYS | MEDICATION_SUPPLEMENT_KEYS
PHARMACY_DISPENSING_SUPPLEMENT_KEYS = PHARMACY_MEDICATION_SUPPLEMENT_KEYS | {DISPENSING_LINK_KEY}
DISPENSING_RELEASE_KEYS = MEDICATION_RELEASE_KEYS | {DISPENSING_LINK_KEY}
OWN_MEDICATION_SUBMITTER_RELEASE_KEYS = DISPENSING_RELEASE_KEYS | {OWN_MEDICATION_SUBMITTER_KEY}
PHARMACY_PICK_LIST_LINK_SUPPLEMENT_KEYS = PHARMACY_DISPENSING_SUPPLEMENT_KEYS | {PICK_LIST_LINK_KEY}
PICK_LIST_LINK_RELEASE_KEYS = OWN_MEDICATION_SUBMITTER_RELEASE_KEYS | {PICK_LIST_LINK_KEY}
CASHIER_OWN_PAYMENT_PRINTER_SUPPLEMENT_KEYS = CASHIER_POSTING_SUPPLEMENT_KEYS | {OWN_PAYMENT_PRINTER_KEY}
OWN_PAYMENT_PRINTER_RELEASE_KEYS = PICK_LIST_LINK_RELEASE_KEYS | {OWN_PAYMENT_PRINTER_KEY}
ACCOUNTING_SETUP_RELEASE_KEYS = OWN_PAYMENT_PRINTER_RELEASE_KEYS | {"ACCOUNTING_SETUP"}
RECEPTION_EDITOR_RELEASE_KEYS = ACCOUNTING_SETUP_RELEASE_KEYS | {RECEPTION_EDITOR_KEY}
CASHIER_SUPPLEMENT_KEY_SETS = (
    CASHIER_SELECTOR_SUPPLEMENT_KEYS, CASHIER_ITEM_READER_SUPPLEMENT_KEYS, CASHIER_ACCOUNT_SELECTOR_SUPPLEMENT_KEYS,
    CASHIER_POSTING_SUPPLEMENT_KEYS, CASHIER_OWN_PAYMENT_PRINTER_SUPPLEMENT_KEYS,
)
PHARMACY_RELEASE_KEY_SETS = (
    PHARMACY_RELEASE_KEYS, PHARMACY_READER_RELEASE_KEYS, PHARMACY_SELECTOR_RELEASE_KEYS,
    PHARMACY_ACCOUNT_READER_RELEASE_KEYS, CASHIER_SELECTOR_RELEASE_KEYS, CASHIER_ITEM_READER_RELEASE_KEYS,
    CASHIER_ACCOUNT_SELECTOR_RELEASE_KEYS, CASHIER_POSTING_RELEASE_KEYS, MEDICATION_RELEASE_KEYS,
    DISPENSING_RELEASE_KEYS, OWN_MEDICATION_SUBMITTER_RELEASE_KEYS, PICK_LIST_LINK_RELEASE_KEYS,
    OWN_PAYMENT_PRINTER_RELEASE_KEYS, ACCOUNTING_SETUP_RELEASE_KEYS,
)
PHARMACY_SUPPLEMENT_KEY_SETS = (
    PHARMACY_SUPPLEMENT_KEYS, PHARMACY_READER_SUPPLEMENT_KEYS, PHARMACY_SELECTOR_SUPPLEMENT_KEYS,
    PHARMACY_ACCOUNT_READER_SUPPLEMENT_KEYS, PHARMACY_MEDICATION_SUPPLEMENT_KEYS,
    PHARMACY_DISPENSING_SUPPLEMENT_KEYS, PHARMACY_PICK_LIST_LINK_SUPPLEMENT_KEYS,
)
RELEASE_KEY_SETS = (
    OWNER_ASSIGNMENT_VERIFIED_KEYS, _RECEPTION_RELEASE_KEYS, *PHARMACY_RELEASE_KEY_SETS,
    RECEPTION_EDITOR_RELEASE_KEYS,
)
_CLINIC_CASHIER = "Clinic Cashier"
_CASHIER_SUPPLEMENT_NAMES = frozenset(
    REVIEWED_CATALOG[key]["role"].casefold() for key in CASHIER_OWN_PAYMENT_PRINTER_SUPPLEMENT_KEYS
)
_CASHIER_TARGET_NAMES = _CASHIER_SUPPLEMENT_NAMES | {_CLINIC_CASHIER.casefold()}
_HEALTHCARE_ADMINISTRATOR = "Healthcare Administrator"
_STOCK_MANAGER = "Stock Manager"
_PHARMACY_TARGET_ROLES = frozenset({
    _STOCK_MANAGER, PHARMACY_BATCH_CREATOR_ROLE, PHARMACY_PURCHASING_ROLE,
})
_PHARMACY_READER_TARGET_ROLES = _PHARMACY_TARGET_ROLES | {PHARMACY_BATCH_READER_ROLE}
_PHARMACY_SELECTOR_TARGET_ROLES = _PHARMACY_READER_TARGET_ROLES | {PHARMACY_PAYMENT_METHOD_SELECTOR_ROLE}
_PHARMACY_ACCOUNT_READER_TARGET_ROLES = _PHARMACY_SELECTOR_TARGET_ROLES | {PHARMACY_ACCOUNT_READER_ROLE}
_PHARMACY_TARGET_NAMES = frozenset(role.casefold() for role in _PHARMACY_ACCOUNT_READER_TARGET_ROLES) | frozenset(
    REVIEWED_CATALOG[key]["role"].casefold()
    for key in PHA_MEDICATION_SUPPLEMENT_KEYS | {DISPENSING_LINK_KEY, PICK_LIST_LINK_KEY}
)
DOCTOR_PRODUCTION_ROLE = "Physician"
_DOCTOR_TARGET_ROLES = frozenset({
    DOCTOR_PRODUCTION_ROLE,
    REVIEWED_CATALOG["DOC_MEDICATION_READER"]["role"],
    REVIEWED_CATALOG["DOC_ITEM_READER"]["role"],
})
_DOCTOR_TARGET_NAMES = frozenset(
    role.casefold() for role in _DOCTOR_TARGET_ROLES | {DOCTOR_OWN_MEDICATION_SUBMITTER_ROLE}
)
FORBIDDEN_RIGHTS = frozenset({
    "delete", "share", "export", "print", "email", "report", "impersonate",
})
KNOWN_PERMISSION_FLAGS = frozenset({
    "read", "write", "create", "submit", "cancel", "delete", "amend",
    "report", "export", "import", "share", "print", "email",
    "set_user_permissions", "select", "impersonate",
})
PERMISSION_ROW_METADATA = frozenset({
    "role", "parent", "doctype", "permlevel", "if_owner", "parenttype",
    "parentfield", "name", "idx", "owner", "creation", "modified",
    "modified_by", "docstatus", "mask", "_assign", "_comments",
    "_liked_by", "_user_tags", "match",
})


def _valid_effect(role, definition):
    reviewed = REVIEWED_CATALOG.get(role)
    if reviewed is None or not isinstance(definition, Mapping):
        return False
    if "if_owner" in reviewed:
        try:
            return json.dumps(dict(definition), sort_keys=True) == json.dumps(
                _site_definition(reviewed), sort_keys=True,
            )
        except (TypeError, ValueError):
            return False
    if (definition.get("role") != reviewed["role"] or definition.get("desk_access") != 0
            or definition.get("permlevel", 0) != 0):
        return False
    permissions = definition.get("permissions")
    if not isinstance(permissions, Mapping) or set(permissions) != set(reviewed["permissions"]):
        return False
    for doctype, rights in permissions.items():
        expected = reviewed["permissions"][doctype]
        if isinstance(rights, Mapping):
            if any(not isinstance(right, str) or type(enabled) is not bool
                   for right, enabled in rights.items()):
                return False
            rights = {right for right, enabled in rights.items() if enabled}
        if (not isinstance(rights, (tuple, list, set, frozenset))
                or any(not isinstance(right, str) for right in rights)
                or set(rights) != expected
                or set(rights).intersection(FORBIDDEN_RIGHTS)):
            return False
    return True


def resolve(key, site_catalog, installed_roles, native_effects):
    """Resolve a site-declared key only when its entire bundle is reviewed."""
    if (not isinstance(key, str) or key not in REVIEWED_CATALOG
            or not isinstance(site_catalog, Mapping) or not isinstance(installed_roles, (set, frozenset))
            or not isinstance(native_effects, Mapping)):
        return None
    site_definition = site_catalog.get(key)
    if not _valid_effect(key, site_definition):
        return None
    role = REVIEWED_CATALOG[key]["role"]
    if role in PROTECTED_ROLE_NAMES or role not in installed_roles:
        return None
    if native_effects.get(role) != REVIEWED_CATALOG[key]:
        return None
    return (role,)


def resolved_catalog(site_catalog, installed_roles, native_effects):
    """Return available stable keys; malformed/unreviewed entries fail closed."""
    if (not isinstance(site_catalog, Mapping)
            or not set(site_catalog).issubset(REVIEWED_CATALOG)
            or not isinstance(installed_roles, (set, frozenset))):
        return {}
    return {
        key: resolved
        for key in REVIEWED_CATALOG
        if (resolved := resolve(key, site_catalog, installed_roles, native_effects)) is not None
    }


def site_owner_identity_matches(actor, configured_owner, current_site, configured_site):
    return (
        isinstance(actor, str) and bool(actor) and actor == configured_owner
        and actor.casefold() not in {"administrator", "guest"}
        and isinstance(current_site, str) and bool(current_site)
        and current_site == configured_site
    )


def _site_definition(definition):
    return {
        **definition,
        "permissions": {
            doctype: {right: True for right in sorted(rights)}
            for doctype, rights in definition["permissions"].items()
        },
        **({"additional_permissions": [dict(row) for row in definition["additional_permissions"]]}
           if "additional_permissions" in definition else {}),
    }


def site_catalog_definition():
    """Full reviewed catalog for template and policy inventory."""
    return {
        key: _site_definition(definition)
        for key, definition in REVIEWED_CATALOG.items()
        if definition is not None
    }


def release_catalog_definition(
    *, include_creator=False, include_pharmacy=False, include_batch_reader=False,
    include_payment_method_selector=False, include_account_reader=False,
    include_customer_selector=False, include_item_reader=False, include_account_selector=False,
    include_cashier_posting=False, include_medication_catalog=False, include_dispensing_link=False,
    include_own_medication_submitter=False, include_pick_list_link=False, include_own_payment_printer=False,
    include_accounting_setup=False, include_editor=False,
):
    """Exact JSON definitions for the keys verified for Owner assignment."""
    if type(include_editor) is not bool or (include_editor and include_accounting_setup is not True):
        raise ValueError("Reception Editor requires the full Accounting Setup catalog release")
    if type(include_accounting_setup) is not bool or (include_accounting_setup and not include_own_payment_printer):
        raise ValueError("Accounting Setup requires the Own Payment Printer catalog release")
    if type(include_own_payment_printer) is not bool:
        raise ValueError("Own Payment Printer release flag must be a boolean")
    if type(include_pick_list_link) is not bool:
        raise ValueError("Pick List Link release flag must be a boolean")
    if include_own_payment_printer and not include_pick_list_link:
        raise ValueError("Own Payment Printer release requires the Pick List Link release")
    if include_pick_list_link and not include_own_medication_submitter:
        raise ValueError("Pick List Link release requires the Own Medication Submitter release")
    if include_own_medication_submitter and not include_dispensing_link:
        raise ValueError("Own Medication Submitter release requires the Dispensing Link release")
    if include_dispensing_link and not include_medication_catalog:
        raise ValueError("Dispensing Link release requires the Medication Catalog release")
    if include_medication_catalog and not include_cashier_posting:
        raise ValueError("Medication Catalog release requires the Cashier Posting release")
    if include_cashier_posting and not include_account_selector:
        raise ValueError("Cashier Posting release requires the Account Selector release")
    if include_account_selector and not include_item_reader:
        raise ValueError("Cashier Account Selector release requires the Item Reader release")
    if include_item_reader and not include_customer_selector:
        raise ValueError("Cashier Item Reader release requires the Customer Selector release")
    if include_customer_selector and not include_account_reader:
        raise ValueError("Cashier Customer Selector release requires the Account Reader release")
    if include_account_reader and not (
        include_creator and include_pharmacy and include_batch_reader and include_payment_method_selector
    ):
        raise ValueError("Account Reader release requires the Payment Method Selector release")
    if include_payment_method_selector and not (include_creator and include_pharmacy and include_batch_reader):
        raise ValueError("Payment Method Selector release requires the reception creator, pharmacy and Batch Reader")
    if include_batch_reader and not (include_creator and include_pharmacy):
        raise ValueError("Batch Reader release requires the reception creator and pharmacy")
    if include_pharmacy and not include_creator:
        raise ValueError("Pharmacy release requires the reception creator")
    if include_pick_list_link:
        if any(flag is not True for flag in (
            include_creator, include_pharmacy, include_batch_reader, include_payment_method_selector,
            include_account_reader, include_customer_selector, include_item_reader, include_account_selector,
            include_cashier_posting, include_medication_catalog, include_dispensing_link,
            include_own_medication_submitter,
        )):
            raise ValueError("Pick List Link release dependencies must be boolean True")
        keys = OWN_PAYMENT_PRINTER_RELEASE_KEYS if include_own_payment_printer else PICK_LIST_LINK_RELEASE_KEYS
        if include_accounting_setup:
            keys = ACCOUNTING_SETUP_RELEASE_KEYS
    elif include_own_medication_submitter:
        keys = OWN_MEDICATION_SUBMITTER_RELEASE_KEYS
    elif include_dispensing_link:
        keys = DISPENSING_RELEASE_KEYS
    elif include_medication_catalog:
        keys = MEDICATION_RELEASE_KEYS
    elif include_cashier_posting:
        keys = CASHIER_POSTING_RELEASE_KEYS
    elif include_account_selector:
        keys = CASHIER_ACCOUNT_SELECTOR_RELEASE_KEYS
    elif include_item_reader:
        keys = CASHIER_ITEM_READER_RELEASE_KEYS
    elif include_customer_selector:
        keys = CASHIER_SELECTOR_RELEASE_KEYS
    elif include_account_reader:
        keys = PHARMACY_ACCOUNT_READER_RELEASE_KEYS
    elif include_payment_method_selector:
        keys = PHARMACY_SELECTOR_RELEASE_KEYS
    elif include_batch_reader:
        keys = PHARMACY_READER_RELEASE_KEYS
    elif include_pharmacy:
        keys = PHARMACY_RELEASE_KEYS
    elif include_creator:
        keys = _RECEPTION_RELEASE_KEYS
    else:
        keys = OWNER_ASSIGNMENT_VERIFIED_KEYS
    if include_editor:
        keys = RECEPTION_EDITOR_RELEASE_KEYS
    return {
        key: definition for key, definition in site_catalog_definition().items()
        if key in keys
    }


def release_catalog_matches(catalog):
    """Compare JSON shapes without Python's bool/int equality alias."""
    if not isinstance(catalog, Mapping):
        return False
    keys = set(catalog)
    if keys not in RELEASE_KEY_SETS:
        return False
    try:
        return json.dumps(dict(catalog), sort_keys=True) == json.dumps(
            release_catalog_definition(
                include_creator=keys != OWNER_ASSIGNMENT_VERIFIED_KEYS,
                include_pharmacy=keys - {RECEPTION_EDITOR_KEY} in PHARMACY_RELEASE_KEY_SETS,
                include_batch_reader="PHA_BATCH_READER" in keys,
                include_payment_method_selector="PHA_PAYMENT_METHOD_SELECTOR" in keys,
                include_account_reader="PHA_ACCOUNT_READER" in keys,
                include_customer_selector="CAS_CUSTOMER_SELECTOR" in keys,
                include_item_reader="CAS_ITEM_READER" in keys,
                include_account_selector="CAS_ACCOUNT_SELECTOR" in keys,
                include_cashier_posting="CAS_INVOICE_POSTER" in keys,
                include_medication_catalog="PHA_MEDICATION_CREATOR" in keys,
                include_dispensing_link=DISPENSING_LINK_KEY in keys,
                include_own_medication_submitter=OWN_MEDICATION_SUBMITTER_KEY in keys,
                include_pick_list_link=PICK_LIST_LINK_KEY in keys,
                include_own_payment_printer=OWN_PAYMENT_PRINTER_KEY in keys,
                include_accounting_setup="ACCOUNTING_SETUP" in keys,
                include_editor=RECEPTION_EDITOR_KEY in keys,
            ),
            sort_keys=True,
        )
    except (TypeError, ValueError):
        return False


def effective_role_definition(role, rows):
    """Normalize complete effective role grants; unknown flags/constraints fail closed."""
    if not isinstance(role, str) or not isinstance(rows, (tuple, list)):
        return None
    permissions = {}
    for row in rows:
        if not isinstance(row, Mapping) or row.get("role") != role:
            return None
        doctype = row.get("parent", row.get("doctype"))
        if not isinstance(doctype, str) or not doctype:
            return None
        if row.get("permlevel", 0) != 0 or row.get("if_owner", 0) not in (0, False, None):
            return None
        mask = row.get("mask", 0)
        if type(mask) not in (int, bool) or mask != 0:
            return None
        if row.get("match") not in (None, ""):
            return None
        rights = set()
        for key, value in row.items():
            if key in PERMISSION_ROW_METADATA:
                continue
            if key not in KNOWN_PERMISSION_FLAGS or type(value) is not bool:
                return None
            if value and key in FORBIDDEN_RIGHTS:
                return None
            if value:
                rights.add(key)
        if rights:
            if doctype in permissions:
                return None
            permissions[doctype] = rights
    return permissions


def reviewed_native_permissions_match(key, rows):
    """Compare effective rows without merging scoped or high-level grants."""
    definition = REVIEWED_CATALOG[key]
    if "if_owner" not in definition:
        return effective_role_definition(definition["role"], rows) == definition["permissions"]
    expected = {
        (doctype, definition["permlevel"], definition["if_owner"], frozenset(rights))
        for doctype, rights in definition["permissions"].items()
    } | {
        (row["doctype"], row["permlevel"], row["if_owner"],
         frozenset(flag for flag in KNOWN_PERMISSION_FLAGS if row.get(flag)))
        for row in definition.get("additional_permissions", ())
    }
    return len(rows) == len(expected) and {
        (row["parent"], row["permlevel"], row["if_owner"],
         frozenset(flag for flag in KNOWN_PERMISSION_FLAGS if row[flag]))
        for row in rows
    } == expected


def normalize_native_permission_row(role, row, rights):
    """Keep every known permission flag and reject unknown native constraints."""
    if (not isinstance(row, Mapping) or row.get("role") != role
            or not isinstance(rights, (tuple, list, set))
            or not set(rights).issubset(KNOWN_PERMISSION_FLAGS)):
        return None
    mask = row.get("mask", 0)
    if type(mask) not in (int, bool) or mask not in (0, 1) or bool(mask):
        return None
    if row.get("match") not in (None, ""):
        return None
    if set(row).difference(PERMISSION_ROW_METADATA | KNOWN_PERMISSION_FLAGS):
        return None
    scoped = role in _OWNER_SCOPED_ROLES
    if scoped and (
        type(row.get("permlevel")) is not int
        or type(row.get("if_owner")) not in (int, bool)
        or row["if_owner"] not in (0, 1)
    ):
        return None
    normalized = {
        "role": role,
        "parent": row.get("parent"),
        "permlevel": row.get("permlevel", 0),
        "if_owner": row.get("if_owner", 0),
        "mask": int(bool(mask)),
    }
    for flag in KNOWN_PERMISSION_FLAGS:
        value = row.get(flag, 0)
        if value not in (0, 1, False, True) or (scoped and type(value) not in (int, bool)):
            return None
        if value and flag in FORBIDDEN_RIGHTS and not (
            flag == "print" and role == CASHIER_OWN_PAYMENT_PRINTER_ROLE
            and normalized["parent"] == "Payment Entry" and normalized["permlevel"] == 0
            and normalized["if_owner"] == 1
        ):
            return None
        if value and flag not in rights:
            return None
        normalized[flag] = bool(value)
    return normalized


def native_permission_mapping(row):
    """Convert native Frappe _dict rows without relying on hasattr/getattr."""
    if isinstance(row, Mapping):
        return dict(row)
    converter = getattr(type(row), "as_dict", None)
    if callable(converter):
        converted = converter(row)
        return dict(converted) if isinstance(converted, Mapping) else None
    return None


def _valid_target_roles(roles):
    return (
        isinstance(roles, (tuple, list, set, frozenset)) and bool(roles)
        and all(isinstance(role, str) and role and role == role.strip() for role in roles)
    )


def _protected_target_role(role):
    return (
        role in PROTECTED_ROLE_NAMES
        or "system manager" in role.casefold()
        or "site administrator" in role.casefold()
    )


def assignment_allowed_keys(roles, catalog):
    """Return keys for direct roles; callers verify release evidence and workspace binding."""
    if not isinstance(catalog, Mapping) or not _valid_target_roles(roles):
        return frozenset()
    keys = set(catalog)
    if RECEPTION_EDITOR_KEY in keys and keys != RECEPTION_EDITOR_RELEASE_KEYS:
        return frozenset()
    base_keys = keys - {RECEPTION_EDITOR_KEY}
    # Each direct workspace contributes its own optional choices. None of
    # these choices is a workspace grant or an automatic role assignment.
    groups = {}
    if keys in RELEASE_KEY_SETS[1:]:
        groups[_HEALTHCARE_ADMINISTRATOR] = _RECEPTION_SUPPLEMENT_KEYS | (keys & {RECEPTION_EDITOR_KEY})
    if base_keys in PHARMACY_RELEASE_KEY_SETS:
        groups[_STOCK_MANAGER] = PHARMACY_PICK_LIST_LINK_SUPPLEMENT_KEYS
        if keys & CASHIER_POSTING_SUPPLEMENT_KEYS:
            groups[_CLINIC_CASHIER] = CASHIER_OWN_PAYMENT_PRINTER_SUPPLEMENT_KEYS
        if keys & DOCTOR_MEDICATION_SUPPLEMENT_KEYS:
            groups[DOCTOR_PRODUCTION_ROLE] = DOCTOR_OWN_MEDICATION_SUBMITTER_SUPPLEMENT_KEYS
    names = set(roles)
    bases = names.intersection(groups)
    if bases:
        allowed = frozenset().union(*(groups[role] for role in bases)).intersection(keys)
        if CASHIER_PAYMENT_POSTER_ROLE not in names:
            allowed = allowed - {OWN_PAYMENT_PRINTER_KEY}
        if len(names) != len(roles) or not names - bases <= {REVIEWED_CATALOG[k]["role"] for k in allowed}:
            return frozenset()
        return allowed
    reserved = _CASHIER_SUPPLEMENT_NAMES | {
        _HEALTHCARE_ADMINISTRATOR.casefold(), ORDINARY_RECEPTION_EDITOR_ROLE.casefold(),
    }
    if _CLINIC_CASHIER in groups:
        reserved |= _CASHIER_TARGET_NAMES
    if _STOCK_MANAGER in groups:
        reserved |= _PHARMACY_TARGET_NAMES
    if DOCTOR_PRODUCTION_ROLE in groups:
        reserved |= _DOCTOR_TARGET_NAMES
    if any(role.casefold() in reserved for role in roles):
        return frozenset()
    if any(_protected_target_role(role) for role in roles):
        return frozenset()
    return OWNER_ASSIGNMENT_VERIFIED_KEYS.intersection(catalog)


def target_eligible(actor, target, roles):
    if (not isinstance(actor, str) or not actor or not isinstance(target, str) or not target
            or target != target.strip() or actor == target
            or target.casefold() in {"administrator", "guest"}):
        return False
    return _valid_target_roles(roles) and not any(_protected_target_role(role) for role in roles)

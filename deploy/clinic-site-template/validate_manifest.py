"""Validate the reviewed, nonsecret template offline; never apply it."""

import argparse
import json
from pathlib import Path


EXPECTED = {
    "schema_version": 1,
    "sit_components": {
        "erpnext_image": "frappe/erpnext:v16.52.1@sha256:88654c9f5fb8e47266b492932270239d4d7c3edd4af3966d0768616c0cd20a42",
        "mariadb_image": "mariadb:11.8@sha256:d36f18d65a0459510b8b0f643b226a6d299e3206486e2b64ff20754a6d291707",
        "redis_image": "redis:6.2-alpine@sha256:3f9c6e23ed6bea3b41d0ef709fc164c1a0b7c00d5a21a60e0e9c33ada5496881",
        "healthcare_tag": "v16.6.1",
        "healthcare_commit": "dda107b26e3a0fe1dbd65c7257371235de054a04",
    },
    "reference_18093": {
        "image_digest": "sha256:738ae2f892caf1c0e448316dc5843e96dcc8b39ea2c57ad0f140b6f4fdb587c2",
        "observed_versions": {
            "frappe": "16.54.0", "erpnext": "16.52.1", "healthcare": "16.6.1",
            "clinic_ui": "0.0.1", "clinic_photos": "0.0.1",
        },
        "lineage": {
            "earlier_booking_commit": "3c1332fea505893d3723e73a2f1cf97e9954ec04",
            "earlier_warehouse_commit": "a3f438aa905338121d506360c8ea8ba70ad9662a",
            "queue_photo_commit": "68be689c4e7a613218cf971a8a6a37da41fbd403",
            "queue_photo_image_digest_prefix": "d17bfd286",
            "manager_report_commit": "580197609ef4522ef7c9eb3a1a8698991742a85d",
        },
    },
    "role_mappings": {
        "REC": {"native_role": "Healthcare Administrator", "status": "observed_uat_assumption_only"},
        "DOC": {"native_role": "Physician", "status": "observed_uat_assumption_only"},
        "PHA": {
            "native_role": "Stock Manager",
            "required_additional_native_roles": ["Purchase Master Manager", "Clinic Pharmacy Purchasing"],
            "status": "observed_uat_assumption_only",
        },
        "CAS": {"native_role": "Accounts User", "status": "observed_uat_assumption_only"},
        "MGR": {"native_role": "Purchase User", "status": "observed_uat_assumption_only"},
        "ADM": {"native_role": "Item Manager", "status": "observed_uat_assumption_only"},
    },
    "required_custom_docperms": {
        "DOC": {"role": "Physician", "doctypes": ["Medication", "Item", "UOM"],
                "permlevel": 0, "permissions": ["read"]},
    },
    "supplemental_native_roles": {
        "PHA": {"role": "Clinic Pharmacy Batch Creator", "doctype": "Batch",
                "permission": "create", "desk_access": 0, "purchasing": {
                    "role": "Clinic Pharmacy Purchasing",
                    "doctypes": ["Purchase Order", "Purchase Invoice", "Payment Entry"],
                    "permissions": ["read", "create", "write", "submit"],
                    "permlevel": 0, "desk_access": 0,
        }},
    },
    "owner_assignment_catalog": {
        "CAS_ACCOUNT_SELECTOR": {"role": "Clinic Cashier Account Selector", "desk_access": 0,
                                 "permlevel": 0,
                                 "permissions": {"Account": {"select": True}}},
        "CAS_CUSTOMER_SELECTOR": {"role": "Clinic Cashier Customer Selector", "desk_access": 0,
                                  "permlevel": 0,
                                  "permissions": {"Customer": {"select": True}}},
        "CAS_INVOICE_POSTER": {"role": "Clinic Cashier Invoice Poster", "desk_access": 0,
                               "permlevel": 0,
                               "permissions": {"Sales Invoice": {"read": True, "create": True,
                                                                 "write": True, "submit": True}}},
        "CAS_ITEM_READER": {"role": "Clinic Cashier Item Reader", "desk_access": 0,
                            "permlevel": 0,
                            "permissions": {"Item": {"read": True}}},
        "CAS_PAYMENT_POSTER": {"role": "Clinic Cashier Payment Poster", "desk_access": 0,
                               "permlevel": 0,
                               "permissions": {"Payment Entry": {"read": True, "create": True,
                                                                 "write": True, "submit": True}}},
        "PHA_ACCOUNT_READER": {"role": "Clinic Pharmacy Account Reader", "desk_access": 0,
                               "permlevel": 0,
                               "permissions": {"Account": {"read": True}}},
        "PHA_BATCH_CREATOR": {"role": "Clinic Pharmacy Batch Creator", "desk_access": 0,
                              "permlevel": 0,
                              "permissions": {"Batch": {"create": True}}},
        "PHA_BATCH_READER": {"role": "Clinic Pharmacy Batch Reader", "desk_access": 0,
                             "permlevel": 0,
                             "permissions": {"Batch": {"read": True}}},
        "PHA_PAYMENT_METHOD_SELECTOR": {"role": "Clinic Pharmacy Payment Method Selector", "desk_access": 0,
                                         "permlevel": 0,
                                         "permissions": {"Mode of Payment": {"select": True}}},
        "PHA_PURCHASING": {"role": "Clinic Pharmacy Purchasing", "desk_access": 0, "permlevel": 0,
                           "permissions": {
                               "Purchase Order": {"read": True, "create": True, "write": True, "submit": True},
                               "Purchase Invoice": {"read": True, "create": True, "write": True, "submit": True},
                               "Payment Entry": {"read": True, "create": True, "write": True, "submit": True},
                           }},
        "CLINICAL_MASTER_MAINTAINER": {"role": "Clinic Clinical Master Maintainer", "desk_access": 0, "permlevel": 0,
                                       "permissions": {
                                           "Healthcare Practitioner": {"read": True, "write": True},
                                           "Lab Test Template": {"read": True, "create": True},
                                           "Item Price": {"read": True, "create": True},
                                           "Medical Department": {"read": True},
                                           "Price List": {"read": True},
                                       }},
        "ACCOUNTING_SETUP": {"role": "Clinic Accounting Setup", "desk_access": 0, "permlevel": 0,
                             "permissions": {
                                 "Company": {"read": True},
                                 "Account": {"read": True, "create": True},
                                 "Mode of Payment": {"read": True, "write": True},
                                 "Bank": {"read": True, "create": True},
                                 "Bank Account": {"read": True, "create": True, "write": True},
                             }},
        "REC_PATIENT_READER": {"role": "Clinic Reception Patient Reader", "desk_access": 0, "permlevel": 0,
                               "permissions": {"Patient": {"read": True}}},
        "REC_PATIENT_CREATOR": {"role": "Clinic Reception Patient Creator", "desk_access": 0, "permlevel": 0,
                                "permissions": {"Patient": {"create": True}}},
        "REC_PATIENT_EDITOR": {"role": "Clinic Reception Patient Editor", "desk_access": 0, "permlevel": 0,
                               "permissions": {"Patient": {"write": True}}},
        "PHA_ITEM_CREATOR": {"role": "Clinic Pharmacy Item Creator", "desk_access": 0, "permlevel": 0,
                             "permissions": {"Item": {"create": True}}},
        "PHA_ITEM_PRICE_CREATOR": {"role": "Clinic Pharmacy Item Price Creator", "desk_access": 0, "permlevel": 0,
                                   "permissions": {"Item Price": {"create": True}}},
        "PHA_PRICE_LIST_READER": {"role": "Clinic Pharmacy Price List Reader", "desk_access": 0, "permlevel": 0,
                                  "permissions": {"Price List": {"read": True}}},
        "PHA_MEDICATION_READER": {"role": "Clinic Pharmacy Medication Reader", "desk_access": 0, "permlevel": 0,
                                  "permissions": {"Medication": {"read": True}}},
        "PHA_MEDICATION_CREATOR": {"role": "Clinic Pharmacy Medication Creator", "desk_access": 0, "permlevel": 0,
                                   "permissions": {"Medication": {"create": True}}},
        "PHA_MEDICATION_WRITER": {"role": "Clinic Pharmacy Medication Writer", "desk_access": 0, "permlevel": 0,
                                  "permissions": {"Medication": {"write": True}}},
        "PHA_MEDICATION_CLASS_READER": {"role": "Clinic Pharmacy Medication Class Reader", "desk_access": 0,
                                        "permlevel": 0,
                                        "permissions": {"Medication Class": {"read": True}}},
        "PHA_DOSAGE_FORM_READER": {"role": "Clinic Pharmacy Dosage Form Reader", "desk_access": 0, "permlevel": 0,
                                   "permissions": {"Dosage Form": {"read": True}}},
        "DOC_MEDICATION_READER": {"role": "Clinic Doctor Medication Reader", "desk_access": 0, "permlevel": 0,
                                  "permissions": {"Medication": {"read": True}}},
        "DOC_ITEM_READER": {"role": "Clinic Doctor Item Reader", "desk_access": 0, "permlevel": 0,
                             "permissions": {"Item": {"read": True}}},
        "PHA_DISPENSING_LINK": {
            "role": "Clinic Pharmacy Dispensing Link", "desk_access": 0,
            "permlevel": 0, "if_owner": True, "permissions": {"Delivery Note": {"read": True}},
            "additional_permissions": [
                {"doctype": "Delivery Note", "permlevel": 2, "if_owner": False,
                 "read": True, "write": True},
            ],
        },
        "DOC_OWN_MEDICATION_SUBMITTER": {
            "role": "Clinic Doctor Own Medication Submitter", "desk_access": 0,
            "permlevel": 0, "if_owner": True,
            "permissions": {"Medication Request": {"read": True, "write": True, "submit": True}},
        },
        "PHA_PICK_LIST_LINK": {
            "role": "Clinic Pharmacy Pick List Link", "desk_access": 0,
            "permlevel": 0, "if_owner": True, "permissions": {"Pick List": {"read": True}},
            "additional_permissions": [
                {"doctype": "Pick List", "permlevel": 2, "if_owner": False,
                 "read": True, "write": True},
            ],
        },
        "CAS_OWN_PAYMENT_PRINTER": {
            "role": "Clinic Cashier Own Payment Printer", "desk_access": 0,
            "permlevel": 0, "if_owner": True,
            "permissions": {"Payment Entry": {"read": True, "print": True}},
        },
    },
    "selectors": {
        name: {"type": doctype, "source": "operator_supplied", "required": True}
        for name, doctype in (
            ("company", "Company"), ("warehouse", "Warehouse"),
            ("practitioner", "Healthcare Practitioner"),
        )
    },
    "settings": {
        "clinic_ui_owner_role_assignment_enabled": {
            "expected_current": {"state": "absent"},
            "intended": True,
            "source": "owner_assignment_review_gate",
        },
        "clinic_ui_owner_role_assignment_site": {
            "expected_current": {"state": "absent"},
            "intended": {"source": "operator_supplied_site_identity", "required": True},
            "source": "owner_assignment_review_gate",
        },
        "clinic_ui_owner_role_assignment_owner_user": {
            "expected_current": {"state": "absent"},
            "intended": {"source": "operator_supplied_named_owner", "required": True},
            "source": "owner_assignment_review_gate",
        },
        "clinic_ui_owner_role_assignment_catalog": {
            "expected_current": {"state": "absent"},
            "intended": {
                "source": "owner_assignment_catalog",
                "keys": ["CLINICAL_MASTER_MAINTAINER", "REC_PATIENT_READER"],
            },
            "source": "owner_assignment_review_gate",
        },
        # These are future clean-site preconditions, not historical observations.
        "clinic_ui_production_booking_enabled": {
            "expected_current": {"state": "absent"},
            "intended": True,
            "source": "reference_18093",
        },
        "clinic_ui_manager_appointments_company": {
            "expected_current": {"state": "absent"},
            "intended": {"type": "Company", "selector": "company"},
            "source": "reference_18093",
        },
        "clinic_ui_receipt_batch_create_enabled": {
            "expected_current": {"state": "absent"},
            "intended": True,
            "source": "reviewed_stock_item_setup_default",
        },
        "clinic_ui_purchase_stock_item_create_enabled": {
            "expected_current": {"state": "absent"},
            "intended": True,
            "source": "reviewed_stock_item_setup_default",
        },
    },
}


def validate(data):
    def matches(value, expected):
        if type(value) is not type(expected):
            return False
        if isinstance(expected, dict):
            return value.keys() == expected.keys() and all(
                matches(value[key], item) for key, item in expected.items()
            )
        if isinstance(expected, list):
            return len(value) == len(expected) and all(
                matches(item, reviewed) for item, reviewed in zip(value, expected)
            )
        return value == expected

    if not matches(data, EXPECTED):
        raise ValueError("Manifest does not match the reviewed schema and values")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def load_validate(path):
    try:
        with Path(path).open(encoding="utf-8") as source:
            data = json.load(source, object_pairs_hook=_unique_object)
        validate(data)
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise ValueError("Invalid manifest") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", nargs="?", const=Path(__file__).with_name("manifest.json"),
                        required=True, type=Path, metavar="PATH")
    args = parser.parse_args()
    try:
        load_validate(args.check)
    except ValueError:
        print("Invalid manifest")
        return 1
    print("Manifest valid")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Native field definitions shared by certificate provisioning and layout validation."""

PREFIX = "custom_clinic_certificate_"

CERTIFICATE_FIELDS = (
    {"fieldname": PREFIX + "number", "label": "Certificate number", "fieldtype": "Data"},
    {"fieldname": PREFIX + "license", "label": "Medical license number", "fieldtype": "Data"},
    {"fieldname": PREFIX + "opinion", "label": "Medical opinion", "fieldtype": "Small Text"},
    {"fieldname": PREFIX + "issued_on", "label": "Date issued", "fieldtype": "Date"},
    {"fieldname": PREFIX + "visit_on", "label": "Visit date", "fieldtype": "Date"},
    {"fieldname": PREFIX + "leave_from", "label": "Leave start date", "fieldtype": "Date"},
    {"fieldname": PREFIX + "leave_to", "label": "Leave end date", "fieldtype": "Date"},
)
FIELD_NAMES = tuple(field["fieldname"] for field in CERTIFICATE_FIELDS)

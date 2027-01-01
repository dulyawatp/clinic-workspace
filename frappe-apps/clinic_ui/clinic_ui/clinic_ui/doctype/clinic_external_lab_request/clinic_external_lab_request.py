from datetime import datetime

import frappe
from frappe.model.document import Document
from frappe.model.workflow import get_workflow_name
from frappe.utils import get_datetime, now_datetime


DOCTOR = "Clinic External Lab Doctor"
RECEPTION = "Clinic External Lab Reception"
DISPATCH = ("provider", "provider_reference", "sent_at")
RECEIPT = ("report_category", "report_file")
REVIEW = ("interpretation",)
AUDIT = ("sent_by", "received_by", "received_at", "reviewed_by", "reviewed_at")
STATE_STATUS = (("Ordered", 0), ("Sent", 0), ("Received", 1), ("Reviewed", 1))
TRANSITIONS = (("Ordered", "Sent"), ("Sent", "Received"), ("Received", "Reviewed"))


class ClinicExternalLabRequest(Document):
    def validate(self) -> None:
        self._validate_request()

    def before_update_after_submit(self) -> None:
        self._validate_request()

    def _validate_request(self) -> None:
        previous = self.get_doc_before_save()
        if previous is not None and self.service_request != previous.service_request:
            frappe.throw("Service Request cannot be changed.")

        order = _read_exact("Service Request", self.service_request)
        if (
            order.docstatus != 1
            or order.template_dt != "Lab Test Template"
            or not order.template_dn
            or order.status != "active-Request Status"
            or order.source_doc != "Patient Encounter"
            or order.order_group_doctype != "Patient Encounter"
            or not order.order_group
            or not order.patient
            or not order.company
            or not order.practitioner
            or order.practitioner != self.practitioner
        ):
            frappe.throw("External lab request requires a submitted active lab order with matching practitioner.")
        if previous is not None and self.practitioner != previous.practitioner:
            frappe.throw("Practitioner cannot be changed.")

        workflow_name = get_workflow_name(self.doctype)
        if not workflow_name:
            frappe.throw("An active External Lab Request Workflow is required.")
        # Match the fresh Workflow read used by Frappe after controller hooks.
        workflow = frappe.get_doc("Workflow", workflow_name)
        states = [
            (getattr(row, "state", None), getattr(row, "doc_status", None))
            for row in workflow.states or ()
        ]
        if (
            workflow.workflow_state_field != "workflow_state"
            or not states
            or states[0][0] != "Ordered"
        ):
            frappe.throw("External Lab Request Workflow must use workflow_state and start at Ordered.")
        if len(states) != len(STATE_STATUS) or any(
            (state, str(status)) not in states for state, status in STATE_STATUS
        ):
            frappe.throw("External Lab Request Workflow must use draft Ordered/Sent and submitted Received/Reviewed exactly once.")

        if previous is None:
            if self.docstatus != 0 or self.workflow_state not in (None, "", "Ordered"):
                frappe.throw("External lab requests must start at Ordered in draft.")
            self._verify_prescriber(order)
            if _changed(self, previous, DISPATCH + RECEIPT + REVIEW + AUDIT):
                frappe.throw("External lab evidence cannot be set on creation.")
            self._verify_encounter(order)
            return

        self._validate_evidence(previous, order)

    def _validate_evidence(self, previous, order):
        state = self.workflow_state
        if (
            (previous.workflow_state, previous.docstatus) not in STATE_STATUS
            or (state, self.docstatus) not in STATE_STATUS
        ):
            frappe.throw("External lab state does not match document status.")
        if previous.workflow_state == "Reviewed":
            frappe.throw("Reviewed external lab requests cannot be saved.")
        if _changed(self, previous, AUDIT):
            frappe.throw("External lab audit fields are set by the server.")

        if state == previous.workflow_state:
            if _changed(self, previous, DISPATCH):
                if state != "Ordered":
                    frappe.throw("Dispatch evidence may only be prepared at Ordered.")
                _require_role(RECEPTION)
            if _changed(self, previous, RECEIPT):
                if state != "Sent":
                    frappe.throw("Receipt evidence may only be prepared at Sent.")
                _require_role(RECEPTION)
            if _changed(self, previous, REVIEW):
                if state != "Received":
                    frappe.throw("Interpretation may only be prepared at Received.")
                self._verify_prescriber(order)
            if state == "Sent" and self.report_file and self.report_file != previous.report_file:
                self._verify_report(self.report_file)
            return

        # Keep native Workflow authorization; also enforce the lifecycle sequence.
        if (previous.workflow_state, state) not in TRANSITIONS:
            frappe.throw("Invalid external lab state transition.")
        # Evidence must already be saved, with no changes in the transition save.
        if _changed(self, previous, DISPATCH + RECEIPT + REVIEW):
            frappe.throw("Save external lab evidence before taking a Workflow action.")
        actor = frappe.session.user
        if state == "Sent":
            _require_role(RECEPTION)
            if previous.sent_by or not _evidence_value(previous, "sent_at"):
                frappe.throw("Dispatch requires a prepared sent time and no prior dispatch.")
            _select_option(self.doctype, "provider", previous.provider)
            self.sent_by = actor
        elif state == "Received":
            _require_role(RECEPTION)
            if not previous.sent_by or previous.received_by:
                frappe.throw("Receipt requires a prior dispatch and no prior receipt.")
            _select_option(self.doctype, "report_category", previous.report_category)
            self._verify_report(previous.report_file)
            self.received_by = actor
            self.received_at = now_datetime()
        elif state == "Reviewed":
            if not previous.received_by or not _evidence_value(previous, "received_at"):
                frappe.throw("Review requires a recorded receipt.")
            self._verify_prescriber(order)
            self._verify_encounter(order)
            if not previous.interpretation or not previous.interpretation.strip():
                frappe.throw("Review requires a saved nonblank interpretation.")
            self._verify_report(previous.report_file)
            self.reviewed_by = actor
            self.reviewed_at = now_datetime()

    def _verify_prescriber(self, order):
        _require_role(DOCTOR)
        actor = frappe.session.user
        practitioner = _read_exact("Healthcare Practitioner", order.practitioner)
        if practitioner.status != "Active" or practitioner.user_id != actor:
            frappe.throw("Only the assigned active practitioner may create, interpret or review.")

    def _verify_encounter(self, order):
        encounter = _read_exact("Patient Encounter", order.order_group)
        order_rows = [
            row for row in encounter.lab_test_prescription if row.service_request == order.name
        ]
        if (
            encounter.docstatus != 1
            or not encounter.appointment
            or encounter.patient != order.patient
            or encounter.company != order.company
            or encounter.practitioner != order.practitioner
            or len(order_rows) != 1
            or order_rows[0].lab_test_code != order.template_dn
        ):
            frappe.throw("Lab order does not match exactly one prescription on its submitted encounter.")

    def _verify_report(self, name):
        file = _read_exact("File", name)
        if (
            file.is_private != 1
            or file.is_folder
            or file.attached_to_doctype != self.doctype
            or file.attached_to_name != self.name
            or not file.file_url
            or not file.file_url.startswith("/private/files/")
            or (file.file_type or "").upper() not in ("PDF", "JPG", "PNG")
        ):
            frappe.throw("Report must be a private PDF, JPG or PNG attached to this external lab request.")


def _require_role(role):
    if role not in frappe.get_roles(frappe.session.user):
        frappe.throw(f"{role} is required for this external lab action.", frappe.PermissionError)


def _select_option(doctype, field, value):
    fields = frappe.get_meta(doctype).get_field(field).options or ""
    if not value or not value.strip() or value not in fields.splitlines():
        frappe.throw(f"A configured value for {field} is required.")


def _changed(doc, previous, fields):
    return any(_evidence_value(doc, field) != _evidence_value(previous, field) for field in fields)


def _evidence_value(doc, field):
    value = getattr(doc, field, None)
    if value in (None, ""):
        return None
    if field in ("sent_at", "received_at", "reviewed_at"):
        if not isinstance(value, (str, datetime)):
            frappe.throw(f"Invalid datetime for {field}.")
        try:
            value = get_datetime(value)
        except (ValueError, OverflowError):
            frappe.throw(f"Invalid datetime for {field}.")
        if value is None:
            frappe.throw(f"Invalid datetime for {field}.")
    return value


def _read_exact(doctype, name):
    if not name:
        frappe.throw(f"{doctype} link is required.")
    doc = frappe.get_doc(doctype, name)
    doc.check_permission("read")
    if doc.name != name:
        frappe.throw(f"{doctype} link must match the resolved document.")
    return doc

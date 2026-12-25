from importlib import import_module
from io import BytesIO
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from PIL import Image
import pytest

from clinic_ui.endpoints import production_read
from clinic_ui.runtime.frappe_gateway import Gateway


ACTOR = "cashier@example.test"
CSRF = "same-session-token"
SECRET = "x" * 32
SITE = "clinic.example.test"
SID = "signed-in-browser"
INPUTS = [("payment", "PAY-1"), ("invoice", "INV-1"), ("kind", "slip")]


class Denied(Exception):
    pass


class Parts(dict):
    def __init__(self, pairs):
        self.pairs = pairs
        super().__init__(pairs)

    def getlist(self, key):
        return [value for name, value in self.pairs if name == key]


def image(fmt="PNG", size=(2, 2), **options):
    target = BytesIO()
    Image.new("RGB", size).save(target, format=fmt, **options)
    return target.getvalue()


@pytest.fixture
def rpc(monkeypatch):
    import base64

    from clinic_ui.core.epoch import session_epoch

    request = SimpleNamespace(
        method="POST", mimetype="multipart/form-data", args={},
        form=Parts(INPUTS), headers={
            "X-Clinic-Workspace": "CAS",
            "X-Clinic-Session-Epoch": session_epoch(SECRET.encode(), SITE, SID),
            "X-Frappe-CSRF-Token": CSRF,
        }, cookies={"sid": SID},
    )
    upload = SimpleNamespace(filename="patient-private.png", stream=Mock(wraps=BytesIO(image())))
    request.files = Parts([("file", upload)])
    reference = SimpleNamespace(
        doctype="Payment Entry Reference", name="ROW-1", docstatus=1, parent="PAY-1",
        parenttype="Payment Entry", parentfield="references",
        reference_doctype="Sales Invoice", reference_name="INV-1",
        allocated_amount=60, outstanding_amount=0,
    )
    payment = SimpleNamespace(
        doctype="Payment Entry", name="PAY-1", owner=ACTOR, docstatus=1,
        company="Clinic", party_type="Customer", party="CUST-1",
        payment_type="Receive", paid_from_account_currency="THB",
        mode_of_payment="Cash", posting_date="2026-12-21",
        paid_to_account_currency="THB", paid_amount=60, received_amount=60,
        difference_amount=0, unallocated_amount=0, references=[reference],
    )
    # Earlier partial payment covered 40 of the original 100. This Receive
    # allocated the final 60 and ERPNext persisted zero remaining on submit.
    invoice = SimpleNamespace(
        doctype="Sales Invoice", name="INV-1", docstatus=1, status="Paid",
        company="Clinic", customer="CUST-1", customer_name="Straße Patient [A]",
        patient="PAT-1", currency="THB",
        party_account_currency="THB", is_return=0, return_against=None, outstanding_amount=0,
        grand_total=100, rounded_total=0, disable_rounded_total=1,
        items=[SimpleNamespace(
            doctype="Sales Invoice Item", name="ITEM-1", docstatus=1,
            parent="INV-1", parenttype="Sales Invoice", parentfield="items",
            reference_dt="Patient Appointment", reference_dn="VISIT-1",
        )],
    )
    customer = SimpleNamespace(doctype="Customer", name="CUST-1")
    company = SimpleNamespace(doctype="Company", name="Clinic")
    visit = dict(name="VISIT-1", patient="PAT-1", company="Clinic", docstatus=0,
                 invoiced=1, ref_sales_invoice="INV-1")
    patient = dict(name="PAT-1", customer="CUST-1")
    draft = Mock()
    draft.name = "FILE-1"
    persisted = SimpleNamespace(
        doctype="File", name=draft.name, owner=ACTOR, is_private=1, is_folder=0,
        attached_to_doctype="Payment Entry", attached_to_name="PAY-1", attached_to_field=None,
        file_url=None, check_permission=Mock(),
        get_content=Mock(), file_size=0, file_name=None,
    )
    meta = Mock()
    meta.get_permlevel_access.return_value = [0]
    meta.get_masked_fields.return_value = []
    meta.get_field.side_effect = lambda field: SimpleNamespace(fieldname=field, permlevel=0)
    db = Mock()
    def get_value(kind, name, field, **kw):
        if (kind, name) == ("User", ACTOR):
            if isinstance(field, str):
                return {"full_name": "Cashier", "enabled": 1}.get(field)
            return {"name": ACTOR, "enabled": 1, "user_type": "System User"}
        if (kind, name, field) == ("Currency", "THB", "enabled"):
            return 1
        if (kind, name) == ("Patient Appointment", "VISIT-1"):
            return visit
        if (kind, name) == ("Patient", "PAT-1"):
            return patient

    db.get_value.side_effect = get_value
    db.get_values.return_value = [("Clinic Cashier",)]
    docs = {
        ("Payment Entry", "PAY-1"): payment, ("Sales Invoice", "INV-1"): invoice,
        ("Customer", "CUST-1"): customer, ("Company", "Clinic"): company,
        ("File", "FILE-1"): persisted,
    }

    def get_doc(doctype, name=None, **kwargs):
        if isinstance(doctype, dict):
            persisted.file_name = doctype["file_name"]
            if persisted.file_url is None:
                persisted.file_url = f"/private/files/{persisted.file_name}"
            persisted.file_size = len(doctype["content"])
            persisted.get_content.return_value = doctype["content"]
            return draft
        return docs[doctype, name]

    session = SimpleNamespace(user=ACTOR, sid=SID, data={"csrf_token": CSRF})
    local = SimpleNamespace(site=SITE, session=session, request=request, flags=SimpleNamespace(),
                            response={}, message_log=["do not leak"])
    frappe = SimpleNamespace(
        whitelist=lambda **kw: lambda fn: fn, local=local, session=session, request=request,
        get_request_header=request.headers.get, PermissionError=Denied, DoesNotExistError=KeyError, db=db,
        get_site_path=lambda name: f"/{name}", get_roles=lambda user: ["Clinic Cashier"],
        has_permission=Mock(return_value=True), get_doc=Mock(side_effect=get_doc),
        get_meta=Mock(return_value=meta), get_system_settings=Mock(return_value=0),
        permissions=SimpleNamespace(get_roles=lambda user, **kw: ["Clinic Cashier"]),
    )
    gateway = Gateway(frappe)
    settings = {
        production_read.ENABLED: True,
        "clinic_ui_production_site": SITE,
        "clinic_ui_production_marker_sha256": "a" * 64,
        "clinic_ui_production_role_map": {"CAS": ["Clinic Cashier"], "REC": ["Clinic Reception"]},
        "clinic_ui_production_epoch_secret": SECRET,
        "clinic_ui_production_patient_ref_key": base64.urlsafe_b64encode(b"k" * 64).rstrip(b"=").decode(),
    }
    gateway.setting = settings.get
    limit = Mock(return_value=8 * 1024 * 1024)
    strip_exif = Mock()
    monkeypatch.setitem(sys.modules, "frappe", frappe)
    monkeypatch.setitem(sys.modules, "frappe.core.api.file", SimpleNamespace(get_max_file_size=limit))
    monkeypatch.setitem(sys.modules, "frappe.utils.image", SimpleNamespace(strip_exif_data=strip_exif))
    monkeypatch.setattr(production_read.production_enrollment, "verify_production_enrollment", lambda *args: True)
    authorize = Mock(wraps=production_read.authorize_if_selected)
    monkeypatch.setattr(production_read, "authorize_if_selected", authorize)
    with patch.dict(sys.modules):
        api = import_module("clinic_ui.api.payment_evidence")
        patient_api = import_module("clinic_ui.api.patients")
    monkeypatch.setattr(api, "frappe", frappe)
    monkeypatch.setattr(patient_api, "frappe", frappe)
    monkeypatch.setattr(api, "Gateway", lambda: gateway)
    return SimpleNamespace(
        api=api, gateway=gateway, frappe=frappe, db=db, request=request, upload=upload,
        payment=payment, invoice=invoice, reference=reference, persisted=persisted,
        draft=draft, meta=meta, settings=settings, limit=limit, authorize=authorize,
        strip_exif=strip_exif, visit=visit, patient=patient, customer=customer, company=company,
    )


@pytest.mark.parametrize("fmt,kind,extension", [("PNG", "slip", "png"), ("JPEG", "photo", "jpg")])
def test_exact_current_cashier_can_insert_original_bytes(rpc, fmt, kind, extension):
    original = image(fmt)
    rpc.request.form = Parts([*INPUTS[:2], ("kind", kind)])
    rpc.upload.stream = BytesIO(original)
    rpc.frappe.get_system_settings.return_value = int(fmt == "PNG")
    assert rpc.api.attach() == {"state": "attached", "kind": kind}
    rpc.strip_exif.assert_not_called()
    if fmt == "JPEG":
        rpc.frappe.get_system_settings.assert_called_once_with("strip_exif_metadata_from_uploaded_images")
    else:
        rpc.frappe.get_system_settings.assert_not_called()
    assert rpc.frappe.get_system_settings.return_value == int(fmt == "PNG")
    assert rpc.frappe.local.response_headers["Cache-Control"] == "no-store"
    assert rpc.authorize.call_args.kwargs["strict_selection"] is True
    assert rpc.authorize.call_args.kwargs["current_actor"] is True
    assert call("Payment Entry", "PAY-1", for_update=True) in rpc.frappe.get_doc.call_args_list
    assert call("Sales Invoice", "INV-1", for_update=True) in rpc.frappe.get_doc.call_args_list
    values = next(args[0] for args, _ in rpc.frappe.get_doc.call_args_list if isinstance(args[0], dict))
    name = values.pop("file_name")
    assert name.startswith(kind + "-") and name.endswith("." + extension)
    assert rpc.upload.filename not in name
    assert values == {
        "doctype": "File", "content": original, "is_private": 1,
        "attached_to_doctype": "Payment Entry", "attached_to_name": "PAY-1",
    }
    assert rpc.draft.mock_calls == [call.check_permission("create"), call.insert()]
    rpc.persisted.check_permission.assert_called_once_with("read")
    rpc.db.commit.assert_not_called()
    rpc.db.sql.assert_not_called()
    rpc.db.get_all.assert_not_called()


def test_wire_slip_attachment_does_not_repost_payment(rpc):
    rpc.payment.mode_of_payment = "Wire Transfer"
    rpc.payment.paid_to = "Secondary Ledger THB"
    rpc.payment.bank_account = "Secondary Bank"
    rpc.payment.reference_no = "BANK-REF-1"
    rpc.payment.reference_date = "2026-12-21"
    assert rpc.api.attach() == {"state": "attached", "kind": "slip"}
    assert [args[0]["doctype"] for args, _ in rpc.frappe.get_doc.call_args_list
            if isinstance(args[0], dict)] == ["File"]
    rpc.db.commit.assert_not_called()


def test_peer_cashier_upload(rpc):
    rpc.payment.owner = "disabled-collector@example.test"
    assert rpc.api.attach() == {"state": "attached", "kind": "slip"}
    assert rpc.payment.owner == "disabled-collector@example.test"
    assert rpc.persisted.owner == ACTOR
    assert rpc.persisted.is_private == 1
    rpc.draft.insert.assert_called_once_with()
    assert not any(dt == "User" and user == rpc.payment.owner
                   for (dt, user, *_), _ in rpc.db.get_value.call_args_list)


@pytest.mark.parametrize("owner,mode,allowed", [
    (ACTOR, "Cash", True), ("other@example.test", "Cash", False),
    (ACTOR, "Wire Transfer", False),
])
def test_shared_sit_upload_requires_owner_and_supported_mode(rpc, owner, mode, allowed):
    from clinic_ui.core.epoch import session_epoch
    from clinic_ui.runtime.sit_payment_slot import SITE as shared_site

    rpc.frappe.local.site = shared_site
    rpc.settings["clinic_ui_production_site"] = shared_site
    rpc.request.headers["X-Clinic-Session-Epoch"] = session_epoch(SECRET.encode(), shared_site, SID)
    rpc.payment.owner = owner
    rpc.payment.mode_of_payment = mode
    if allowed:
        assert rpc.api.attach() == {"state": "attached", "kind": "slip"}
        rpc.draft.insert.assert_called_once_with()
    else:
        with pytest.raises(Denied, match="^Not permitted$"):
            rpc.api.attach()
        rpc.draft.insert.assert_not_called()


@pytest.mark.parametrize("case", ["missing_visit", "wrong_company", "reversed", "share_only", "revoked"])
def test_non_patient_or_revoked_denied(rpc, case):
    if case == "missing_visit":
        rpc.invoice.items = []
    elif case == "wrong_company":
        rpc.visit["company"] = "Other"
    elif case == "reversed":
        rpc.invoice.status = "Credit Note Issued"
    elif case == "share_only":
        rpc.frappe.has_permission.side_effect = lambda kind, **kw: (
            kind != "Payment Entry" or kw["ptype"] != "write" or not kw["ignore_share_permissions"]
        )
    elif case == "revoked":
        rpc.frappe.has_permission.side_effect = lambda kind, **kw: kind != "Sales Invoice"
    with pytest.raises(Denied, match="^Not permitted$"):
        rpc.api.attach()
    rpc.draft.insert.assert_not_called()

@pytest.mark.parametrize("actual", ["transformed", "original", "wrong_bytes", "wrong_size"])
def test_native_jpeg_policy_controls_persisted_content_not_insert_input(rpc, actual):
    exif = Image.Exif()
    exif[270] = "test metadata"
    original = image("JPEG", exif=exif)
    transformed = image("JPEG")
    rpc.upload.stream = BytesIO(original)
    rpc.frappe.get_system_settings.return_value = 1

    def native_strip(content, mimetype):
        rpc.frappe.get_doc.assert_not_called()
        return transformed

    def native_insert():
        values = next(args[0] for args, _ in rpc.frappe.get_doc.call_args_list if isinstance(args[0], dict))
        assert values["content"] == original
        stored = {"original": original, "wrong_bytes": bytes(len(transformed))}.get(actual, transformed)
        rpc.persisted.file_size = len(stored) + int(actual == "wrong_size")
        rpc.persisted.get_content.return_value = stored

    rpc.strip_exif.side_effect = native_strip
    rpc.draft.insert.side_effect = native_insert
    if actual == "transformed":
        assert rpc.api.attach() == {"state": "attached", "kind": "slip"}
    else:
        with pytest.raises(Denied, match="^Not permitted$"):
            rpc.api.attach()
    rpc.strip_exif.assert_called_once_with(original, "image/jpeg")
    rpc.frappe.get_system_settings.assert_called_once_with("strip_exif_metadata_from_uploaded_images")
    assert rpc.frappe.get_system_settings.return_value == 1
    rpc.draft.insert.assert_called_once_with()
    rpc.db.commit.assert_not_called()


@pytest.mark.parametrize("case", ["empty", "over_site_limit", "over_absolute_limit"])
def test_invalid_native_jpeg_transform_refused_before_locks(rpc, case):
    original = image("JPEG")
    rpc.upload.stream = BytesIO(original)
    rpc.frappe.get_system_settings.return_value = 1
    if case == "empty":
        rpc.strip_exif.return_value = b""
    elif case == "over_site_limit":
        rpc.limit.return_value = len(original)
        rpc.strip_exif.return_value = original + b"x"
    else:
        rpc.strip_exif.return_value = bytes(5 * 1024 * 1024 + 1)
    with pytest.raises(Denied):
        rpc.api.attach()
    rpc.strip_exif.assert_called_once_with(original, "image/jpeg")
    rpc.frappe.get_doc.assert_not_called()
    rpc.draft.insert.assert_not_called()


@pytest.mark.parametrize("case", [
    "guest", "workspace", "epoch", "cookie", "token_auth", "csrf", "impersonated", "audit_user",
    "disabled", "revoked", "legacy",
])
def test_wrong_session_denies_before_any_documents(rpc, case):
    request = rpc.request
    if case == "guest":
        rpc.frappe.session.user = "Guest"
    if case == "workspace":
        request.headers["X-Clinic-Workspace"] = "REC"
    if case == "epoch":
        del request.headers["X-Clinic-Session-Epoch"]
    if case == "cookie":
        request.cookies["sid"] = "old-session"
    if case == "token_auth":
        request.headers["Authorization"] = "token api:secret"
    if case == "csrf":
        del request.headers["X-Frappe-CSRF-Token"]
    if case == "impersonated":
        rpc.frappe.session.data["impersonated_by"] = "manager@example.test"
    if case == "audit_user":
        rpc.frappe.session.data["audit_user"] = "manager@example.test"
    if case == "disabled":
        rpc.db.get_value.return_value = None
        rpc.db.get_value.side_effect = lambda *args, **kw: 0
    if case == "revoked":
        rpc.db.get_values.return_value = [("Clinic Reception",)]
    if case == "legacy":
        rpc.settings[production_read.ENABLED] = False
    with pytest.raises(Denied):
        rpc.api.attach()
    rpc.frappe.get_doc.assert_not_called()
    rpc.upload.stream.read.assert_not_called()
    assert rpc.frappe.local.flags.disable_traceback is True


@pytest.mark.parametrize("attr,value", [
    ("method", "GET"), ("mimetype", "application/json"), ("args", {"payment": "PAY-2"}),
    ("form", Parts([*INPUTS, ("payment", "PAY-1")])),
    ("form", Parts([*INPUTS, ("invoice", "INV-2")])),
    ("form", Parts([*INPUTS, ("kind", "slip")])),
    ("form", Parts([*INPUTS, ("csrf_token", CSRF)])),
    ("form", Parts([*INPUTS, ("owner", ACTOR)])),
    ("form", Parts(INPUTS[:2])), ("form", Parts([*INPUTS[:2], ("kind", "other")])),
    ("files", Parts([])), ("files", Parts([("file", object()), ("file", object())])),
    ("files", Parts([("file", object()), ("photo", object())])),
])
def test_exact_multipart_only(rpc, attr, value):
    setattr(rpc.request, attr, value)
    with pytest.raises(Denied):
        rpc.api.attach()
    rpc.frappe.get_doc.assert_not_called()
    rpc.upload.stream.read.assert_not_called()


@pytest.mark.parametrize("case", ["garbage", "truncated", "oversized_pixels", "animated", "gif", "layered_limit", "site_limit"])
def test_invalid_image_never_inserts(rpc, case):
    if case == "garbage":
        content = b"\x89PNG\r\n\x1a\nnot an image"
    elif case == "truncated":
        content = image("JPEG")[:-15]
    elif case == "oversized_pixels":
        content = image(size=(4001, 4000))
    elif case == "animated":
        content = image(save_all=True, append_images=[Image.new("RGB", (2, 2), "red")])
    elif case == "gif":
        content = image("GIF")
    elif case == "layered_limit":
        content = image() + b"\x00" * (5 * 1024 * 1024)
    else:
        content = image()
        rpc.limit.return_value = len(content) - 1
    rpc.upload.stream = BytesIO(content)
    with pytest.raises(Denied):
        rpc.api.attach()
    rpc.draft.insert.assert_not_called()


@pytest.mark.parametrize("doc,field,value", [
    ("payment", "name", "PAY-2"), ("payment", "mode_of_payment", "Cheque"),
    ("payment", "docstatus", 2), ("payment", "payment_type", "Pay"),
    ("payment", "party_type", "Supplier"), ("payment", "party", "CUST-2"),
    ("payment", "paid_amount", 0), ("payment", "paid_amount", float("nan")),
    ("payment", "received_amount", 61), ("payment", "paid_from_account_currency", "USD"),
    ("payment", "company", "Other"), ("payment", "unallocated_amount", 1),
    ("payment", "difference_amount", -1), ("payment", "references", []),
    ("reference", "allocated_amount", 59), ("reference", "outstanding_amount", 60),
    ("reference", "outstanding_amount", 0.001), ("reference", "outstanding_amount", -1),
    ("reference", "reference_name", "INV-2"), ("reference", "reference_doctype", "Sales Order"),
    ("invoice", "name", "INV-2"), ("invoice", "docstatus", 0),
    ("invoice", "status", "Unpaid"), ("invoice", "outstanding_amount", 0.001),
    ("invoice", "is_return", 1), ("invoice", "customer", "CUST-2"),
    ("invoice", "currency", "USD"), ("invoice", "party_account_currency", "USD"),
])
def test_payment_and_invoice_must_be_exact_current_settlement(rpc, doc, field, value):
    setattr(getattr(rpc, doc), field, value)
    with pytest.raises(Denied):
        rpc.api.attach()
    rpc.draft.insert.assert_not_called()


@pytest.mark.parametrize("doctype,ptype", [
    ("Payment Entry", "read"), ("Payment Entry", "write"), ("Sales Invoice", "read"),
    ("Customer", "read"), ("Company", "read"),
])
def test_native_document_permissions_required(rpc, doctype, ptype):
    rpc.frappe.has_permission.side_effect = lambda kind, **kw: (kind, kw["ptype"]) != (doctype, ptype)
    with pytest.raises(Denied):
        rpc.api.attach()
    rpc.draft.insert.assert_not_called()


@pytest.mark.parametrize("field", ["paid_amount", "allocated_amount", "status", "is_private"])
def test_masked_authority_fields_denied(rpc, field):
    rpc.meta.get_masked_fields.return_value = [SimpleNamespace(fieldname=field)]
    with pytest.raises(Denied):
        rpc.api.attach()
    rpc.draft.insert.assert_not_called()


def test_file_create_permission_failed_before_insert(rpc):
    rpc.draft.check_permission.side_effect = Denied("native detail")
    with pytest.raises(Denied, match="^Not permitted$"):
        rpc.api.attach()
    rpc.draft.insert.assert_not_called()


@pytest.mark.parametrize("case", [
    "insert_error", "public", "public_url", "unrelated_private_url",
    "wrong_target", "wrong_bytes", "read_denied", "wrong_owner",
])
def test_failed_native_write_or_persisted_verification_raises_for_request_rollback(rpc, case):
    sensitive = f"native message about {rpc.upload.filename}"
    if case == "insert_error":
        rpc.draft.insert.side_effect = RuntimeError(sensitive)
    if case == "public":
        rpc.persisted.is_private = 0
    if case == "public_url":
        rpc.persisted.file_url = "/files/open.png"
    if case == "unrelated_private_url":
        rpc.persisted.file_url = "/private/files/unrelated.png"
    if case == "wrong_target":
        rpc.persisted.attached_to_name = "PAY-2"
    if case == "wrong_bytes":
        rpc.persisted.get_content.side_effect = lambda **kw: b"changed"
    if case == "read_denied":
        rpc.persisted.check_permission.side_effect = Denied(sensitive)
    if case == "wrong_owner":
        rpc.persisted.owner = "previous-shift@example.test"
    with pytest.raises(Denied, match="^Not permitted$"):
        rpc.api.attach()
    rpc.draft.insert.assert_called_once_with()
    rpc.db.commit.assert_not_called()
    assert rpc.frappe.local.message_log == []

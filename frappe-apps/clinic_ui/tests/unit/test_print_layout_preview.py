import json
from contextvars import copy_context
from importlib import import_module
from types import SimpleNamespace

import pytest

from clinic_ui import hooks
from clinic_ui.core.certificate_fields import CERTIFICATE_FIELDS
from clinic_ui.core.certificate_publication import INERT_HTML, render_snapshot
from clinic_ui.runtime import certificate_publication as publications
from clinic_ui.runtime import print_layouts

from . import test_print_layouts


NAME = "Clinic Layout - Visit Summary"


def test_fictional_preview(monkeypatch):
    case = test_print_layouts.PrintLayoutsTests()
    case.setUp()
    try:
        case.certificate_ready = True
        layout = json.loads(test_print_layouts.static_layout())
        layout["sections"][0]["columns"][0]["fields"].extend(CERTIFICATE_FIELDS)
        entries = []
        render = test_print_layouts.PreviewRenderer.render_pdf

        def capture(renderer):
            entries.append(renderer.doc.copy())
            return render(renderer)

        monkeypatch.setattr(test_print_layouts.PreviewRenderer, "render_pdf", capture)
        pdf = case.call("preview_pdf", format_data=json.dumps(layout))
        assert "อาการดีขึ้น พักผ่อนให้เพียงพอ".encode() in pdf
        assert b"<p>Leave start date</p>" in pdf
        assert b"<p>Leave end date</p>" in pdf
        assert not entries[0].get("custom_clinic_certificate_leave_from")
        assert not entries[0].get("custom_clinic_certificate_leave_to")
        assert len(case.f.get_doc.call_args_list) == 1
        assert case.f.get_doc.call_args.args[0]["doctype"] == "Clinical Note"
        case.f.get_list.assert_not_called()
        assert case.events == []
    finally:
        case.doCleanups()


class NativePrintFormat:
    def __init__(self, **fields):
        self.__dict__.update({
            **print_layouts._NATIVE,
            "doctype": "Print Format",
            "name": NAME,
            "format_data": test_print_layouts.static_layout(),
            **fields,
        })
        self.events = []

    def on_update(self):
        self.events.append("export")
        return self.enqueue_preview_generation()

    def enqueue_preview_generation(self):
        self.events.append("enqueue")
        return "native"


def fake_frappe(controller):
    def get_module(path):
        assert path == "frappe.model.document"

        def get_controller(doctype):
            assert doctype == "Print Format"
            return controller

        return SimpleNamespace(get_controller=get_controller)

    return SimpleNamespace(get_module=get_module)


@pytest.fixture
def preview():
    return import_module("clinic_ui.runtime.print_layout_preview")


@pytest.fixture
def controller(preview):
    return type("ExtendedPrintFormat", (preview.PrintFormatPreviewMixin, NativePrintFormat), {})


def test_registered_hook_skips_only_enqueue():
    paths = getattr(hooks, "extend_doctype_class", {}).get("Print Format", [])
    assert len(paths) == 1
    module_path, class_name = paths[0].rsplit(".", 1)
    preview = import_module(module_path)
    mixin = getattr(preview, class_name)
    controller = type("ExtendedPrintFormat", (mixin, NativePrintFormat), {})
    frappe = fake_frappe(controller)
    doc = controller()

    assert preview.sample_preview_suppression_available(frappe) is True
    with preview.without_sample_preview(frappe, NAME):
        assert doc.on_update() is None
    assert doc.events == ["export"]


def test_native_call_without_scope_keeps_enqueue_despite_document_flags(controller):
    doc = controller(flags={"without_sample_preview": True, "clinic_ui_skip_sample_preview": True})
    assert doc.on_update() == "native"
    assert doc.events == ["export", "enqueue"]


def test_other_source_delegates_inside_scope(preview, controller):
    other = controller(name="Clinic Layout - Other")
    with preview.without_sample_preview(fake_frappe(controller), NAME):
        assert other.on_update() == "native"
        controller().on_update()
    assert other.events == ["export", "enqueue"]


@pytest.mark.parametrize("fields", [
    {"doctype": "Other"},
    {"print_format_for": "Report"},
    {"doc_type": "Other"},
    {"standard": "Yes"},
    {"disabled": 0},
    {"print_format_builder_beta": 0},
    {"format_data": "not a layout"},
    {"html": "<p>Unrelated HTML</p>"},
])
def test_malformed_scoped_source_rejected_before_enqueue(preview, controller, fields):
    doc = controller(**fields)
    with pytest.raises(print_layouts.LayoutWriteUncertain):
        with preview.without_sample_preview(fake_frappe(controller), NAME):
            doc.on_update()
    assert doc.events == ["export"]


@pytest.mark.parametrize("kind", ["unregistered", "shadowed", "no-native-method", "resolver-error"])
def test_unavailable_controller_blocks_scope_before_mutation(preview, controller, kind):
    class Shadow:
        def enqueue_preview_generation(self):
            raise AssertionError("must not run")

    if kind == "unregistered":
        frappe = fake_frappe(NativePrintFormat)
    elif kind == "shadowed":
        frappe = fake_frappe(type("Shadowed", (Shadow, controller), {}))
    elif kind == "no-native-method":
        frappe = fake_frappe(preview.PrintFormatPreviewMixin)
    else:
        frappe = SimpleNamespace()

    assert preview.sample_preview_suppression_available(frappe) is False
    with pytest.raises(print_layouts.LayoutUnavailable):
        with preview.without_sample_preview(frappe, NAME):
            pytest.fail("entered mutation with inactive guard")


def test_unowned_name_blocks_scope_before_mutation(preview, controller):
    with pytest.raises(ValueError):
        with preview.without_sample_preview(fake_frappe(controller), "Other Print Format"):
            pytest.fail("entered mutation for unowned name")


def test_scope_requires_acknowledgement_for_exact_target(preview, controller):
    other = controller(name="Clinic Layout - Other")
    with pytest.raises(print_layouts.LayoutWriteUncertain):
        with preview.without_sample_preview(fake_frappe(controller), NAME):
            other.on_update()
    assert other.events == ["export", "enqueue"]
    assert controller().on_update() == "native"


def test_scope_clears_on_error_and_preserves_original_exception(preview, controller):
    failure = RuntimeError("native save failed")
    with pytest.raises(RuntimeError) as caught:
        with preview.without_sample_preview(fake_frappe(controller), NAME):
            controller().on_update()
            raise failure
    assert caught.value is failure
    assert controller().on_update() == "native"


def test_scope_does_not_leak_into_other_or_retained_context(preview, controller):
    outside = copy_context()
    with preview.without_sample_preview(fake_frappe(controller), NAME):
        inside = copy_context()
        assert outside.run(controller().on_update) == "native"
        controller().on_update()
    assert inside.run(controller().on_update) == "native"


def publication_fields(disabled=0, **changes):
    snapshot = render_snapshot(json.loads(test_print_layouts.static_layout()))
    return {
        **publications.NATIVE,
        "name": "Clinic MC Layout - Visit",
        "html": snapshot,
        "disabled": disabled,
        **changes,
    }


@pytest.mark.parametrize("disabled", [0, 1])
def test_publication_scope_suppresses_enqueue_only_for_canonical_publication(preview, controller, disabled):
    frappe = fake_frappe(controller)
    assert preview.publication_preview_suppression_available(frappe) is True
    doc = controller(**publication_fields(disabled=disabled))
    with preview.without_publication_preview(frappe, "Clinic MC Layout - Visit"):
        assert doc.on_update() is None
    assert doc.events == ["export"]


@pytest.mark.parametrize("fields", [
    {"doctype": "Other"},
    {"custom_format": 0},
    {"standard": "Yes"},
    {"doc_type": "Other"},
    {"print_format_for": "Report"},
    {"print_format_builder": 1},
    {"print_format_builder_beta": 1},
    {"disabled": 2},
    {"raw_printing": 1},
    {"pdf_generator": "wkhtmltopdf"},
    {"format_data": test_print_layouts.static_layout()},
    {"draft_data": json.dumps({"format_data": test_print_layouts.static_layout()})},
    {"classic_format_data": test_print_layouts.static_layout()},
    {"css": "body {}"},
    {"report": "Report"},
    {"raw_commands": "command"},
    {"html": "<p>not a snapshot</p>"},
])
def test_malformed_scoped_publication_rejected_before_enqueue(preview, controller, fields):
    doc = controller(**publication_fields(**fields))
    with pytest.raises(print_layouts.LayoutWriteUncertain):
        with preview.without_publication_preview(fake_frappe(controller), "Clinic MC Layout - Visit"):
            doc.on_update()
    assert doc.events == ["export"]


def test_source_scope_does_not_suppress_publication_and_vice_versa(preview, controller):
    publication = controller(**publication_fields())
    source = controller()
    with preview.without_sample_preview(fake_frappe(controller), NAME):
        assert publication.on_update() == "native"
        source.on_update()
    assert publication.events == ["export", "enqueue"]
    with preview.without_publication_preview(fake_frappe(controller), "Clinic MC Layout - Visit"):
        assert source.on_update() == "native"
        controller(**publication_fields()).on_update()
    assert source.events == ["export", "export", "enqueue"]


def test_publication_scope_requires_acknowledgement_for_exact_target(preview, controller):
    other = controller(**publication_fields(name="Clinic MC Layout - Other"))
    with pytest.raises(print_layouts.LayoutWriteUncertain):
        with preview.without_publication_preview(fake_frappe(controller), "Clinic MC Layout - Visit"):
            other.on_update()
    assert other.events == ["export", "enqueue"]


@pytest.mark.parametrize("name", ["Clinic Layout - Visit", "Other", "Clinic MC Layout - Visit "])
def test_publication_scope_rejects_unowned_name_before_mutation(preview, controller, name):
    with pytest.raises(ValueError):
        with preview.without_publication_preview(fake_frappe(controller), name):
            pytest.fail("entered mutation for unowned publication name")


def test_publication_scope_clears_and_does_not_leak(preview, controller):
    failure = RuntimeError("native save failed")
    frappe = fake_frappe(controller)
    with pytest.raises(RuntimeError) as caught:
        with preview.without_publication_preview(frappe, "Clinic MC Layout - Visit"):
            controller(**publication_fields()).on_update()
            raise failure
    assert caught.value is failure
    assert controller(**publication_fields()).on_update() == "native"
    outside = copy_context()
    with preview.without_publication_preview(frappe, "Clinic MC Layout - Visit"):
        inside = copy_context()
        assert outside.run(controller(**publication_fields()).on_update) == "native"
        controller(**publication_fields()).on_update()
    assert inside.run(controller(**publication_fields()).on_update) == "native"


@pytest.fixture
def certificate_source_data():
    cert_layout = json.loads(test_print_layouts.static_layout())
    cert_layout["sections"][0]["columns"][0]["fields"].extend(CERTIFICATE_FIELDS)
    return json.dumps(cert_layout)


@pytest.mark.parametrize("disabled", [0, 1])
def test_validate_leaves_unscoped_source_untouched(controller, certificate_source_data, disabled):
    source = controller(format_data=certificate_source_data, disabled=disabled)
    source.validate()
    assert (source.custom_format, source.html) == (0, None)


def test_validate_protects_only_authorized_scoped_source(preview, controller, certificate_source_data):
    source = controller(format_data=certificate_source_data)
    other = controller(name="Clinic Layout - Other", format_data=certificate_source_data)
    with preview.without_sample_preview(fake_frappe(controller), NAME, protect_source=True):
        other.validate()
        source.validate()
        assert source.on_update() is None
    assert (source.custom_format, source.html) == (1, INERT_HTML)
    assert (other.custom_format, other.html) == (0, None)


@pytest.mark.parametrize("drift", [
    {"disabled": 0},
    {"custom_format": 1, "html": "<p>Unrelated HTML</p>"},
    {"format_data": "invalid custom_clinic_certificate_opinion"},
])
def test_scoped_validate_rejects_malformed_source_without_rewriting(
    preview, controller, certificate_source_data, drift,
):
    source = controller(**{"format_data": certificate_source_data, **drift})
    original = (source.custom_format, source.html)
    with pytest.raises(print_layouts.LayoutWriteUncertain):
        with preview.without_sample_preview(fake_frappe(controller), NAME, protect_source=True):
            source.validate()
    assert (source.custom_format, source.html) == original
    assert source.events == []


def test_scoped_validate_rejects_unapproved_source_transition(preview, controller, certificate_source_data):
    source = controller(format_data=certificate_source_data)
    with pytest.raises(print_layouts.LayoutWriteUncertain):
        with preview.without_sample_preview(fake_frappe(controller), NAME):
            source.validate()
    assert (source.custom_format, source.html) == (0, None)

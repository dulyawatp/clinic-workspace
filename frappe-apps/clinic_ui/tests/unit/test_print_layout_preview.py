import json
from contextvars import copy_context
from importlib import import_module
from types import SimpleNamespace

import pytest

from clinic_ui import hooks
from clinic_ui.core.certificate_fields import CERTIFICATE_FIELDS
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
            "doctype": "Print Format",
            "name": NAME,
            "print_format_for": "DocType",
            "doc_type": "Clinical Note",
            "standard": "No",
            "disabled": 1,
            "print_format_builder_beta": 1,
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


@pytest.mark.parametrize("fields", [
    {"name": "Clinic Layout - Other"},
    {"doctype": "Other"},
    {"print_format_for": "Report"},
    {"doc_type": "Other"},
    {"standard": "Yes"},
    {"disabled": 0},
    {"print_format_builder_beta": 0},
])
def test_other_documents_delegate_inside_scope(preview, controller, fields):
    other = controller(**fields)
    with preview.without_sample_preview(fake_frappe(controller), NAME):
        assert other.on_update() == "native"
        controller().on_update()
    assert other.events == ["export", "enqueue"]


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

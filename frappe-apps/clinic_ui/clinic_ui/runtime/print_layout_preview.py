"""Skip native sample previews only during Clinic UI layout create/apply."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from clinic_ui.runtime.print_layouts import LayoutUnavailable, LayoutWriteUncertain, _check_name


@dataclass
class _Suppression:
    name: str
    occurred: bool = False
    active: bool = True


_scope = ContextVar("clinic_ui_print_layout_preview", default=None)


class PrintFormatPreviewMixin:
    def enqueue_preview_generation(self):
        scope = _scope.get()
        if (
            scope is not None
            and scope.active
            and self.name == scope.name
            and self.doctype == "Print Format"
            and self.print_format_for == "DocType"
            and self.doc_type == "Clinical Note"
            and self.standard == "No"
            and self.disabled == 1
            and self.print_format_builder_beta == 1
        ):
            scope.occurred = True
            return
        return super().enqueue_preview_generation()


def sample_preview_suppression_available(frappe):
    try:
        controller = frappe.get_module("frappe.model.document").get_controller("Print Format")
        return (
            issubclass(controller, PrintFormatPreviewMixin)
            and controller.enqueue_preview_generation is PrintFormatPreviewMixin.enqueue_preview_generation
            and callable(getattr(super(PrintFormatPreviewMixin, controller), "enqueue_preview_generation", None))
        )
    except Exception:
        return False


@contextmanager
def without_sample_preview(frappe, name):
    _check_name(name)
    if not sample_preview_suppression_available(frappe):
        raise LayoutUnavailable

    scope = _Suppression(name)
    token = _scope.set(scope)
    try:
        yield
        if not scope.occurred:
            raise LayoutWriteUncertain
    finally:
        scope.active = False  # Invalidate copies of the context, too.
        _scope.reset(token)

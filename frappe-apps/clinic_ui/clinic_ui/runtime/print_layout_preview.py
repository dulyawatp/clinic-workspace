"""Skip native sample previews only during Clinic UI layout edits and publication."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from clinic_ui.core.certificate_publication import INERT_HTML, layout_has_certificate_fields, parse_snapshot
from clinic_ui.core.print_layout import parse_print_layout
from clinic_ui.runtime.certificate_publication import check_name as check_publication_name
from clinic_ui.runtime.print_layouts import _NATIVE, LayoutUnavailable, LayoutWriteUncertain, _check_name


@dataclass
class _Suppression:
    name: str
    publication: bool = False
    protect_source: bool = False
    occurred: bool = False
    active: bool = True


_scope = ContextVar("clinic_ui_print_layout_preview", default=None)


def _value(doc, field):
    getter = getattr(doc, "get", None)
    if callable(getter):
        return getter(field)
    return getattr(doc, field, None)


def _target_scope(doc):
    scope = _scope.get()
    if scope is not None and scope.active and _value(doc, "name") == scope.name:
        return scope
    return None


def _check_source(doc, *, protect=False):
    if _value(doc, "doctype") != "Print Format":
        raise LayoutWriteUncertain
    for field, expected in _NATIVE.items():
        if field not in ("custom_format", "html"):
            if _value(doc, field) not in ((None, "") if expected is None else (expected,)):
                raise LayoutWriteUncertain
    try:
        layout = parse_print_layout(_value(doc, "format_data"))
    except ValueError:
        raise LayoutWriteUncertain from None
    custom_format, html = _value(doc, "custom_format"), _value(doc, "html")
    if custom_format == 1 and html == INERT_HTML:
        return
    if custom_format != 0 or html not in (None, ""):
        raise LayoutWriteUncertain
    if layout_has_certificate_fields(layout):
        if not protect:
            raise LayoutWriteUncertain
        doc.custom_format = 1
        doc.html = INERT_HTML


def _publication_document(doc):
    if (
        getattr(doc, "doctype", None) != "Print Format"
        or getattr(doc, "print_format_for", None) != "DocType"
        or getattr(doc, "doc_type", None) != "Clinical Note"
        or getattr(doc, "standard", None) != "No"
        or getattr(doc, "custom_format", None) != 1
        or getattr(doc, "print_format_type", None) != "Jinja"
        or getattr(doc, "pdf_generator", None) != "chrome"
        or getattr(doc, "disabled", None) not in (0, 1)
        or getattr(doc, "raw_printing", None) != 0
        or getattr(doc, "print_format_builder", None) != 0
        or getattr(doc, "print_format_builder_beta", None) != 0
        or getattr(doc, "raw_commands", None) not in (None, "")
        or getattr(doc, "format_data", None) not in (None, "")
        or getattr(doc, "classic_format_data", None) not in (None, "")
        or getattr(doc, "draft_data", None) not in (None, "")
        or getattr(doc, "report", None) not in (None, "")
        or getattr(doc, "css", None) not in (None, "")
    ):
        return False
    try:
        parse_snapshot(getattr(doc, "html", None))
    except ValueError:
        return False
    return True


class PrintFormatPreviewMixin:
    def validate(self):
        scope = _target_scope(self)
        if scope is not None and not scope.publication:
            _check_source(self, protect=scope.protect_source)
        validate = getattr(super(), "validate", None)
        if callable(validate):
            validate()

    def enqueue_preview_generation(self):
        scope = _target_scope(self)
        if scope is None:
            return super().enqueue_preview_generation()
        if scope.publication:
            if not _publication_document(self):
                raise LayoutWriteUncertain
        else:
            _check_source(self)
        scope.occurred = True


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


def publication_preview_suppression_available(frappe):
    return sample_preview_suppression_available(frappe)


@contextmanager
def without_sample_preview(frappe, name, *, protect_source=False):
    _check_name(name)
    if not sample_preview_suppression_available(frappe):
        raise LayoutUnavailable

    scope = _Suppression(name, protect_source=protect_source)
    token = _scope.set(scope)
    try:
        yield
        if not scope.occurred:
            raise LayoutWriteUncertain
    finally:
        scope.active = False  # Invalidate copies of the context, too.
        _scope.reset(token)


@contextmanager
def without_publication_preview(frappe, name):
    check_publication_name(name)
    if not publication_preview_suppression_available(frappe):
        raise LayoutUnavailable

    scope = _Suppression(name, publication=True)
    token = _scope.set(scope)
    try:
        yield
        if not scope.occurred:
            raise LayoutWriteUncertain
    finally:
        scope.active = False  # Invalidate copies of the context, too.
        _scope.reset(token)

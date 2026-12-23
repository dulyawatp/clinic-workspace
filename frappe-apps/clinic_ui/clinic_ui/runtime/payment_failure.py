"""Fixed, request-free diagnostics for uncertain visit payments."""

from clinic_ui.core.patient_write import WriteUncertain


def _category(exc):
    # Match exact types without touching the exception or its class name.
    kind = type(exc)
    if kind is WriteUncertain:
        return "write_uncertain"
    if kind is TimeoutError:
        return "timeout"
    if kind is ConnectionError:
        return "connection"
    return "unknown"


class NativePaymentUncertain(WriteUncertain):
    """Carry safe diagnostics across the native write's exception boundary."""

    def __init__(self, stage, exc):
        super().__init__()
        self.stage = stage
        self.category = _category(exc)


def log_uncertain(gateway, stage, exc):
    try:
        if stage == "insert" and type(exc) is NativePaymentUncertain:
            stage, category = exc.stage, exc.category
        else:
            category = _category(exc)
        gateway.frappe.logger(
            "clinic_ui_payment", with_more_info=False, allow_site=False,
        ).error("stage=%s category=%s", stage, category)
    except Exception:
        pass

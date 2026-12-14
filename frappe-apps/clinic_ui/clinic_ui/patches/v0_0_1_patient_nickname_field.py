"""Add the optional nickname field to Patient when metadata is unambiguous."""


def execute():
    from clinic_ui.runtime.frappe_gateway import _install_patient_nickname_field

    _install_patient_nickname_field()

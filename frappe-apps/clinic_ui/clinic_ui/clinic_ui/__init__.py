"""Frappe module package for the ``Clinic UI`` module declared in modules.txt.

Frappe reads ``modules.txt``, scrubs each line (``Clinic UI`` -> ``clinic_ui``)
and then imports ``<app>.<module>`` — for example in
``frappe.model.sync.sync_for``, which does::

    folder = os.path.dirname(frappe.get_module(app_name + "." + module_name).__file__)

That import needs this package to exist as a real package (``__init__.py``), not
a namespace package whose ``__file__`` is ``None``. Without it, install and
migrate fail before any of this app's code runs.

This package is the module anchor and contains the private Cashier billing
handoff DocType. Feature code also lives in
``clinic_ui.core``, ``clinic_ui.endpoints``, ``clinic_ui.api``, ``clinic_ui.runtime``
and ``clinic_ui.www``.
"""

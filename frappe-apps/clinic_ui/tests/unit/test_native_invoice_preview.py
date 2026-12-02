import unittest
from types import SimpleNamespace

from clinic_ui.runtime.frappe_gateway import Gateway


class Invoice:
    def __init__(self, denied=None, drift=None):
        self.events = []
        self.denied = denied
        self.drift = drift
        self.checked_companies = []
        self.values = {"doctype": "Sales Invoice", "docstatus": 0}
        self.meta = SimpleNamespace(fields=[
            SimpleNamespace(fieldname="company", fieldtype="Link", options="Company"),
            SimpleNamespace(fieldname="customer", fieldtype="Link", options="Customer"),
            SimpleNamespace(fieldname="discount_amount", fieldtype="Currency", options=None),
            SimpleNamespace(fieldname="additional_discount_percentage", fieldtype="Percent", options=None),
            SimpleNamespace(fieldname="grand_total", fieldtype="Currency", options=None),
            SimpleNamespace(fieldname="items", fieldtype="Table", options="Sales Invoice Item"),
        ])

    def check_permission(self, action):
        self.events.append(action)
        self.checked_companies.append(self.values.get("company"))
        if action == self.denied:
            raise PermissionError(action)
        if self.drift == "create" and action == "create" and "company" in self.values:
            self.values["company"] = "Other Company"

    def __getattr__(self, name):
        if name == "company":
            return self.values.get("company")
        raise AttributeError(name)

    def set(self, key, value):
        self.values[key] = value

    def validate_higher_perm_levels(self):
        self.events.append("validate_fields")
        if self.drift == "validate":
            self.values["company"] = "Other Company"

    def set_missing_values(self):
        self.events.append("missing")
        if self.drift == "missing":
            self.values["company"] = "Default Company"

    def calculate_taxes_and_totals(self):
        self.events.append("calculate")
        if self.drift == "calculate":
            self.values["company"] = "Default Company"
        self.values["grand_total"] = 105

    def apply_fieldlevel_read_permissions(self):
        self.events.append("mask")
        self.values.pop("customer", None)

    def as_dict(self):
        return self.values.copy()


class Frappe:
    def __init__(self, denied=None, drift=None):
        self.invoice = Invoice(denied, drift)

    def new_doc(self, doctype):
        assert doctype == "Sales Invoice"
        return self.invoice

    def get_meta(self, doctype):
        assert doctype == "Sales Invoice Item"
        return SimpleNamespace(fields=[
            SimpleNamespace(fieldname="item_code", fieldtype="Link", options="Item"),
            SimpleNamespace(fieldname="qty", fieldtype="Float", options=None),
        ])


class NativeInvoicePreviewTests(unittest.TestCase):
    def test_preview_is_new_masked_native_invoice(self):
        frappe = Frappe()
        result = Gateway(frappe).preview_native_invoice({
            "doctype": "Sales Invoice", "name": "existing", "docstatus": 1,
            "flags": {"ignore_permissions": 1}, "company": "CO-1", "customer": "C-1",
            "additional_discount_percentage": 5,
            "items": [{"doctype": "User", "name": "row", "item_code": "I-1",
                       "qty": 2, "flags": {"ignore_permissions": 1}}],
        })
        self.assertEqual(result["items"], [{"item_code": "I-1", "qty": 2}])
        self.assertEqual(result["grand_total"], 105)
        self.assertEqual(result["docstatus"], 0)
        self.assertNotIn("name", result)
        self.assertNotIn("customer", result)
        self.assertEqual(result["additional_discount_percentage"], 5)
        self.assertEqual(result["company"], "CO-1")
        self.assertEqual(frappe.invoice.events,
                         ["create", "create", "validate_fields", "read", "missing", "calculate", "read", "mask"])
        # The first check is doctype-level (no document yet); later checks are bound to the company.
        self.assertEqual(frappe.invoice.checked_companies, [None, "CO-1", "CO-1", "CO-1"])

    def test_fixed_discount_survives_native_preview_fields(self):
        result = Gateway(Frappe()).preview_native_invoice(
            {"company": "CO-1", "customer": "C-1", "discount_amount": 10})
        self.assertEqual(result["discount_amount"], 10)
        self.assertNotIn("customer", result)

    def test_create_or_read_denial_stops_calculation(self):
        for denied in ("create", "read"):
            frappe = Frappe(denied)
            with self.subTest(denied=denied), self.assertRaises(PermissionError):
                Gateway(frappe).preview_native_invoice({"company": "CO-1", "customer": "C-1"})
            self.assertNotIn("calculate", frappe.invoice.events)

    def test_rejects_non_invoice_and_malformed_children(self):
        for data in ({"doctype": "User", "company": "CO-1"},
                     {"company": "CO-1", "items": [{"qty": {"x": 1}}]},
                     {"company": "CO-1", "items": {"doctype": "User"}}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                Gateway(Frappe()).preview_native_invoice(data)

    def test_missing_blank_or_non_string_company_is_rejected_before_native_work(self):
        for company in (None, "", "   ", 7, ["CO-1"], {"name": "CO-1"}):
            frappe = Frappe()
            with self.subTest(company=company), self.assertRaises(ValueError):
                Gateway(frappe).preview_native_invoice({"company": company, "customer": "C-1"})
            self.assertEqual(frappe.invoice.events, [])
        frappe = Frappe()
        with self.assertRaises(ValueError):
            Gateway(frappe).preview_native_invoice({"customer": "C-1"})
        self.assertEqual(frappe.invoice.events, [])

    def test_company_drift_before_defaults_and_calculation_is_rejected(self):
        for drift in ("create", "validate"):
            frappe = Frappe(drift=drift)
            with self.subTest(drift=drift), self.assertRaises(ValueError):
                Gateway(frappe).preview_native_invoice({"company": "CO-1", "customer": "C-1"})
            self.assertNotIn("missing", frappe.invoice.events)
            self.assertNotIn("calculate", frappe.invoice.events)

    def test_company_drift_from_defaults_is_rejected(self):
        frappe = Frappe(drift="missing")
        with self.assertRaises(ValueError):
            Gateway(frappe).preview_native_invoice({"company": "CO-1", "customer": "C-1"})
        self.assertNotIn("calculate", frappe.invoice.events)

        frappe = Frappe(drift="calculate")
        with self.assertRaises(ValueError):
            Gateway(frappe).preview_native_invoice({"company": "CO-1", "customer": "C-1"})
        self.assertIn("calculate", frappe.invoice.events)


if __name__ == "__main__":
    unittest.main()

import base64
import re
import unittest
from html import unescape

try:
    from jinja2.sandbox import SandboxedEnvironment
except ImportError:
    SandboxedEnvironment = None

from clinic_ui.core.certificate_format import (
    format_name,
    parse_format,
    render_format,
    validate_config,
)


CONFIG = {
    "title": "Visit {2026}",
    "language": "en",
    "kind": "visit",
    "clinicName": "Clinic A & B",
    "heading": "Medical Certificate",
    "statement": "Examined in person.\nTemperature < 38 °C.",
}

DOC = {
    "doctype": "Clinical Note",
    "clinical_note_type": "Medical Certificate",
    "reference_doc": "Patient Encounter",
    "note": "DO NOT PRINT NOTE",
    "patientName": "DO NOT PRINT DOC PATIENT",
}


class CertificateFormatTest(unittest.TestCase):
    def test_validation_returns_exact_trimmed_config(self):
        raw = dict(CONFIG, title="  Visit {2026} ", language=" en ", kind=" visit\n")
        self.assertEqual(validate_config(raw), CONFIG)
        self.assertEqual(raw["title"], "  Visit {2026} ")
        self.assertEqual(format_name(raw), "Clinic MC - Visit {2026}")

    def test_validation_rejects_non_schema_values(self):
        missing = dict(CONFIG)
        del missing["heading"]
        for raw in (None, [], missing, dict(CONFIG, extra="ignored")):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate_config(raw)
        for key, invalid in (
            ("title", 42),
            ("title", " "),
            ("title", "X" * 91),
            ("title", "two\nlines"),
            ("language", "TH"),
            ("kind", "other"),
            ("clinicName", "X" * 141),
            ("heading", "X" * 141),
            ("heading", "<b>Rich text</b>"),
            ("statement", "{{ expression }}"),
            ("statement", "X" * 1001),
            ("statement", "a\x00b"),
        ):
            with self.subTest(key=key, invalid=invalid), self.assertRaises(ValueError):
                validate_config(dict(CONFIG, **{key: invalid}))

    def test_parse_round_trips_exact_templates_and_rejects_edits(self):
        for language in ("th", "en"):
            for kind in ("visit", "leave", "health", "custom"):
                config = dict(CONFIG, language=language, kind=kind, heading="ใบรับรอง")
                html = render_format(config)
                self.assertEqual(parse_format(html), config)
                for changed in (
                    html + " ",
                    html.replace("ใบรับรอง", "changed"),
                    html.replace("format:v1", "format:v2", 1),
                    "",
                ):
                    with self.subTest(language=language, kind=kind), self.assertRaises(ValueError):
                        parse_format(changed)

    def test_parse_rejects_unreadable_config_with_value_error(self):
        payload = base64.urlsafe_b64encode(b"[" * 3000 + b"]" * 3000).decode("ascii")
        with self.assertRaises(ValueError):
            parse_format("{# clinic-certificate-format:v1 " + payload + " #}\n")


@unittest.skipIf(SandboxedEnvironment is None, "Jinja not installed")
class CertificateTemplateTest(unittest.TestCase):
    def render(self, config=CONFIG, doc=DOC):
        return SandboxedEnvironment(autoescape=False).from_string(
            render_format(config)
        ).render(doc=doc)

    def test_untrusted_or_wrong_document_renders_only_neutral_placeholder(self):
        trusted = dict(DOC, flags={"clinic_certificate_render": {"number": "MC-1"}})
        placeholder = self.render(doc=DOC).strip()
        self.assertIn("unavailable", placeholder.lower())
        self.assertNotIn("Clinic A", placeholder)
        self.assertNotIn("Medical Certificate", placeholder)
        self.assertNotIn("Examined in person", placeholder)
        for doc in (
            None,
            dict(DOC, clinic_certificate_render={"number": "MC-1"}),
            dict(DOC, flags={"clinic_certificate_render": True}),
            dict(trusted, doctype="Other"),
            dict(trusted, clinical_note_type="Other"),
            dict(trusted, reference_doc="Other"),
        ):
            with self.subTest(doc=doc):
                self.assertEqual(self.render(doc=doc).strip(), placeholder)
        self.assertEqual(
            self.render(dict(CONFIG, language="th", heading="Secret"), DOC).strip(),
            placeholder,
        )

    def test_trusted_render_escapes_values_and_ignores_other_fields(self):
        values = {
            "number": "MC-1",
            "patientName": "<img src=x>",
            "doctorName": "Doctor A & B",
            "license": "LIC-1",
            "visitDate": "2026-12-21",
            "issuedDate": "2026-12-22",
            "opinion": "Rest {{ literal }}",
            "leaveFrom": "2026-12-23",
            "leaveTo": "2026-12-24",
            "unexpected": "DO NOT PRINT EXTRA",
        }
        doc = dict(DOC, flags={"clinic_certificate_render": values})
        result = self.render(doc=doc)
        self.assertIn("Clinic A &amp; B", result)
        self.assertIn("Temperature &lt; 38", result)
        self.assertIn("Medical Certificate", result)
        self.assertIn("Signature", result)
        self.assertNotIn("<img", result)
        self.assertNotIn("DO NOT PRINT", result)
        for field in (
            "number", "patientName", "doctorName", "license", "visitDate", "issuedDate", "opinion"
        ):
            self.assertIn(values[field], unescape(result))
        for field in ("leaveFrom", "leaveTo"):
            self.assertNotIn(values[field], result)
            self.assertIn(values[field], self.render(dict(CONFIG, kind="leave"), doc))
        self.assertIn("แพทย์", self.render(dict(CONFIG, language="th"), doc))

    def test_non_string_flag_values_are_not_rendered(self):
        doc = dict(DOC, flags={"clinic_certificate_render": {"number": {"private": 42}}})
        self.assertNotIn("private", self.render(doc=doc))

    def test_fields_follow_preview_rows_before_statement_and_opinion(self):
        doc = dict(DOC, flags={"clinic_certificate_render": {
            "number": "NUM_VALUE",
            "issuedDate": "ISSUED_VALUE",
            "patientName": "PATIENT_VALUE",
            "doctorName": "DOCTOR_VALUE",
            "license": "LICENSE_VALUE",
            "visitDate": "VISIT_VALUE",
            "opinion": "OPINION_VALUE",
        }})
        result = self.render(doc=doc)
        table = re.search(r"<table\b[^>]*>(.*?)</table>", result, re.S)
        self.assertIsNotNone(table)
        rows = re.findall(r"<tr>(.*?)</tr>", table[1], re.S)
        self.assertEqual(
            [re.findall(r"\b\w+_VALUE\b", row) for row in rows],
            [
                ["NUM_VALUE", "ISSUED_VALUE"],
                ["PATIENT_VALUE", "DOCTOR_VALUE"],
                ["LICENSE_VALUE", "VISIT_VALUE"],
            ],
        )
        for row in rows:
            self.assertEqual(len(re.findall(r"<td>", row)), 2)
        self.assertLess(result.index("Medical Certificate"), table.start())
        self.assertLess(table.end(), result.index("Examined in person."))
        self.assertLess(result.index("Examined in person."), result.index("OPINION_VALUE"))
        self.assertLess(result.index("OPINION_VALUE"), result.index("Signature"))
        self.assertNotIn("specimen", result.lower())

    def test_leave_dates_form_one_range_after_opinion(self):
        doc = dict(DOC, flags={"clinic_certificate_render": {
            "opinion": "OPINION_VALUE",
            "leaveFrom": "2026-12-23",
            "leaveTo": "2026-12-24",
        }})
        result = self.render(dict(CONFIG, kind="leave"), doc)
        date_range = "2026-12-23 – 2026-12-24"
        self.assertLess(result.index("OPINION_VALUE"), result.index(date_range))
        self.assertLess(result.index(date_range), result.index("Signature"))
        self.assertNotIn(date_range, self.render(doc=doc))

    def test_static_braces_are_encoded_before_template_render(self):
        doc = dict(DOC, flags={"clinic_certificate_render": {"number": "MC-1"}})
        config = dict(CONFIG, heading="Medical {Certificate}")
        self.assertNotIn("Medical {Certificate}", render_format(config))
        self.assertIn("Medical {Certificate}", unescape(self.render(config, doc)))

    def test_font_is_emitted_only_for_trusted_view_with_server_font(self):
        trusted = {"clinic_certificate_render": {"number": "MC-1"}}
        self.assertNotIn("@font-face", self.render(doc=dict(DOC, flags=trusted)))
        self.assertNotIn("data:font", render_format(CONFIG).splitlines()[0])

        font = "AAEAAA+/AA=="
        font_flag = {"clinic_certificate_font_base64": font}
        self.assertNotIn("data:font", self.render(doc=dict(DOC, flags=font_flag)))
        result = self.render(doc=dict(DOC, flags=trusted | font_flag))
        self.assertIn("@font-face", result)
        self.assertIn("font-family: Sarabun, sans-serif", result)
        self.assertIn(f"url(data:font/ttf;base64,{font}) format('truetype')", result)

    def test_non_base64_font_flag_is_not_emitted(self):
        doc = dict(
            DOC,
            flags={
                "clinic_certificate_render": {"number": "MC-1"},
                "clinic_certificate_font_base64": "AAEAAA\n",
            },
        )
        self.assertNotIn("@font-face", self.render(doc=doc))

"""Provision the native File folder used by private appointment reports."""

from clinic_ui.endpoints.lab_reports import FOLDER


def ensure_lab_report_folder():
    import frappe
    from frappe.core.api.file import create_new_folder

    parent, label = FOLDER.rsplit("/", 1)
    fields = ["name", "folder", "file_name", "is_folder"]
    roots = frappe.get_list(
        "File", filters={"name": parent}, fields=[*fields, "is_home_folder"], limit_page_length=1
    )
    if not roots or (
        roots[0].name != parent
        or roots[0].file_name != parent
        or roots[0].folder not in (None, "")
        or roots[0].is_folder != 1
        or roots[0].is_home_folder != 1
    ):
        raise RuntimeError(f"Cannot provision {FOLDER}: invalid or missing {parent} root folder")

    def canonical_exists():
        rows = frappe.get_list(
            "File", filters={"name": FOLDER}, fields=fields, limit_page_length=1
        )
        if rows and (rows[0].name, rows[0].folder, rows[0].file_name, rows[0].is_folder) != (
            FOLDER, parent, label, 1
        ):
            raise RuntimeError(f"Cannot provision {FOLDER}: conflicting canonical File")
        if frappe.get_list(
            "File",
            filters={"folder": parent, "file_name": label, "name": ["!=", FOLDER]},
            fields=["name"],
            limit_page_length=1,
        ):
            raise RuntimeError(f"Cannot provision {FOLDER}: conflicting sibling File")
        return bool(rows)

    if not canonical_exists():
        create_new_folder(label, parent)
        if not canonical_exists():
            raise RuntimeError(f"Cannot provision {FOLDER}: native creation did not persist folder")

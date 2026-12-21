import copy
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_provision_pharmacy_payment_selector import FakeFrappe


SCRIPT = Path(__file__).with_name("provision_pharmacy_payment_selector.py")
ROLE = "Clinic Pharmacy Pick List Link"
PICK_LIST = "Pick List"
ITEM = "Pick List Item"
LINK = {
    "fieldname": "custom_medication_request", "fieldtype": "Link", "options": "Medication Request",
    "permlevel": 2, "reqd": 0, "no_copy": 1, "print_hide": 1, "report_hide": 1,
    "default": None, "fetch_from": "", "hidden": 0, "read_only": 0,
}
UNUSABLE_LINK_METADATA = [
    ("default", "MR-0001"), ("default", 0), ("fetch_from", "item_code.medication_request"),
    ("fetch_from", False), ("hidden", 1), ("hidden", False), ("read_only", 1), ("read_only", "0"),
]
LOCATION = {"fieldname": "locations", "fieldtype": "Table", "options": ITEM, "permlevel": 0}
POSTING = dict.fromkeys(
    ("amend", "cancel", "create", "delete", "email", "export", "print", "read",
     "report", "share", "submit", "write"), 1,
)
NATIVE = [
    {"parent": PICK_LIST, "role": role, "permlevel": 0, "if_owner": 0, **POSTING}
    for role in ("Stock Manager", "Stock User", "Manufacturing Manager", "Manufacturing User")
]


class PickListFrappe(FakeFrappe):
    def __init__(self):
        super().__init__()
        self.rows["DocPerm"].extend(copy.deepcopy(NATIVE))
        self.committed = copy.deepcopy(self.rows)
        self.meta[PICK_LIST] = SimpleNamespace(fields=[LOCATION.copy()])
        self.meta[ITEM] = SimpleNamespace(fields=[LINK.copy()], istable=1)
        self.install_hook = lambda: None
        self.inspect_effective = lambda rows: None
        self.allow_create = True
        self.deny_role = None

    def get_attr(self, path):
        if path == "frappe.model.meta.Meta":
            effective = super().get_attr(path)

            def meta(doctype):
                result = effective(doctype)
                result.fields = self.meta[doctype].fields
                result.istable = getattr(self.meta[doctype], "istable", 0)
                if doctype == PICK_LIST:
                    self.inspect_effective(result.permissions)
                return result

            return meta
        if path == "frappe.core.doctype.doctype.doctype.validate_permissions":
            return lambda meta: self.install_hook()
        return super().get_attr(path)

    def get_rights(self, doctype):
        assert doctype == PICK_LIST
        return (*POSTING, "select", "audit")

    def get_doc(self, row):
        if row["doctype"] == "Custom DocPerm" and row["role"] == self.deny_role:
            def insert():
                raise PermissionError("Individual Custom DocPerm insert denied")

            return SimpleNamespace(insert=insert)
        return super().get_doc(row)

    def has_permission(self, doctype, right):
        assert (doctype, right) == ("Custom DocPerm", "create")
        return self.allow_create


@pytest.fixture
def reconcile():
    namespace = {}
    exec(compile(SCRIPT.read_text(), SCRIPT, "exec"), namespace)
    return namespace.get("reconcile_pick_list_link")


def test_checked_pick_list_installer_is_available(reconcile):
    assert callable(reconcile)


def test_first_install_copies_four_native_rows_and_only_adds_two_grants(reconcile):
    site = PickListFrappe()
    before = copy.deepcopy(site.rows)
    assert reconcile(site) == {"status": "pending"}
    assert site.rows == before
    assert not site.after_commit and not site.after_rollback
    assert reconcile(site, apply=True) == {"status": "ready"}
    assert site.committed == before
    assert site.rows["DocPerm"] == before["DocPerm"]
    assert site.rows["Has Role"] == before["Has Role"]
    assert site.rows["Role"] == [
        {"name": ROLE, "role_name": ROLE, "desk_access": 0, "disabled": 0, "is_custom": 1,
         "two_factor_auth": 0, "home_page": None, "restrict_to_domain": None},
    ]
    rows = [{key: value for key, value in row.items() if value or key in {"permlevel", "if_owner"}}
            for row in site.rows["Custom DocPerm"]]
    assert Counter(tuple(sorted(row.items())) for row in rows) == Counter(
        tuple(sorted(row.items())) for row in [
            *NATIVE,
            {"parent": PICK_LIST, "role": ROLE, "permlevel": 0, "if_owner": 1, "read": 1},
            {"parent": PICK_LIST, "role": ROLE, "permlevel": 2, "if_owner": 0, "read": 1, "write": 1},
        ]
    )
    site.commit()
    assert site.clears == [PICK_LIST]
    site.rows["Has Role"].append({"role": ROLE, "parenttype": "User", "parentfield": "roles"})
    before = copy.deepcopy(site.rows)
    assert reconcile(site, apply=True) == {"status": "ready"}
    assert site.rows == before


def test_existing_exact_overlay_is_not_rewritten(reconcile):
    site = PickListFrappe()
    site.rows["Custom DocPerm"] = copy.deepcopy(NATIVE)
    site.deny_role = "Stock Manager"
    assert reconcile(site, apply=True) == {"status": "ready"}
    assert [row for row in site.rows["Custom DocPerm"] if row["role"] != ROLE] == NATIVE


@pytest.mark.parametrize("field,value", [
    ("fieldtype", "Data"), ("options", "Patient"), ("permlevel", 1), ("permlevel", 2.0),
    ("reqd", 1), ("reqd", False), ("mandatory_depends_on", "eval:doc.name"),
    ("no_copy", 0), ("print_hide", 0), ("report_hide", "1"),
])
def test_refuses_target_field_metadata_drift(reconcile, field, value):
    site = PickListFrappe()
    site.meta[ITEM].fields[0][field] = value
    with pytest.raises(ValueError):
        reconcile(site, apply=True)
    assert site.rows == site.committed


@pytest.mark.parametrize("field,value", UNUSABLE_LINK_METADATA)
@pytest.mark.parametrize("installed", [False, True])
def test_refuses_autofill_and_unusable_links_without_writes(reconcile, field, value, installed):
    site = PickListFrappe()
    if installed:
        assert reconcile(site, apply=True) == {"status": "ready"}
        site.commit()
    site.meta[ITEM].fields[0][field] = value
    for apply in (False, True):
        with pytest.raises(ValueError, match="medication request link differs"):
            reconcile(site, apply=apply)
    assert site.rows == site.committed
    assert not site.after_commit and not site.after_rollback


def test_accepts_alternate_native_empty_autofill_settings(reconcile):
    site = PickListFrappe()
    site.meta[ITEM].fields[0].update(default="", fetch_from=None)
    assert reconcile(site) == {"status": "pending"}
    assert reconcile(site, apply=True) == {"status": "ready"}


@pytest.mark.parametrize("mutate", [
    lambda meta: meta[PICK_LIST].fields.clear(),
    lambda meta: meta[PICK_LIST].fields[0].update(fieldtype="Table MultiSelect"),
    lambda meta: meta[PICK_LIST].fields.append({**LOCATION, "fieldname": "other_locations"}),
    lambda meta: meta[PICK_LIST].fields.append({**LINK, "fieldname": "unexpected"}),
    lambda meta: setattr(meta[ITEM], "istable", 0),
    lambda meta: meta[ITEM].fields.clear(),
    lambda meta: meta[ITEM].fields.append({**LINK, "permlevel": 0}),
    lambda meta: meta[ITEM].fields.append({**LINK, "fieldname": "unexpected"}),
])
def test_refuses_table_and_level_surface_drift(reconcile, mutate):
    site = PickListFrappe()
    mutate(site.meta)
    with pytest.raises(ValueError):
        reconcile(site, apply=True)
    assert site.rows == site.committed


@pytest.mark.parametrize("mutate", [
    lambda site: site.rows["DocPerm"].pop(),
    lambda site: site.rows["DocPerm"][-1].update(export=0),
    lambda site: site.rows["DocPerm"][-1].update(read=2),
    lambda site: site.rows["Custom DocPerm"].extend(copy.deepcopy(NATIVE[:-1])),
    lambda site: site.rows["Role"].append({"name": ROLE}),
    lambda site: site.rows["Has Role"].append(
        {"role": ROLE, "parenttype": "User", "parentfield": "roles"}),
    lambda site: setattr(site, "inspect_effective", lambda rows: rows[0].update(read="1")),
])
def test_refuses_prior_acl_drift_without_writes(reconcile, mutate):
    site = PickListFrappe()
    mutate(site)
    before = copy.deepcopy(site.rows)
    for apply in (False, True):
        with pytest.raises(ValueError):
            reconcile(site, apply=apply)
    assert site.rows == before


@pytest.mark.parametrize("field,value", [
    ("if_owner", False), ("if_owner", 1), ("write", "1"), ("write", True), ("export", 1),
    ("audit", None), ("parent", ITEM),
])
def test_refuses_existing_grant_drift(reconcile, field, value):
    site = PickListFrappe()
    reconcile(site, apply=True)
    site.rows["Custom DocPerm"][-1][field] = value
    before = copy.deepcopy(site.rows)
    with pytest.raises(ValueError):
        reconcile(site, apply=True)
    assert site.rows == before


def test_refuses_apply_without_native_create_permission(reconcile):
    site = PickListFrappe()
    site.allow_create = False
    with pytest.raises(ValueError, match="Custom DocPerm Create"):
        reconcile(site, apply=True)
    assert site.rows == site.committed


@pytest.mark.parametrize("role", ["Manufacturing Manager", ROLE])
def test_insert_denial_rolls_back_role_and_rows(reconcile, role):
    site = PickListFrappe()
    site.deny_role = role
    with pytest.raises(PermissionError, match="Individual Custom DocPerm insert denied"):
        reconcile(site, apply=True)
    assert site.rows == site.committed
    assert site.clears == [PICK_LIST]


@pytest.mark.parametrize("drift", [
    lambda site: site.rows["Custom DocPerm"][0].update(export="1"),
    lambda site: setattr(site, "inspect_effective", lambda rows: rows[-1].update(write=True)),
    lambda site: site.meta[ITEM].fields[0].update(report_hide=0),
    lambda site: site.rows["Has Role"].append(
        {"role": ROLE, "parenttype": "User", "parentfield": "roles"}),
])
def test_post_install_drift_rolls_back_role_and_rows(reconcile, drift):
    site = PickListFrappe()
    site.install_hook = lambda: drift(site)
    with pytest.raises(ValueError):
        reconcile(site, apply=True)
    assert site.rows == site.committed
    assert site.clears == [PICK_LIST]
    assert not site.after_commit


@pytest.mark.parametrize("field,value", UNUSABLE_LINK_METADATA)
def test_post_install_autofill_or_unusable_link_drift_rolls_back(reconcile, field, value):
    site = PickListFrappe()
    site.install_hook = lambda: site.meta[ITEM].fields[0].update({field: value})
    with pytest.raises(ValueError, match="medication request link differs"):
        reconcile(site, apply=True)
    assert site.rows == site.committed
    assert site.clears == [PICK_LIST]
    assert not site.after_commit


def test_non_boolean_apply_is_rejected(reconcile):
    site = PickListFrappe()
    with pytest.raises(ValueError, match="apply must be a boolean"):
        reconcile(site, apply=1)
    assert site.rows == site.committed

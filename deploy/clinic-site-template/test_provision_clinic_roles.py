import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from clinic_ui.core.owner_clinic_role_assignment import release_catalog_definition


STOCK_ROLE = "System Manager"
SITE = "fresh-clinic.test"
ACCOUNTING = {
    "role": "Clinic Accounting Setup",
    "desk_access": 0,
    "permlevel": 0,
    "permissions": {
        "Company": {"read": True},
        "Account": {"read": True, "create": True},
        "Mode of Payment": {"read": True, "write": True},
        "Bank": {"read": True, "create": True},
        "Bank Account": {"read": True, "create": True, "write": True},
    },
}
PICK = "Clinic Pharmacy Pick List Link"
LEGACY = "Clinic Pharmacy Batch PO Reader"
PAYMENT = "Clinic Payment Settings Maintainer"
CASHIER = "Clinic Cashier"
BANK_SELECTOR = "Clinic Cashier Bank Selector"
HANDOFF = "Clinic UI Handoff Internal"
APP = {
    "Clinic Finance Reader": ("Clinic Financial Summary", ("read",)),
    "Clinic Finance Publisher": ("Clinic Financial Summary", ("read", "create")),
    HANDOFF: ("Clinic UI Cashier Billing Handoff", ("select",)),
}
WORKSPACES = {
    "REC": ["Healthcare Administrator"], "DOC": ["Physician"], "PHA": ["Stock Manager"],
    "CAS": ["Accounts User", "Clinic Cashier"],
    "MGR": ["Purchase User", "Clinic Owner Practitioner Editor"], "ADM": ["Item Manager"],
}
RIGHTS = {
    "select", "read", "write", "create", "delete", "submit", "cancel", "amend",
    "print", "email", "report", "import", "export", "share", "mask",
}


def perm(parent, role, *rights, level=0, owner=0):
    return {
        "parent": parent, "role": role, "permlevel": level, "if_owner": owner,
        **{right: int(right in rights) for right in RIGHTS},
    }


def grant_bits(frappe, doctype, role):
    return {
        (row["permlevel"], row["if_owner"], frozenset(right for right in RIGHTS if row[right]))
        for row in frappe.effective(doctype) if row["role"] == role
    }


class NativeDocument:
    """Frappe Meta returns Documents, not dictionary permission rows."""

    def __init__(self, row):
        self.row = row

    def get(self, key):
        return self.row.get(key)

    def as_dict(self, *, no_private_properties):
        return {"doctype": "DocPerm", **self.row}


class NativeSite:
    """DB boundary: whole-DocType overlays, fresh metadata and explicit transaction."""

    def __init__(self, manifest):
        self.local = SimpleNamespace(site=SITE)
        self.conf = {}
        self.permissions = SimpleNamespace(get_rights=lambda _: RIGHTS, get_all_perms=self.role_perms)
        self.db = SimpleNamespace(commit=self.commit, rollback=self.rollback, table_exists=lambda _: True)
        self.roles = {}
        self.stock = []
        self.overlay = []
        self.memberships = [{"parent": "existing-user", "role": "Clinic Payment Settings Maintainer",
                             "parenttype": "User", "parentfield": "roles"}]
        self.doctypes = {
            doctype for definition in manifest["owner_assignment_catalog"].values()
            for doctype in definition["permissions"]
        } | {
            "File", "UOM", "Company", "Bank", "Bank Account", "Delivery Note Item", "Pick List Item",
            "Purchase Request", "Purchase Receipt", *(doctype for doctype, _ in APP.values()),
        }
        for name in {role for roles in WORKSPACES.values() for role in roles} - {
            "Clinic Cashier", "Clinic Owner Practitioner Editor",
        } | {STOCK_ROLE, "Purchase Master Manager"}:
            self.add_role(name, desk=1, custom=0)
        for doctype in sorted(self.doctypes):
            self.stock.append(perm(doctype, STOCK_ROLE, "read", "mask"))
        for name, (doctype, rights) in APP.items():
            self.add_role(name, desk=1, custom=0)
            self.stock.append(perm(doctype, name, *rights))
        self.add_role(PAYMENT, desk=0, custom=1)
        for doctype, rights in (("Account", ("read", "create")), ("Mode of Payment", ("read", "write"))):
            self.overlay.extend(row for row in self.stock if row["parent"] == doctype)
            self.overlay.append(perm(doctype, PAYMENT, *rights))
        self.changes = []
        self.commits = 0
        self.rollbacks = 0
        self.cached_override = {}
        self.field_override = {}
        self.validate = lambda _: None
        self.clear_cache = lambda *, doctype: None
        self.committed = self.snapshot()

    def add_role(self, name, *, desk, custom):
        self.roles[name] = {
            "name": name, "role_name": name, "desk_access": desk, "is_custom": custom,
            "disabled": 0, "two_factor_auth": 0, "home_page": None, "restrict_to_domain": None,
        }

    def snapshot(self):
        return copy.deepcopy((self.roles, self.overlay, self.memberships, self.conf))

    def commit(self):
        self.commits += 1
        self.committed = self.snapshot()

    def rollback(self):
        self.rollbacks += 1
        self.roles, self.overlay, self.memberships, self.conf = copy.deepcopy(self.committed)

    def has_permission(self, doctype, ptype):
        return doctype in {"Role", "Custom DocPerm"} and ptype == "create"

    def effective(self, doctype):
        return [row for row in self.overlay if row["parent"] == doctype] or [
            row for row in self.stock if row["parent"] == doctype
        ]

    def role_perms(self, role):
        return [row for doctype in self.doctypes for row in self.effective(doctype) if row["role"] == role]

    def get_all(self, doctype, *, filters=None, fields=None):
        data = {
            "Role": self.roles.values(),
            "DocPerm": self.stock,
            "Custom DocPerm": self.overlay,
            "Has Role": self.memberships,
            "DocType": [{"name": name} for name in self.doctypes],
            "DocField": [],
            "Custom Field": [],
        }[doctype]
        return [dict(row) if fields == ["*"] else {key: row.get(key) for key in fields}
                for row in data if all(row.get(k) == v for k, v in (filters or {}).items())]

    def get_meta(self, doctype, *, cached=True):
        if doctype in {"DocPerm", "Custom DocPerm"}:
            return SimpleNamespace(fields=[
                {"fieldname": flag, "fieldtype": "Check"} for flag in RIGHTS | {"if_owner"}
            ])
        parent_tables = {"Delivery Note": ("items", "Delivery Note Item"), "Pick List": ("locations", "Pick List Item")}
        fields = []
        if doctype in parent_tables:
            fieldname, options = parent_tables[doctype]
            fields.append({"fieldname": fieldname, "fieldtype": "Table", "options": options})
        if doctype in {"Delivery Note Item", "Pick List Item"}:
            fields.append({
                "fieldname": "custom_medication_request", "fieldtype": "Link", "options": "Medication Request",
                "permlevel": 2, "reqd": 0, "no_copy": 1, "print_hide": 1, "report_hide": 1,
                "hidden": 0, "read_only": 0,
            })
        return SimpleNamespace(
            istable=int(doctype in {"Delivery Note Item", "Pick List Item"}),
            fields=self.field_override.get(doctype, fields),
            permissions=[
                NativeDocument(dict(row)) for row in (
                    self.cached_override.get(doctype, self.effective(doctype)) if cached else self.effective(doctype)
                )
            ],
        )

    def get_attr(self, dotted):
        return {
            "frappe.model.meta.Meta": lambda name: self.get_meta(name, cached=False),
            "frappe.core.doctype.doctype.doctype.validate_permissions": self.validate,
        }[dotted]

    def get_doc(self, document):
        def insert():
            target = document["doctype"]
            row = {k: v for k, v in document.items() if k != "doctype"}
            if target == "Role":
                self.add_role(row["role_name"], desk=row["desk_access"], custom=row["is_custom"])
            elif target == "Custom DocPerm":
                # Native defaults must not manufacture Read or Export.
                self.overlay.append({"read": 1, "export": 1, **row})
            else:
                raise AssertionError(f"Unexpected write: {target}")
            self.changes.append(document)
        return SimpleNamespace(insert=insert)


@pytest.fixture
def manifest():
    manifest = json.loads(Path(__file__).with_name("manifest.json").read_text())
    manifest["owner_assignment_catalog"]["ACCOUNTING_SETUP"] = copy.deepcopy(ACCOUNTING)
    return manifest


@pytest.fixture
def site(manifest):
    return NativeSite(manifest)


def run(site, manifest, *, apply=False):
    try:
        from provision_clinic_roles import reconcile
    except ModuleNotFoundError as exc:
        if exc.name == "provision_clinic_roles":
            pytest.fail("Cross-site clinic role reconciler does not exist")
        raise
    return reconcile(site, manifest, site=SITE, apply=apply)


def cashier_before_customer_read(site):
    site.add_role(CASHIER, desk=1, custom=1)
    for doctype in ("Company", "Sales Invoice"):
        site.overlay.extend(site.effective(doctype))
        site.overlay.append(perm(doctype, CASHIER, "read"))
    site.memberships.append({"parent": "existing-cashier", "role": CASHIER,
                             "parenttype": "User", "parentfield": "roles"})


@pytest.mark.parametrize("upgrade", [False, True], ids=["fresh-stock", "upgrade-overlay"])
def test_cashier_customer_read_plan_apply_noop(site, manifest, upgrade):
    selector = "Clinic Cashier Customer Selector"
    selector_row = perm("Customer", selector, "select")
    if upgrade:
        cashier_before_customer_read(site)
        site.add_role(selector, desk=0, custom=1)
        site.overlay.extend([selector_row, perm("Customer", "Accounts User", "read", owner=1)])
    stock = copy.deepcopy(site.stock)
    roles, overlays, memberships, config = site.snapshot()
    prior_customer = copy.deepcopy(site.effective("Customer"))
    customer_grant = {
        "doctype": "Customer", "role": CASHIER, "permlevel": 0,
        "if_owner": False, "rights": ["read"],
    }
    expected = [customer_grant]
    if not upgrade:
        expected = [{**customer_grant, "doctype": doctype}
                    for doctype in ("Company", "Customer", "Sales Invoice")]

    plan = run(site, manifest)
    assert plan["status"] == "pending"
    assert [grant for grant in plan["planned_grants"] if grant["role"] == CASHIER] == expected
    assert site.snapshot() == (roles, overlays, memberships, config)
    assert not site.changes and not site.commits

    report = run(site, manifest, apply=True)
    assert report["status"] == report["roles"][CASHIER] == "ready"
    assert [grant for grant in report["applied_grants"] if grant["role"] == CASHIER] == expected
    assert (CASHIER in report["applied_roles"]) is not upgrade
    if upgrade:
        assert site.roles[CASHIER] == roles[CASHIER]
    assert site.stock == stock and site.overlay[:len(overlays)] == overlays
    assert site.memberships == memberships and site.conf == config
    assert site.effective("Customer") == (
        prior_customer + [perm("Customer", CASHIER, "read")] + ([] if upgrade else [selector_row])
    )
    assert sorted(site.role_perms(CASHIER), key=lambda row: row["parent"]) == [
        perm(doctype, CASHIER, "read") for doctype in ("Company", "Customer", "Sales Invoice")
    ]
    assert grant_bits(site, "Customer", selector) == {(0, 0, frozenset({"select"}))}
    n = len(site.changes)
    for apply in (False, True):
        readback = run(site, manifest, apply=apply)
        assert readback["status"] == readback["roles"][CASHIER] == "ready"
        assert not readback["planned_grants"]
    assert site.commits == 1 and len(site.changes) == n


@pytest.mark.parametrize("drift", [
    "hidden-customer", "hidden-identical", "duplicate", "excess", "foreign-doctype",
    "modified", "missing", "role", "foreign-link",
])
def test_cashier_customer_read_blocks_noncanonical_upgrade(site, manifest, drift):
    cashier_before_customer_read(site)
    company = next(row for row in site.overlay if row["role"] == CASHIER)
    if drift == "hidden-customer":
        site.overlay.append(perm("Customer", STOCK_ROLE, "read"))
        site.stock.append(perm("Customer", CASHIER, "read"))
    elif drift == "hidden-identical":
        site.stock.append(dict(company))
    elif drift == "duplicate":
        site.overlay.append(dict(company))
    elif drift == "excess":
        site.overlay.append(perm("Customer", CASHIER, "read", "write"))
    elif drift == "foreign-doctype":
        site.stock.append(perm("Unmanaged DocType", CASHIER, "read"))
    elif drift == "modified":
        company["if_owner"] = 1
    elif drift == "missing":
        site.overlay.remove(company)
    elif drift == "role":
        site.roles[CASHIER]["desk_access"] = 0
    else:
        get_all = site.get_all

        def with_foreign_link(doctype, *, filters=None, fields=None):
            if doctype == "Custom Field" and filters == {"fieldtype": "Link", "options": "Role"}:
                return [{"dt": "Unmanaged DocType", "fieldname": "allowed_role"}]
            if doctype == "Unmanaged DocType":
                return [{"name": "foreign-role-reference"}] if filters == {"allowed_role": CASHIER} else []
            return get_all(doctype, filters=filters, fields=fields)

        site.get_all = with_foreign_link
    before = site.snapshot()
    for apply in (False, True):
        report = run(site, manifest, apply=apply)
        assert report["status"] == "blocked"
        assert report["roles"][CASHIER] == "conflict"
        assert not any(grant["role"] == CASHIER for grant in report["planned_grants"])
    assert site.snapshot() == before and not site.changes and not site.commits


def test_dry_run_reports_missing_roles_without_site_writes(site, manifest):
    before = site.snapshot()
    report = run(site, manifest)
    assert report["status"] == "pending"
    assert report["roles"]["Clinic Accounting Setup"] == "missing"
    assert report["app_roles"][HANDOFF] == "ready"
    assert report["workspace"]["status"] == "missing"
    assert {"doctype": "File", "role": "Physician", "permlevel": 0, "if_owner": True,
            "rights": ["read", "share"]} in report["planned_grants"]
    assert site.snapshot() == before and not site.changes and not site.commits


def test_apply_preserves_stock_and_custom_overlays_and_second_run_is_noop(site, manifest):
    native_grant = perm("Mode of Payment", "Accounts User", "write", "read")
    site.overlay.append(native_grant)
    stock_before = copy.deepcopy(site.stock)
    overlay_before = copy.deepcopy(site.overlay)
    assignments_before = copy.deepcopy(site.memberships)
    report = run(site, manifest, apply=True)
    assert report["status"] == "ready" and not report["release_ready"]
    assert report["applied_roles"] and report["applied_grants"]
    assert site.stock == stock_before
    assert site.overlay[:len(overlay_before)] == overlay_before
    assert grant_bits(site, "Bank", STOCK_ROLE) == {(0, 0, frozenset({"read", "mask"}))}
    assert site.memberships == assignments_before and not site.conf
    assert site.roles["Clinic Clinical Master Maintainer"]["is_custom"] == 0
    assert site.roles["Clinic Reception Patient Creator"]["is_custom"] == 0
    assert site.roles["Clinic Cashier"]["desk_access"] == 1
    assert sum(name.startswith("Clinic ") for name in site.roles) == 39
    assert len(site.changes) > 0 and site.commits == 1
    before = len(site.changes)
    run(site, manifest, apply=True)
    assert len(site.changes) == before and site.commits == 1


@pytest.mark.parametrize("has_overlay", [False, True], ids=["fresh", "upgrade"])
def test_cashier_bank_selector_installs_only_select_without_assignments(site, manifest, has_overlay):
    if has_overlay:
        site.overlay.append(perm("Bank Account", "Accounts User", "read", "write"))
    previous = site.effective("Bank Account")
    memberships = copy.deepcopy(site.memberships)
    plan = run(site, manifest)
    assert plan["roles"][BANK_SELECTOR] == "missing"
    assert [grant for grant in plan["planned_grants"] if grant["role"] == BANK_SELECTOR] == [{
        "doctype": "Bank Account", "role": BANK_SELECTOR, "permlevel": 0,
        "if_owner": False, "rights": ["select"],
    }]
    assert not site.changes

    report = run(site, manifest, apply=True)
    assert report["roles"][BANK_SELECTOR] == "ready"
    assert (site.roles[BANK_SELECTOR]["is_custom"], site.roles[BANK_SELECTOR]["desk_access"]) == (1, 0)
    assert site.role_perms(BANK_SELECTOR) == [perm("Bank Account", BANK_SELECTOR, "select")]
    assert all(row in site.effective("Bank Account") for row in previous)
    assert all(definition["role"] != BANK_SELECTOR for definition in manifest["owner_assignment_catalog"].values())
    assert site.memberships == memberships
    assert {document["doctype"] for document in site.changes} == {"Role", "Custom DocPerm"}


@pytest.mark.parametrize("upgrade", [False, True], ids=["fresh", "upgrade"])
def test_reception_editor_provisions_only_patient_write(site, manifest, upgrade, monkeypatch):
    editor = "Clinic Reception Patient Editor"
    pin = "clinic_ui_owner_role_assignment_catalog"
    site.conf["clinic_ui_production_role_map"] = copy.deepcopy(WORKSPACES)
    if upgrade:
        prior = copy.deepcopy(manifest)
        prior["owner_assignment_catalog"].pop("REC_PATIENT_EDITOR", None)
        site.conf[pin] = copy.deepcopy(prior["owner_assignment_catalog"])
        assert len(site.conf[pin]) == 28
        from clinic_ui.core import owner_clinic_role_assignment as assignment

        prior_catalog = assignment.site_catalog_definition
        with monkeypatch.context() as patch:
            patch.setattr(assignment, "site_catalog_definition", lambda: {
                key: value for key, value in prior_catalog().items() if key != "REC_PATIENT_EDITOR"
            })
            assert run(site, prior, apply=True)["release_ready"]
    before = site.snapshot()
    report = run(site, manifest)
    assert report["roles"][editor] == "missing"
    grant = {"doctype": "Patient", "role": editor, "permlevel": 0, "if_owner": False,
             "rights": ["write"]}
    assert grant in report["planned_grants"]
    if upgrade:
        assert report["planned_grants"] == [grant]
    assert site.snapshot() == before
    report = run(site, manifest, apply=True)
    assert report["status"] == "ready"
    assert report["release_ready"] is upgrade
    assert site.roles[editor]["desk_access"] == 0
    assert grant_bits(site, "Patient", editor) == {(0, 0, frozenset({"write"}))}
    assert site.memberships == before[2] and site.conf == before[3]
    if upgrade:
        assert report["applied_roles"] == [editor]
        assert site.overlay[:-1] == before[1]
    site.conf[pin] = copy.deepcopy(manifest["owner_assignment_catalog"])
    assert len(site.conf[pin]) == 29
    before = site.snapshot()
    report = run(site, manifest, apply=True)
    assert report["release_ready"] and report["planned_grants"] == []
    assert site.snapshot() == before


def test_cashier_bank_selector_refuses_existing_read_grant(site, manifest):
    site.add_role(BANK_SELECTOR, desk=0, custom=1)
    site.overlay.append(perm("Bank Account", BANK_SELECTOR, "select", "read"))
    report = run(site, manifest, apply=True)
    assert report["status"] == "blocked"
    assert report["roles"][BANK_SELECTOR] == "conflict"
    assert not site.changes and not site.commits


def test_approved_grants_keep_exact_scope(site, manifest):
    run(site, manifest, apply=True)
    posting = {(0, 0, frozenset({"read", "create", "write", "submit"}))}
    assert grant_bits(site, "Batch", LEGACY) == {(0, 0, frozenset({"read"}))}
    for doctype in ("Purchase Order", "Purchase Invoice", "Payment Entry"):
        assert grant_bits(site, doctype, LEGACY) == posting
        assert grant_bits(site, doctype, "Clinic Pharmacy Purchasing") == posting
    assert not grant_bits(site, "Purchase Request", LEGACY)
    assert not grant_bits(site, "Purchase Receipt", LEGACY)
    assert grant_bits(site, "Account", PAYMENT) == {(0, 0, frozenset({"read", "create"}))}
    assert grant_bits(site, "Mode of Payment", PAYMENT) == {(0, 0, frozenset({"read", "write"}))}
    assert not grant_bits(site, "Bank", PAYMENT)
    assert grant_bits(site, "Bank Account", "Clinic Accounting Setup") == {
        (0, 0, frozenset({"read", "create", "write"})),
    }
    assert grant_bits(site, "Pick List", PICK) == {
        (0, 1, frozenset({"read"})), (2, 0, frozenset({"read", "write"})),
    }
    assert grant_bits(site, "File", "Physician") == {(0, 1, frozenset({"read", "share"}))}
    assert grant_bits(site, "UOM", "Physician") == {(0, 0, frozenset({"read"}))}


@pytest.mark.parametrize("drift", [
    "excess", "masked_stock", "classification", "restricted_field", "app_overlay", "unknown_right",
    "missing_grant",
])
def test_preflight_blocks_conflicts_without_writes(site, manifest, drift):
    if drift == "excess":
        site.overlay.append(perm("Company", PAYMENT, "read"))
    elif drift == "masked_stock":
        site.stock.append(perm("Mode of Payment", PAYMENT, "read", "write", "delete"))
    elif drift == "classification":
        site.roles[PAYMENT]["is_custom"] = 0
    elif drift == "restricted_field":
        site.field_override["Pick List Item"] = []
    elif drift == "app_overlay":
        site.overlay.append(perm("Clinic UI Cashier Billing Handoff", STOCK_ROLE, "read"))
    elif drift == "unknown_right":
        row = next(row for row in site.overlay if row["role"] == PAYMENT)
        row["unreviewed_right"] = 1
    else:
        site.overlay.remove(next(row for row in site.overlay if row["role"] == PAYMENT))
    report = run(site, manifest, apply=True)
    assert report["status"] == "blocked"
    assert report["conflicts"]
    assert not site.changes and not site.commits


def test_reports_missing_app_role_separately_never_creates_it(site, manifest):
    del site.roles[HANDOFF]
    report = run(site, manifest, apply=True)
    assert report["app_roles"][HANDOFF] == "missing"
    assert HANDOFF not in site.roles
    assert not site.changes


def test_site_pin_and_workspace_drift_reported_without_overwriting(site, manifest):
    site.conf["clinic_ui_production_role_map"] = copy.deepcopy(WORKSPACES)
    site.conf["clinic_ui_production_role_map"]["PHA"].append("Clinic Accounting Setup")
    stale = release_catalog_definition()
    stale["REC_PATIENT_READER"]["desk_access"] = 1
    site.conf["clinic_ui_owner_role_assignment_catalog"] = stale
    before = copy.deepcopy(site.conf)
    report = run(site, manifest, apply=True)
    assert report["workspace"]["status"] == "mismatch"
    assert report["catalog_pin"]["status"] == "mismatch"
    assert site.conf == before and not report["release_ready"]


@pytest.mark.parametrize("state", ["no_definition", "unreviewed_right"])
def test_accounting_manifest_must_match_reviewed_definition(site, manifest, state):
    definitions = manifest["owner_assignment_catalog"]
    if state == "no_definition":
        definitions.pop("ACCOUNTING_SETUP")
    else:
        definitions["ACCOUNTING_SETUP"]["permissions"]["Bank"]["delete"] = True
    report = run(site, manifest, apply=True)
    assert report["accounting_definition"] == ("missing" if state == "no_definition" else "mismatch")
    assert "Clinic Accounting Setup" not in site.roles
    assert not report["release_ready"]


def test_write_failure_rolls_back_all_metadata(site, manifest):
    before = site.snapshot()

    def reject(_meta):
        raise ValueError("Native permission validation rejected change")

    site.validate = reject
    with pytest.raises(ValueError, match="Native permission validation rejected change"):
        run(site, manifest, apply=True)
    assert site.snapshot() == before
    assert site.rollbacks == 1 and not site.commits


def test_preflight_rejects_cached_permission_drift(site, manifest):
    site.cached_override["Bank"] = []
    report = run(site, manifest, apply=True)
    assert report["status"] == "blocked"
    assert not site.changes


def test_accounting_pin_and_workspace_readback_can_be_release_ready(site, manifest):
    site.conf["clinic_ui_production_role_map"] = copy.deepcopy(WORKSPACES)
    site.conf["clinic_ui_owner_role_assignment_catalog"] = copy.deepcopy(manifest["owner_assignment_catalog"])
    report = run(site, manifest, apply=True)
    assert report["release_ready"]


def test_valid_legacy_pin_still_allows_metadata_apply_without_transfer_readiness(site, manifest):
    site.conf["clinic_ui_production_role_map"] = copy.deepcopy(WORKSPACES)
    legacy = copy.deepcopy(manifest["owner_assignment_catalog"])
    legacy.pop("ACCOUNTING_SETUP")
    legacy.pop("REC_PATIENT_EDITOR")
    site.conf["clinic_ui_owner_role_assignment_catalog"] = legacy
    report = run(site, manifest, apply=True)
    assert report["status"] == "ready" and not report["release_ready"]
    assert report["catalog_pin"]["status"] == "accounting_not_pinned"
    assert site.conf["clinic_ui_owner_role_assignment_catalog"] == legacy


def test_failed_postcommit_readback_reports_committed_state(site, manifest):
    from provision_clinic_roles import CommittedVerificationError

    def fail_cached_readback(*, doctype):
        site.cached_override[doctype] = []

    site.clear_cache = fail_cached_readback
    with pytest.raises(CommittedVerificationError, match="Metadata committed"):
        run(site, manifest, apply=True)
    assert site.commits == 1 and not site.rollbacks

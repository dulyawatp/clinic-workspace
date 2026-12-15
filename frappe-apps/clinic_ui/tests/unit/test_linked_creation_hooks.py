from copy import deepcopy
import hashlib
import json
from types import ModuleType, SimpleNamespace

import pytest

from clinic_ui.runtime import owner_assignment_site_policy as policy


CONTACT = "frappe.contacts.doctype.contact.contact"
USER = "frappe.core.doctype.user.user"
SETTINGS = "frappe.desk.doctype.notification_settings.notification_settings"
CONTACT_PERMS = "frappe.contacts.address_and_contact"
GOOGLE = "frappe.integrations.doctype.google_contacts.google_contacts"
CALL_LOG = "erpnext.telephony.doctype.call_log.call_log"
CRM = "erpnext.crm.utils"
ISSUE = "erpnext.support.doctype.issue.issue"
NAMING = "frappe.model.naming"
CONTROLLERS = {
    "User": (USER, "User"),
    "Contact": (CONTACT, "Contact"),
    "Notification Settings": (SETTINGS, "NotificationSettings"),
    "User Permission": ("frappe.core.doctype.user_permission.user_permission", "UserPermission"),
    "Healthcare Practitioner": (
        "healthcare.healthcare.doctype.healthcare_practitioner.healthcare_practitioner",
        "HealthcarePractitioner",
    ),
}


@pytest.fixture
def observed(tmp_path, monkeypatch):
    events = {
        "User": {"after_insert": [f"{CONTACT}.update_contact"]},
        "*": {"on_update": ["frappe.desk.notifications.clear_doctype_notifications"]},
        "Contact": {
            "validate": [f"{CRM}.update_lead_phone_numbers"],
            "after_insert": [
                f"{GOOGLE}.insert_contacts_to_google_contacts",
                f"{CALL_LOG}.link_existing_conversations",
            ],
            "on_update": [f"{GOOGLE}.update_contacts_to_google_contacts"],
            "on_trash": [f"{ISSUE}.update_issue"],
        },
    }
    # Unrelated raw tuple registration is expanded by get_doc_hooks.
    events[("Item", "Item Group")] = {"validate": ["unreviewed.item.validate"]}
    user_graph = {key: events[key] for key in ("User", "*")}
    encoded = json.dumps(user_graph, sort_keys=True, separators=(",", ":")).encode()
    monkeypatch.setattr(policy, "_DOC_EVENTS_SHA256", hashlib.sha256(encoded).hexdigest())
    hooks = {
        "doc_events": events,
        "has_permission": {
            "User": [f"{USER}.has_permission"],
            "Contact": [f"{CONTACT_PERMS}.has_permission"],
            "Notification Settings": [f"{SETTINGS}.has_permission"],
        },
        "permission_query_conditions": {
            "User": [f"{USER}.get_permission_query_conditions"],
            "Contact": [f"{CONTACT_PERMS}.get_permission_query_conditions_for_contact"],
            "Notification Settings": [f"{SETTINGS}.get_permission_query_conditions"],
        },
        "extend_doctype_class": {"Address": ["unreviewed.address.Mixin"]},
    }
    doc_events = deepcopy(events)
    for scope in ("Item", "Item Group"):
        doc_events[scope] = doc_events[("Item", "Item Group")]
    del doc_events[("Item", "Item Group")]
    document = "frappe.model.document"
    sources = {document: "class Document: pass\n", NAMING: "# stock naming fixture\n"}
    for name, klass in CONTROLLERS.values():
        sources[name] = f"class {klass}(Document): pass\n"
    paths = {
        path for key in ("User", "*", "Contact")
        for handlers in events[key].values() for path in handlers
    } | {
        path for key in ("has_permission", "permission_query_conditions")
        for handlers in hooks[key].values() for path in handlers
    } | {f"{USER}.create_contact"}
    for path in sorted(paths):
        module, symbol = path.rsplit(".", 1)
        sources[module] = sources.get(module, "") + (
            f"def {symbol}(*args): raise AssertionError('handler ran')\n"
        )
    sources[USER] = sources[USER].replace(
        "class User(Document): pass",
        "class User(Document):\n    def on_update(self): raise AssertionError('callback queued')",
    )
    modules, hashes = {}, {}
    for name, source in sources.items():
        file = tmp_path / name
        file.write_text(source)
        module = modules[name] = ModuleType(name)
        module.__file__ = str(file)
        if name != document:
            module.Document = modules[document].Document
        exec(compile(source, str(file), "exec"), vars(module))
        hashes[name] = hashlib.sha256(file.read_bytes()).hexdigest()
    controllers = {
        doctype: getattr(modules[module], symbol)
        for doctype, (module, symbol) in CONTROLLERS.items()
    }
    modules[document].get_controller = controllers.__getitem__
    resolved = {
        path: getattr(modules[path.rsplit(".", 1)[0]], path.rsplit(".", 1)[1])
        for path in paths
    }
    monkeypatch.setattr(policy, "_NATIVE_SOURCE_PINS", {document: hashes[document]})
    monkeypatch.setattr(policy, "_USER_WRITE_SOURCE_PINS", {
        name: hashes[name] for name in (document, USER, CONTACT, "frappe.desk.notifications")
    })
    monkeypatch.setattr(policy, "_LINKED_HOOK_SOURCE_PINS", {
        name: digest for name, digest in hashes.items()
        if name not in policy._USER_WRITE_SOURCE_PINS and name != NAMING
    }, raising=False)
    monkeypatch.setattr(policy, "_LINKED_NAMING_SOURCE_PIN", hashes[NAMING], raising=False)
    imports, resolutions = [], []

    def import_module(name):
        imports.append(name)
        return modules[name]

    def get_attr(path):
        resolutions.append(path)
        return resolved[path]

    monkeypatch.setattr(policy.importlib, "import_module", import_module)
    frappe = SimpleNamespace(
        get_installed_apps=lambda: ["frappe", "erpnext", "healthcare", "clinic_ui", "clinic_photos"],
        get_hooks=lambda key, default: hooks.get(key, default),
        get_doc_hooks=lambda: doc_events,
        get_attr=get_attr,
    )
    return SimpleNamespace(
        frappe=frappe, hooks=hooks, events=events, doc_events=doc_events,
        controllers=controllers, modules=modules, resolved=resolved,
        imports=imports, resolutions=resolutions,
    )


def test_observes_standard_controllers_and_handlers_without_running_them(observed):
    assert policy._observe_linked_creation_hooks(observed.frappe) is True
    assert set(observed.resolutions) == set(observed.resolved)
    assert observed.resolutions.index(f"{GOOGLE}.insert_contacts_to_google_contacts") < (
        observed.resolutions.index(f"{CALL_LOG}.link_existing_conversations")
    )
    assert f"{USER}.create_contact" in observed.resolutions


@pytest.mark.parametrize("doctype", CONTROLLERS)
def test_rejects_replaced_controller(observed, doctype):
    observed.controllers[doctype] = type("Replacement", (observed.controllers[doctype],), {})
    assert policy._observe_linked_creation_hooks(observed.frappe) is False


@pytest.mark.parametrize("module", [
    "frappe.model.document", *[module for module, _ in CONTROLLERS.values()],
    CONTACT_PERMS, GOOGLE, CALL_LOG, CRM, ISSUE, NAMING, "frappe.desk.notifications",
])
def test_rejects_source_drift(observed, module):
    with open(observed.modules[module].__file__, "a") as source:
        source.write("# drift\n")
    assert policy._observe_linked_creation_hooks(observed.frappe) is False


@pytest.mark.parametrize("phase", ["events", "doc_events"])
@pytest.mark.parametrize(("scope", "event"), [
    ("Contact", "validate"), ("Contact", "after_insert"),
    ("Contact", "on_update"), ("Contact", "on_trash"),
    ("User", "after_insert"), ("*", "on_update"),
])
def test_rejects_missing_registration_or_dispatch_event(observed, phase, scope, event):
    del getattr(observed, phase)[scope][event]
    assert policy._observe_linked_creation_hooks(observed.frappe) is False
    assert not observed.imports
    assert not observed.resolutions


@pytest.mark.parametrize("phase", ["events", "doc_events"])
def test_rejects_reordered_contact_after_insert(observed, phase):
    getattr(observed, phase)["Contact"]["after_insert"].reverse()
    assert policy._observe_linked_creation_hooks(observed.frappe) is False
    assert not observed.resolutions


@pytest.mark.parametrize("phase", ["events", "doc_events"])
@pytest.mark.parametrize("value", [None, (), "unreviewed.module.callback", []])
def test_rejects_extra_contact_event(observed, phase, value):
    getattr(observed, phase)["Contact"]["before_insert"] = value
    assert policy._observe_linked_creation_hooks(observed.frappe) is False
    assert not observed.imports


@pytest.mark.parametrize("phase", ["events", "doc_events"])
@pytest.mark.parametrize("scope", ["Healthcare Practitioner", "Notification Settings", "User Permission"])
@pytest.mark.parametrize("value", [{}, {"validate": ["unreviewed.module.callback"]}, None])
def test_rejects_unexpected_linked_doc_scope(observed, phase, scope, value):
    getattr(observed, phase)[scope] = value
    assert policy._observe_linked_creation_hooks(observed.frappe) is False
    assert not observed.imports


@pytest.mark.parametrize("phase", ["events", "doc_events"])
def test_rejects_tuple_registration_covering_contact(observed, phase):
    getattr(observed, phase)[("Item", "Contact")] = {"validate": ["unreviewed.module.callback"]}
    assert policy._observe_linked_creation_hooks(observed.frappe) is False
    assert not observed.resolutions


@pytest.mark.parametrize("phase", ["events", "doc_events"])
@pytest.mark.parametrize("value", [None, (), "not a map", {"Contact": []}])
def test_rejects_malformed_event_map(observed, phase, value):
    if phase == "events":
        observed.hooks["doc_events"] = value
    else:
        observed.frappe.get_doc_hooks = lambda: value
    assert policy._observe_linked_creation_hooks(observed.frappe) is False


@pytest.mark.parametrize("key", ["override_doctype_class", "extend_doctype_class"])
@pytest.mark.parametrize("scope", [*CONTROLLERS, "*"])
@pytest.mark.parametrize("value", [[], ["unreviewed.module.Controller"]])
def test_rejects_relevant_class_registration_before_resolving(observed, key, scope, value):
    observed.hooks.setdefault(key, {})[scope] = value
    assert policy._observe_linked_creation_hooks(observed.frappe) is False
    assert not observed.imports


@pytest.mark.parametrize("key", ["has_permission", "permission_query_conditions"])
@pytest.mark.parametrize("scope", [*CONTROLLERS, "Has Role", "*"])
def test_rejects_permission_hook_scope_drift_before_resolving(observed, key, scope):
    hooks = observed.hooks[key]
    if scope in hooks:
        del hooks[scope]
    else:
        hooks[scope] = []
    assert policy._observe_linked_creation_hooks(observed.frappe) is False
    assert not observed.imports


@pytest.mark.parametrize("key", ["has_permission", "permission_query_conditions"])
def test_rejects_extra_permission_handler_before_resolving(observed, key):
    observed.hooks[key]["Contact"].append("unreviewed.module.callback")
    assert policy._observe_linked_creation_hooks(observed.frappe) is False
    assert not observed.resolutions


@pytest.mark.parametrize("key", [
    "override_doctype_class", "extend_doctype_class",
    "has_permission", "permission_query_conditions",
])
def test_rejects_malformed_class_or_permission_map(observed, key):
    observed.hooks[key] = []
    assert policy._observe_linked_creation_hooks(observed.frappe) is False
    assert not observed.imports


@pytest.mark.parametrize("path", [
    f"{USER}.create_contact", f"{USER}.has_permission", f"{CONTACT_PERMS}.has_permission",
    f"{SETTINGS}.get_permission_query_conditions", f"{CRM}.update_lead_phone_numbers",
    f"{GOOGLE}.insert_contacts_to_google_contacts", f"{CALL_LOG}.link_existing_conversations",
    f"{GOOGLE}.update_contacts_to_google_contacts", f"{ISSUE}.update_issue",
    "frappe.desk.notifications.clear_doctype_notifications",
])
@pytest.mark.parametrize("replacement", [None, lambda *args: None])
def test_rejects_missing_or_replaced_resolved_handler(observed, path, replacement):
    observed.resolved[path] = replacement
    assert policy._observe_linked_creation_hooks(observed.frappe) is False


def test_rejects_callback_replaced_in_module_and_resolver(observed):
    replacement = lambda *args: None
    observed.modules[USER].create_contact = replacement
    observed.resolved[f"{USER}.create_contact"] = replacement
    assert policy._observe_linked_creation_hooks(observed.frappe) is False


def test_rejects_replaced_user_callback_call_site(observed):
    observed.controllers["User"].on_update = lambda *args: None
    assert policy._observe_linked_creation_hooks(observed.frappe) is False

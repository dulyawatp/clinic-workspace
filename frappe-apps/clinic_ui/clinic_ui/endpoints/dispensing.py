"""Transport policy for Doctor dispensing release and Pharmacy shared history."""

import hmac
import math
import re
from datetime import date
from fractions import Fraction

from clinic_ui.endpoints import common
from clinic_ui.runtime import dispensing, dispensing_history, dispensing_status, production_linked

_RELEASE_FIELDS = {"appointment_number", "request", "version", "medication", "item_code"}
_AUTHORIZATION_EVIDENCE = _RELEASE_FIELDS | {"recipients", "review_token"}
_AUTHORIZATION_REVIEW_IDS = ("appointment_number", "request")
_AUTHORIZATION_DISPLAY_IDS = ("medication", "item_code", "dosage", "dosage_form", "period")
_ORDER_FIELDS = ("request", "version", "company", "medication", "item_code")
_ORDER_DETAIL_FIELDS = _ORDER_FIELDS + ("patient", "patient_name", "dosage", "dosage_form", "period", "stock_uom")
_ORDERS_PAGE_SIZE = 20
_PREPARATION_IDS = ("request", "version", "company", "item_code", "stock_uom")
_PREPARATION_FIELDS = set(_PREPARATION_IDS) | {"quantity", "state", "balances"}
_PREPARATION_BALANCE_LIMIT = 20
_LOT_QUANTITIES = ("available_qty", "outstanding_qty", "pickable_qty")
_SELECTED_LOT_FIELDS = {"batch_no", "expiry_date"}
_LOT_FIELDS = set(_LOT_QUANTITIES) | _SELECTED_LOT_FIELDS
_PICK_REVIEW_FIELDS = {"request", "version", "warehouse"}
_PICK_CONFIRM_FIELDS = _PICK_REVIEW_FIELDS | {"action", "review_token"}
_PICK_REVIEW_IDS = _PREPARATION_IDS + ("warehouse",)
_PICK_RESULT_FIELDS = set(_PICK_REVIEW_IDS) | {"quantity", "state", "pick", "pick_version", "review_token"}
_PICK_RECOVERY_REVIEW_FIELDS = {"request", "version"}
_PICK_RECOVERY_PICK_IDS = ("pick", "pick_version")
_PICK_RECOVERY_CONFIRM_FIELDS = _PICK_RECOVERY_REVIEW_FIELDS | {"pick", "pick_version", "action", "review_token"}
_PICK_RECOVERY_RESULT_IDS = _PICK_REVIEW_IDS + _PICK_RECOVERY_PICK_IDS
_PICK_RECOVERY_RESULT_FIELDS = set(_PICK_RECOVERY_RESULT_IDS) | {"quantity", "batch_no", "action", "review_token"}
_PICK_RECOVERY_ACTIONS = ("delete", "cancel")
_HANDOVER_TEXT = {"request", "patient_name", "medication", "item_code", "stock_uom", "warehouse"}
_HANDOVER_FIELDS = _HANDOVER_TEXT | {"quantity", "review_token"}


def _valid_lot_identity(batch_no, expiry_date):
    return production_linked._identity(batch_no) and (
        expiry_date is None or (type(expiry_date) is str and date.fromisoformat(expiry_date).isoformat() == expiry_date)
    )


def _valid_handover_group(body):
    if "selections" in body:
        rows = body["selections"]
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) and row.keys() == {"request", "review_token"}
            and _valid_review_token(row["review_token"]) for row in rows
        ):
            return False
        requests = [row["request"] for row in rows]
    else:
        requests = body["requests"]
    return (
        isinstance(requests, list) and len(requests) >= 2
        and all(production_linked._identity(name) for name in requests)
        and len(set(requests)) == len(requests)
    )


def _handover_actor(gateway, body, csrf, fields):
    common.begin(gateway)
    session = gateway.frappe.session.data
    if (
        not gateway.csrf_token_valid(csrf) or session.get("impersonated_by") or session.get("audit_user")
        or not isinstance(body, dict) or body.keys() != fields
        or not all(production_linked._identity(body[key]) for key in fields - {"review_token", "selections", "requests"})
        or (fields.intersection({"selections", "requests"}) and not _valid_handover_group(body))
        or ("review_token" in fields and not _valid_review_token(body["review_token"]))
    ):
        gateway.deny()
    try:
        return dispensing_history._require_pharmacy_actor(gateway)
    except Exception:
        gateway.deny()


def review_handover(gateway, body, csrf):
    _handover_actor(gateway, body, csrf, {"invoice"})
    from clinic_ui.runtime.dispensing_handover import review_handover as review

    try:
        rows = review(gateway, body["invoice"])
        if not isinstance(rows, list):
            raise ValueError()
        seen = set()
        for row in rows:
            if (
                not isinstance(row, dict) or row.keys() not in (_HANDOVER_FIELDS, _HANDOVER_FIELDS | _SELECTED_LOT_FIELDS)
                or ("batch_no" in row and not _valid_lot_identity(row["batch_no"], row["expiry_date"]))
                or not all(production_linked._identity(row[key]) for key in _HANDOVER_TEXT)
                or row["request"] in seen or not _valid_review_token(row["review_token"])
                or type(row["quantity"]) is not int or not 1 <= row["quantity"] <= 9007199254740991
            ):
                raise ValueError()
            seen.add(row["request"])
        return {"state": "ready", "invoice": body["invoice"], "rows": rows}
    except Exception:
        gateway.deny()
    finally:
        gateway.strip_message_channels()


def _delivered(body, name):
    if not production_linked._identity(name):
        raise ValueError()
    result = {"state": "delivered", "invoice": body["invoice"], "delivery_note": name}
    if "request" in body:
        result["request"] = body["request"]
    elif "selections" in body:
        result["requests"] = [row["request"] for row in body["selections"]]
    else:
        result["requests"] = body["requests"]
    return result


def confirm_handover(gateway, body, csrf):
    grouped = isinstance(body, dict) and "selections" in body
    fields = {"invoice", "selections"} if grouped else {"invoice", "request", "review_token"}
    actor = _handover_actor(gateway, body, csrf, fields)

    try:
        # Release the authorization snapshot before taking current document locks.
        gateway.reset_native_read_snapshot()
        if actor != dispensing_history._require_pharmacy_actor(gateway):
            raise ValueError()
        if grouped:
            from clinic_ui.runtime.dispensing_delivery import submit_handovers
            name = submit_handovers(gateway, body["invoice"], body["selections"])
        else:
            from clinic_ui.runtime.dispensing_delivery import submit_handover
            name = submit_handover(gateway, body["invoice"], body["request"], body["review_token"])
        return _delivered(body, name)
    except Exception:
        gateway.rollback()
        gateway.deny()
    finally:
        gateway.strip_message_channels()


def handover_status(gateway, body, csrf):
    grouped = isinstance(body, dict) and "requests" in body
    key = "requests" if grouped else "request"
    _handover_actor(gateway, body, csrf, {"invoice", key})

    try:
        if grouped:
            from clinic_ui.runtime.dispensing_delivery import handovers_status as read_status
        else:
            from clinic_ui.runtime.dispensing_delivery import handover_status as read_status
        name = read_status(gateway, body["invoice"], body[key])
        return {"state": "unavailable"} if name is None else _delivered(body, name)
    except Exception:
        gateway.deny()
    finally:
        gateway.strip_message_channels()


def review_release(gateway, body, csrf):
    common.begin(gateway)
    try:
        if (
            not gateway.csrf_token_valid(csrf)
            or not isinstance(body, dict) or set(body) != {"appointment_number", "request"}
            or not all(isinstance(value, str) for value in body.values())
        ):
            raise ValueError()
        preview = dispensing.review_release(gateway, body["appointment_number"], body["request"])
        return {
            "state": "ready",
            **{key: preview[key] for key in (
                "appointment_number", "request", "version", "medication", "item_code", "recipients",
            )},
        }
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def _require_release_evidence(gateway, body, csrf):
    common.begin(gateway)
    if (
        not gateway.csrf_token_valid(csrf)
        or gateway.frappe.session.data.get("impersonated_by")
        or not isinstance(body, dict) or set(body) != _RELEASE_FIELDS | {"recipients"}
        or not all(production_linked._identity(body[key]) for key in _RELEASE_FIELDS)
    ):
        gateway.deny()
    recipients = body["recipients"]
    if (
        not isinstance(recipients, list) or not recipients
        or not all(production_linked._identity(user) for user in recipients)
        or len(set(recipients)) != len(recipients)
    ):
        gateway.deny()


def _release_response(state, evidence):
    return {
        "state": state,
        **{key: evidence[key] for key in ("appointment_number", "request", "version")},
    }


def confirm_release(gateway, body, csrf):
    _require_release_evidence(gateway, body, csrf)
    try:
        dispensing.confirm_release(gateway, body)
        return _release_response("submitted", body)
    except Exception:
        try:
            gateway.rollback()
        except Exception:
            # Still fail the native request if an explicit rollback fails.
            pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def release_status(gateway, body, csrf):
    _require_release_evidence(gateway, body, csrf)
    try:
        state = dispensing_status.release_status(gateway, body)
        return _release_response(state, body)
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def shared_history(gateway, body, csrf):
    common.begin(gateway)
    try:
        if (
            not gateway.csrf_token_valid(csrf)
            or not isinstance(body, dict) or set(body) != {"offset"}
            or type(body["offset"]) is not int or body["offset"] < 0
        ):
            raise ValueError()
        return dispensing_history.shared_history(gateway, body["offset"])
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def _valid_review_token(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _valid_authorization_recipients(recipients):
    return (
        isinstance(recipients, (list, tuple)) and bool(recipients)
        and all(production_linked._identity(user) for user in recipients)
        and list(recipients) == sorted(set(recipients))
    )


def _authorization_review_response(preview, requested):
    state = preview["state"]
    if (
        state not in ("ready", "recorded", "manual_review")
        or any(preview[key] != requested[key] for key in _AUTHORIZATION_REVIEW_IDS)
        or not production_linked._identity(preview["version"])
    ):
        raise ValueError()
    response = _release_response(state, preview)
    if state != "ready":
        return response

    recipients, quantity, comment, token = (
        preview["recipients"], preview["quantity"], preview["comment"], preview["review_token"],
    )
    if (
        not _valid_authorization_recipients(recipients) or type(quantity) is not int or quantity < 1
        or not all(production_linked._identity(preview[key]) for key in _AUTHORIZATION_DISPLAY_IDS)
        or (comment is not None and not isinstance(comment, str)) or not _valid_review_token(token)
    ):
        raise ValueError()
    return {
        **response,
        **{key: preview[key] for key in _AUTHORIZATION_DISPLAY_IDS},
        "recipients": list(recipients), "quantity": quantity, "comment": comment, "review_token": token,
    }


def review_authorization(gateway, body, csrf):
    common.begin(gateway)
    try:
        if (
            not gateway.csrf_token_valid(csrf) or gateway.frappe.session.data.get("impersonated_by")
            or not isinstance(body, dict) or body.keys() != set(_AUTHORIZATION_REVIEW_IDS)
            or not all(production_linked._identity(value) for value in body.values())
        ):
            raise ValueError()
        from clinic_ui.runtime.dispensing_authorization import review_authorization as review

        return _authorization_review_response(review(gateway, body["appointment_number"], body["request"]), body)
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def confirm_authorization(gateway, body, csrf):
    common.begin(gateway)
    attempted = False
    try:
        if (
            not gateway.csrf_token_valid(csrf) or gateway.frappe.session.data.get("impersonated_by")
            or not isinstance(body, dict) or body.keys() != _AUTHORIZATION_EVIDENCE
            or not all(production_linked._identity(body[key]) for key in _RELEASE_FIELDS)
            or not isinstance(body["recipients"], list) or not _valid_authorization_recipients(body["recipients"])
            or not _valid_review_token(body["review_token"])
        ):
            raise ValueError()
        from clinic_ui.runtime.dispensing_authorization import confirm_authorization as confirm

        attempted = True
        confirm(gateway, body.copy())
        return _release_response("submitted", body)
    except Exception:
        if attempted:
            try:
                gateway.rollback()
            except Exception:
                # Still fail the native request if an explicit rollback fails.
                pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def _order_projection(record, fields):
    if not isinstance(record, dict):
        raise ValueError()
    projected = {key: record[key] for key in fields}
    if not all(production_linked._identity(value) for value in projected.values()):
        raise ValueError()
    return projected


def authorized_orders(gateway, body, csrf):
    common.begin(gateway)
    try:
        if (
            not gateway.csrf_token_valid(csrf) or gateway.frappe.session.data.get("impersonated_by")
            or not isinstance(body, dict) or body.keys() != {"offset"}
            or type(body["offset"]) is not int or body["offset"] < 0
        ):
            raise ValueError()
        from clinic_ui.runtime.dispensing_orders import authorized_orders as read_orders

        page = read_orders(gateway, body["offset"])
        if not isinstance(page, dict):
            raise ValueError()
        items, has_more, manual_review = page["items"], page["has_more"], page["manual_review"]
        if (
            not isinstance(items, list) or len(items) > _ORDERS_PAGE_SIZE
            or type(has_more) is not bool or type(manual_review) is not bool
        ):
            raise ValueError()
        projected = [_order_projection(item, _ORDER_FIELDS) for item in items]
        if len({item["request"] for item in projected}) != len(projected):
            raise ValueError()
        return {"items": projected, "has_more": has_more, "manual_review": manual_review}
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def review_order(gateway, body, csrf):
    common.begin(gateway)
    try:
        if (
            not gateway.csrf_token_valid(csrf) or gateway.frappe.session.data.get("impersonated_by")
            or not isinstance(body, dict) or body.keys() != {"request", "version"}
            or not all(production_linked._identity(value) for value in body.values())
        ):
            raise ValueError()
        from clinic_ui.runtime.dispensing_orders import review_order_source

        detail, request, _ = review_order_source(gateway, body["request"], body["version"])
        projected = _order_projection(detail, _ORDER_DETAIL_FIELDS)
        quantity, comment = detail["quantity"], detail["comment"]
        if (
            any(projected[key] != value for key, value in body.items())
            or type(quantity) is not int or quantity < 1
            or (comment is not None and not isinstance(comment, str))
        ):
            raise ValueError()
        # A session-local equality hint, never authorization or a client-supplied visit ID.
        sid = gateway.frappe.session.sid
        if not sid or not production_linked._identity(request.order_group):
            raise ValueError()
        group = hmac.new(sid.encode(), b"clinic:pick-visit:" + request.order_group.encode(), "sha256")
        return {**projected, "quantity": quantity, "comment": comment, "visit_group": group.hexdigest()}
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def _lot_projection(lots, actual_qty):
    if lots is None:
        return None
    if not isinstance(lots, list):
        raise ValueError()
    seen, projected = set(), []
    for lot in lots:
        if not isinstance(lot, dict) or lot.keys() != _LOT_FIELDS:
            raise ValueError()
        batch_no, expiry = lot["batch_no"], lot["expiry_date"]
        quantities = {key: lot[key] for key in _LOT_QUANTITIES}
        if (
            not _valid_lot_identity(batch_no, expiry) or batch_no in seen
            or any(type(qty) not in (int, float) or not math.isfinite(qty) or qty < 0 for qty in quantities.values())
            or lot["pickable_qty"] > min(lot["available_qty"], actual_qty)
        ):
            raise ValueError()
        # Compare exact decimal quantities, avoiding binary subtraction and a tolerance.
        if lot["pickable_qty"] and (
            Fraction(str(lot["pickable_qty"])) + Fraction(str(lot["outstanding_qty"]))
            > Fraction(str(lot["available_qty"]))
        ):
            raise ValueError()
        seen.add(batch_no)
        projected.append({"batch_no": batch_no, "expiry_date": expiry, **quantities})
    return projected


def _preparation_projection(review, requested):
    if not isinstance(review, dict) or review.keys() not in (
        _PREPARATION_FIELDS, _PREPARATION_FIELDS | _SELECTED_LOT_FIELDS,
    ):
        raise ValueError()
    projected = _order_projection(review, _PREPARATION_IDS)
    quantity, state, balances = review["quantity"], review["state"], review["balances"]
    if (
        any(projected[key] != value for key, value in requested.items())
        or type(quantity) is not int or quantity < 1
        or type(state) is not str or state not in ("unpicked", "draft", "submitted", "manual_review")
        or not isinstance(balances, list) or len(balances) > _PREPARATION_BALANCE_LIMIT
        or (state != "unpicked" and balances)
    ):
        raise ValueError()
    if "batch_no" in review:
        if state not in ("draft", "submitted") or not _valid_lot_identity(review["batch_no"], review["expiry_date"]):
            raise ValueError()
        projected.update({key: review[key] for key in _SELECTED_LOT_FIELDS})

    warehouses = set()
    projected_balances = []
    for balance in balances:
        if not isinstance(balance, dict) or balance.keys() not in (
            {"warehouse", "actual_qty"}, {"warehouse", "actual_qty", "lots"},
        ):
            raise ValueError()
        warehouse, actual_qty = balance["warehouse"], balance["actual_qty"]
        has_lots = "lots" in balance
        if (
            not production_linked._identity(warehouse) or warehouse in warehouses
            or type(actual_qty) not in (int, float) or not math.isfinite(actual_qty) or actual_qty <= 0
            or (projected_balances and has_lots != ("lots" in projected_balances[0]))
        ):
            raise ValueError()
        warehouses.add(warehouse)
        projected_balance = {"warehouse": warehouse, "actual_qty": actual_qty}
        if has_lots:
            projected_balance["lots"] = _lot_projection(balance["lots"], actual_qty)
        projected_balances.append(projected_balance)
    return {**projected, "quantity": quantity, "state": state, "balances": projected_balances}


def review_preparation(gateway, body, csrf):
    common.begin(gateway)
    try:
        if (
            not gateway.csrf_token_valid(csrf) or gateway.frappe.session.data.get("impersonated_by")
            or not isinstance(body, dict) or body.keys() != {"request", "version"}
            or not all(production_linked._identity(value) for value in body.values())
        ):
            raise ValueError()
        from clinic_ui.runtime.dispensing_preparation import review_preparation as review

        return _preparation_projection(review(gateway, body["request"], body["version"]), body)
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def _pick_projection(review, requested):
    has_lot = "batch_no" in requested
    fields = _PICK_RESULT_FIELDS | _SELECTED_LOT_FIELDS if has_lot else _PICK_RESULT_FIELDS
    if not isinstance(review, dict) or review.keys() != fields:
        raise ValueError()
    projected = _order_projection(review, _PICK_REVIEW_IDS)
    if has_lot:
        if review["batch_no"] != requested["batch_no"] or not _valid_lot_identity(review["batch_no"], review["expiry_date"]):
            raise ValueError()
        projected.update({key: review[key] for key in _SELECTED_LOT_FIELDS})
    quantity, state = review["quantity"], review["state"]
    pick, pick_version, token = review["pick"], review["pick_version"], review["review_token"]
    if (
        any(projected[key] != requested[key] for key in ("request", "version"))
        or type(quantity) is not int or quantity < 1
        or type(state) is not str or state not in ("unpicked", "draft", "submitted")
    ):
        raise ValueError()
    if state == "unpicked":
        if requested["warehouse"] != projected["warehouse"] or pick is not None or pick_version is not None:
            raise ValueError()
    elif (
        requested["warehouse"] is not None
        or not production_linked._identity(pick) or not production_linked._identity(pick_version)
    ):
        raise ValueError()
    if state == "submitted":
        if token is not None:
            raise ValueError()
    elif not _valid_review_token(token):
        raise ValueError()
    return {
        **projected, "quantity": quantity, "state": state,
        "pick": pick, "pick_version": pick_version, "review_token": token,
    }


def review_pick(gateway, body, csrf):
    common.begin(gateway)
    try:
        if (
            not gateway.csrf_token_valid(csrf) or gateway.frappe.session.data.get("impersonated_by")
            or not isinstance(body, dict) or body.keys() not in (_PICK_REVIEW_FIELDS, _PICK_REVIEW_FIELDS | {"batch_no"})
            or not all(production_linked._identity(body[key]) for key in ("request", "version"))
            or (body["warehouse"] is not None and not production_linked._identity(body["warehouse"]))
            or ("batch_no" in body and not production_linked._identity(body["batch_no"]))
        ):
            raise ValueError()
        from clinic_ui.runtime.dispensing_pick import review_pick as review

        batch_args = (body["batch_no"],) if "batch_no" in body else ()
        return _pick_projection(review(gateway, body["request"], body["version"], body["warehouse"], *batch_args), body)
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def confirm_pick(gateway, body, csrf):
    common.begin(gateway)
    attempted = False
    try:
        session = gateway.frappe.session.data
        if not gateway.csrf_token_valid(csrf) or session.get("impersonated_by") or session.get("audit_user"):
            raise ValueError()
        grouped = isinstance(body, dict) and body.keys() == {"selections"}
        rows = body["selections"] if grouped else [body]
        if not isinstance(rows, list) or (grouped and not 2 <= len(rows) <= _ORDERS_PAGE_SIZE):
            raise ValueError()
        for row in rows:
            if (
                not isinstance(row, dict) or row.keys() not in (_PICK_CONFIRM_FIELDS, _PICK_CONFIRM_FIELDS | {"batch_no"})
                or not all(production_linked._identity(row[key]) for key in _PICK_REVIEW_FIELDS)
                or ("batch_no" in row and not production_linked._identity(row["batch_no"]))
                or row["action"] not in ("create", "submit") or not _valid_review_token(row["review_token"])
            ):
                raise ValueError()
        requests = [row["request"] for row in rows]
        if len(set(requests)) != len(rows) or len({row["action"] for row in rows}) != 1:
            raise ValueError()
        from clinic_ui.runtime.dispensing_pick import confirm_pick as confirm

        attempted = True
        if confirm(gateway, body.copy()) is not None:
            raise ValueError()
        if grouped:
            return {"requests": requests, "action": rows[0]["action"], "status": "acknowledged"}
        return {
            "request": body["request"], "version": body["version"],
            "action": body["action"], "status": "acknowledged",
        }
    except Exception:
        if attempted:
            try:
                gateway.rollback()
            except Exception:
                # Still fail the native request if an explicit rollback fails.
                pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def _require_pick_recovery_body(gateway, body, csrf, fields):
    session = gateway.frappe.session.data
    if (
        not gateway.csrf_token_valid(csrf) or session.get("impersonated_by") or session.get("audit_user")
        or not isinstance(body, dict) or body.keys() != fields
        or not all(production_linked._identity(body[key]) for key in fields - {"action", "review_token"})
    ):
        raise ValueError()


def review_pick_recovery(gateway, body, csrf):
    common.begin(gateway)
    try:
        _require_pick_recovery_body(gateway, body, csrf, _PICK_RECOVERY_REVIEW_FIELDS)
        from clinic_ui.runtime.dispensing_pick_recovery import review_pick_recovery as review

        result = review(gateway, body["request"], body["version"])
        if not isinstance(result, dict) or result.keys() != _PICK_RECOVERY_RESULT_FIELDS:
            raise ValueError()
        projected = _order_projection(result, _PICK_RECOVERY_RESULT_IDS)
        quantity, batch_no = result["quantity"], result["batch_no"]
        action, token = result["action"], result["review_token"]
        if (
            any(projected[key] != value for key, value in body.items())
            or type(quantity) is not int or quantity < 1
            or (batch_no is not None and not production_linked._identity(batch_no))
            or type(action) is not str or action not in _PICK_RECOVERY_ACTIONS or not _valid_review_token(token)
        ):
            raise ValueError()
        return {**projected, "quantity": quantity, "batch_no": batch_no, "action": action, "review_token": token}
    except Exception:
        pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()


def confirm_pick_recovery(gateway, body, csrf):
    common.begin(gateway)
    attempted = False
    try:
        _require_pick_recovery_body(gateway, body, csrf, _PICK_RECOVERY_CONFIRM_FIELDS)
        if body["action"] not in _PICK_RECOVERY_ACTIONS or not _valid_review_token(body["review_token"]):
            raise ValueError()
        from clinic_ui.runtime.dispensing_pick_recovery import confirm_pick_recovery as confirm

        attempted = True
        if confirm(gateway, body.copy()) is not None:
            raise ValueError()
        return {
            "request": body["request"], "version": body["version"],
            "action": body["action"], "status": "acknowledged",
        }
    except Exception:
        if attempted:
            try:
                gateway.rollback()
            except Exception:
                pass
    finally:
        gateway.strip_message_channels()
    gateway.deny()

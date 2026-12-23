"""Designed invoice writes and a native full-balance payment lane.

The family now spans two lanes:

- the **converted invoice lane** (``save_invoice_draft`` and
  ``submit_invoice``) relies on Frappe/Marley permissions, validation,
  controller lifecycle and native transactions instead of the historical
  operation fence, write budget, deployment marker, receipt and
  acknowledgement barrier. The preview resolves the installed document the
  submit would post and writes nothing. The submit inserts and submits exactly
  one ``Sales Invoice`` and reads it back under the caller's own native read
  authority. ``view`` and ``invoices`` are its bounded, permission-aware
  read/discovery surface for an unknown outcome;
- the **native payment lane** (``receive_payment``) requires authenticated
  payment-role session/CSRF and current native Payment Entry permissions.
  Ordinary visit collection uses an exact native invoice lock and verifies
  the submitted payment and invoice. The established full-ledger path
  retains its invoice/Payment Ledger Entry locks and effects verification.
  The historical ``ack`` route remains only for already-posted legacy keys.

The client sends at most a customer, a selling price list, an explicit due date
and itemized ``(item, quantity)`` lines — never a rate, a total, a currency, a
company, a docstatus, a ledger account, a tax row or a card number. Every
pre-dispatch refusal is named; a post-dispatch failure is uncertain and is
never retried automatically.

A payment is one ``Payment Entry`` of type ``Receive``; the reference
allocation is server-built and must sum to the paid amount. No PAN/CVV is ever
accepted, prepared, logged or echoed.
"""

from clinic_ui.core import config, finance_contract, patient_write, write_fence
from clinic_ui.core.policy import INVOICE_ROLE_CODES, PAYMENT_ROLE_CODES
from clinic_ui.core.text import is_valid_text
from clinic_ui.endpoints import aliases, common, production_read
from clinic_ui.endpoints.linked_encounter import LinkedEncounterError
from clinic_ui.runtime import doctor_billing_handoff_source, sit_payment_slot, visit_settlement
from clinic_ui.runtime.cashier_review_transaction import invoice_review_transaction
from clinic_ui.runtime.payment_failure import log_uncertain

HTTP_OK = 200
HTTP_REFUSED = finance_contract.HTTP_REFUSED
HTTP_UNPROCESSABLE = 422
HTTP_CONFLICT = 409
HTTP_FORBIDDEN = 403

VALIDATION_CODE = "VALIDATION"
LOCKED_CODE = "WRITE_LOCKED"
CONFLICT_CODE = "OPERATION_CONFLICT"
UNCERTAIN_CODE = "WRITE_UNCERTAIN"
DENIED_CODE = "DENIED"
GL_ENTRY_DOCTYPE = "GL Entry"
PAYMENT_LEDGER_DOCTYPE = "Payment Ledger Entry"

PREVIEW_RESULT = "preview"
SUBMITTED_RESULT = "submitted"
RECEIVED_RESULT = "received"

# Discovery is bounded, and a page over the bound refuses rather than truncates.
MAX_NATIVE_INVOICES = 50
MAX_INVOICE_STATUS_LENGTH = 64


class SuccessUncertain(Exception):
    """The native write committed but the success response could not be built."""


class CommitUncertain(patient_write.WriteUncertain):
    """The native commit may have succeeded despite a failed response."""


class ManualInvestigationRequired(RuntimeError):
    """Neither the site latch nor the operation fallback could be persisted."""


def _respond_error(gateway, status, code):
    return gateway.respond_write(status, {"code": code})


def _locked_response(gateway):
    return _respond_error(gateway, HTTP_CONFLICT, LOCKED_CODE)


def _refusal(gateway, problems):
    """Return the first named pre-fence refusal as the fixed safe envelope.

    The envelope carries only the fixed code and the refusal's field label
    (never a record value), so an operator or an audit line can name the
    decision while the body stays free of record detail.
    """

    if not problems:
        return None
    status, label = problems[0][0], problems[0][1]
    return gateway.respond_write(status, {"code": VALIDATION_CODE, "problem": label})


def _mark_unknown(claim, reason):
    try:
        claim.unknown(reason)
    except Exception:
        return


def _deny_unreadable_masters(gateway, detail, payload):
    """Refuse a master the caller's own native read permission does not cover.

    The gateway marks a document that exists but is unreadable (or a price that
    came from an unreadable Item Price row) explicitly. That is a permission
    denial (403), never a validation message that would disclose record state.
    """

    if not isinstance(detail, dict):
        gateway.deny()
    if detail.get("company_denied") is True:
        gateway.deny()
    if detail.get("customer_denied") is True:
        gateway.deny()
    if detail.get("price_denied") is True:
        gateway.deny()
    price_list = detail.get("price_list")
    if isinstance(price_list, dict) and price_list.get("denied") is True:
        gateway.deny()
    items = detail.get("items")
    if not isinstance(items, dict):
        gateway.deny()
    for line in payload["items"]:
        entry = items.get(line["item_code"])
        if not isinstance(entry, dict):
            gateway.deny()
        if entry.get("denied") is True:
            gateway.deny()


class RollbackFailed(RuntimeError):
    """The failed write could not be rolled back; the request must fail loudly.

    Returning a normal 409 would let Frappe's end-of-request commit for an
    unsafe method persist a partial native write. The caller propagates this to
    Frappe cleanup instead; the fence key stays ``UNKNOWN``/``DISPATCHED``.
    """


def _rollback_or_raise(gateway):
    """Discard the partial transaction; a rollback failure must escape.

    Do not swallow this: a normal error response could trigger Frappe's implicit
    request-end commit. The key stays unresolved — ``UNKNOWN`` when the caller
    could mark it, otherwise ``DISPATCHED`` — so the lock is retained even when
    rollback itself fails.
    """

    try:
        gateway.rollback()
    except BaseException as exc:
        raise RollbackFailed(
            "native finance write rollback failed"
        ) from exc


def _latch_or_raise(gateway, actor, kind, operation_key, reason):
    try:
        gateway.latch_manual_investigation(reason)
        return
    except Exception:
        try:
            gateway.latch_operation_uncertain(actor, kind, operation_key, reason)
            return
        except Exception as exc:
            raise ManualInvestigationRequired(reason) from exc


def _budget_remaining(gateway, kind):
    """Durable budget from committed receipts; an over-full page is exhausted."""

    limit = finance_contract.budget(kind)
    try:
        records = gateway.list_committed_finance_receipts(limit, kind=kind)
    except finance_contract.FinanceBudgetExhausted:
        return False
    return len(records) < limit


def _require_budget(gateway, kind):
    if not _budget_remaining(gateway, kind):
        raise finance_contract.FinanceBudgetExhausted()


def _shared_gate(gateway, csrf_token, allowed_codes):
    settings, view, role = common.authorize_finance_write(
        gateway, allowed_codes, csrf_token
    )
    if role not in allowed_codes:
        gateway.deny()
    if gateway.native_finance_boundary_problem() is not None:
        gateway.deny()
    if gateway.native_finance_payment_install_problem() is not None:
        gateway.deny()
    return settings, view, role


def _shared_sit_payment_ack_gate(gateway, csrf_token):
    gateway.refresh_site_config()
    settings, view, role = common._authorize_finance_base(
        gateway, PAYMENT_ROLE_CODES, csrf_token
    )
    if role not in PAYMENT_ROLE_CODES:
        gateway.deny()
    if sit_payment_slot.payment_lane(gateway) != "shared_slot_v1":
        gateway.deny()
    return settings, view, role


def _shared_sit_payment_gate(gateway, csrf_token):
    settings, view, role = _shared_sit_payment_ack_gate(gateway, csrf_token)
    if gateway.native_finance_boundary_problem() is not None:
        gateway.deny()
    if gateway.native_finance_payment_install_problem() is not None:
        gateway.deny()
    return settings, view, role


def _write_authority(gateway, allowed_codes, csrf_token):
    """Enrolled production authority when selected; otherwise the legacy native gate.

    Selection, the fresh workspace role, and the session epoch are decided by
    ``production_read.authorize_if_selected``. The enrolled case additionally
    requires the browser session cookie, the same-session CSRF token, and the
    reserved actor boundary. Native permissions are still checked per request
    by the caller; no role is widened here.
    """

    production = production_read.authorize_if_selected(
        gateway, allowed_codes, include_roles=True
    )
    if production is None:
        return common.authorize_invoice_write(gateway, allowed_codes, csrf_token)
    settings, view, role = production[0], production[1], production[2]
    production_read.require_browser_session(gateway, view)
    if role not in allowed_codes or view.user == write_fence.LATCH_ACTOR:
        gateway.deny()
    if not gateway.csrf_token_valid(csrf_token):
        gateway.deny()
    return settings, view, role


def _invoice_gate(gateway, csrf_token):
    """Converted invoice gate: authenticated role, CSRF and installed fields.

    No operation fence, write budget, receipt, acknowledgement token,
    deployment marker, site switch or controller-version pin is read. The
    installed-field preflight and native create/submit authority stay. Payment
    keeps ``_shared_gate`` unchanged.
    """

    settings, view, role = _write_authority(
        gateway, INVOICE_ROLE_CODES, csrf_token
    )
    if role not in INVOICE_ROLE_CODES:
        gateway.deny()
    if gateway.native_finance_invoice_install_problem() is not None:
        gateway.deny()
    return settings, view, role


DOCUMENTS = {
    finance_contract.INVOICE_KIND: finance_contract.INVOICE_DOCTYPE,
    finance_contract.PAYMENT_KIND: finance_contract.PAYMENT_DOCTYPE,
}


def _digest_fields(payload):
    fields = {}
    for name, value in payload.items():
        if name == "operation_key" or name == "kind":
            continue
        if isinstance(value, float):
            fields[name] = format(value, ".6f")
        elif isinstance(value, list):
            fields[name] = "[" + ";".join(
                "|".join(
                    f"{key}={format(item[key], '.6f')}"
                    if isinstance(item.get(key), float)
                    else f"{key}={item.get(key)}"
                    for key in sorted(item)
                )
                for item in value
            ) + "]"
        else:
            fields[name] = "" if value is None else str(value)
    return fields


def _prepare_invoice(detail, payload):
    """The server-resolved invoice body: rates, accounts and totals are ours."""

    totals = finance_contract.invoice_totals(detail, payload)
    income_accounts = detail.get("income_accounts") or {}
    cost_centers = detail.get("cost_centers") or {}
    items = detail.get("items") or {}
    lines = []
    for priced in totals["lines"]:
        code = priced["item_code"]
        unit = (items.get(code) or {}).get("stock_uom")
        lines.append(
            {
                "item_code": code,
                "qty": priced["qty"],
                "rate": priced["rate"],
                "amount": priced["amount"],
                "price_list_rate": priced["rate"],
                "uom": unit,
                "stock_uom": unit,
                "income_account": income_accounts.get(code),
                "cost_center": cost_centers.get(code)
                or detail.get("cost_center"),
            }
        )
    deductions = []
    if totals["discount"] > 0:
        # The discount rides the child row only; the account is the invoice's
        # own income account, never an invented write-off account.
        deductions.append(
            {
                "account": income_accounts.get(payload["items"][0]["item_code"]),
                "cost_center": detail.get("cost_center"),
                "amount": totals["discount"],
            }
        )
    return {
        "kind": finance_contract.INVOICE_KIND,
        "customer": payload["customer"],
        "company": detail.get("company"),
        "currency": detail.get("currency"),
        "conversion_rate": 1.0,
        "selling_price_list": payload["selling_price_list"],
        "due_date": payload["due_date"],
        "posting_date": detail.get("today"),
        "update_stock": finance_contract.PINNED_UPDATE_STOCK,
        "debit_to": detail.get("receivable_account"),
        "cost_center": detail.get("cost_center"),
        "taxes": [],
        "discount": totals["discount"],
        "deductions": deductions,
        "items": lines,
    }


def _prepare_payment(detail, payload):
    invoice = detail.get("invoice") or {}
    mode = detail.get("mode") or {}
    return {
        "kind": finance_contract.PAYMENT_KIND,
        "payment_type": "Receive",
        "party_type": "Customer",
        "party": invoice.get("customer"),
        "company": detail.get("company"),
        "currency": detail.get("currency"),
        "paid_from": detail.get("receivable_account"),
        "paid_to": mode.get("account"),
        "paid_amount": payload["amount"],
        "received_amount": payload["amount"],
        "source_exchange_rate": 1.0,
        "target_exchange_rate": 1.0,
        "posting_date": detail.get("today"),
        "mode_of_payment": payload["mode_of_payment"],
        "reference_no": payload.get("reference_no"),
        "reference_date": detail.get("today"),
        "references": [
            {
                "reference_doctype": finance_contract.INVOICE_DOCTYPE,
                "reference_name": entry["invoice"],
                "allocated_amount": entry["amount"],
                "outstanding_amount": invoice.get("outstanding_amount"),
                "total_amount": invoice.get("grand_total"),
            }
            for entry in payload["allocations"]
        ],
    }


def _receipt_kwargs(payload, reference, expected, prepared):
    if payload["kind"] == finance_contract.PAYMENT_KIND:
        return {
            "kind": finance_contract.PAYMENT_KIND,
            "reference": reference,
            "invoice": payload["invoice"],
            "customer": (prepared or {}).get("party") or "",
            "amount": payload["amount"],
            "mode_of_payment": payload["mode_of_payment"],
            "status": expected.get("status")
            or expected.get("unchanged_status")
            or "",
        }
    return {
        "kind": finance_contract.INVOICE_KIND,
        "reference": reference,
        "invoice": reference,
        "customer": payload["customer"],
        "amount": expected["grand_total"],
        "status": expected["status"],
    }


def _finish_fence(gateway, claim, payload, reference, expected, prepared):
    """Encode the receipt, commit the native write, then append the terminal.

    The receipt is encoded by the contract codec before the site commit.
    On encoder refusal the caller attempts to mark the key ``UNKNOWN`` and
    then attempts rollback. If rollback fails, ``RollbackFailed`` escapes;
    the native transaction outcome is not established.

    The fence spans all three steps; the ``FOR UPDATE`` row locks do not, so the
    native commit and the terminal append are never one transaction, and a
    failure after the commit is uncertain rather than retryable. A native commit
    failure is itself uncertain: the commit may have applied before it raised,
    and the caller's fallback ``UNKNOWN`` marker is a best-effort append that can
    fail or be interrupted. A terminal append failure leaves the outcome
    unresolved as well: the append may never have landed, leaving the key
    ``DISPATCHED``, or it may have been durable before the error surfaced,
    leaving ``COMMITTED`` with the receipt. There is no ``ABORTED`` terminal, no
    automatic recovery and no unlock: an unresolved ``DISPATCHED`` or
    ``UNKNOWN`` row locks the whole site for every actor until an operator
    reconciles it.
    """

    receipt = finance_contract.encode_receipt(
        **_receipt_kwargs(payload, reference, expected, prepared)
    )
    gateway.commit()
    claim.commit(receipt)
    return receipt


def _success(gateway, payload, reference, ack_token, expected):
    try:
        if payload["kind"] == finance_contract.PAYMENT_KIND:
            body = {
                "status": RECEIVED_RESULT,
                "payment": reference,
                "invoice": payload["invoice"],
                "outstanding": expected["outstanding_after"],
                "ackToken": ack_token,
            }
        else:
            body = {
                "status": SUBMITTED_RESULT,
                "invoice": reference,
                "total": expected["grand_total"],
                "ackToken": ack_token,
            }
        gateway.strip_message_channels()
        return gateway.respond_write(HTTP_OK, body)
    except Exception as exc:
        raise SuccessUncertain() from exc


def _prepare_locked_payment_settlement(gateway, current, payload, prepared, kind):
    settlement = gateway.payment_settlement_facts(
        payload["invoice"], (current.get("mode") or {}).get("account"),
        payload["amount"], payload["allocations"][0]["amount"],
        payload["mode_of_payment"],
    )
    if (
        not isinstance(settlement, dict)
        or settlement.get("company") != current.get("company")
        or settlement.get("currency") != current.get("currency")
        or settlement.get("customer") != (current.get("invoice") or {}).get("customer")
    ):
        raise finance_contract.FinanceTargetNotEligible()
    settlement["reference_no"] = payload.get("reference_no") or ""
    settlement["reference_date"] = current.get("today")
    prepared.update({
        "company": settlement["company"],
        "currency": settlement["currency"],
        "party": settlement["customer"],
        "paid_from": settlement["receivable_account"],
        "paid_to": settlement["mode_account"],
        "paid_amount": float(settlement["outstanding"]),
        "received_amount": float(settlement["outstanding"]),
    })
    prepared["references"][0]["allocated_amount"] = float(settlement["outstanding"])
    prepared["references"][0]["outstanding_amount"] = float(settlement["outstanding"])
    if finance_contract.prepared_problem(kind, prepared) is not None:
        raise finance_contract.FinanceTargetNotEligible()
    return settlement


def _post_shared_sit_payment(gateway, payload, actor, deployment_id, reauthorize, *, read_detail):
    """Post under the slot lock; caller supplies authorized, fence-free detail."""
    try:
        lock_profile = gateway.finance_payment_lock_profile()
        gateway.reset_native_read_snapshot()
        sit_payment_slot.lock_slot(gateway, deployment_id)
        gateway.lock_finance_invoice(payload["invoice"])
        gateway.lock_finance_payment_ledger_ranges(payload["invoice"], lock_profile)
        if reauthorize() != actor:
            raise patient_write.WriteUncertain()
        if (
            gateway.native_finance_can_write(finance_contract.PAYMENT_DOCTYPE) is not True
            or gateway.native_finance_can_submit(finance_contract.PAYMENT_DOCTYPE) is not True
            or gateway.native_finance_can_read_invoice(payload["invoice"]) is not True
        ):
            raise finance_contract.FinanceTargetNotEligible()
        current = read_detail()
        if current is None or finance_contract.payment_problems(current, payload):
            raise finance_contract.FinanceTargetNotEligible()
        expected = finance_contract.expected_payment(current, payload)
        prepared = _prepare_payment(current, payload)
        kind = finance_contract.PAYMENT_KIND
        if finance_contract.prepared_problem(kind, prepared) is not None:
            raise finance_contract.FinanceTargetNotEligible()
        settlement = _prepare_locked_payment_settlement(
            gateway, current, payload, prepared, kind
        )
        reference = gateway.create_native_payment_entry(prepared)
        if gateway.verify_full_payment_effects(reference, settlement) is not True:
            raise patient_write.WriteUncertain()
        receipt = finance_contract.encode_receipt(
            **_receipt_kwargs(payload, reference, expected, prepared)
        )
        sit_payment_slot.consume_slot(
            gateway, deployment_id, actor, payload["operation_key"], receipt
        )
        try:
            gateway.commit()
        except Exception as exc:
            raise CommitUncertain() from exc
        return reference, receipt, expected
    except BaseException:
        _rollback_or_raise(gateway)
        raise


def _perform(
    gateway,
    body,
    csrf_token,
    *,
    kind,
    allowed_codes,
    validate,
    read_detail,
    problems,
    expected,
    prepare,
    mutate,
    read_facts,
):
    """Run one finance operation with the shared gate/fence/re-read order."""

    settings, view, role = _shared_gate(gateway, csrf_token, allowed_codes)
    try:
        payload = validate(body)
    except finance_contract.FinanceContractError:
        return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)

    actor = view.user
    if gateway.native_finance_can_write(DOCUMENTS[kind]) is not True:
        gateway.deny()

    try:
        detail = read_detail(gateway, payload, settings)
    except (patient_write.WriteLocked, patient_write.StoreUnavailable):
        return _locked_response(gateway)
    if detail is None:
        return _locked_response(gateway)

    prepared = prepare(detail, payload)
    refused = _refusal(gateway, problems(detail, payload))
    if refused is not None:
        return refused
    if finance_contract.prepared_problem(kind, prepared) is not None:
        return _respond_error(gateway, HTTP_REFUSED, VALIDATION_CODE)

    expected_effects = expected(detail, payload)
    try:
        digest = finance_contract.operation_digest(
            settings.epoch_secret,
            kind=kind,
            operation_key=payload["operation_key"],
            fields=_digest_fields(payload),
        )
        budget_ok = _budget_remaining(gateway, kind)
        if budget_ok and kind != finance_contract.PAYMENT_KIND:
            baseline = gateway.native_finance_baseline(
                kind, payload.get("invoice")
            )
        else:
            baseline = None
    except finance_contract.FinanceContractError:
        return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
    except (
        patient_write.StoreUnavailable,
        patient_write.WriteUncertain,
        patient_write.WriteLocked,
    ):
        return _locked_response(gateway)
    if not budget_ok:
        return _locked_response(gateway)

    reference = None
    try:
        fence = (
            gateway.finance_payment_lease
            if kind == finance_contract.PAYMENT_KIND
            else gateway.finance_write_fence
        )
        with fence(
            actor, kind, payload["operation_key"], digest
        ) as held:
            claim = None if kind == finance_contract.PAYMENT_KIND else held
            try:
                _require_budget(gateway, kind)
                if kind == finance_contract.PAYMENT_KIND:
                    lock_profile = gateway.finance_payment_lock_profile()
                gateway.reset_native_read_snapshot()
                if kind == finance_contract.PAYMENT_KIND:
                    gateway.lock_finance_invoice(payload["invoice"])
                    gateway.lock_finance_payment_ledger_ranges(
                        payload["invoice"], lock_profile
                    )
                fence_settings, fence_view, fence_role = _shared_gate(
                    gateway, csrf_token, allowed_codes
                )
                if fence_view.user != actor:
                    raise patient_write.WriteUncertain()
                if fence_role not in allowed_codes:
                    gateway.deny()
                if kind == finance_contract.PAYMENT_KIND and (
                    gateway.native_finance_can_write(finance_contract.PAYMENT_DOCTYPE) is not True
                    or gateway.native_finance_can_submit(finance_contract.PAYMENT_DOCTYPE) is not True
                    or gateway.native_finance_can_read_invoice(payload["invoice"]) is not True
                ):
                    raise finance_contract.FinanceTargetNotEligible()
                current = read_detail(gateway, payload, fence_settings)
                if current is None or problems(current, payload):
                    raise finance_contract.FinanceTargetNotEligible()
                expected_effects = expected(current, payload)
                prepared = prepare(current, payload)
                if finance_contract.prepared_problem(kind, prepared) is not None:
                    raise finance_contract.FinanceTargetNotEligible()
                if kind == finance_contract.PAYMENT_KIND:
                    settlement = _prepare_locked_payment_settlement(
                        gateway, current, payload, prepared, kind
                    )
                    claim = held.dispatch()
                reference = mutate(gateway, prepared)
                if kind == finance_contract.PAYMENT_KIND:
                    if gateway.verify_full_payment_effects(reference, settlement) is not True:
                        raise patient_write.WriteUncertain()
                else:
                    facts = read_facts(gateway, reference, expected_effects, baseline)
                    if finance_contract.side_effect_problem(facts, expected_effects) is not None:
                        raise patient_write.WriteUncertain()
                receipt = _finish_fence(
                    gateway,
                    claim,
                    payload,
                    reference,
                    expected_effects,
                    prepared,
                )
            except (
                finance_contract.FinanceTargetNotEligible,
                finance_contract.FinanceBudgetExhausted,
            ):
                _rollback_or_raise(gateway)
                raise
            except (
                patient_write.WriteLocked,
                patient_write.WriteConflict,
                patient_write.StoreUnavailable,
                patient_write.WriteUncertain,
                patient_write.UnsafeSideEffect,
            ):
                _rollback_or_raise(gateway)
                raise
            except Exception:
                if claim is not None:
                    _mark_unknown(
                        claim,
                        "native finance write outcome not established",
                    )
                _rollback_or_raise(gateway)
                raise patient_write.WriteUncertain() from None
    except finance_contract.FinanceTargetNotEligible:
        return _locked_response(gateway)
    except finance_contract.FinanceBudgetExhausted:
        return _locked_response(gateway)
    except patient_write.WriteLocked:
        return _locked_response(gateway)
    except patient_write.WriteConflict:
        return _respond_error(gateway, HTTP_CONFLICT, CONFLICT_CODE)
    except patient_write.StoreUnavailable:
        return _locked_response(gateway)
    except patient_write.WriteUncertain:
        return _locked_response(gateway)
    except patient_write.UnsafeSideEffect:
        gateway.deny()

    try:
        ack_token = finance_contract.ack_token(
            settings.epoch_secret,
            gateway.site,
            actor,
            kind,
            payload["operation_key"],
            receipt,
        )
        return _success(gateway, payload, reference, ack_token, expected_effects)
    except (SuccessUncertain, finance_contract.FinanceContractError):
        _latch_or_raise(
            gateway,
            actor,
            kind,
            payload["operation_key"],
            "post-commit finance write response construction failed",
        )
        return _locked_response(gateway)


def save_invoice_draft(gateway, body, csrf_token=None):
    """Return the server-resolved invoice preview; nothing is persisted."""

    settings, _view, _role = _invoice_gate(gateway, csrf_token)
    try:
        payload = finance_contract.validate_invoice(body)
    except finance_contract.FinanceContractError:
        return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)

    if gateway.native_finance_can_write(finance_contract.INVOICE_DOCTYPE) is not True:
        gateway.deny()

    try:
        detail = gateway.native_finance_invoice_detail(
            payload, config.invoice_discount_policy(gateway.setting)
        )
    except Exception:
        # Nothing has been dispatched yet; an unreadable target is a refusal.
        gateway.deny()
    if detail is None:
        gateway.deny()
    _deny_unreadable_masters(gateway, detail, payload)

    refused = _refusal(
        gateway, finance_contract.invoice_problems(detail, payload)
    )
    if refused is not None:
        return refused
    prepared = _prepare_invoice(detail, payload)
    if (
        finance_contract.prepared_problem(
            finance_contract.INVOICE_KIND, prepared
        )
        is not None
    ):
        return _respond_error(gateway, HTTP_REFUSED, VALIDATION_CODE)

    totals = finance_contract.invoice_totals(detail, payload)
    return gateway.respond_write(
        HTTP_OK,
        {
            "status": PREVIEW_RESULT,
            "customer": payload["customer"],
            "currency": detail.get("currency"),
            "company": detail.get("company"),
            "selling_price_list": payload["selling_price_list"],
            "due_date": payload["due_date"],
            "lines": totals["lines"],
            "net_total": totals["net_total"],
            "discount": totals["discount"],
            "discount_available": detail.get("discount_available") is True,
            "total_taxes": totals["total_taxes"],
            "total": totals["grand_total"],
        },
    )


def submit_invoice(gateway, body, csrf_token=None):
    """Create and submit exactly one sales invoice through the native lane."""

    settings, _view, role = _invoice_gate(gateway, csrf_token)
    if role not in INVOICE_ROLE_CODES:
        gateway.deny()
    try:
        payload = finance_contract.validate_invoice(body)
    except finance_contract.FinanceContractError:
        return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)

    if gateway.native_finance_can_write(finance_contract.INVOICE_DOCTYPE) is not True:
        gateway.deny()
    if gateway.native_finance_can_submit(finance_contract.INVOICE_DOCTYPE) is not True:
        gateway.deny()

    try:
        detail = gateway.native_finance_invoice_detail(
            payload, config.invoice_discount_policy(gateway.setting)
        )
    except Exception:
        # Nothing has been dispatched yet; an unreadable target is a refusal.
        gateway.deny()
    if detail is None:
        gateway.deny()
    _deny_unreadable_masters(gateway, detail, payload)

    prepared = _prepare_invoice(detail, payload)
    refused = _refusal(gateway, finance_contract.invoice_problems(detail, payload))
    if refused is not None:
        return refused
    if (
        finance_contract.prepared_problem(
            finance_contract.INVOICE_KIND, prepared
        )
        is not None
    ):
        return _respond_error(gateway, HTTP_REFUSED, VALIDATION_CODE)

    expected = finance_contract.expected_invoice(detail, payload)
    try:
        reference = gateway.create_and_submit_native_sales_invoice(prepared)
        facts = gateway.native_finance_invoice_posted_facts(reference, expected)
        if (
            facts is None
            or finance_contract.side_effect_problem(facts, expected) is not None
        ):
            raise patient_write.WriteUncertain()
        gateway.commit()
    except Exception:
        # The insert/submit may have reached the installed controller; never
        # claim that nothing changed.
        _rollback_or_raise(gateway)
        return _respond_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)

    gateway.strip_message_channels()
    return gateway.respond_write(
        HTTP_OK,
        {
            "status": SUBMITTED_RESULT,
            "invoice": reference,
            "total": facts["grand_total"],
        },
    )


def _receive_shared_sit_payment(gateway, body, csrf_token=None):
    """Prepare a shared-slot payment without routing public requests."""
    settings, view, _role = _shared_sit_payment_gate(gateway, csrf_token)
    try:
        payload = finance_contract.validate_payment(body)
    except finance_contract.FinanceContractError:
        return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
    if gateway.native_finance_settlement_verified() is not True:
        return _locked_response(gateway)
    deployment_id = sit_payment_slot.shared_sit_payment_identity(gateway)
    if deployment_id != sit_payment_slot.DEPLOYMENT_ID:
        return _locked_response(gateway)
    actor = view.user

    def reauthorize():
        _settings, current_view, _current_role = _shared_sit_payment_gate(
            gateway, csrf_token
        )
        if sit_payment_slot.shared_sit_payment_identity(gateway) != deployment_id:
            raise patient_write.WriteUncertain()
        return current_view.user

    try:
        reference, receipt, expected = _post_shared_sit_payment(
            gateway, payload, actor, deployment_id, reauthorize,
            read_detail=lambda: gateway.shared_sit_finance_payment_detail(payload),
        )
    except CommitUncertain:
        return _respond_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)
    except (
        finance_contract.FinanceTargetNotEligible,
        finance_contract.FinanceBudgetExhausted,
        sit_payment_slot.SlotUnavailable,
        patient_write.WriteLocked,
        patient_write.WriteConflict,
        patient_write.StoreUnavailable,
        patient_write.WriteUncertain,
    ):
        return _locked_response(gateway)

    try:
        token = finance_contract.ack_token(
            settings.epoch_secret, gateway.site, actor,
            finance_contract.PAYMENT_KIND, payload["operation_key"], receipt,
        )
        return _success(gateway, payload, reference, token, expected)
    except (SuccessUncertain, finance_contract.FinanceContractError):
        return _respond_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)


class _Refused(Exception):
    """A deterministic pre-dispatch refusal: roll back, then return this safe code."""

    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


def _receive_native_payment(gateway, body, csrf_token=None):
    """Receive one full-balance payment using native auth and transaction locks.

    Deterministic refusals before dispatch roll back and return a safe 422/403.
    Any exception at or after dispatch rolls back and returns the generic
    uncertain envelope, so the browser-wide pending marker is never left behind
    for a write that may have landed.
    """
    _settings, view, _role = _write_authority(
        gateway, PAYMENT_ROLE_CODES, csrf_token
    )
    try:
        payload = finance_contract.validate_payment(body)
    except finance_contract.FinanceContractError:
        return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)

    if (
        gateway.native_finance_payment_install_problem() is not None
        or gateway.native_finance_can_write(finance_contract.PAYMENT_DOCTYPE) is not True
        or gateway.native_finance_can_submit(finance_contract.PAYMENT_DOCTYPE) is not True
        or gateway.native_finance_can_read_invoice(payload["invoice"]) is not True
        or gateway.native_doctype_can_read(GL_ENTRY_DOCTYPE) is not True
        or gateway.native_doctype_can_read(PAYMENT_LEDGER_DOCTYPE) is not True
    ):
        gateway.deny()

    actor = view.user
    dispatched = False

    def native_authority_holds():
        return (
            gateway.native_finance_can_write(finance_contract.PAYMENT_DOCTYPE) is True
            and gateway.native_finance_can_submit(finance_contract.PAYMENT_DOCTYPE) is True
            and gateway.native_finance_can_read_invoice(payload["invoice"]) is True
            and gateway.native_doctype_can_read(GL_ENTRY_DOCTYPE) is True
            and gateway.native_doctype_can_read(PAYMENT_LEDGER_DOCTYPE) is True
        )

    def reauthorize():
        _settings, current_view, current_role = _write_authority(
            gateway, PAYMENT_ROLE_CODES, csrf_token
        )
        if current_role not in PAYMENT_ROLE_CODES:
            raise _Refused(HTTP_FORBIDDEN, DENIED_CODE)
        return current_view.user

    try:
        # This preflight is read-only. The locked re-read and settlement facts
        # below are authoritative; the preflight only gives a named refusal.
        detail = gateway.shared_sit_finance_payment_detail(payload)
        if detail is None:
            return _locked_response(gateway)
        refused = _refusal(
            gateway, finance_contract.payment_problems(detail, payload)
        )
        if refused is not None:
            return refused
        prepared = _prepare_payment(detail, payload)
        if finance_contract.prepared_problem(
            finance_contract.PAYMENT_KIND, prepared
        ) is not None:
            return _respond_error(gateway, HTTP_REFUSED, VALIDATION_CODE)

        lock_profile = gateway.finance_payment_lock_profile()
        gateway.reset_native_read_snapshot()
        gateway.lock_finance_invoice(payload["invoice"])
        gateway.lock_finance_payment_ledger_ranges(
            payload["invoice"], lock_profile
        )
        if reauthorize() != actor:
            raise _Refused(HTTP_FORBIDDEN, DENIED_CODE)
        if not native_authority_holds():
            raise _Refused(HTTP_FORBIDDEN, DENIED_CODE)

        current = gateway.shared_sit_finance_payment_detail(payload)
        if current is None:
            raise _Refused(HTTP_UNPROCESSABLE, VALIDATION_CODE)
        if finance_contract.payment_problems(current, payload):
            raise _Refused(HTTP_UNPROCESSABLE, VALIDATION_CODE)
        expected = finance_contract.expected_payment(current, payload)
        prepared = _prepare_payment(current, payload)
        settlement = _prepare_locked_payment_settlement(
            gateway, current, payload, prepared, finance_contract.PAYMENT_KIND
        )
        dispatched = True
        reference = gateway.create_native_payment_entry(prepared)
        if gateway.verify_full_payment_effects(reference, settlement) is not True:
            raise patient_write.WriteUncertain()
        gateway.commit()
    except Exception as exc:
        _rollback_or_raise(gateway)
        if dispatched:
            return _respond_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)
        if isinstance(exc, _Refused):
            return _respond_error(gateway, exc.status, exc.code)
        if isinstance(exc, finance_contract.FinanceTargetNotEligible):
            return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
        if gateway.is_native_permission_denial(exc):
            raise
        if isinstance(exc, (
            patient_write.WriteLocked,
            patient_write.WriteConflict,
            patient_write.StoreUnavailable,
            patient_write.WriteUncertain,
        )):
            return _locked_response(gateway)
        return _respond_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)

    try:
        gateway.strip_message_channels()
        return gateway.respond_write(
            HTTP_OK,
            {
                "status": RECEIVED_RESULT,
                "payment": reference,
                "invoice": payload["invoice"],
                "outstanding": expected["outstanding_after"],
            },
        )
    except Exception:
        return _respond_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)


def _visit_payment_actor(gateway, csrf_token, *, current_actor=False):
    selected = production_read.authorize_if_selected(
        gateway, PAYMENT_ROLE_CODES, strict_selection=True, current_actor=current_actor,
        include_roles=True,
    )
    if selected is None:
        gateway.deny()
    settings, view, role, roles = selected
    session = gateway.frappe.session
    if (
        role not in PAYMENT_ROLE_CODES or view.user == write_fence.LATCH_ACTOR
        or view.user != session.user or view.sid != session.sid
        or not gateway.csrf_token_valid(csrf_token) or session.data.get("impersonated_by")
        or session.data.get("audit_user")
        or set(roles) != set(gateway.frappe.permissions.get_roles(view.user, with_standard=False))
    ):
        gateway.deny()
    return settings, view.user, view.sid


def _receive_visit_payment(gateway, body, csrf_token):
    binding = _visit_payment_actor(gateway, csrf_token)
    try:
        payload = finance_contract.validate_visit_payment(body)
    except finance_contract.FinanceContractError:
        return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
    if (
        not visit_settlement.payment_authority(gateway)
        or gateway.native_finance_can_read_invoice(payload["invoice"]) is not True
    ):
        gateway.deny()

    dispatched = False
    stage = "review"
    try:
        # Start with the invoice lock before any ordinary reads of settlement
        # facts. A second call through this lane must see the preceding write.
        gateway.reset_native_read_snapshot()
        invoice = visit_settlement.lock_invoice(gateway, payload["invoice"])
        if (
            _visit_payment_actor(gateway, csrf_token, current_actor=True) != binding
            or not visit_settlement.payment_authority(gateway)
        ):
            gateway.deny()
        actor = binding[1]
        # Exact locked SI comes from the write transaction. Inspect bounded
        # competing documents on a fresh snapshot after taking that lock.
        with invoice_review_transaction(gateway.frappe):
            scope = doctor_billing_handoff_source.authorize_shared_handoff_scope(gateway, actor)
            detail, identity = visit_settlement.payment_detail(gateway, invoice, scope["company"], payload)
        bank = None
        if payload["mode_of_payment"] == finance_contract.WIRE_TRANSFER_MODE:
            from clinic_ui.runtime.transfer_destinations import resolve_destination

            if not detail["today"] or payload["reference_date"] > detail["today"]:
                raise finance_contract.FinanceTargetNotEligible()
            # Resolve the reviewed destination on the locking/write connection.
            stage = "destination"
            bank = resolve_destination(gateway, detail["company"], payload["destination"],
                                       payload["destination_revision"])
            stage = "review"
            detail["mode"] = {"exists": True, "accepted": True, "account": bank.account}
        prepared = _prepare_payment(detail, payload)
        if bank is not None:
            prepared.update(bank_account=bank.name, reference_date=payload["reference_date"])
        if (
            finance_contract.payment_problems(detail, payload)
            or finance_contract.prepared_problem(finance_contract.PAYMENT_KIND, prepared) is not None
        ):
            raise finance_contract.FinanceTargetNotEligible()
        dispatched = True
        stage = "insert"
        reference = gateway.create_native_payment_entry(prepared)
        stage = "verification"
        visit_settlement.verify_payment(gateway, reference, prepared, identity, actor)
        stage = "commit"
        gateway.commit()
    except Exception as exc:
        try:
            _rollback_or_raise(gateway)
        except RollbackFailed as rollback_error:
            log_uncertain(gateway, "rollback", rollback_error.__cause__)
            raise
        if not dispatched:
            if gateway.is_native_permission_denial(exc):
                raise
            if isinstance(exc, LinkedEncounterError):
                return _respond_error(gateway, HTTP_FORBIDDEN, DENIED_CODE)
            if isinstance(exc, finance_contract.FinanceTargetNotEligible):
                return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
        log_uncertain(gateway, stage, exc)
        return _respond_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)

    try:
        gateway.strip_message_channels()
        return gateway.respond_write(HTTP_OK, {
            "status": RECEIVED_RESULT, "payment": reference, "invoice": payload["invoice"],
            "outstanding": 0,
        })
    except Exception as exc:
        log_uncertain(gateway, "post_commit_response", exc)
        return _respond_error(gateway, HTTP_CONFLICT, UNCERTAIN_CODE)


def receive_payment(gateway, body, csrf_token=None):
    """Receive one payment against one submitted invoice."""
    if (
        gateway.site != sit_payment_slot.SITE and gateway.setting(production_read.ENABLED) is True
        and not (
            gateway.native_doctype_can_read(GL_ENTRY_DOCTYPE) is True
            and gateway.native_doctype_can_read(PAYMENT_LEDGER_DOCTYPE) is True
        )
    ):
        return _receive_visit_payment(gateway, body, csrf_token)
    return _receive_native_payment(gateway, body, csrf_token)


def acknowledge(gateway, body, csrf_token=None):
    """One-shot acknowledgement of a committed finance operation."""

    common._authorize_finance_base(
        gateway, INVOICE_ROLE_CODES | PAYMENT_ROLE_CODES, csrf_token
    )
    try:
        payload = finance_contract.validate_ack(body)
    except finance_contract.FinanceContractError:
        if sit_payment_slot.payment_lane(gateway) == "shared_slot_v1":
            _shared_sit_payment_ack_gate(gateway, csrf_token)
        else:
            common.authorize_finance_write(
                gateway, INVOICE_ROLE_CODES | PAYMENT_ROLE_CODES, csrf_token
            )
        return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)

    if (
        payload["kind"] == finance_contract.PAYMENT_KIND
        and sit_payment_slot.payment_lane(gateway) == "shared_slot_v1"
    ):
        settings, view, _role = _shared_sit_payment_ack_gate(gateway, csrf_token)
        try:
            status = sit_payment_slot.verify_slot_ack(
                gateway, sit_payment_slot.DEPLOYMENT_ID, settings.epoch_secret,
                view.user, payload["operation_key"], payload["ack_token"],
            )
        except sit_payment_slot.SlotUnavailable:
            return _locked_response(gateway)
        if status == "acked":
            return gateway.respond_write(HTTP_OK, {"acknowledged": True})
        if status == "invalid":
            return _respond_error(gateway, HTTP_CONFLICT, CONFLICT_CODE)
        if status != "not_owned":
            return _locked_response(gateway)

    settings, view, _role = common.authorize_finance_write(
        gateway, INVOICE_ROLE_CODES | PAYMENT_ROLE_CODES, csrf_token
    )
    try:
        status = gateway.acknowledge_finance_write(
            settings.epoch_secret,
            view.user,
            payload["kind"],
            payload["operation_key"],
            payload["ack_token"],
        )
    except finance_contract.FinanceContractError:
        return _respond_error(gateway, HTTP_UNPROCESSABLE, VALIDATION_CODE)
    except (
        patient_write.WriteLocked,
        patient_write.StoreUnavailable,
        patient_write.WriteUncertain,
    ):
        return _locked_response(gateway)
    if status != "acked":
        return _respond_error(gateway, HTTP_CONFLICT, CONFLICT_CODE)
    return gateway.respond_write(HTTP_OK, {"acknowledged": True})


# -- read surface ----------------------------------------------------------
#
# Converted-workflow inspection only. Nothing here resolves write authority,
# reads an amount, line or rate, or dispatches a native mutation. The read lane
# is independent of the finance write flag: turning writes off must not hide an
# invoice that already exists.


def _strict_text(value, max_length):
    """Bounded, control-free text without surrounding whitespace, else ``None``."""

    if not is_valid_text(value, max_length) or value != value.strip():
        return None
    return value


def _invoice_read_gate(gateway):
    """Authenticated/no-store gate for the invoice read surface.

    It requires the authenticated session, a finance clinic role and the exact
    approved development site. Every record read afterwards still needs the
    current user's own native Sales Invoice read permission and field rights.
    """

    _settings, _view, role = common.authorize(gateway, INVOICE_ROLE_CODES)
    if role not in INVOICE_ROLE_CODES:
        gateway.deny()
    if aliases.native_read_scope_enabled(gateway) is not True:
        gateway.deny()


def _invoice_item(gateway, invoice_id):
    """Return the three-field item for one readable invoice, or ``None``."""

    try:
        detail = gateway.native_finance_invoice_view(invoice_id)
    except Exception:
        return None
    if not isinstance(detail, dict):
        return None
    name = detail.get("invoice_id")
    status = detail.get("status")
    docstatus = detail.get("docstatus")
    if name is None or status is None:
        return None
    if _strict_text(name, finance_contract.MAX_TEXT_LENGTH) is None:
        return None
    if name != invoice_id:
        return None
    if _strict_text(status, MAX_INVOICE_STATUS_LENGTH) is None:
        return None
    if (
        not isinstance(docstatus, int)
        or isinstance(docstatus, bool)
        or docstatus not in (0, 1, 2)
    ):
        return None
    return {
        "invoice_id": name,
        "status": status,
        "docstatus": docstatus,
    }


def view(gateway, invoice_id=None):
    """Return one readable invoice's native id, status and docstatus.

    The caller supplies a native docname; only the identifier it supplied is
    echoed back. No customer, item, quantity or amount is returned. A
    malformed, unknown or unreadable value is a 403.
    """

    _invoice_read_gate(gateway)
    if _strict_text(invoice_id, finance_contract.MAX_TEXT_LENGTH) is None:
        gateway.deny()
    item = _invoice_item(gateway, invoice_id)
    if item is None:
        gateway.deny()
    return {"invoice": item}


def invoices(gateway, customer=None):
    """Return the readable recent invoices for one Customer.

    Discovery is bounded and permission-filtered: the caller's own native
    Customer read authority is required before the query, the list is read
    through the framework's permission-filtered ``get_list``, each row is
    re-checked under the caller's own native Sales Invoice read authority, and
    an over-full, malformed or duplicated page refuses the whole read rather
    than returning a partial list. This is enough to inspect an unknown submit
    outcome without a fence receipt.
    """

    _invoice_read_gate(gateway)
    if _strict_text(customer, finance_contract.MAX_TEXT_LENGTH) is None:
        gateway.deny()
    if (
        gateway.native_doctype_can_read(finance_contract.CUSTOMER_DOCTYPE, customer)
        is not True
    ):
        gateway.deny()
    try:
        names = gateway.native_finance_invoice_names(
            customer, MAX_NATIVE_INVOICES
        )
    except Exception:
        gateway.deny()
    if not isinstance(names, (list, tuple)):
        gateway.deny()

    items = []
    seen = set()
    for name in names:
        if _strict_text(name, finance_contract.MAX_TEXT_LENGTH) is None:
            gateway.deny()
        if name in seen:
            gateway.deny()
        seen.add(name)
        item = _invoice_item(gateway, name)
        if item is None:
            gateway.deny()
        items.append(item)
    return {"items": items}

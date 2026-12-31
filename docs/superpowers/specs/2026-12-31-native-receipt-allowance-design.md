# Native PO receipt allowance

Pharmacy must be able to enter what arrived against an open PO child,
including more than the ordinary remainder. Display the mapped remainder
as a reference, not a promise that posting will succeed. Preserve the
reviewed quantity, lot split, amount and distinct confirmation before
posting. A saved draft is not stock or evidence of permission to post.

## Approaches

Keeping the current cap prevents legitimate over-receipt. Copying Item
fallbacks, role checks and rounding into Clinic would diverge from ERPNext.
Use the approved third option: ERPNext's native Purchase Receipt submit
decides cumulative tolerance and role exceptions. Never override its
decision. Keep the mapper, exact source revision, permissions, duplicate
and allocation checks, and stock/accounting reconciliation for both
automatic batches and manual lots. Do not reopen fulfilled lines.

Only a definite native rejection may be shown as rejected. Preserve
readback-first handling of ambiguous outcomes. No new endpoint, role,
custom tolerance rule, global setting change or production deployment.

## Acceptance

Use the existing private UAT and isolated synthetic items only. Record
the original Item allowance and verify the effective native settings.
Temporarily set only the test Item to 20%, one item at a time, during
its backed-up test window. Keep the global setting and roles unchanged.
For independent open orders of 5 Nos, test 6 allowed and 7 denied, plus
the zero-allowance control. Use Clinic UI for all business transactions.
Verify the actual receipt, PO child, lots, Bin, stock and accounting
effects independently. Restore and read back the original setting after
each window, including on failure; never replay ambiguous writes.

## Approved rejection message

Generic HTTP 417 does not identify the native rule that rejected a receipt.
Keep the error sanitizer and its generic fallback. Only ERPNext's
`OverAllowanceError` during receipt submission may produce the fixed
`OVER_RECEIPT_ALLOWANCE` code. Show “จำนวนรับสินค้าเกินเกณฑ์ที่ ERPNext อนุญาต”
or its English equivalent. Never forward exception text, parse a user-supplied
reason, or calculate the limit in Clinic. Keep the original rollback path.

Use fresh orders for all six cases. Preserve the earlier unclassified HTTP
417 and draft as separate evidence, not a classified denial or a retry target.

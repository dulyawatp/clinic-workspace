# Pharmacy preparation and grouped handover

Keep whole prescription lines and native documents. Never group by SKU. No new grants, SQL, custom locking, or changes to ERPNext. Retain the single-line contract.

- [x] `runtime/dispensing_orders.py`, `dispensing_preparation.py`, `dispensing_pick.py`: reproduce the billed-order exclusion. Verify the submitted SI, matching source, release evidence and remaining quantity without requiring settlement for preparation. Reject returns, stale versions and completed lines.
- [x] `runtime/dispensing_handover.py`, `dispensing_delivery.py`: unit-test two picks mapping to one DN, including repeated SKU and aggregate Bin demand. Lock and recheck selected lines, submit once, reload and reconcile exact children, sibling counters and stock. Reject stale or duplicate selections and ambiguous recovery.
- [x] `endpoints/dispensing.py`, `app/src/transport/native/dispensing.ts`, `NativePaidHandover.tsx`: confirm `{invoice, selections:[{request,review_token}]}`; status `{invoice,requests}`; success `{state:"delivered",invoice,requests,delivery_note}`. Test subset/all, language, session changes and single readback without replay.
- [x] Group preparation selections within one visit, retaining individual native Pick references. Test mixed readiness and stock shortage. Keep unavailable items pending.
- [ ] Back up 18093 before UAT. Verify native Selling Settings allows repeated item rows without changing configuration. Test billed preparation, one DN for multiple ready lines and later delivery of the remainder; reconcile SI, PE, DN, Pick, GL, PLE and SLE.

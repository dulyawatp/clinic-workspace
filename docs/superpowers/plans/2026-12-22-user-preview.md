# Cashier mixed preview on UAT

This supersedes the public preview veto in the [private mapping plan](2026-12-22-private-mixed-mapping.md), not the posting restriction. The [invoice-based handover design](../specs/2026-12-21-invoice-based-handover-design.md) remains authoritative.

- [ ] Expose only the complete billable snapshot through the existing read-only preview transaction. Reject stale, missing, unknown lab and no-charge rows without calling a fallback.
- [ ] Require an ordered strict response with `basis: native_mapping`, exact units and quantities. Keep appointment-only input.
- [ ] Display the unsaved preview in Thai and English. Preserve duplicate items, medication units and fractional lab quantities. Clarify the Doctor handoff description.
- [ ] Review the diff, test the backend and frontend, typecheck, build and run browser checks. Push only the reviewed changes.
- [ ] Verify the existing 18093 baseline and cold backup before switching code. Keep the owner marker, permissions and queues unchanged.
- [ ] Verify real staff sessions against a synthetic visit. Confirm no billing, payment, delivery or stock movement. Identify the requirements for a fresh user-created visit, including available schedules and photo processing.

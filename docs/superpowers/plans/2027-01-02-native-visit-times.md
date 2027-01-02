# Native visit times

**Goal:** distinguish offered windows, estimated visit ends and the end
derived from a saved appointment. A slot is not a promise that a visit
of any duration will fit. Keep native writes and authorization unchanged.

## Reception booking and Checkout

- [x] Test `app/src/transport/native/appointment-booking.test.ts` first.
  In the sibling transport, use Frappe's list endpoint filtered by exact
  Appointment Type name with only name and default duration. Require one
  matching row. Do not infer an estimate from an unavailable type.
  Test canceled queries, a 15-minute grid with a saved 30-minute visit,
  invalid data and day boundaries. Match date and normalized start before
  showing a saved end; missing timing does not invalidate a successful write.
- [x] Test `app/src/features/reception/AppointmentBooking.test.tsx` first.
  Update the shared form and TH/EN catalogs. Keep queue windows distinct
  from timed starts. Scope reads to the active session and type. Do not
  send preview data in the write. Show the saved result if it differs.
- [x] Run the two tests with `pnpm --filter @clinic/app test` using paths
  relative to `app`, plus `src/features/reception/checkout.test.tsx` and
  `src/features/reception/booking-return.test.tsx`. Review the diff,
  typecheck and run app tests. Check a native build outside tracked files.
- [ ] Private UAT after release qualification: compare the estimate and
  resulting native date, start, duration and end. Include adjacent,
  later-conflicting, interrupted and closing-time cases. Read back before
  retrying any uncertain result.

## Separate reschedule follow-up

`move_fields` omits duration when the original has one. Frappe can
nevertheless fetch the type default again during link validation. For
practitioner moves, check duration readability before
any projection, distinguish check-in from timed entries and bind actual
timing to the saved revision. Never add duration to the client write.
`reception-appointment-changes.ts:290–382` rejects unknown receipt keys;
an unsolicited response change could make an older client report a
successful move as uncertain. Test compatibility with an already open
tab. Leave department, service-unit moves and cancellation unaffected.

### Implementation checks

- [x] In `runtime/reception_appointment_actions.py` and
  `tests/unit/test_reception_appointment_changes.py`, test legacy response
  shapes, field access, type lookup, queue mode and exact native readback.
  An opt-in `X-Clinic-Visit-Timing: 1` header requests the projection, not
  additional permissions. Use the authorized type default for a draft
  whose metadata fetches it on every save. Do not infer an end from a
  grid interval if the required source is unavailable.
- [x] In `app/src/transport/native/reception-appointment-changes.ts` and
  its tests, validate `visit_end_time` as optional HH:mm for same-day
  timed appointments, null for a queue. Old servers may omit it.
  Preserve the existing body and strict write identity checks.
- [x] In `ReceptionAppointmentChanges.tsx` and its tests, distinguish
  estimated from saved ends. No stale receipt, cancellation or later
  observation should present an end as a confirmed change.
- [x] Review both directions of compatibility, run suites and native build.
- [ ] Qualify the combined release before private UAT.

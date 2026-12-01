# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Ordinary clinic staff use Clinic to do their daily work without needing to learn ERPNext Desk. Pharmacy staff match incoming deliveries to their paperwork, record what arrived, and check stock by warehouse and lot.

## Product Purpose

Make clinic tasks easy to complete in a Thai/English web interface while keeping Frappe, Marley, and ERPNext as the systems of record.

## Capabilities and Constraints

- Use native records, permissions, and validations rather than recreating them in React. Do not make routine clinic work depend on Desk.
- Keep product setup, receiving, stock movements, dispensing, and billing distinct. Show the difference between a draft and a posted document. Never imply that a draft changes stock.
- Pharmacy starts receiving from the supplier's delivery note. One delivery can contain several items; a purchase order is optional. Recording the delivery does not move stock. Post the Purchase Receipt once, after all required lot assignments have passed ERPNext validation.
- Preserve clear Sample and Demo labels. Do not present sample evidence as proof of a live workflow.

## Evidence on Hand

- `../OpenDesign Requirements v3/Clinic_Functional_Requirements_v3.md` describes product requirements.
- `../docs/superpowers/specs/2026-11-30-pharmacy-receipts-list-design.md` records the approved list-first receiving workflow.
- `../docs/superpowers/specs/2026-11-30-pharmacy-receipt-lot-assignment-design.md` records the delivery-note-first, multi-item receiving design; it is not evidence that every path is implemented.

## Product Principles

- Start with the information staff use to recognize the record in front of them.
- Show the few fields needed for the current decision; reveal exceptions only when relevant.
- Show what has actually been saved or posted, and distinguish uncertainty from success.

## Accessibility & Inclusion

Preserve Thai and English support, keyboard operation, and usability on phone, tablet, and desktop.

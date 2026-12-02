# React Stock Item and Batch Setup

The separate purchase-only setup action below was superseded by the approved [unified Pharmacy product setup](../plans/2026-12-01-unified-pharmacy-product-setup.md). The native Batch authority and receipt handoff still apply.

## Goal

Pharmacy can set up purchase stock items and their batches in React, then receive a delivery without using Desk or making manual API calls. Inventory setup never posts stock. The existing signed-in receiving acceptance on UAT stays separate.

## Approach

Add **New stock item** next to the existing Product Setup in **Pharmacy → Stock items**. Link to the same form from **Receive** without discarding work in the delivery. Extending the selling-product form would couple purchase setup to selling prices and medication fields; doing setup implicitly on receipt save would couple master-data changes to posting. Neither fits.

Staff enter item code, name, group and existing stock unit, and choose **Ordinary** or **Batch-tracked**. The new Item is a purchase stock item; no opening stock, selling price, serial tracking or automatic batch creation. Expiry tracking is explicit; the app never invents an expiry or changes another Item’s tracking. After verified Item creation, staff can explicitly add a batch using the existing native Batch flow. Both actions use native validation, confirmed readback and safe exact recovery, independently of each other and of receipt save/submit. Keep Thai and English, accessible focus, and native denial explanations.

## Default Pharmacy permission

Give enrolled Pharmacy staff a dedicated native **Clinic Pharmacy Batch Creator** entitlement by default. Its added permission is **Create on Batch only**; preserve existing native read/select rules and do not grant Write, Delete, role management or a new workspace. Do not add the supplemental role to the primary workspace-matching map and do not widen shared ERPNext roles. Validate actual effective permissions and preserve all other Batch permissions when provisioning it.

Separate the Batch create capability from the existing broader Batch master write flag. Create requires strict selected Pharmacy, a current authenticated session, CSRF, and native document/field permission. A create-enabled site must not acquire expiry-edit or delete capability just by enabling creation. Use reviewed configuration-only defaults for new sites. Reconcile existing UAT staff explicitly through the approved enrollment/access path; no blanket grants or permission changes during development.

## Verification

Prove ordinary and batch-tracked Item creation, explicit batch creation by an ordinary enrolled Pharmacy actor, and no opening stock, ledger, receipt or price changes during setup. Verify continued denial for other workspaces, unauthorized actors, Batch edit/delete without their separate grants, and unsupported defaults. Then use the existing UAT, the verified image and one approved synthetic receipt to prove setup → receive → reopen → revise lots → confirm → post once. No new site or warehouse.

# Native site configuration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Select native site settings per environment without rebuilding the image.

**Architecture:** Keep non-secret examples outside the image and apply only the selected key through Bench. The deployed site volume remains authoritative.

**Tech Stack:** Frappe 16.54, Bench, Docker.

**Spec:** `docs/superpowers/specs/2026-12-23-native-site-config-design.md`

## Global Constraints

Use the existing UAT site only. No replacement of site files, changes to SIT, production access or certificate replay.

## Review Focus

1. A sample must not overwrite credentials or signing keys.
2. A single-site change must not affect other sites.
3. Production links must use the actual public HTTPS origin.
4. Host loopback and backend loopback are distinct; UAT's runtime LAN route must be rechecked after backend restart or replacement.
5. A successful config read is not a PDF acceptance test.

---

### Task 1: Runtime examples and operator verification

**Files:** `deploy/environments/{uat,production}/site_config.json.example`, `deploy/environments/{README.md,.gitignore}`.

- [x] Check the current site's effective `host_name` without dumping its config.
- [x] Add one-key JSON examples for UAT and a clearly marked HTTPS production placeholder. Ignore local site and common config files.
- [x] Document selecting the exact site, backing up the volume, updating only `host_name` when different, readback, reload and rollback. Never run against `all` or use global config for this value.
- [x] Parse both examples and assert exactly `host_name` with the expected origins; verify local JSON is ignored and examples are tracked. Run `git diff --cached --check`.
- [x] Document independent browser and backend checks for the same print CSS URL, production TLS, correct site and actual native PDF output. Record the historical UAT loopback failure and current LAN routing separately; explain HTTP browser limits.
- [x] Review the scoped files before committing.

## Current UAT context
The native `host_name` is `http://10.0.100.43:18093` for
`clinic-18093-uat.local`. The relay listens on IPv4 wildcard port 18093 and
local loopback access remains available. Recorded LAN CSS and native PDF
checks passed. The backend's runtime `/32` route and absence of a default
route must be rechecked and, under the approved procedure, reapplied after
backend restart or replacement; older lifecycle scripts expect loopback.
LAN HTTP is not TLS and browsers may restrict secure-context features.
This UAT routing is separate from production HTTPS routing.

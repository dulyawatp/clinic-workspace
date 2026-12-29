# ERPNext default company — private UAT

## Scope

The native header and Profile used a proxy-only read which fails before
network I/O in native mode. The replacement uses the current user's ERPNext
default company, subject to native document Select and an exact match in a
permission-filtered list. It does not set a transaction company, change
workspace authority or grant Company Read.

A separate read-only count found one Company record on UAT. The seven
permission-checked account expectations contained one distinct default.
Reception, Doctor and Pharmacy could select it without full Company Read.
Switching workspaces here can establish fresh selection and correct
display, not cross-company isolation.

## Candidate

The release candidate `56425e164533c44525081a8c0143bea862478905` is a Git
tree based on A3 `e224b7512a96334c18d3ef7962be0ef42eac3294` with only the
13 reviewed source and test paths for this change. It excludes unrelated
branch work. The first candidate's photo test for rejecting repository-local
artifacts failed because the exported source directory had no enclosing Git
repository. The final candidate was checked out in a private Git repository
with an index matching its source tree. The unchanged regression test
passed there. No photo code or permission checks were modified.

## Verification before cutover

| Check | Branch | Target |
|---|---:|---:|
| Clinic Python | 11,445 passed, 41 skipped | 11,222 passed, 41 skipped |
| Photo Python | 2,353 passed, 14 skipped | 2,352 passed, 14 skipped |
| App tests | 4,924 passed | 4,835 passed |
| Typecheck and native build | Passed | Passed |

The four formatting-only changes through `2ac612c` emitted identical
JavaScript. Both app suites, typechecks and builds were repeated, as was
the complete candidate photo suite. The unchanged Clinic Python and branch
photo results were reused. Scoped Biome exited 1 with the baseline eight
errors and four warnings. The isolated index matched all 1,867 source
blobs. The ten UI asset hashes matched the prior build, with Vite
manifest SHA-256 `f8619301938cbbacca797dd38a96ac82005aa3f705384d86f2044ecb42976927`.

The sealed manual cutover checks passed 29 offline tests. The UAT
preflight verified the source mounts, owner marker, site and common
configuration, network membership and empty queues. It did not change
company defaults or permissions.

## Deployment and native readback

After draining ingress, scheduler, web and worker, the worker and deferred
queues were empty. The old web container exited 137 without a reported OOM.
Verified 14 backup artifacts, including 894 base tables, six sequences
and 63 site archive members. Backup manifest SHA-256:
`3f586594089b70091d5c3ed65ae18632a413fa4ff6116c144607fabe8ad69f67`.
This was not a restore test.

The route marker was published 4.25 seconds after backend start intent.
Relay stop intent to start completion took 99.47 seconds. Site and common
configuration bytes and the owner marker were unchanged. The worker was
idle, the scheduler process present, and private HTTP, host TLS and backend
TLS each returned 200 with seven matching served asset hashes. All 17
monitored baseline entries matched after reopening.

In separate read-only contexts for all seven synthetic accounts, the
deployed gateway result matched both `erpnext.get_default_company()` and
the pre-cutover permission-checked expected value. This establishes the
resolver result, not the rendered label.

## Live browser acceptance

The final run passed **14/14** independent browser contexts: seven
synthetic accounts in English at 1440 CSS pixels and in Thai at 390 CSS
pixels. The selected bootstrap, Topbar and Profile displayed the exact
permission-checked ERPNext default. These were viewport checks, not tests
on physical phones or a multi-company site.

| Accounts | Selection checked in both viewports |
|---|---|
| Reception, Doctor, Cashier, Pharmacy, Manager | Single workspace, direct Profile link |
| Clinic Admin with Reception | ADM → REC → ADM |
| Pharmacy with Cashier | PHA → CAS → PHA |

Both switching paths used the keyboard and fresh workspace bootstraps.
The anonymous response was HTTP 401 with only `code: AUTH_EXPIRED`.
On the login and workspace selection screens, the operator found no
company header or visible exact company-name text. Neither bootstrap
response contained `defaultCompany` or the exact company name as a JSON
value. No proxy Profile request was attempted. The browser operator
allowed login as the only POST and blocked unrelated background requests;
this was not acceptance of those other workflows.

Earlier runs stopped on operator assumptions about the anonymous response
envelope, single-role navigation and the Admin account's second workspace.
Only the test operator changed. All nine operator checks passed before
the final run. All 17 monitored baseline entries and both configuration
digests still matched after the browser checks. Denied or missing defaults
were tested locally, not by changing permissions or defaults on UAT.

# Native Frappe configuration per environment

Promote the same image digest. Keep each environment's `sites` volume
independent. Use native `site_config.json` for the public `host_name` of
one existing site and `common_site_config.json` for shared Bench settings.
Keep credentials, signing keys, database identity, enrollment and role maps
in the deployment, never in examples or images.

## Approaches

Use reviewed, non-secret per-environment examples and native site-scoped
`bench --site EXACT_SITE set-config host_name URL` when a change is needed.
Do not replace an existing site file with a partial example. A global
`host_name` affects unrelated sites, while a Docker service name in public
URLs breaks browser and email links. No custom environment-variable reader,
Frappe Core edit, image rebuild or new PDF renderer.

## Boundaries and acceptance

UAT uses `http://10.0.100.43:18093` on `clinic-18093-uat.local`. The relay
listens on IPv4 wildcard port 18093 and retains local access at
`http://127.0.0.1:18093`; the latter is not the native `host_name`. Production
uses the operator's HTTPS origin, not a sample domain. Service names are for
internal routing only. In production, resolve the same public name internally
to a reverse proxy serving the correct site and trusted certificate.

Native configuration alone does not route container loopback to the host.
Previously, the UAT native print CSS loaded from the web service and produced
a PDF, but the same CSS at the public loopback URL failed from the backend.
DNS cannot remap a literal IP. The current LAN setup uses a dedicated backend
route to the LAN host; recorded LAN CSS and native PDF checks passed. Recheck
and, under the approved deployment procedure, reapply the runtime `/32` route
and verify no default route after backend restart or replacement. Older
lifecycle scripts expect loopback and may not preserve the LAN setup.

UAT LAN HTTP is not TLS; browsers may restrict secure-context features on
non-loopback HTTP even where local loopback access works. Never treat a direct
service test or UAT result as proof that production HTTPS or native printing
works: independently check the same print CSS URL from browser and backend,
the correct site, valid production TLS, and actual native PDF output. Do not
automatically retry certificate failures.

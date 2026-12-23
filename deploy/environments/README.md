# Native site configuration

These files are non-secret examples, not configuration loaders. Promote the
same image digest across environments, with an independent `sites` volume for
each. The deployed site volume remains authoritative. Never copy an example
over an existing config: it would discard other settings, including credentials
and signing keys. Keep real site and common config files out of Git.

For every new site **and every upgrade**, run the [clinic role
inventory](../clinic-site-template/README.md#site-role-deployment) after
app migration and before accepting the release. Check the actual target
site, not a template or another environment's result. Do not copy staff
assignments or grant accounting permissions as part of image promotion.

UAT uses site `clinic-18093-uat.local` and origin
`https://clinic-uat.home.local`. A private UAT reverse proxy terminates TLS on
port 443 and forwards HTTP to port 18093. The relay still exposes HTTP on the
existing IP and loopback; these HTTP endpoints are not the native `host_name`.
The production example is a placeholder only:
replace it with the operator-approved public HTTPS origin, not a service name
or the example domain. Never use global configuration for `host_name`.

## Change one existing site

1. Confirm the environment, image, volume, exact site name and approved origin.
   Back up the site's volume using the deployment's approved backup procedure
   and verify the backup can be restored. Protect it as sensitive data.
2. Read only the selected site's effective `host_name` using the deployment's
   approved configuration inspection procedure; do not dump the full config
   into logs. If it already equals the approved origin, do not change it.
3. If different, run the following within the selected environment's Bench
   context, substituting the exact site and approved origin:

   ```sh
   bench --site EXACT_SITE set-config host_name APPROVED_ORIGIN
   ```

   Never target `all`, use a global setting, or replace the site config file.
4. Read back only the effective `host_name` for that same site. Reload the
   affected processes using the deployment's approved procedure, then read it
   back again and perform the routing and PDF checks below. In UAT, a backend
   restart or replacement can lose the runtime-specific `/32` route to the
   proxy. For a manual start, restore that route before starting service; under
   the approved deployment procedure, recheck it and verify there is no default
   route before relying on backend access.
5. If validation fails, restore the previous value with the same site-scoped
   command, reload, and verify readback and behavior. If recovery requires the
   backup, follow the approved restore procedure for the affected volume.

## Routing and print acceptance

For the selected site, independently fetch the **same native print CSS URL**
from a browser and with a TLS-validating curl request in the backend runtime.
Both paths must reach the correct site and return the expected CSS, using the
configured HTTPS origin with a trusted certificate and matching hostname. For
production use the actual public HTTPS origin. Then generate and inspect an
actual native PDF, including its styling. A configuration readback or a direct
internal service request alone is not PDF acceptance. Do not automatically
retry certificate failures or bypass TLS verification; investigate and obtain
approval for any subsequent operation.

The earlier UAT backend fetch of the public loopback URL failed: backend
loopback is not host loopback, and DNS cannot remap a literal IP. The current
UAT backend uses an isolated `/32` route to the private TLS proxy. The runtime
route is not durable across backend restart or replacement. Older lifecycle
scripts expect loopback and must not be assumed to preserve this setup. These
examples do not apply routing and require no new application code. This UAT
arrangement is not a production solution. Production needs the public name
resolved internally to a reverse proxy serving the correct site and trusted
certificate.

UAT backend trust uses a combined PEM bundle and a hashed CA certificate in
the UAT environment only; do not put the CA or its private key in Git. Browser
trust must also be established and validated separately. The actual native
wkhtml PDF renderer ignores TLS errors, so a rendered PDF alone does not prove
certificate validation. Python strict validation rejects this CA's noncritical
basicConstraints; do not treat that Python check as a successful TLS proof.
Use the separate validating curl CSS check above and investigate any failure.
The retained HTTP endpoints do not provide TLS and non-loopback HTTP can
restrict browser secure-context features. Do not send real credentials or
patient data over LAN HTTP.

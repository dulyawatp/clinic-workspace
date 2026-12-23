# Native site configuration

These files are non-secret examples, not configuration loaders. Promote the
same image digest across environments, with an independent `sites` volume for
each. The deployed site volume remains authoritative. Never copy an example
over an existing config: it would discard other settings, including credentials
and signing keys. Keep real site and common config files out of Git.

UAT uses site `clinic-18093-uat.local` and origin
`http://10.0.100.43:18093`. The current UAT relay listens on IPv4 wildcard
port 18093; access at `http://127.0.0.1:18093` is also preserved, but is not
the native `host_name`. The production example is a placeholder only:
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
   restart or replacement can lose the runtime-specific host route: recheck
   and, under the approved deployment procedure, reapply the `/32` route and
   verify there is no default route before relying on backend access.
5. If validation fails, restore the previous value with the same site-scoped
   command, reload, and verify readback and behavior. If recovery requires the
   backup, follow the approved restore procedure for the affected volume.

## Routing and print acceptance

For the selected site, independently fetch the **same native print CSS URL**
from a browser and from the backend runtime that generates PDFs. Both paths
must reach the correct site and return the expected CSS; for production both
must use the actual public HTTPS origin with a valid, trusted certificate and
hostname. Then generate and inspect an actual native PDF, including its styling.
A configuration readback or a direct internal service request alone is not
PDF acceptance. Do not automatically retry certificate failures or bypass TLS
verification; investigate and obtain approval for any subsequent operation.

The earlier UAT backend fetch of the public loopback URL failed: backend
loopback is not host loopback, and DNS cannot remap a literal IP. The current
LAN setup uses a dedicated backend route to the LAN host, rather than changing
native configuration alone; its recorded LAN CSS and native PDF checks passed.
The runtime route is not durable across backend restart or replacement. Older
lifecycle scripts expect loopback and must not be assumed to preserve the LAN
setup. These examples do not apply routing, and this UAT arrangement is not a
production solution. Production needs the public name resolved internally to
a reverse proxy serving the correct site and trusted certificate.

UAT's LAN origin is HTTP, not TLS. Browsers can restrict secure-context
features on a non-loopback HTTP origin; successful local loopback access does
not establish that those features work over the LAN or that traffic is
encrypted. In the tested browser, `crypto.randomUUID()` was unavailable on
the LAN origin but available on loopback. Use loopback on the Mac for staff
tests such as check-in and payment that need this method. Do not send real
credentials or patient data over LAN HTTP. Production HTTPS and browser
behavior require separate validation.

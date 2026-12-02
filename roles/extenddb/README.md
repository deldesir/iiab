# extenddb role

Installs [ExtendDB](https://github.com/ExtendDB/extenddb), a DynamoDB-compatible server, on the box's own
PostgreSQL, as the store the flow engine's three services write their history and logs to. Without it the
fork's mode runs with that store off and drops what upstream writes there.

A box does not build: the binary comes from the releases of `extenddb_release_repo`, built there from upstream
at the tag `extenddb_release` and verified against the release's `SHA256SUMS`.

What the role does, once: a system user; a PostgreSQL admin role (CREATEDB, CREATEROLE) with a generated password
(root-only); `extenddb init`, which creates the two databases, the self-signed certificate (`localhost`) and
the configuration, and prints the administrator's password once, kept root-only; the address, port, region and
the smallest pools pinned in the configuration; the certificate published world-readable for the clients, in a directory every user may enter (the secrets in it are closed by their own modes); a
hardened systemd unit. Every pass: the unit rendered, the service enabled and started, and through the running
server a user `flow-engine` with a policy allowing every DynamoDB action and a key generated on the box and
imported (root-only, in a file systemd reads for the services' units).

Pointing the three services at it is the `rapidpro` role's third mode (`rapidpro_dynamo_backend: extenddb`).

## Variables

See `defaults/main.yml`. On a box: `extenddb_install: True`, `extenddb_enabled: True` in `/etc/iiab/local_vars.yml`;
the box's PostgreSQL limit (`postgresql_max_connections`) must leave room for the two pools.

Left open: the server keeps the key its stored secrets are encrypted under inside its catalog and says so at every start; `extenddb encryption-key switch --key-file <path>` would move it to a file outside the catalog. Not done yet.

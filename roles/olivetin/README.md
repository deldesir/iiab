# OliveTin README

[OliveTin](https://www.olivetin.app) gives a web form to predefined commands: each action is a command with its questions, who may run it, one at a time, with the output of each run kept. Nothing can be typed that the settings do not allow.

It runs natively: one binary from the project's `.deb`, a systemd unit, no database. This role pins the version and its checksum, runs the service as its own user, puts NGINX in front, and writes OliveTin's settings from `local_vars.yml`.

## Install It

(1) Set these two variables in [/etc/iiab/local_vars.yml](http://FAQ.IIAB.IO#What_is_local_vars.yml_and_how_do_I_customize_it%3F) prior to installing Internet-in-a-Box (or run `sudo iiab` / `./runrole olivetin` afterwards):

    olivetin_install: True
    olivetin_enabled: True

(2) OliveTin wants the site root, so it does not live under an IIAB sub-path. It listens on loopback only; NGINX is its one door, on a port of its own (default 8935) on every interface. On a box with a public side, bind that door to a private address:

    olivetin_bind: 10.0.0.12

(3) Say who NGINX lets in. Either another site on the box already signs people in, and NGINX asks it (with the browser's cookies) whether this person is signed in:

    olivetin_signed_in_url: http://127.0.0.1:8000/api/method/some.method
    olivetin_signed_in_host: site.local
    olivetin_signin_url: http://10.0.0.12:8000/login

or OliveTin's own login page is used, for the user `operator`:

    olivetin_operator_password_hash: "$argon2id$..."

(4) Say what it offers. `olivetin_actions_from` names a YAML file holding OliveTin's `actions:`, `entities:` and `actionGroups:`; it is appended to the settings as it is. Without it there is one sample action.

    olivetin_actions_from: /opt/iiab/iiab/scripts/fleet-tasks/olivetin-actions.yml

(5) A command that needs root is run through sudo, limited to what is listed:

    olivetin_sudo_commands:
      - /usr/local/sbin/fleet check *

## Using It

- A person opens `http://<box>:8935/`. NGINX lets in who is signed in and adds the operator's key itself; the key never reaches the browser.
- A program starts an action on loopback with the console's key (`/etc/iiab/olivetin-console.key`), and can run only the actions that name `acls: [console]`:

      curl -X POST -H "Authorization: Bearer $(cat /etc/iiab/olivetin-console.key)" -H "Content-Type: application/json" \
        http://127.0.0.1:8936/api/olivetin.api.v1.OliveTinApiService/StartAction \
        --data '{"bindingId": "date", "arguments": []}'

  `ExecutionStatus` with the returned `executionTrackingId` says how the run ended; `KillAction` stops it.
- The results and the output of each run are kept under `/var/lib/olivetin`.

## Notes

- The settings are `/etc/OliveTin/config.yaml`, written by the role; edit `local_vars.yml` and run the role again.
- An action is started by a POST only: NGINX refuses OliveTin's start-by-link calls.
- To move to a newer version, set `olivetin_version` and `olivetin_deb_sha256` (from the release's `checksums.txt`), remove `olivetin_installed` from `/etc/iiab/iiab_state.yml` and run the role.
- `olivetin_enabled: False` stops the service, removes the NGINX listener and the sudo rule.

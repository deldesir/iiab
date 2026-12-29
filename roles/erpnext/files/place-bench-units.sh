#!/bin/bash
# place-bench-units.sh NEW UNITS HOME: put the units of the folder NEW into UNITS (/etc/systemd/system),
# over the links into HOME, the folder of the bench's account, that bench makes there. Each one
# moves in whole. systemd reads them again, and a service that runs goes on as it is: it takes its new
# unit at its next start. One line is printed for each change, and none when there is none.
set -euo pipefail
new=$1 units=$2 home=$3
cd "$new"
files=(*)

# all of them are read before the first one moves: with a unit that systemd refuses, a shop stays closed
systemd-analyze verify --man=no --recursive-errors=no "${files[@]/#/$new/}" >&2

changed=0
say() { echo "$*"; changed=1; }
for f in "${files[@]}"; do
  to=$units/$f was=""
  if [ -L "$to" ]; then was=" (it was a link to $(readlink "$to"))"
  elif [ -e "$to" ] && cmp -s "$f" "$to" && [ "$(stat -c '%u %a' "$to")" = "$(id -u) 644" ]; then continue; fi
  chmod 0644 "$f"
  sync "$f"
  mv -T "$f" "$to"
  say "unit: $f$was"
done

# What else there leads into the account's folder. A link in a .wants folder has a name to start and
# nothing that is read, but the next `systemctl enable` stops at one that leads elsewhere.
while IFS= read -r -d '' link; do
  case "$(readlink -m "$link")" in "$(readlink -m "$home")"/*) ;; *) continue;; esac
  name=$(basename "$link") dir=$(basename "$(dirname "$link")")
  if [[ "$dir" == *.wants || "$dir" == *.requires ]] && [ -f "$units/$name" ] && [ ! -L "$units/$name" ]; then
    ln -s "$units/$name" "$link.new" && mv -T "$link.new" "$link"
    say "starts at boot from its new place: $name"
  elif [[ "$name" == frappe-bench-*@*.service ]] && [ -f "$units/${name%%@*}@.service" ] && [ ! -L "$units/${name%%@*}@.service" ]; then
    rm "$link"
    say "link of one worker removed, $(basename "${name%%@*}")@.service serves it: $name"
  else
    echo "WARNING: $link is still read from the account's folder"
  fi
done < <(find "$units" -type l -print0 | sort -z)

[ "$changed" = 0 ] || systemctl daemon-reload

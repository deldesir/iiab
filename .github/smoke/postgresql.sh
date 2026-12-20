#!/bin/bash
# Installs PostgreSQL through IIAB's role without postgresql_max_connections,
# then reinstalls it with the variable set to 100, and reads the running
# server's max_connections each time.
set -euo pipefail
cd /opt/iiab/iiab
lv=/etc/iiab/local_vars.yml
set_var() {
  if sudo grep -q "^$1:" $lv; then sudo sed -i "s/^$1:.*/$1: $2/" $lv; else echo "$1: $2" | sudo tee -a $lv >/dev/null; fi
}
show() { (cd /tmp && sudo -u postgres psql -tAc 'SHOW max_connections'); }
set_var postgresql_install True
set_var postgresql_enabled True
sudo ./runrole postgresql
unset_value=$(show)
echo "Variable unset, $(free -m | awk '/^Mem:/{print $2}') MB RAM: max_connections = $unset_value"
set_var postgresql_max_connections 100
sudo ./runrole --reinstall postgresql
sudo systemctl restart postgresql-iiab
set_value=$(show)
echo "postgresql_max_connections: 100: max_connections = $set_value"
sudo grep -E "^max_connections" /library/pgsql-iiab/postgresql.conf
[ "$unset_value" = 60 ] && [ "$set_value" = 100 ] && echo "PASS: 60 from the RAM size when unset, 100 when set"

#!/bin/bash
# Semaphore task wrapper: the fleet tool updated from the install repository's master.
set -uo pipefail
exec sudo -n /usr/local/sbin/fleet self-update

#!/bin/bash
# Serves a self-signed HTTPS site from IIAB's nginx and probes each TLS
# version, first with this change's ssl_protocols line, then with upstream's.
set -euo pipefail
sudo openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost \
  -keyout /etc/nginx/smoke.key -out /etc/nginx/smoke.crt 2>/dev/null
sudo tee /etc/nginx/sites-enabled/smoke-tls.conf >/dev/null <<'NGINX'
server {
    listen 127.0.0.1:8443 ssl;
    ssl_certificate /etc/nginx/smoke.crt;
    ssl_certificate_key /etc/nginx/smoke.key;
    return 200 "ok\n";
}
NGINX
probe() {
  sudo nginx -t -q && sudo systemctl reload nginx && sleep 2
  grep -E '^\s*ssl_protocols' /etc/nginx/nginx.conf | sed -E 's/^\s+//'
  for v in tls1 tls1_1 tls1_2 tls1_3; do
    if openssl s_client -connect 127.0.0.1:8443 -$v -cipher 'DEFAULT:@SECLEVEL=0' </dev/null >/dev/null 2>&1
    then echo "  $v accepted"; else echo "  $v refused"; fi
  done
}
echo "nginx $(nginx -v 2>&1 | sed 's/.*\///'), $(openssl version)"
echo "With this change:"; with=$(probe); echo "$with"
sudo sed -i -E 's/^(\s*)ssl_protocols .*/\1ssl_protocols TLSv1 TLSv1.1 TLSv1.2; # upstream line/' /etc/nginx/nginx.conf
echo "With upstream's line:"; without=$(probe); echo "$without"
grep -q "tls1_3 accepted" <<<"$with" && grep -q "tls1_2 accepted" <<<"$with" && grep -q "tls1_1 refused" <<<"$with" \
  && grep -q "tls1_3 refused" <<<"$without" && echo "PASS: the change turns TLS 1.3 on and leaves TLS 1.0 and 1.1 off"

#!/bin/bash
###################################################################################################
# One-time (and re-runnable) root setup for portal.tripproofonline.com - production.
#
#   sudo bash /home/spsimmons/tripproof-portal-stage/deploy/bootstrap-portal.sh
#
# Everything it needs is staged in /home/spsimmons/tripproof-portal-stage as spsimmons: the api,
# the migrations, the built web, a python venv and the .env (its own database, its own keys).
# Production starts with an empty database: nothing from dev is loaded here.
# Re-running it is safe: it updates the tree in place and restarts the service.
###################################################################################################
set -euo pipefail

APP=/applications/portal.tripproofonline.com
STAGE=/home/spsimmons/tripproof-portal-stage
OWNER=spsimmons
SITE=portal.tripproofonline.com
UNIT=portal-tripproof-api

[[ $EUID -eq 0 ]] || { echo "Run this with sudo."; exit 1; }
[[ -d $STAGE ]] || { echo "Nothing staged at $STAGE"; exit 1; }
[[ -f $STAGE/.env ]] || { echo "No $STAGE/.env"; exit 1; }

say() { printf '\n\033[1;36m== %s\033[0m\n' "$1"; }

say "application directory $APP"
install -d -o "$OWNER" -g www-data -m 2750 "$APP"
install -d -o "$OWNER" -g www-data -m 2750 "$APP/storage"

say "copying the staged tree into place"
for part in api db web venv; do
    rsync -a --delete "$STAGE/$part/" "$APP/$part/"
done
install -o "$OWNER" -g www-data -m 640 "$STAGE/.env" "$APP/.env"
[[ -f $STAGE/fcm-service-account.json ]] && install -o "$OWNER" -g www-data -m 600 "$STAGE/fcm-service-account.json" "$APP/fcm-service-account.json"
chown -R "$OWNER":www-data "$APP"
chmod -R a+rX "$APP/web"
echo "ok"

say "database"
DBNAME=$(grep -E '^DB_NAME=' "$APP/.env" | cut -d= -f2-)
DBUSER=$(grep -E '^DB_USER=' "$APP/.env" | cut -d= -f2-)
DBPASS=$(grep -E '^DB_PASSWORD=' "$APP/.env" | cut -d= -f2-)
mariadb <<SQL
CREATE DATABASE IF NOT EXISTS \`$DBNAME\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS '$DBUSER'@'localhost' IDENTIFIED BY '$DBPASS';
ALTER USER '$DBUSER'@'localhost' IDENTIFIED BY '$DBPASS';
GRANT ALL PRIVILEGES ON \`$DBNAME\`.* TO '$DBUSER'@'localhost';
FLUSH PRIVILEGES;
SQL
echo "database $DBNAME and user $DBUSER ready"

say "systemd units"
install -m 644 "$STAGE/deploy/$UNIT.service" "/etc/systemd/system/$UNIT.service"
for x in screening screenings; do
    install -m 644 "$STAGE/deploy/portal-tripproof-$x.service" "/etc/systemd/system/portal-tripproof-$x.service"
    install -m 644 "$STAGE/deploy/portal-tripproof-$x.timer" "/etc/systemd/system/portal-tripproof-$x.timer"
done
systemctl daemon-reload
systemctl enable "$UNIT" >/dev/null
systemctl enable --now portal-tripproof-screening.timer portal-tripproof-screenings.timer >/dev/null
systemctl restart "$UNIT"
sleep 5
systemctl --no-pager --lines=15 status "$UNIT" || true

say "deploying without a password prompt (restart this service, reload nginx)"
install -m 440 -o root -g root "$STAGE/deploy/tripproof-portal.sudoers" /etc/sudoers.d/tripproof-portal
visudo -c -f /etc/sudoers.d/tripproof-portal

say "nginx site"
install -m 644 "$STAGE/deploy/$SITE.nginx" "/etc/nginx/sites-available/$SITE"
ln -sfn "/etc/nginx/sites-available/$SITE" "/etc/nginx/sites-enabled/$SITE"
nginx -t
systemctl reload nginx
echo "ok"

say "certificate"
if [[ ! -d /etc/letsencrypt/live/$SITE ]]; then
    certbot --nginx -d "$SITE" --non-interactive --agree-tos --redirect
else
    echo "already issued"
fi

say "health check"
curl -fsS "https://$SITE/api/health" && echo
echo
echo "Done."

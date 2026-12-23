#!/usr/bin/env bash
# Throwaway Postgres and MySQL for the integration tests. Plain `docker run`, data in memory.
#
#   scripts/services.sh start    # start both and print the variables the tests read
#   scripts/services.sh stop     # remove both
#   scripts/services.sh status
#
# Safe to run several at once: each run gets its own ports and container names.
#   TELLTALE_TEST_RUN_ID      unique id (default: this shell's PID)
#   TELLTALE_TEST_PG_PORT     Postgres port (default: random, 5433-6432)
#   TELLTALE_TEST_MYSQL_PORT  MySQL port (default: random, 13306-14305)
set -euo pipefail

RUN_ID="${TELLTALE_TEST_RUN_ID:-$$}"
PG_PORT="${TELLTALE_TEST_PG_PORT:-$(( 5433 + RANDOM % 1000 ))}"
MYSQL_PORT="${TELLTALE_TEST_MYSQL_PORT:-$(( 13306 + RANDOM % 1000 ))}"
PG_NAME="telltale-pg-test-$RUN_ID"
MYSQL_NAME="telltale-mysql-test-$RUN_ID"
DB_USER=testuser
DB_PASS=testpass
DB_NAME=telltale_test

start() {
    docker rm -f "$PG_NAME" "$MYSQL_NAME" >/dev/null 2>&1 || true
    docker run -d --name "$PG_NAME" -p "127.0.0.1:$PG_PORT:5432" --tmpfs /var/lib/postgresql/data \
        -e POSTGRES_USER="$DB_USER" -e POSTGRES_PASSWORD="$DB_PASS" -e POSTGRES_DB="$DB_NAME" postgres:17 >/dev/null
    docker run -d --name "$MYSQL_NAME" -p "127.0.0.1:$MYSQL_PORT:3306" --tmpfs /var/lib/mysql \
        -e MYSQL_ROOT_PASSWORD="$DB_PASS" -e MYSQL_DATABASE="$DB_NAME" mysql:8.0 >/dev/null
    for _ in $(seq 1 60); do
        docker exec "$PG_NAME" pg_isready -U "$DB_USER" -d "$DB_NAME" >/dev/null 2>&1 && break
        sleep 0.5
    done
    # MySQL restarts once while it sets itself up, so wait for a real query over TCP, not for the first ping
    for _ in $(seq 1 120); do
        docker exec "$MYSQL_NAME" mysql -h 127.0.0.1 -uroot -p"$DB_PASS" -e "SELECT 1" "$DB_NAME" >/dev/null 2>&1 && break
        sleep 0.5
    done
    docker exec "$PG_NAME" pg_isready -U "$DB_USER" -d "$DB_NAME" >/dev/null 2>&1 || { echo "Postgres did not start" >&2; docker logs "$PG_NAME" >&2 | tail -20; exit 1; }
    docker exec "$MYSQL_NAME" mysql -h 127.0.0.1 -uroot -p"$DB_PASS" -e "SELECT 1" "$DB_NAME" >/dev/null 2>&1 || { echo "MySQL did not start" >&2; docker logs "$MYSQL_NAME" 2>&1 | tail -20 >&2; exit 1; }
    echo "TELLTALE_TEST_PG_URL=postgresql://$DB_USER:$DB_PASS@127.0.0.1:$PG_PORT/$DB_NAME"
    echo "TELLTALE_TEST_MYSQL_URL=mysql://root:$DB_PASS@127.0.0.1:$MYSQL_PORT/$DB_NAME"
}

case "${1:-}" in
    start) start ;;
    stop) docker rm -f "$PG_NAME" "$MYSQL_NAME" >/dev/null 2>&1 || true ;;
    status) docker ps -f "name=$PG_NAME" -f "name=$MYSQL_NAME" --format '{{.Names}}  {{.Ports}}  {{.Status}}' ;;
    *) echo "usage: $0 start|stop|status" >&2; exit 2 ;;
esac

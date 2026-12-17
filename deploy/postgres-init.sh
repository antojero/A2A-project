#!/bin/bash
# First start of the postgres container only: Keycloak's own database and login.
set -e
psql -v ON_ERROR_STOP=1 -U postgres -v pw="$KEYCLOAK_DB_PASSWORD" <<'SQL'
CREATE ROLE keycloak LOGIN PASSWORD :'pw';
CREATE DATABASE keycloak OWNER keycloak;
REVOKE ALL ON DATABASE keycloak FROM PUBLIC;
SQL

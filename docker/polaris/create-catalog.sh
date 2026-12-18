#!/bin/sh
# Creates the Iceberg catalog for the bronze layer in Apache Polaris.
# Idempotent: if the catalog already exists, it only makes sure the grants are set.
set -eu

echo "getting an access token from Polaris"
TOKEN=$(curl -fsS "${POLARIS_URL}/api/catalog/v1/oauth/tokens" \
  -d grant_type=client_credentials \
  -d client_id="${CLIENT_ID}" \
  -d client_secret="${CLIENT_SECRET}" \
  -d scope=PRINCIPAL_ROLE:ALL | sed -n 's/.*"access_token":"\([^"]*\)".*/\1/p')
[ -n "$TOKEN" ] || { echo "could not get a token"; exit 1; }
AUTH="Authorization: Bearer ${TOKEN}"

status=$(curl -s -o /dev/null -w '%{http_code}' -H "$AUTH" \
  "${POLARIS_URL}/api/management/v1/catalogs/${CATALOG_NAME}")

if [ "$status" = "200" ]; then
  echo "catalog ${CATALOG_NAME} already exists"
else
  echo "creating catalog ${CATALOG_NAME} on s3://${BUCKET}"
  # endpointInternal: how Polaris itself reaches MinIO (inside Docker).
  #   We do NOT set "endpoint", because Polaris would hand it to every client,
  #   and http://minio:9000 only resolves inside Docker. Each client sets its
  #   own endpoint instead (localhost:9000 on your laptop, minio:9000 in Airflow).
  # stsUnavailable: MinIO has no AWS STS, so Polaris does not vend temporary
  #   credentials; each client (PyIceberg, DuckDB) uses its own S3 keys.
  # drop-with-purge: lets us drop a table AND delete its files (handy in dev).
  curl -fsS -X POST -H "$AUTH" -H 'Content-Type: application/json' \
    "${POLARIS_URL}/api/management/v1/catalogs" -d @- <<JSON
{
  "catalog": {
    "name": "${CATALOG_NAME}",
    "type": "INTERNAL",
    "properties": {
      "default-base-location": "s3://${BUCKET}",
      "polaris.config.drop-with-purge.enabled": "true"
    },
    "storageConfigInfo": {
      "storageType": "S3",
      "allowedLocations": ["s3://${BUCKET}/"],
      "endpointInternal": "http://minio:9000",
      "pathStyleAccess": true,
      "stsUnavailable": true
    }
  }
}
JSON
  echo
fi

# Let the root principal (service_admin) manage tables in this catalog.
curl -fsS -X PUT -H "$AUTH" -H 'Content-Type: application/json' \
  "${POLARIS_URL}/api/management/v1/catalogs/${CATALOG_NAME}/catalog-roles/catalog_admin/grants" \
  -d '{"grant": {"type": "catalog", "privilege": "CATALOG_MANAGE_CONTENT"}}'
echo "catalog ${CATALOG_NAME} is ready"

#!/bin/sh
# Creates the AI analyst's own storage login. It can only read files under
# gold/ in the DuckLake bucket: no silver, no bronze, no writing, no deleting.
# Safe to rerun.
set -eu
: "${AGENT_S3_SECRET:?set AGENT_S3_SECRET in .env}"

cat > /tmp/gold-read.json <<JSON
{
  "Version": "2012-10-17",
  "Statement": [
    {"Effect": "Allow", "Action": ["s3:GetObject"], "Resource": ["arn:aws:s3:::${BUCKET}/gold/*"]}
  ]
}
JSON

mc alias set --quiet store http://minio:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null
mc admin policy create store gold-read /tmp/gold-read.json >/dev/null
mc admin user add store "$AGENT_S3_USER" "$AGENT_S3_SECRET" >/dev/null
case "$(mc admin user info store "$AGENT_S3_USER")" in
  *gold-read*) ;; # the policy is attached already
  *) mc admin policy attach store gold-read --user "$AGENT_S3_USER" >/dev/null ;;
esac
echo "storage login ${AGENT_S3_USER}: read-only on s3://${BUCKET}/gold/"

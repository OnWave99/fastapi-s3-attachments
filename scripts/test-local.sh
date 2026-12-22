#! /usr/bin/env bash

# Exit in case of error
set -e

docker-compose down -v --remove-orphans # Remove possibly previous broken stacks left hanging after an error

if [ $(uname -s) = "Linux" ]; then
    echo "Remove __pycache__ files"
    sudo find . -type d -name __pycache__ -exec rm -r {} \+
fi

docker-compose build
docker-compose run --rm backend bash scripts/prestart.sh
docker-compose up -d
# Presigned URLs must use the MinIO host that the backend container can reach.
docker-compose exec -T -e S3_PUBLIC_ENDPOINT_URL=http://minio:9000 backend bash scripts/tests-start.sh "$@"

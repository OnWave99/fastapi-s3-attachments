#! /usr/bin/env bash

set -e
set -x

# Run migrations
alembic upgrade head

# Create initial data in DB
python app/initial_data.py

# Create the S3 bucket and its lifecycle rule. Safe to run more than once.
python -c "from app.core.storage import get_storage; get_storage().ensure_bucket()"

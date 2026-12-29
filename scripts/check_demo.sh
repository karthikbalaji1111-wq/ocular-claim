#!/bin/sh
set -eu

docker compose up --build --detach
attempts=0
until curl --silent --fail --max-time 5 http://127.0.0.1:8000/readyz >/dev/null; do
    attempts=$((attempts + 1))
    if [ "$attempts" -ge 60 ]; then
        docker compose ps
        exit 1
    fi
    sleep 2
done
docker compose exec -T -e DEMO_API=http://api:8000 -e DEMO_INSURER=http://insurer:8000     api python -m scripts.demo verify
docker compose exec -T -e DEMO_API=http://api:8000 -e DEMO_INSURER=http://insurer:8000     api python -m scripts.verify_manual

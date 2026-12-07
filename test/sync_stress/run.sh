#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
root=$PWD
python=${SYNC_BENCH_PYTHON:-$root/src/server/.venv/bin/python}
if [[ ! -x "$python" ]]; then
  (cd src/server && uv sync --frozen)
fi
python=$(realpath -s "$python")
out=${SYNC_BENCH_OUT:-$(mktemp -d /tmp/cosound-sync-results.XXXXXXXX)}
mkdir -p "$out"
out=$(realpath "$out")
if [[ -e "$out/results.jsonl" ]]; then
  echo "Choose an empty output directory: $out" >&2; exit 1
fi
tmp=$(mktemp -d /tmp/cosound-sync-runtime.XXXXXXXX)
tag=cosound-sync-${tmp##*.}
trap 'systemctl --user stop "$tag.scope" 2>/dev/null || :; docker rm -f "$tag-db" "$tag-redis" >/dev/null 2>&1 || :; rm -rf "$tmp"' EXIT
echo "Starting isolated CoSound ASGI, PostgreSQL and Redis. Results: $out"
docker run -d --name "$tag-db" -p 127.0.0.1::5432 --memory=256m --memory-swap=256m --cpus=1 \
  -e POSTGRES_USER=sync_bench -e POSTGRES_DB=sync_bench -e POSTGRES_PASSWORD=sync_bench \
  pgvector/pgvector:pg16 -c shared_buffers=96MB -c max_connections=20 \
  -c effective_cache_size=256MB -c work_mem=4MB -c maintenance_work_mem=32MB > /dev/null
docker run -d --name "$tag-redis" -p 127.0.0.1::6379 --memory=64m --memory-swap=64m \
  --tmpfs /data redis:8-alpine redis-server --save '' --appendonly no --maxmemory 32mb \
  --maxmemory-policy noeviction > /dev/null
db_port=$(docker port "$tag-db" 5432 | cut -d: -f2)
redis_port=$(docker port "$tag-redis" 6379 | cut -d: -f2)
port=$("$python" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
wait_for() {
  for _ in {1..60}; do if "$@" >/dev/null 2>&1; then return; fi; sleep 0.5; done
  echo "Test service failed to start: $*" >&2; exit 1
}
wait_for docker exec "$tag-db" pg_isready -h 127.0.0.1 -U sync_bench -d sync_bench
wait_for docker exec "$tag-redis" redis-cli ping
# Empty environment prevents inheriting production database, media, or service keys.
runenv=(env -i "HOME=$HOME" "PATH=$PATH" PYTHON_DOTENV_DISABLED=1 DEBUG=False PROD_HOSTS=127.0.0.1
    SECRET_KEY=throwaway-sync-bench AWS_ACCESS_KEY_ID=local-test AWS_SECRET_ACCESS_KEY=local-test
    AWS_STORAGE_BUCKET_NAME=cosound-sync-bench.invalid AWS_S3_REGION_NAME=us-east-1
    OPENBLAS_NUM_THREADS=1
    "DATABASE_URL=postgresql://sync_bench:sync_bench@127.0.0.1:$db_port/sync_bench"
    "REDIS_URL=redis://127.0.0.1:$redis_port/0"
    "PYTHONPATH=$root/src/server/src" DJANGO_SETTINGS_MODULE=config.settings)
(
  cd src/server
  "${runenv[@]}" "$python" src/main.py migrate --noinput
  "${runenv[@]}" "$python" src/main.py createcachetable
) >"$out/setup.log" 2>&1
entrypoint=config.asgi:application
if [[ ${SYNC_BENCH_TRACE_STATE:-0} == 1 ]]; then
  entrypoint=player_state_trace:application
fi
systemd-run --user --scope --unit="$tag" -p CPUQuota=100% -p MemoryMax=640M -p MemorySwapMax=0 \
  "${runenv[@]}" "$python" -m gunicorn "$entrypoint" --pythonpath "$root/test/sync_stress" -k uvicorn_worker.UvicornWorker \
  --bind "127.0.0.1:$port" --workers 1 --chdir "$root/src/server/src" \
  --access-logfile - --log-level warning >"$out/web.log" 2>&1 &
wait_for curl -sS --max-time 2 -o /dev/null "http://127.0.0.1:$port/api/player"
web_group=$(systemctl --user show "$tag.scope" -p ControlGroup --value)
db_id=$(docker inspect -f '{{.Id}}' "$tag-db")
redis_id=$(docker inspect -f '{{.Id}}' "$tag-redis")
db_group=$(awk -F: '{print $3}' "/proc/$(docker inspect -f '{{.State.Pid}}' "$db_id")/cgroup")
redis_group=$(awk -F: '{print $3}' "/proc/$(docker inspect -f '{{.State.Pid}}' "$redis_id")/cgroup")
git rev-parse HEAD > "$out/source-commit.txt"
"${runenv[@]}" "$python" test/sync_stress/bench.py --port "$port" --out "$out" \
  --cgroups "$web_group" "$db_group" "$redis_group" "$@"

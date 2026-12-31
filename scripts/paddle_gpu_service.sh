#!/usr/bin/env bash
# Run these infrastructure targets on Arsene using rootless Podman.
set -euo pipefail
image=localhost/home-budget-paddle-gpu:3.4.0-cu129
name=home-budget-paddle-gpu
env_file=${PADDLE_SERVICE_ENV:-.env.paddle-gpu}
results_dir=${PADDLE_RESULT_CACHE_DIR:-/mnt/brownrook/home-budget/receipts/derived/paddle-gpu-results}
case "${1:-}" in
  build)
    podman build -f Dockerfile.paddle-gpu -t "$image" .
    ;;
  up)
    test -f "$env_file" || { echo "Copy the prepared private service env file to $env_file first." >&2; exit 1; }
    # Do not silently recreate a local cache if the persistent PVE mount is absent.
    case "$results_dir" in
      /*) ;;
      *) echo "PADDLE_RESULT_CACHE_DIR must be an absolute path." >&2; exit 1 ;;
    esac
    test ! -L "$results_dir" || { echo "GPU result cache must be a directory, not a symlink." >&2; exit 1; }
    test -d "$(dirname "$results_dir")" || { echo "Mount the PVE cache parent directory before starting the service." >&2; exit 1; }
    # An automount can report both its autofs layer and the mounted share.
    cache_fs=$(findmnt --noheadings --raw --target "$(dirname "$results_dir")" --output FSTYPE | tail -n 1)
    case "$cache_fs" in
      cifs|nfs|nfs4) ;;
      *) echo "GPU result cache requires mounted network storage; refusing a local fallback." >&2; exit 1 ;;
    esac
    mkdir -p -- "$results_dir"
    test -w "$results_dir" || { echo "GPU result cache is not writable by the service operator." >&2; exit 1; }
    # Refuse accidental replacement; stop/remove an old service explicitly.
    podman run -d --name "$name" --restart=unless-stopped \
      --device=nvidia.com/gpu=0 --security-opt=label=disable \
      --env-file "$env_file" -p "${PADDLE_BIND:-192.168.2.201}:11436:8000" \
      -v paddle-gpu-service-models:/models:z \
      --mount "type=bind,src=$results_dir,dst=/ocr-results,rw" "$image"
    ;;
  logs) podman logs --tail 100 "$name" ;;
  status) podman inspect --format '{{.State.Status}}' "$name" ;;
  down) podman stop -t 120 "$name"; podman rm "$name" ;;
  *) echo 'Use build, up, logs, status or down.' >&2; exit 2 ;;
esac

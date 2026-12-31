#!/usr/bin/env bash
# Run these infrastructure targets on Arsene using rootless Podman.
set -euo pipefail
image=localhost/home-budget-paddle-gpu:3.4.0-cu129
name=home-budget-paddle-gpu
env_file=${PADDLE_SERVICE_ENV:-.env.paddle-gpu}
case "${1:-}" in
  build)
    podman build -f Dockerfile.paddle-gpu -t "$image" .
    ;;
  up)
    test -f "$env_file" || { echo "Copy the prepared private service env file to $env_file first." >&2; exit 1; }
    # Refuse accidental replacement; stop/remove an old service explicitly.
    podman run -d --name "$name" --restart=unless-stopped \
      --device=nvidia.com/gpu=0 --security-opt=label=disable \
      --env-file "$env_file" -p "${PADDLE_BIND:-192.168.2.201}:11436:8000" \
      -v paddle-gpu-service-models:/models:z \
      -v paddle-gpu-service-results:/ocr-results:z "$image"
    ;;
  logs) podman logs --tail 100 "$name" ;;
  status) podman inspect --format '{{.State.Status}}' "$name" ;;
  down) podman stop -t 120 "$name"; podman rm "$name" ;;
  *) echo 'Use build, up, logs, status or down.' >&2; exit 2 ;;
esac

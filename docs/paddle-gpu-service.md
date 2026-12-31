# Shared Arsene GPU OCR

The native Mac development worker and both production workers can call the same
private GPU PaddleOCR service on Arsene, like their existing remote Ollama calls.
Only rendered page images and OCR observations cross this interface. The service
has no database, RabbitMQ credentials, source receipt mount or financial-write API.
It uses Paddle GPU 3.4.0/CUDA 12.9, PaddleOCR/PaddleX 3.8.0 and the tested
PP-OCRv6 medium detector/recognizer. One process and one inference thread own the
model. Ollama and Paddle share the physical GPU; simultaneous workloads can change
latency and available memory.

## Shared results versus Ledger caches

The service owns a persistent `paddle-gpu-service-results` volume. Results are keyed
by the request image bytes, actual model file hashes, package versions, fixed OCR
settings and implementation hash. Both environments reuse a matching result.
Model/configuration/code changes produce a different cache key. Clients cannot
overwrite cached results, and failed inference is never cached. Corrupt entries
are retained with a `.corrupt` suffix before recomputation. Images are not retained;
the cached OCR text is private receipt data and belongs in the private backup policy.

Ledger's existing dev and production OCR caches remain separate. Those caches
include the complete rendering/Tesseract/Paddle/selection pipeline and extraction
artifacts, and currently use source filenames as keys. Sharing that writable
directory would allow a development run to replace production observations even
when both use the same Paddle service. The shared service cache avoids repeated
GPU work without coupling those histories or the databases.

## User-run rollout

The following are prepared commands, not evidence of deployment. Use the existing
Mac `.venv`. No new virtual environment or Mac Paddle source build is needed for
remote inference. Activation checks run synthetic OCR through the HTTP client.

On the Mac, from the repository root:

```bash
make ocr-gpu-prepare
rsync -avR --exclude __pycache__ --exclude '*.egg-info' \
  Dockerfile.paddle-gpu pyproject.toml README.md Makefile src \
  scripts/paddle_gpu_service.sh arsene:home-budget-paddle-gpu/
scp .validation/paddle-service/service.env \
  arsene:home-budget-paddle-gpu/.env.paddle-gpu
```

`prepare` creates a private random bearer token and fails if the file already
exists, preserving existing credentials. Reuse it on subsequent starts. The env
file is private; do not paste it into chat, Jira or source control.

On Arsene:

```bash
cd ~/home-budget-paddle-gpu
chmod 600 .env.paddle-gpu
make ocr-gpu-build
make ocr-gpu-up
make ocr-gpu-logs
```

The service binds only Arsene's private LAN address, `192.168.2.201:11436`.
NVIDIA CDI mounts the driver and GPU. Both model and result volumes persist across
container replacement. Startup requires CUDA, verifies a GPU tensor, recognizes
synthetic text and hashes the downloaded model files before becoming ready.
This build installs the prebuilt GPU wheel; it does not compile Paddle.

On the Mac, after startup completes:

```bash
make ocr-gpu-check
make ocr-gpu-dev
```

The second command preserves a private `.env.dev` snapshot before setting
`HOME_BUDGET_PADDLE_URL`, `HOME_BUDGET_PADDLE_TOKEN`,
`HOME_BUDGET_PADDLE_TIMEOUT=120` and `HOME_BUDGET_PADDLE_OCR=true`.
Restart the native dev receipt worker using its existing Ledger service workflow
so it reloads `.env.dev`:

```bash
ledger --env-file .env.dev receipts services reload
```

Process representative real receipts in dev and compare
retained text, geometry, totals, product codes and missing-field rates before
production activation. Existing cache hits do not run fresh OCR; use the existing
audited OCR refresh workflow for that validation, preserving baseline artifacts.
No cache rebuild or queue publication is performed by these infrastructure targets.

After merging/deploying the new application image and worker manifests through
the existing release workflow, activate production from the Mac:

```bash
make ocr-gpu-prod
```

This verifies remote synthetic recognition, writes the URL/token to a Kubernetes
Secret named `paddle-remote` and requests Argo CD restarts of its Deployment clients.
It uses `.env.k3s` for cluster selection. It refuses activation if the deployed
manifests do not reference that Secret. Inspect rollout and real-receipt telemetry
afterward. Until the Secret exists, the optional reference preserves local CPU OCR.
Both workers record the remote GPU/model metadata and shared-cache hit status in
each Paddle pass. A remote timeout/failure is recorded as a failed Paddle pass;
the existing Tesseract candidates remain available for selection.

## Operations and rollback

### GPU-first receipt processing

With a remote Paddle URL configured, the application defaults to
`HOME_BUDGET_OCR_POLICY=paddle-first`. `exhaustive` retains the original complete
Tesseract search for baseline comparison or difficult receipts. Without a remote
URL, the default remains `exhaustive`.

The adaptive search starts with raw Paddle at 200 DPI. A successful reading that
passes confidence, date, header arithmetic and item-allocation checks can stop
there. Confidence checks require an average of at least 97%, and uncertain
numeric lines below 95% or other lines below 90% need exact independent agreement.
Otherwise a second GPU reading at 300 DPI is attempted when the first GPU
request was readable, followed by targeted Tesseract recovery at 200/raw/PSM6,
300/enhanced/PSM6 and 450/raw/PSM6 as needed. It performs at most two GPU and three
Tesseract recognition passes per page. An outage skips the second GPU call and
uses CPU recovery. Disabling Paddle explicitly preserves the full CPU search.

These checks are conservative heuristics, not a guarantee of OCR correctness.
Unresolved numeric disagreements and confidence concerns require receipt review;
they are retained rather than suppressed to make the fast path appear successful.
Page-level missing dates/totals also remain in the observations; the existing
receipt-level checks assess those fields over the complete receipt. There are no
receipt-specific overrides.

If a selected, accepted Paddle result supplies geometry for every selected line,
Ledger reuses those boxes and their recorded deskew transform. Otherwise it runs
the layout OCR fallback. Native PDF text or supplementary embedded lines without
matching Paddle geometry retain that fallback. Original scans are unchanged.

Each cache records `metadata.search_policy`. Pass metrics carry policy, search
pass count and initial/remaining fallback reasons. Loki receives
`event=ocr_search_decision` with elapsed page-search seconds, plus individual pass
durations, remote device and shared-cache hit status. The OCR pass metrics have a
bounded `search_policy` label, allowing Grafana to separate baseline and adaptive
runs. Compare whole-receipt duration and extracted-field quality as well as GPU
pass time; a shared-cache hit is not a fresh inference measurement.

Reload application workers after installing this change. The GPU service does
not need rebuilding: this policy runs in the receipt workers. Existing completed
caches remain baseline evidence until explicitly rebuilt; cache reuse does not
retroactively apply the new policy. Preserve them before rebuilding. The running
baseline was deliberately left unchanged while this optimization was prepared.

Use `make ocr-gpu-status` and `make ocr-gpu-logs` on Arsene. The container has
`unless-stopped` restart policy. Reboot startup also requires the host's rootless
Podman restart/user-lingering setup; verify that separately before relying on it.
The GPU endpoint is private HTTP, as with existing private Ollama calls; do not
expose this port to the internet. Protect both private volumes and the token.

To replace the service, use `make ocr-gpu-down`, rebuild and start it again; named
volumes are retained. To roll back dev, restore its private pre-GPU env snapshot
and restart the worker. To roll back production, remove `HOME_BUDGET_PADDLE_URL`
from the `paddle-remote` Secret through the infrastructure workflow and restart
its clients through Argo CD. With no remote URL, the application uses its local
CPU Paddle path. Preserve source/cache evidence before any rebuild or deletion.

The synthetic benchmark demonstrated identical readings and approximately 87–96x
GPU speedup over a two-thread, oneDNN-disabled CPU control. It did not establish
production speedup, real receipt accuracy, or resolution of the separate CPU PIR bug.

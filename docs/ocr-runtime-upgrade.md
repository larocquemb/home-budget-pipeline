# Align the OCR runtimes

The prepared upgrade targets Tesseract 5.5.6, PaddlePaddle 3.4.0,
PaddleOCR/PaddleX 3.8.0, PDFium binding 5.16.1, Pillow 13.0.0 and
pdfplumber 0.11.11. These are dependency targets, not proof that the running
workers have been upgraded. Installation, native compilation, real recognition
checks and deployment must succeed before another fresh cache batch is queued.

PaddlePaddle 3.4.0 is released on GitHub and its official CPU wheel index has
Python 3.12 Linux wheels. PyPI still lists 3.3.1, and the official index has no
3.4.0 macOS wheel. Production explicitly installs the official Linux wheel
before resolving project extras. Native Apple Silicon development needs a
source-built wheel installed into the existing project `.venv` first.

The released oneDNN converter still lacks `ArrayAttribute<DoubleAttribute>`
handling. This upgrade disables oneDNN in both environments; it does not claim
the upstream bug is fixed. CPU throughput may decrease. Version agreement also
does not guarantee identical OCR across macOS/ARM and Linux/x86, because math
libraries, rendering, build flags and hardware can differ.

## Investigate the native Mac build

The upstream 3.4 source has an `APPLE AND WITH_ARM` build path, uses Apple's
Accelerate framework when available and supports Python 3.12. This is a
source-backed build procedure; a successful 3.4.0 Mac build and OCR run have
not yet been demonstrated for this project.

Your existing project environment uses native arm64 Python 3.12. Use that
interpreter throughout. Do not create a new environment. Xcode Command Line
Tools are required. CMake is currently missing; the command below installs the
3.x build tool into the existing environment to avoid introducing CMake 4
compatibility changes in third-party source projects. It does not alter the
chosen OCR versions.

Paul runs these commands. Stop development receipt services before changing
packages; already-published jobs remain on RabbitMQ and can resume later.
Do not run another cache rebuild while the earlier batches are still queued.

```bash
cd /Users/paul/Developer/home-budget-pipeline
source .venv/bin/activate
ledger --env-file .env.dev receipts services stop

# Use a separate source directory, not the household receipt repository.
git clone --branch v3.4.0 --depth 1 --recurse-submodules --shallow-submodules \
  https://github.com/PaddlePaddle/Paddle.git \
  /Users/paul/Developer/Paddle-3.4.0

python -m pip install 'cmake>=3.31,<4' wheel 'numpy<2.4' \
  -r /Users/paul/Developer/Paddle-3.4.0/python/requirements.txt

mkdir -p .validation/paddle-build
set -o pipefail
make paddle-macos-wheel PADDLE_BUILD_JOBS=2 \
  2>&1 | tee .validation/paddle-build/build.log
```

The Make target verifies the source tag and host architecture, uses the current
project interpreter, enables ARM, disables GPU/MKL/distributed/test builds and
limits compilation to two jobs. It builds a wheel without installing it.
The wheel is written to `.validation/paddle-wheels/`. No fixed build duration
or disk-space requirement has been measured on this host. Save the original
failure log if compilation fails; do not install or deploy an unbuilt wheel.

## Install and verify only after compilation succeeds

```bash
cd /Users/paul/Developer/home-budget-pipeline
source .venv/bin/activate

python -m pip install .validation/paddle-wheels/paddlepaddle-3.4.0-*.whl
python -m pip install --upgrade -e '.[db,paddle,dev]'
python -m pip check
python -c 'import paddle; print(paddle.__version__); paddle.utils.run_check()'
make test-paddle-runtime
```

The synthetic detection/recognition check must report success, with oneDNN
disabled. Package import or a framework self-check alone is insufficient.
The dependencies are pinned in `pyproject.toml`; installing an older framework
and then reinstalling the project will not satisfy the new 3.4.0 pin.
After verification, Paul can restart development services:

```bash
ledger --env-file .env.dev receipts services start
ledger --env-file .env.dev receipts services status
```

## Production gate

Keep the upgrade unmerged until the native Mac investigation is accepted.
The main image workflow builds and publishes its versioned Tesseract base
before building the application image, avoiding a race on a new base tag.
The existing UBI 9.6 build remains compatible with older x86-64 CPUs. The
application no longer references an unrelated base tag whose Tesseract version
is ambiguous. The production application image runs real Paddle recognition
as a build gate; failed recognition prevents image publication and deployment.
The optional multi-architecture OCR base workflow is manually dispatched.

Paul runs any merge, image build and deployment commands. Do not upgrade the
running production environment or queue another batch merely because these
source changes exist. Read back installed versions and test recognition in
both environments before an explicitly selected cache refresh. A fresh batch
needs a new request ID; retrying an existing request ID resumes/deduplicates
that earlier run and does not replace already-completed OCR with newer engines.

## Upstream references

- [PaddlePaddle 3.4.0 release](https://github.com/PaddlePaddle/Paddle/releases/tag/v3.4.0)
- [Official CPU wheel index](https://www.paddlepaddle.org.cn/packages/stable/cpu/paddlepaddle/)
- [3.4 macOS source-build instructions](https://github.com/PaddlePaddle/docs/blob/release/3.4/docs/install/compile/macos-compile-make_en.md)
- [3.4.0 CMake ARM configuration](https://github.com/PaddlePaddle/Paddle/blob/v3.4.0/CMakeLists.txt)
- [3.4.0 CPU BLAS selection](https://github.com/PaddlePaddle/Paddle/blob/v3.4.0/cmake/cblas.cmake)
- [3.4.0 oneDNN converter](https://github.com/PaddlePaddle/Paddle/blob/v3.4.0/paddle/fluid/framework/new_executor/instruction/onednn/onednn_instruction.cc)
- [Upstream oneDNN/PIR regression](https://github.com/PaddlePaddle/Paddle/issues/77340)

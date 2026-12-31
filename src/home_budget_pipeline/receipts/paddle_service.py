"""Private, stateless CUDA OCR endpoint; one process serializes GPU inference."""
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
import asyncio
from dataclasses import asdict
from importlib.metadata import version
import io
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile
import threading

from fastapi import FastAPI, HTTPException, Request
from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

from . import ingest
from .paddle_remote import MAX_BYTES

LOCK = threading.Lock()
EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix='paddle-gpu')


def initialize(app):
    if len(os.environ.get("HOME_BUDGET_PADDLE_TOKEN", "")) < 32:
        raise RuntimeError("Set a service token of at least 32 characters")
    import paddle
    if not paddle.is_compiled_with_cuda() or paddle.device.cuda.device_count() < 1:
        raise RuntimeError("Paddle service requires CUDA and a visible GPU")
    paddle.set_device("gpu:0")
    probe = paddle.ones([1])
    if not probe.place.is_gpu_place():
        raise RuntimeError("Paddle tensor did not execute on GPU")
    os.environ["HOME_BUDGET_PADDLE_DEVICE"] = "gpu:0"
    image = Image.new("RGB", (900, 350), "white")
    ImageDraw.Draw(image).text((30, 30), "BROWNROOK OCR CHECK\nTOTAL 12.34",
                              fill="black", font=ImageFont.load_default(size=40))
    candidate = ingest._run_local_paddle_candidate(image, dpi=200)
    if candidate.status != "success" or not all(v in candidate.text for v in ("BROWNROOK", "12.34")):
        raise RuntimeError("GPU OCR startup recognition failed")
    paddle.device.synchronize("gpu:0")
    app.state.runtime = {
        "device": "gpu:0", "tensor_place": str(probe.place), "enable_mkldnn": False,
        "detection_model": os.getenv("HOME_BUDGET_PADDLE_DET_MODEL", "PP-OCRv6_medium_det"),
        "recognition_model": os.getenv("HOME_BUDGET_PADDLE_REC_MODEL", "PP-OCRv6_medium_rec"),
        "packages": {name: version(name) for name in ("paddlepaddle-gpu", "paddleocr", "paddlex", "numpy", "Pillow")},
    }
    models = Path(os.getenv("PADDLE_PDX_CACHE_HOME", str(Path.home() / '.paddlex'))) / 'official_models'
    model_hashes = {}
    for name in (app.state.runtime['detection_model'], app.state.runtime['recognition_model']):
        files = [models / name / ('inference.' + suffix) for suffix in ('json', 'yml', 'pdiparams')]
        for path in files:
            # Hash the actual downloaded configuration and weights, not only the name.
            model_hashes[str(path.relative_to(models))] = hashlib.sha256(path.read_bytes()).hexdigest()
    app.state.runtime['model_hashes'] = model_hashes
    app.state.runtime['implementation_sha256'] = hashlib.sha256(b''.join(
        path.read_bytes() for path in (Path(__file__), Path(ingest.__file__),
                                      Path(__file__).with_name('paddle_geometry.py')))).hexdigest()
    app.state.runtime['cache_schema'] = 1


@asynccontextmanager
async def lifespan(app):
    # Initialization and every prediction use the same OS thread: Paddle's
    # selected device and predictor state must not drift between HTTP workers.
    await asyncio.get_running_loop().run_in_executor(EXECUTOR, initialize, app)
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def authorize(request):
    token = os.environ.get("HOME_BUDGET_PADDLE_TOKEN", "")
    if not token or not secrets.compare_digest(
            request.headers.get("authorization", "").encode(), ("Bearer " + token).encode()):
        raise HTTPException(401, "Unauthorized")


@app.get("/health")
def health(request: Request):
    authorize(request)
    return {"status": "ready", "runtime": request.app.state.runtime}


def predict(raw, runtime):
    try:
        with Image.open(io.BytesIO(raw)) as original:
            if original.width * original.height > 40_000_000:
                raise HTTPException(413, "Image exceeds pixel limit")
            image = original.convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(422, "Invalid image") from None
    if not LOCK.acquire(timeout=60):
        raise HTTPException(503, "OCR service busy")
    try:
        key = hashlib.sha256(json.dumps(runtime, sort_keys=True).encode() + b'\0' + raw).hexdigest()
        root = Path(os.getenv('HOME_BUDGET_PADDLE_RESULT_CACHE', '/ocr-results'))
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = root / (key + '.json')
        if path.is_file():
            try:
                cached = json.loads(path.read_text())
                if cached['runtime'] == runtime and cached['schema_version'] == 1:
                    return {**cached, 'cache_hit': True}
            except (ValueError, KeyError):
                path.rename(root / (key + '.corrupt.' + secrets.token_hex(8) + '.json'))
        candidate = ingest._run_local_paddle_candidate(image, dpi=200)
        if candidate.status != "success":
            raise HTTPException(503, "GPU OCR failed")
        result = {"schema_version": 1, "lines": [asdict(line) for line in candidate.lines],
                  "runtime": runtime}
        # Atomic publication and private permissions; callers never write this cache.
        with tempfile.NamedTemporaryFile(mode='w', dir=root, delete=False) as tmp:
            temporary = Path(tmp.name)
            json.dump(result, tmp)
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return {**result, 'cache_hit': False}
    finally:
        LOCK.release()


@app.post("/v1/ocr")
async def ocr(request: Request):
    authorize(request)
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BYTES:
            raise HTTPException(413, "Image exceeds byte limit")
    return await asyncio.get_running_loop().run_in_executor(
        EXECUTOR, predict, bytes(raw), request.app.state.runtime)

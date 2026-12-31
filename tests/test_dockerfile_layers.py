from pathlib import Path


def test_ocr_base_uses_x86_64_v2_compatible_ubi9():
    dockerfile = Path("Dockerfile.ocr-base").read_text(encoding="utf-8")

    assert "ubi9/python-312-minimal:9.6" in dockerfile
    assert "ubi10/" not in dockerfile


def test_runtime_dependencies_are_cached_before_application_source():
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")

    metadata_copy = dockerfile.index("COPY pyproject.toml README.md ./")
    dependency_install = dockerfile.index("'.[db,paddle,object-storage,graph]'")
    source_copy = dockerfile.index("COPY src ./src")
    project_install = dockerfile.index("--no-deps --no-build-isolation --force-reinstall")

    assert metadata_copy < dependency_install < source_copy < project_install


def test_project_layer_does_not_resolve_dependencies_again():
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    project_layer = dockerfile[dockerfile.index("COPY src ./src") :]

    assert "--no-deps" in project_layer


def test_paddle_native_runtime_is_installed_before_model_preload():
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")

    native_libraries = dockerfile.index("microdnf install -y libgomp mesa-libGL")
    paddle_preload = dockerfile.index("python -m home_budget_pipeline.receipts.ocr_smoke")

    assert native_libraries < paddle_preload


def test_application_build_publishes_its_versioned_ocr_base_first():
    import re
    import tomllib
    import yaml
    from packaging.requirements import Requirement
    base = Path('Dockerfile.ocr-base').read_text()
    version = re.search(r'^ARG TESSERACT_VERSION=(\S+)', base, re.M).group(1)
    app = Path('Dockerfile').read_text()
    image = re.search(r'^ARG OCR_BASE_IMAGE=(\S+)', app, re.M).group(1)
    assert image.endswith('-tesseract' + version)
    extras = tomllib.loads(Path('pyproject.toml').read_text())['project']['optional-dependencies']['paddle']
    paddle = next(Requirement(r) for r in extras if Requirement(r).name == 'paddlepaddle')
    paddle_version = str(paddle.specifier).removeprefix('==')
    assert f'/paddlepaddle-{paddle_version}-cp312-cp312-linux_$(uname -m).whl' in app
    workflow = yaml.safe_load(Path('.github/workflows/ci.yml').read_text())
    steps = workflow['jobs']['build-and-push']['steps']
    base_step = next(i for i,s in enumerate(steps) if s.get('with',{}).get('file')=='Dockerfile.ocr-base')
    app_step = next(i for i,s in enumerate(steps) if s.get('name')=='Build and push amd64 image')
    assert base_step < app_step
    assert steps[base_step]['with']['tags'] == image

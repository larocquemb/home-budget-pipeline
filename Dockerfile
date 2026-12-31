ARG OCR_BASE_IMAGE=ghcr.io/larocquemb/home-budget-pipeline-ocr-base:rhel9.6-tesseract5.5.6

FROM ${OCR_BASE_IMAGE}

LABEL org.opencontainers.image.source="https://github.com/larocquemb/home-budget-pipeline"

ENV HOME_BUDGET_DATA_ROOT=/data \
    HOME_BUDGET_SQL_DIR=/opt/app-root/src/sql \
    PADDLE_PDX_CACHE_HOME=/opt/paddlex-cache \
    PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True \
    PYTHONWARNINGS="ignore:No ccache found.*:UserWarning"

USER 0

WORKDIR /opt/app-root/src

# Paddle's CPU wheel links against GNU OpenMP, while PaddleX's required OpenCV
# wheel links against libGL. The slim OCR base omits both runtime libraries.
RUN microdnf install -y libgomp mesa-libGL \
    && microdnf clean all

COPY pyproject.toml README.md ./

# The 3.4.0 CPU wheels are published on Paddle's own index, not PyPI.
# Install the matching Python 3.12 Linux wheel before resolving project extras.
RUN python -m pip install --no-cache-dir \
    "https://paddle-whl.cdn.bcebos.com/stable/cpu/paddlepaddle/paddlepaddle-3.4.0-cp312-cp312-linux_$(uname -m).whl"

# Install third-party dependencies before copying application source so this
# expensive layer remains cached for source-only changes. The temporary package
# lets pip resolve the canonical dependency metadata directly from pyproject.
RUN mkdir -p src/home_budget_pipeline \
    && touch src/home_budget_pipeline/__init__.py \
    && python -m pip install --no-cache-dir 'setuptools>=77' \
    && python -m pip install --no-cache-dir --no-build-isolation '.[db,paddle,object-storage,graph]'

COPY src ./src
COPY sql ./sql
COPY config ./config
COPY scripts/stage_db_bootstrap.sh ./scripts/stage_db_bootstrap.sh

RUN python -m pip install --no-cache-dir --no-deps --no-build-isolation --force-reinstall . \
    && mkdir -p /data /opt/paddlex-cache \
    && chown -R 1001:0 /data /opt/app-root/src /opt/paddlex-cache \
    && chmod -R g=u /data /opt/app-root/src /opt/paddlex-cache

USER 1001

RUN tesseract --version \
    && tesseract --list-langs | grep -qx eng \
    && python -m home_budget_pipeline.receipts.ocr_smoke

ENTRYPOINT ["ledger"]
CMD ["receipts", "process"]

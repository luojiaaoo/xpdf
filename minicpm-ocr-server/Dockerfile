FROM python:3.12-slim-bookworm

ARG DEBIAN_MIRROR=https://mirrors.ustc.edu.cn
ARG PIP_INDEX_URL=https://mirrors.ustc.edu.cn/pypi/simple
ARG PIP_DISABLE_PIP_VERSION_CHECK=1

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OCRWEB_DATA_DIR=/data \
    OCR_LAYOUT_MODEL_DIR=/opt/models/PP-DocLayoutV3_infer \
    OCR_UPRIGHT_DIR=/opt/models/paddle_upright \
    PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True

RUN --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    sed -Ei "s@^(URIs: )https?://deb\.debian\.org/@\1${DEBIAN_MIRROR%/}/@" \
        /etc/apt/sources.list.d/debian.sources \
    && apt-get -o APT::Update::Error-Mode=any update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl libgl1 libglib2.0-0 libgomp1

ARG PADDLE_MODEL_BASE=https://paddle-model-ecology.bj.bcebos.com/paddlex/official_inference_model/paddle3.0.0
RUN set -eu; \
    mkdir -p /opt/models "$OCR_UPRIGHT_DIR"; \
    for name in PP-DocLayoutV3 PP-LCNet_x1_0_doc_ori PP-OCRv5_mobile_det PP-LCNet_x1_0_textline_ori; do \
        archive="${name}_infer"; \
        curl -fsSL --retry 3 --connect-timeout 20 -o /tmp/model.tar "$PADDLE_MODEL_BASE/$archive.tar"; \
        tar -xf /tmp/model.tar -C /opt/models; \
        test -s "/opt/models/$archive/inference.json"; \
        test -s "/opt/models/$archive/inference.pdiparams"; \
        test -s "/opt/models/$archive/inference.yml"; \
        if [ "$name" != PP-DocLayoutV3 ]; then \
            mv "/opt/models/$archive" "$OCR_UPRIGHT_DIR/$name"; \
        fi; \
    done; \
    rm /tmp/model.tar

RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --index-url "$PIP_INDEX_URL" \
        'minicpm-ocr[all]==1.0.5' fastapi uvicorn python-multipart

ARG PADDLE_DEP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple
# The USTC mirror redirects this wheel to a URL that can return HTTP 403.
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --index-url "$PADDLE_DEP_INDEX_URL" --no-deps \
        'nvidia-cuda-nvrtc-cu12==12.9.41; platform_system == "Linux" and platform_machine == "x86_64"'

# Use the USTC mirror for cuDNN and cache its install separately.
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --index-url "$PIP_INDEX_URL" --no-deps \
        'nvidia-cudnn-cu12==9.9.0.52; platform_system == "Linux" and platform_machine == "x86_64"'

ARG PADDLE_PACKAGE=paddlepaddle-gpu==3.3.0
ARG PADDLE_NJU_INDEX_URL=https://mirror.nju.edu.cn/pypi/web/simple
ARG PADDLE_TENCENT_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple

# Preinstall the large wheels from the mirrors tested for Paddle 3.3.0 / CUDA 12.9.
RUN --mount=type=cache,target=/root/.cache/pip \
    if [ "$PADDLE_PACKAGE" = paddlepaddle-gpu==3.3.0 ]; then \
        python -m pip install --index-url "$PADDLE_NJU_INDEX_URL" --no-deps \
            'nvidia-cublas-cu12==12.9.0.13; platform_system == "Linux" and platform_machine == "x86_64"' \
            'nvidia-cusolver-cu12==11.7.4.40; platform_system == "Linux" and platform_machine == "x86_64"' \
            'nvidia-cusparselt-cu12==0.7.1; platform_system == "Linux" and platform_machine == "x86_64"' \
            'nvidia-nccl-cu12==2.27.3; platform_system == "Linux" and platform_machine == "x86_64"'; \
    fi

RUN --mount=type=cache,target=/root/.cache/pip \
    if [ "$PADDLE_PACKAGE" = paddlepaddle-gpu==3.3.0 ]; then \
        python -m pip install --index-url "$PADDLE_TENCENT_INDEX_URL" --no-deps \
            'nvidia-cufft-cu12==11.4.0.6; platform_system == "Linux" and platform_machine == "x86_64"' \
            'nvidia-curand-cu12==10.3.10.19; platform_system == "Linux" and platform_machine == "x86_64"' \
            'nvidia-cusparse-cu12==12.5.9.5; platform_system == "Linux" and platform_machine == "x86_64"' \
            'nvidia-nvjitlink-cu12==12.9.41; platform_system == "Linux" and platform_machine == "x86_64"'; \
    fi

ARG PADDLE_INDEX=https://www.paddlepaddle.org.cn/packages/stable/cu129/
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --index-url "$PADDLE_INDEX" --extra-index-url "$PADDLE_TENCENT_INDEX_URL" "$PADDLE_PACKAGE" \
    && python -m pip check

WORKDIR /app/backend
RUN useradd --create-home --uid 10001 ocr-api && install -d -o ocr-api -g ocr-api /data
COPY LICENSE /app/LICENSE
COPY backend/*.py ./
USER ocr-api
EXPOSE 8966
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD curl -fsS http://127.0.0.1:8966/health || exit 1
CMD ["python", "-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8966", "--workers", "1"]

FROM python:3.11-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN groupadd -g 10001 app && useradd -u 10001 -g app -M app
ARG REQUIRE_LOCKS=0
COPY requirements*.txt ./
RUN if [ "$REQUIRE_LOCKS" = "0" ]; then \
      pip install --no-compile -r requirements.txt; \
    elif [ -f requirements-runtime.lock.txt ]; then \
      pip install --no-compile --require-hashes -r requirements-runtime.lock.txt; \
    else \
      echo "Missing requirements-runtime.lock.txt" >&2 && exit 1; \
    fi
COPY claimreview claimreview
COPY config config
COPY migrations migrations
COPY scripts scripts

FROM base AS runtime
RUN pip uninstall -y setuptools wheel
USER 10001:10001

FROM runtime AS api
CMD ["uvicorn", "claimreview.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--limit-concurrency", "12"]

FROM runtime AS demo-worker
CMD ["python", "-m", "claimreview.worker"]

FROM base AS worker
ENV HF_HOME=/tmp/huggingface HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
RUN if [ "$REQUIRE_LOCKS" = "0" ]; then \
      pip install --no-compile torch==2.10.0 torchvision==0.25.0 --index-url https://download.pytorch.org/whl/cpu && \
      pip install --no-compile -r requirements-ml.txt; \
    elif [ -f requirements-worker.lock.txt ]; then \
      pip install --no-compile --require-hashes -r requirements-worker.lock.txt; \
    else \
      echo "Missing requirements-worker.lock.txt" >&2 && exit 1; \
    fi && pip uninstall -y setuptools wheel
USER 10001:10001
CMD ["python", "-m", "claimreview.worker"]

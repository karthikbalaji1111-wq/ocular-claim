FROM registry.access.redhat.com/ubi9/ubi-minimal:9.9 AS system
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 \
    PATH=/opt/claimreview/bin:$PATH HOME=/tmp
RUN microdnf update -y && \
    microdnf install -y --setopt=install_weak_deps=0 python3.11 libgomp libstdc++ && \
    microdnf clean all && \
    printf '%s\n' 'claimreview:x:10001:' >> /etc/group && \
    printf '%s\n' 'claimreview:x:10001:10001:Claim Review:/tmp:/sbin/nologin' >> /etc/passwd

FROM system AS dependencies
WORKDIR /build
RUN microdnf install -y --setopt=install_weak_deps=0 python3.11-pip && microdnf clean all && \
    python3.11 -m venv /opt/claimreview
ARG REQUIRE_LOCKS=0
COPY requirements*.txt ./
RUN if [ "$REQUIRE_LOCKS" = "0" ]; then \
      python -m pip install --no-compile -r requirements.txt; \
    else \
      python -m pip install --no-compile --require-hashes -r requirements-runtime.lock.txt; \
    fi

FROM dependencies AS api-dependencies
RUN python -m pip uninstall -y setuptools wheel pip

FROM dependencies AS worker-dependencies
RUN if [ "$REQUIRE_LOCKS" = "0" ]; then \
      python -m pip install --no-compile torch==2.10.0 torchvision==0.25.0 \
        --index-url https://download.pytorch.org/whl/cpu && \
      python -m pip install --no-compile -r requirements-ml.txt; \
    else \
      python -m pip install --no-compile --require-hashes -r requirements-worker.lock.txt; \
    fi && python -m pip uninstall -y setuptools wheel pip

FROM system AS runtime
WORKDIR /app
COPY claimreview claimreview
COPY config config
COPY migrations migrations
COPY scripts scripts
USER 10001:10001

FROM runtime AS api
COPY --from=api-dependencies /opt/claimreview /opt/claimreview
CMD ["uvicorn", "claimreview.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--limit-concurrency", "12"]

FROM api AS demo-worker
CMD ["python", "-m", "claimreview.worker"]

FROM runtime AS worker
COPY --from=worker-dependencies /opt/claimreview /opt/claimreview
ENV HF_HOME=/tmp/huggingface HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
CMD ["python", "-m", "claimreview.worker"]

FROM python:3.11.15-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KB_XLANG=0 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false \
    RAYON_NUM_THREADS=2 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       ca-certificates libseccomp2 pandoc poppler-utils \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/andantino
COPY engine/requirements-linux.txt /opt/andantino/requirements-linux.txt
RUN python -m pip install --no-cache-dir --only-binary=:all: \
        -r /opt/andantino/requirements-linux.txt \
    && python -m pip check
COPY engine/ /opt/andantino/engine/
COPY LICENSE NOTICE.md /opt/andantino/
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "-IB"]
CMD ["engine/andantino_http.py", "--help"]

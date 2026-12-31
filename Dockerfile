# Multi-stage build for RoaringLion FastAPI + Rust PyO3/Rayon kernel
FROM python:3.12-slim AS rust-builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl ca-certificates pkg-config \
    && rm -rf /var/lib/apt/lists/*

ENV RUSTUP_HOME=/usr/local/rustup \
    CARGO_HOME=/usr/local/cargo \
    PATH=/usr/local/cargo/bin:$PATH

RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
    | sh -s -- -y --profile minimal --default-toolchain stable

RUN pip install --no-cache-dir "maturin>=1.7,<2.0"

WORKDIR /build/engine
COPY engine/Cargo.toml engine/Cargo.lock engine/pyproject.toml ./
COPY engine/src ./src

# Enable AVX2 + FMA + BMI2 (`x86-64-v3`) on x86_64 hosts (all Xeon/EPYC/cloud CPUs since 2013);
# pass `--build-arg RUST_TARGET_CPU=""` for pre-2013 legacy CPUs. ARM64 uses native NEON automatically.
ARG RUST_TARGET_CPU="x86-64-v3"
RUN ARCH="$(uname -m)" \
    && if [ "$ARCH" = "x86_64" ] && [ -n "$RUST_TARGET_CPU" ]; then \
         RUSTFLAGS="-C target-cpu=$RUST_TARGET_CPU" maturin build --release --out /wheels; \
       else \
         maturin build --release --out /wheels; \
       fi


FROM python:3.12-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 kraken \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin kraken

WORKDIR /app

COPY --from=rust-builder /wheels/*.whl /tmp/wheels/
COPY backend/pyproject.toml /app/backend/pyproject.toml
COPY backend/alembic.ini /app/backend/alembic.ini
COPY backend/alembic /app/backend/alembic
COPY backend/app /app/backend/app
COPY backend/scripts/migrate_sqlite_to_postgres.py /app/backend/scripts/migrate_sqlite_to_postgres.py
COPY backend/scripts/export_openapi.py /app/backend/scripts/export_openapi.py
COPY bench/results.json /app/bench/results.json

RUN pip install --no-cache-dir /tmp/wheels/*.whl \
    && pip install --no-cache-dir "/app/backend[modal]" \
    && rm -rf /tmp/wheels

ENV PYTHONPATH=/app/backend \
    ROARING_LION_DATA_DIR=/data \
    PORT=8000 \
    MALLOC_ARENA_MAX=2

COPY deploy/docker/api-entrypoint.sh /usr/local/bin/api-entrypoint.sh
RUN chmod 0755 /usr/local/bin/api-entrypoint.sh \
    && mkdir -p /data && chown -R kraken:kraken /data

EXPOSE 8000

# Runs as UID 10001, the same UID as the customer appliance image.
# Only for a host whose data volume is root-owned: build with
# --build-arg KRAKEN_IMAGE_USER=0:0 (or start the container as root). The entrypoint
# then fixes the volume owner and drops to UID 10001 before the API starts.
ARG KRAKEN_IMAGE_USER=10001:10001
USER ${KRAKEN_IMAGE_USER}

ENTRYPOINT ["/usr/local/bin/api-entrypoint.sh"]
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --no-server-header"]

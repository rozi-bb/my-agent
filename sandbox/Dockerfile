# Image sandbox untuk tool `execute` (lihat sandbox/docker_sandbox.py).
# Build: `make sandbox`. Isinya Python + coreutils saja; container-nya jalan tanpa
# internet, tanpa env, bukan root, dengan root filesystem hanya-baca.
FROM python:3.13-slim

RUN useradd --uid 1000 --create-home sandbox \
    && mkdir /workspace \
    && chown sandbox:sandbox /workspace

USER sandbox
WORKDIR /workspace
CMD ["sleep", "infinity"]

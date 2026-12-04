# Pin by tag; after the first successful pull, replace with the digest:
#   docker inspect --format='{{index .RepoDigests 0}}' python:3.12.8-slim-bookworm
FROM python:3.12.8-slim-bookworm@sha256:2199a62885a12290dc9c5be3ca0681d367576ab7bf037da120e564723292a2f0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0 \
    PYTHONPATH=/app/src \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.lock .
RUN pip install --require-hashes -r requirements.lock

COPY pyproject.toml run.sh ./
COPY config ./config
COPY src ./src
COPY tests ./tests
COPY data ./data

RUN useradd --create-home --uid 10001 neri && mkdir -p /app/out && chown -R neri /app
USER neri

CMD ["sh", "run.sh"]

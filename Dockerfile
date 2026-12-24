# Worker image (no HTTP port): the container runs ``python -m worker``.
# Environment: ORCHESTRATOR_URL, MOCK_PROVIDERS_URL, FETCH_STRATEGIES_REPLICAS, MESSAGE_BROKER,
# RABBITMQ_URL and LOG_LEVEL (see README.md).
#
# Build with the shared library as a named context (the repository is not published):
#   docker build --build-context common=../vehicle-debts-common -t fetch-strategies .
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home app

WORKDIR /app

# Third-party dependencies (service + shared library + setuptools build backend), pinned with
# hashes: a tampered or unexpected release fails the build instead of entering the image.
COPY requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

# --no-deps: everything is already installed; --no-build-isolation: reuse the pinned setuptools.
COPY --from=common pyproject.toml README.md /common/
COPY --from=common src /common/src
RUN pip install --no-deps --no-build-isolation /common

COPY . /app
RUN pip install --no-deps --no-build-isolation /app

USER app

CMD ["python", "-m", "worker"]

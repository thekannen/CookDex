# Vite 8 requires Node ^20.19 || >=22.12 (see web/package.json engines).
# The web files are the same on every platform, so they are built once, on the
# build machine's own platform, instead of under emulation for each target.
FROM --platform=$BUILDPLATFORM node:22-alpine AS web-build
WORKDIR /web
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web ./
RUN npm run build:docker

FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    COOKDEX_ROOT=/app

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends bash curl ca-certificates gosu \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml constraints.txt README.md VERSION ./
COPY src ./src
COPY scripts ./scripts
COPY configs ./configs
COPY --from=web-build /web/dist ./web/dist

RUN python -m pip install --upgrade pip \
    && pip install --no-cache-dir -c constraints.txt '.[db]' \
    && rm -rf build src/*.egg-info

# The tagger data the ingredient parser needs; without it the library tries
# to download it at run time.
ENV NLTK_DATA=/usr/share/nltk_data
RUN python -m nltk.downloader -q -d "$NLTK_DATA" averaged_perceptron_tagger_eng \
    && rm -f "$NLTK_DATA"/taggers/*.zip

RUN addgroup --system app \
    && adduser --system --ingroup app app \
    && mkdir -p /app/cache /app/logs /app/reports \
    && chown -R app:app /app/configs /app/cache /app/logs /app/reports \
    && chmod +x /app/scripts/docker/entrypoint.sh

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD if [ "${WEB_SSL:-true}" = "false" ]; then \
        curl -f http://localhost:${WEB_BIND_PORT:-4820}${WEB_BASE_PATH:-/cookdex}/api/v1/health; \
      else \
        curl -fk https://localhost:${WEB_BIND_PORT:-4820}${WEB_BASE_PATH:-/cookdex}/api/v1/health; \
      fi || exit 1

ENTRYPOINT ["/app/scripts/docker/entrypoint.sh"]
CMD []

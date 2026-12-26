FROM python:3.12-slim

LABEL org.opencontainers.image.title="AI Visibility Monitor" \
      org.opencontainers.image.licenses="AGPL-3.0-only"

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

# The versions the tests passed on (constraints.txt; docs/testing.md)
COPY requirements.txt constraints.txt ./
RUN pip install -r requirements.txt -c constraints.txt

COPY src/ src/

# The core's version, which the release workflow passes (config.core_version(); docs/deployment.md). An instance's image
# inherits it.
ARG CORE_VERSION=""
ENV GEO_CORE_VERSION=$CORE_VERSION

# The instance's configuration folder (GEO_CONFIG_DIR, docs/configuration.md) is not part of the image: an instance
# builds FROM this image and copies its own into /app/config, or mounts one there. Empty, the tables start empty.
# Run as uid 1000 so files written to a mounted ./data volume belong to the usual host user.
RUN useradd --uid 1000 --create-home app && mkdir -p data config && chown app:app data
USER app

EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8501/_stcore/health')"

# The dashboard. The tick runs the same image with `python src/tick.py` as its command (docs/deployment.md).
CMD ["sh", "src/start.sh"]

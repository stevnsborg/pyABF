# The owners' association API. Build from the repository root (the image includes pyabf for PDFs):
#
#   docker build -f database/Dockerfile -t oa-api:$(git rev-parse --short HEAD) .
#
# Runs as a non-root user (uid 10001) with a read-only root filesystem; only /tmp must be writable.
# Commands:  uvicorn (default) · python -m app.retention · python db/migrate.py

ARG PYTHON_IMAGE=python:3.13-slim-trixie

FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY database/requirements.txt /build/database/requirements.txt
RUN pip install -r /build/database/requirements.txt
COPY pyproject.toml README.md LICENSE /build/
COPY src /build/src
RUN pip install "/build[docs]"

FROM ${PYTHON_IMAGE}
# Pango/HarfBuzz for WeasyPrint (PDF), and fonts for the house style's font stack.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 \
        fonts-dejavu-core fonts-liberation \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin app
COPY --from=build /opt/venv /opt/venv
WORKDIR /srv
COPY database/app ./app
COPY database/db ./db
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    XDG_CACHE_HOME=/tmp/.cache
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--timeout-graceful-shutdown", "20", "--no-server-header"]

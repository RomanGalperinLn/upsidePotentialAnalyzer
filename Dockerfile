# Website image: FastAPI + the same engine/CLI the desktop app uses.
# Build:  docker build -t upside-potential .
# Run:    docker run -p 8000:8000 upside-potential   →  http://localhost:8000
FROM python:3.12-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt requirements-web.txt ./
RUN python -m venv /venv && /venv/bin/pip install -r requirements-web.txt

FROM python:3.12-slim
ENV PATH=/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    MPLBACKEND=Agg \
    PORT=8000 \
    REPORT_CACHE_DIR=/home/app/reports
COPY --from=build /venv /venv
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --chown=app:app fund_analyzer ./fund_analyzer
USER app
RUN python -c "import fund_analyzer.web.app"   # fail the build, not the deploy, on an import error
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz', timeout=4)"
# ONE process on purpose: the report cache and rate limits live in memory.
CMD ["sh", "-c", "exec uvicorn fund_analyzer.web.app:app --host 0.0.0.0 --port ${PORT} --proxy-headers --forwarded-allow-ips='*'"]

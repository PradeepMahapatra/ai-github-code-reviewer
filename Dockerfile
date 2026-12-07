# syntax=docker/dockerfile:1

# --- build: install the app's packages and Semgrep into two separate venvs ---
FROM python:3.13-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/app && python -m venv /opt/semgrep
COPY requirements.txt .
RUN /opt/app/bin/pip install -r requirements.txt
# Own venv: Semgrep pins its dependency versions, which would clash with the app's.
# 1.188.0 is the version the pinned ruleset was verified with (CLAUDE.md).
RUN /opt/semgrep/bin/pip install semgrep==1.188.0

# --- runtime: no compilers, no pip caches, non-root ---
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/app/bin:$PATH" \
    DATABASE_PATH=/data/reviews.db
COPY --from=build /opt/app /opt/app
COPY --from=build /opt/semgrep /opt/semgrep
RUN ln -s /opt/semgrep/bin/semgrep /usr/local/bin/semgrep \
    && useradd --create-home --uid 10001 app \
    && mkdir /data && chown app /data
WORKDIR /app
COPY app ./app
# The Semgrep ruleset is NOT in the image (its license forbids distributing it).
# Mount it at /app/semgrep_rules at run time; docker-compose.yml does this.
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLCONFIGDIR=/tmp/matplotlib \
    FLS_DB_PATH=/data/frontline.db

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY tests ./tests
COPY pytest.ini .

# Run as an unprivileged user; /data is the only place it may write.
RUN useradd --system --uid 10001 fls && mkdir -p /data && chown fls /data
USER fls
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=4s --start-period=20s --retries=6 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"

# One worker on purpose: the terrain cache lives in this process's memory.
# h11 on purpose: the httptools parser drops the bodies Arma Reforger sends over http://.
# Keep-alive must outlast the plugin's 5 s posting interval: when a connection closes just
# as the game reuses it, the game repeats the request with an empty body.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--http", "h11", \
     "--timeout-keep-alive", "120"]

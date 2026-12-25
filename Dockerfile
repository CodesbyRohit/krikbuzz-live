FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN groupadd -r krikbuzz -g 10001 && useradd -r -u 10001 -g krikbuzz krikbuzz \
    && mkdir -p /data && chown 10001:10001 /data

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY krikbuzz krikbuzz
COPY migrations migrations
COPY scripts scripts
COPY public public
COPY server.py .

ENV PORT=8080 \
    HOST=0.0.0.0 \
    DB=/data/match.db \
    ENV=production

USER 10001
EXPOSE 8080

HEALTHCHECK --interval=15s --timeout=4s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; p=os.getenv('PORT','8080'); urllib.request.urlopen(f'http://127.0.0.1:{p}/api/ready', timeout=3)"

CMD ["python", "server.py"]

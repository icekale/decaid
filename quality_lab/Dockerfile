FROM python:3.12-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    QUALITY_LAB_DB=/data/quality_lab.sqlite3 \
    QUALITY_LAB_HOST=0.0.0.0 \
    QUALITY_LAB_PORT=8787

RUN addgroup -S -g 10001 qualitylab \
    && adduser -S -D -H -u 10001 -G qualitylab -h /app -s /sbin/nologin qualitylab \
    && mkdir -p /app/quality_lab /data \
    && chown qualitylab:qualitylab /data

WORKDIR /app
COPY --chown=root:root *.py /app/quality_lab/

COPY --chown=root:root ui/ /app/quality_lab/ui/

USER qualitylab
VOLUME ["/data"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('QUALITY_LAB_PORT', '8787') + '/health', timeout=4)"]

CMD ["python", "-m", "quality_lab", "serve"]

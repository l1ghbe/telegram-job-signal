FROM python:3.11-slim
WORKDIR /app
COPY requirements-runtime.txt /app/requirements-runtime.txt
RUN python -m pip install --no-cache-dir -r requirements-runtime.txt \
    && mkdir -p /data && chown 10001:10001 /data
COPY outputs/telegram-jobs-bot/ /app/
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TELEGRAM_JOB_SIGNAL_DATA=/data
VOLUME ["/data"]
HEALTHCHECK --interval=30s --start-period=60s --timeout=5s \
    CMD python -c "import json,datetime,pathlib; p=pathlib.Path('/data/.health.json'); h=json.loads(p.read_text()); assert (datetime.datetime.now(datetime.timezone.utc)-datetime.datetime.fromisoformat(h['heartbeat_at'])).total_seconds()<120"
CMD ["python", "product.py", "run", "--data-dir", "/data"]

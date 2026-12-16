FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEMO_DATABASE_PATH=/app/fixtures/demo_collector.db

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

RUN useradd --create-home --uid 10001 demo
COPY --chown=demo:demo app ./app
COPY --chown=demo:demo fixtures/demo_collector.db ./fixtures/demo_collector.db

USER demo

CMD ["python", "-m", "app.demo"]

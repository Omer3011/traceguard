# One image, two roles:
#   default            scoring API + analyst dashboard on $PORT (hosted demo: bundled samples, trained model)
#   docker compose     mock bank on :8000 and scorer on :8001 sharing ./data (see docker-compose.yml)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN useradd --create-home --uid 1000 app && chown -R app /app
USER app

ENV PORT=7860 TG_DATA_DIR=/app/samples
EXPOSE 7860
CMD ["sh", "-c", "uvicorn scorer.api:app --host 0.0.0.0 --port ${PORT}"]

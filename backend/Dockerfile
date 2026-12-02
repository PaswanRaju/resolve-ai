FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    # Where fastembed keeps the local embedding model, inside the image.
    FASTEMBED_CACHE_PATH=/app/models
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Download the local embedding model (about 70 MB) at build time, so containers start fast
# and work offline. Only used when EMBEDDING_PROVIDER=local (the default).
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')" \
    && useradd --create-home appuser \
    && chown -R appuser /app/models

COPY app ./app
COPY scripts ./scripts
# The synthetic data generator, for the one-off seeding task in AWS (make deploy-seed).
COPY seed ./seed

USER appuser

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

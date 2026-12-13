FROM python:3.12

ENV PYTHONUNBUFFERED=1 \
    SHELF_DB=/data/shelf.db \
    UNSHIP_SNAPSHOT_REF=seed:7 \
    UNSHIP_SNAPSHOT_SCOPE=instance

RUN apt-get update && apt-get install -y \
    build-essential \
    gcc \
    git \
    curl \
    vim \
    libpq-dev \
    && pip install --upgrade pip uv

WORKDIR /srv/shelf
COPY . .

RUN uv export --no-hashes --format requirements-txt > requirements.txt \
    && pip install -r requirements.txt

RUN mkdir -p /data

EXPOSE 8080
CMD ["sh", "-c", "python -m app.seed --reset && uvicorn app.main:app --host 0.0.0.0 --port 8080"]

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TIDAL_DB=/app/data/trips.db

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p /app/data

EXPOSE 8000

# 演示规模：单 worker + 多线程即可；SQLite 短连接 + WAL。
CMD ["gunicorn", "-w", "1", "--threads", "8", "--bind", "0.0.0.0:8000", "app:app"]

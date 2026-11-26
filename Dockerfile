FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Europe/Paris
WORKDIR /app

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 motus \
    && useradd --uid 10001 --gid 10001 --no-create-home motus \
    && install -d -o motus -g motus /app/data

COPY motus/ ./motus/

USER motus
CMD ["python", "-m", "motus"]

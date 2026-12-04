FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . /app/backend/

ENV PYTHONPATH=/app

EXPOSE 8000

# Loopback by default. For `docker run -p` (bridge networking) set BIND_HOST=0.0.0.0 and publish on
# loopback only (-p 127.0.0.1:8000:8000). Trust X-Forwarded-* from loopback only; single worker (the
# login rate limiter is per-worker).
CMD ["sh", "-c", "exec uvicorn backend.main:app --host \"${BIND_HOST:-127.0.0.1}\" --port 8000 --proxy-headers --forwarded-allow-ips 127.0.0.1"]

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/home/demo \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt
WORKDIR /app/server
COPY server/requirements.txt ./requirements.txt
RUN test -s "$SSL_CERT_FILE" \
    && pip install --no-cache-dir -r requirements.txt \
    && useradd --create-home demo \
    && install -d -o demo -g demo /var/lib/hesperides
COPY server/apps ./apps
COPY server/modules ./modules
COPY client /app/client
COPY evals/resultados /app/evals/resultados
USER demo
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/api/health', timeout=2).close()"]
CMD ["python", "-m", "uvicorn", "apps.api:app_desde_entorno", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-graceful-shutdown", "10"]

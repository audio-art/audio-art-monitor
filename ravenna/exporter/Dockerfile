# Construir desde la raíz del repositorio (necesita el cliente Ember+ de wireless/):
#   docker build -f ravenna/exporter/Dockerfile -t ravenna-exporter .
FROM python:3.12-slim
WORKDIR /app
COPY ravenna/exporter/ravenna_exporter.py ravenna/exporter/lawo_ember.py ./
COPY wireless/exporter/drivers/emberplus.py ./
ENV PYTHONUNBUFFERED=1 METRICS_PORT=9877
EXPOSE 9877
CMD ["python", "/app/ravenna_exporter.py"]

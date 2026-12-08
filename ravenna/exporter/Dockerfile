FROM python:3.12-slim
WORKDIR /app
COPY ravenna_exporter.py .
ENV PYTHONUNBUFFERED=1 METRICS_PORT=9877
EXPOSE 9877
CMD ["python", "/app/ravenna_exporter.py"]

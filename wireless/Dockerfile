FROM python:3.12-alpine
WORKDIR /app
COPY exporter/ /app/exporter/
EXPOSE 9878
ENTRYPOINT ["python3", "/app/exporter/wireless_exporter.py", "-c", "/config/config.json"]

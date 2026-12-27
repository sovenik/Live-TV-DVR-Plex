ARG BUILD_FROM=ghcr.io/home-assistant/aarch64-base:latest
FROM ${BUILD_FROM}

ENV LANG C.UTF-8

RUN apk add --no-cache python3 py3-pip gzip ca-certificates tzdata

WORKDIR /app

COPY run.py /app/run.py
RUN chmod +x /app/run.py

EXPOSE 8081

ENTRYPOINT ["python3", "-u", "/app/run.py"]

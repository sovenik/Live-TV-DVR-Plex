ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base:latest
FROM ${BUILD_FROM}

ENV LANG C.UTF-8

# Install Python3 and HTTP dependencies
RUN apk add --no-cache python3 py3-pip py3-requests py3-urllib3

WORKDIR /app
COPY run.py /app/run.py

EXPOSE 8080

CMD [ "python3", "-u", "/app/run.py" ]

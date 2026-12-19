ARG BUILD_FROM=kometateam/kometa:latest
FROM ${BUILD_FROM}

ENV LANG C.UTF-8

WORKDIR /app

# Create automatic sync wrapper script with explicit writable /config/config.yml path
RUN echo '#!/bin/sh' > /run_kometa.sh && \
    echo 'if [ -f /homeassistant/config.yml ]; then cp /homeassistant/config.yml /config/config.yml; fi' >> /run_kometa.sh && \
    echo 'if [ -f /homeassistant/config.yaml ]; then cp /homeassistant/config.yaml /config/config.yaml; fi' >> /run_kometa.sh && \
    echo 'exec python3 /app/kometa.py --config /config/config.yml "$@"' >> /run_kometa.sh && \
    chmod +x /run_kometa.sh

ENTRYPOINT ["/run_kometa.sh"]

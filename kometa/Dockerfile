ARG BUILD_FROM=kometateam/kometa:latest
FROM ${BUILD_FROM}

ENV LANG C.UTF-8

# Create wrapper entrypoint script with automatic kometa.py path resolution
RUN echo '#!/bin/sh' > /run_kometa.sh && \
    echo 'if [ -f /homeassistant/config.yml ]; then cp /homeassistant/config.yml /config/config.yml; fi' >> /run_kometa.sh && \
    echo 'if [ -f /homeassistant/config.yaml ]; then cp /homeassistant/config.yaml /config/config.yaml; fi' >> /run_kometa.sh && \
    echo 'find / -maxdepth 3 -name "kometa.py" -exec python3 {} "$@" \;' >> /run_kometa.sh && \
    chmod +x /run_kometa.sh

ENTRYPOINT ["/run_kometa.sh"]

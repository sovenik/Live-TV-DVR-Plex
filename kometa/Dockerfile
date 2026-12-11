ARG BUILD_FROM=kometateam/kometa:latest
FROM ${BUILD_FROM}

ENV LANG C.UTF-8

# Symlink persistent HA /data to /config so settings persist permanently
RUN mkdir -p /data && rm -rf /config && ln -s /data /config

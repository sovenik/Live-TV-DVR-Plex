ARG BUILD_FROM=lscr.io/linuxserver/transmission:latest
FROM ${BUILD_FROM}

ENV LANG C.UTF-8

# Symlink persistent HA /data to /config
RUN rm -rf /config && ln -s /data /config

EXPOSE 9091 51413

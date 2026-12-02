ARG BUILD_FROM=lscr.io/linuxserver/bazarr:latest
FROM ${BUILD_FROM}

ENV LANG C.UTF-8

# Symlink persistent Home Assistant /data directory to /config
RUN rm -rf /config && ln -s /data /config

EXPOSE 6767

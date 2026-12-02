ARG BUILD_FROM=lscr.io/linuxserver/overseerr:latest
FROM ${BUILD_FROM}

ENV LANG C.UTF-8

# Symlink persistent Home Assistant /data directory to /config so settings persist permanently across restarts
RUN rm -rf /config && ln -s /data /config

EXPOSE 5055

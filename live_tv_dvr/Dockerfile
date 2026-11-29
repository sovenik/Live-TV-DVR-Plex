FROM python:3.11-alpine

ENV LANG C.UTF-8
ENV PYTHONUNBUFFERED 1

WORKDIR /app
COPY run.py /app/run.py

EXPOSE 8080

CMD [ "python3", "-u", "/app/run.py" ]

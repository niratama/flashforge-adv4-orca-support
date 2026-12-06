ARG BUILD_FROM=ghcr.io/home-assistant/amd64-base-python:3.12-alpine3.20
FROM ${BUILD_FROM}

ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml ./
COPY proxy/ ./proxy/
COPY run.sh ./

RUN apk add --no-cache gcc musl-dev linux-headers \
    && pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . \
    && chmod a+x /app/run.sh

CMD [ "/app/run.sh" ]

FROM python:3.14.5-alpine3.22

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

RUN apk add --no-cache gcc musl-dev libffi-dev

COPY pyproject.toml uv.lock ./
# uv needs git to fetch the logger package; nothing needs it afterwards.
RUN apk add --no-cache --virtual .fetch-deps git \
    && uv sync --frozen --no-dev --no-install-project \
    && apk del .fetch-deps
COPY rltournamentbot/ rltournamentbot/
COPY main.py .

CMD ["uv", "run", "--no-sync", "python", "main.py"]

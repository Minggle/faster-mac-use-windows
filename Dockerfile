FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE ATTRIBUTION.md TRADEMARKS.md NOTICE ./
COPY src ./src
COPY extension ./extension

RUN pip install --no-cache-dir .

ENTRYPOINT ["fmu", "mcp"]

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

LABEL io.modelcontextprotocol.server.name="io.github.yannabadie/eu-us-opendata-mcp"
LABEL org.opencontainers.image.source="https://github.com/yannabadie/eu-us-opendata-mcp"
LABEL org.opencontainers.image.licenses="MIT"

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src

RUN pip install --no-cache-dir --no-compile . \
    && groupadd --system --gid 10001 mcpuser \
    && useradd --system --uid 10001 --gid mcpuser --no-create-home --shell /usr/sbin/nologin mcpuser

USER 10001:10001

ENTRYPOINT ["eu-us-opendata-mcp"]

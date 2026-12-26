FROM node:24-slim AS vendor
WORKDIR /tmp
RUN npm pack --silent mermaid@13.0.0 && tar xzf mermaid-13.0.0.tgz

FROM python:3.14-slim
WORKDIR /app
COPY requirements.txt .
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt
COPY --from=vendor /tmp/package/dist/mermaid.min.js /opt/vendor/
COPY . .
ENV PYTHONDONTWRITEBYTECODE=1
USER nobody
CMD ["uvicorn", "app:from_environment", "--factory", "--host", "0.0.0.0", "--port", "8790", "--reload", "--reload-include", "*.html"]

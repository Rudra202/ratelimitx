FROM python:3.12-slim
WORKDIR /opt/ratelimitx
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir ".[fastapi,redis]" "uvicorn>=0.23"
COPY deploy/app.py /srv/app.py
RUN useradd --system app
USER app
WORKDIR /srv
EXPOSE 8000
# Behind a reverse proxy, configure trusted_proxies instead of proxy headers.
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]

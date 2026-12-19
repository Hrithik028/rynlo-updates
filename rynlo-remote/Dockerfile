FROM python:3.12-slim

WORKDIR /app

COPY server/requirements.txt ./server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt

COPY server ./server

ENV PYTHONUNBUFFERED=1
# Inside the container we listen on 0.0.0.0 while docker-compose binds the host port
# strictly to 127.0.0.1 or the Tailscale interface IP.
ENV BIND_HOST=0.0.0.0
ENV ALLOW_INSECURE_PUBLIC_BIND=true
ENV RYNLO_REMOTE_PORT=8787
ENV RYNLO_REMOTE_DB_PATH=/data/rynlo_remote.db

VOLUME ["/data"]
EXPOSE 8787

CMD ["python", "-m", "server.main"]

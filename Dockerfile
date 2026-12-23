FROM python:3.13-alpine
LABEL org.opencontainers.image.source=https://github.com/chix1/claudes-fun
RUN apk add --no-cache tzdata
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Europe/Stockholm
WORKDIR /app
COPY saldo ./saldo
VOLUME /config
EXPOSE 8612
HEALTHCHECK --interval=5m --timeout=5s --start-period=10s CMD wget -qO /dev/null "http://127.0.0.1:${PORT:-8612}/healthz" || exit 1
CMD ["python", "-m", "saldo"]

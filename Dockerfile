FROM python:3.12-alpine
COPY app /app
RUN mkdir /data && chown 99:100 /data
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 99:100
VOLUME /data
EXPOSE 8090
HEALTHCHECK --interval=60s CMD wget -qO /dev/null "http://127.0.0.1:${PORT:-8090}/health"
CMD ["python", "/app/server.py"]

# The staging cron job (M2 B10): retention alert every hour, encrypted backup once a day. Built by Render from the
# public repository; holds no secret. Context: the repository root.
#   docker build -f backend/ops/staging/Dockerfile -t carvis-staging-cron .
FROM postgres:17-alpine@sha256:af0fdbc877fc571fd90e131fc083cd84b6ab35e2123a34192592c016cffb8428
RUN apk add --no-cache age rclone
COPY backend/ops/staging/ /carvis/
USER postgres
WORKDIR /tmp
ENTRYPOINT []
CMD ["sh", "/carvis/cron.sh"]

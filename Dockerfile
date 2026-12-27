# One small image for a shared 1 OCPU VM: no browser. The spare voice (VOICEVOX) is a container of its own.
# ffmpeg (Debian's build, with librsvg) draws the slides and maps; poppler reads the PDF charts and books (poppler-data: Japanese ones that do not carry their character tables); pango sets the text of the PDF in the ZIP.
FROM python:3.12-slim-bookworm AS sso
# Compiled here, so that the compiler stays out of the image.
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev libkrb5-dev
COPY requirements-sso.txt ./
RUN pip wheel --no-cache-dir -w /wheels -r requirements-sso.txt

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 XDG_CACHE_HOME=/tmp/cache HOME=/tmp CAVOK_DATA=/data
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg poppler-utils poppler-data libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 libgssapi-krb5-2 fonts-noto-cjk fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=sso /wheels /wheels
RUN pip install --no-cache-dir --no-index /wheels/*.whl
COPY cavok ./cavok
COPY web ./web
RUN chmod -R a+rX cavok web && mkdir -p /data && chown 10001:10001 /data
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3)"]
CMD ["python", "-m", "cavok"]

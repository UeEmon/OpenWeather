# Small image for a shared 1 OCPU VM: no browser, no local speech engine.
# ffmpeg (Debian build, with librsvg) renders the SVG slides and encodes MP4.
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 XDG_CACHE_HOME=/tmp/cache HOME=/tmp
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY --chmod=644 facts.py taf_judge.py providers.py scriptgen.py speech.py slides.py server.py ./
RUN mkdir -p /data/briefings && chown -R 10001:10001 /data
USER 10001:10001
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health',timeout=3)"]
CMD ["python", "server.py"]

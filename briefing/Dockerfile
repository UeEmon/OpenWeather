# Playwright's image ships Chromium and its system libraries for amd64 and arm64 (Oracle Ampere).
FROM mcr.microsoft.com/playwright/python:v1.65.3-noble
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY --chmod=644 facts.py providers.py scriptgen.py speech.py render.py server.py ./
COPY --chmod=644 render ./render
RUN mkdir -p /data/briefings && chown -R pwuser:pwuser /data && chmod 755 /app/render
USER pwuser
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health',timeout=3)"]
CMD ["python", "server.py"]

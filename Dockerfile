FROM python:3.11-slim

# poppler-utils: pdftotext for drawings; GL/X libs: needed by OpenCascade (cadquery-ocp / vtk) even headless
RUN apt-get update && apt-get install -y --no-install-recommends \
        poppler-utils libgl1 libglu1-mesa libxrender1 libxext6 libxi6 libsm6 libxkbcommon0 \
    && rm -rf /var/lib/apt/lists/*

# Hugging Face Spaces run as uid 1000
RUN useradd -m -u 1000 app
WORKDIR /app

COPY pyproject.toml ./
COPY mplanner ./mplanner
RUN pip install --no-cache-dir -e . && chown -R app /app

COPY web ./web
COPY docs/licenses ./licenses

ENV MPLANNER_DATA=/tmp/mplanner PYTHONUNBUFFERED=1
USER app
EXPOSE 7860
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:7860/healthz')"
CMD ["uvicorn", "mplanner.api:app", "--host", "0.0.0.0", "--port", "7860", "--workers", "1", "--proxy-headers", "--forwarded-allow-ips", "*"]

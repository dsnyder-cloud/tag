FROM python:3.13-slim-bookworm@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# 1.8.0: fpcalc (Chromaprint) listens for the theme TV episodes share, to mark their intros.
# 1.9.0: ffmpeg/ffprobe read the end of each episode for its closing music (credits).
RUN apt-get update && apt-get install -y --no-install-recommends libchromaprint-tools ffmpeg && rm -rf /var/lib/apt/lists/*
COPY requirements.txt ./
# Pillow makes the small fanart thumbnails; pinned by version and wheel hash.
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements.txt
COPY app.py VERSION ./
COPY static ./static
# Any non-root user works; compose.yaml usually sets one that owns the media folders.
USER 1000:1000
EXPOSE 8787
CMD ["python", "-B", "app.py"]

FROM python:3.12-slim

# Install FFmpeg and Opus runtime libraries for Discord voice streaming
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg libopus0 && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .
COPY bot_app ./bot_app
COPY web ./web

RUN mkdir -p /app/data/cache /app/data/tts_tmp

EXPOSE 8443

CMD ["python", "bot.py"]

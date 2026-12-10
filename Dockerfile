FROM python:3.12-slim

# yt-dlp needs a JS runtime (Deno) for YouTube extraction
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

ENV PYTHONUNBUFFERED=1
EXPOSE 8765
CMD ["python", "server_simple.py"]

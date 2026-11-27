FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    tesseract-ocr \
    libzbar0 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . /app
RUN pip install --no-cache-dir -e ".[ocr]"

EXPOSE 8420
ENTRYPOINT ["briefgate"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8420"]

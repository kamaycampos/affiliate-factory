# Factory HQ: every member's factory on one server we own (Oracle Cloud Always Free, $0).
FROM python:3.11-slim-bookworm

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg git curl ca-certificates fonts-liberation cmake build-essential openssl \
    && rm -rf /var/lib/apt/lists/*

# whisper.cpp pinned to the commit the Mac and the old GitHub factories run (same word timings).
RUN git clone -q https://github.com/ggml-org/whisper.cpp /tmp/w && git -C /tmp/w checkout -q 2ca53bb45e38748d07b310eeb36245a7157ac882 \
 && cmake -S /tmp/w -B /tmp/w/build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DBUILD_SHARED_LIBS=OFF -DWHISPER_BUILD_TESTS=OFF >/dev/null \
 && cmake --build /tmp/w/build -j"$(nproc)" --config Release --target whisper-cli >/dev/null \
 && mkdir -p /opt/wcache && cp /tmp/w/build/bin/whisper-cli /opt/wcache/ && rm -rf /tmp/w \
 && curl -sL -o /opt/wcache/ggml-small.en.bin https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-small.en.bin \
 && test -s /opt/wcache/ggml-small.en.bin

RUN pip install --no-cache-dir opencv-python-headless numpy pillow requests pyyaml \
      "yt-dlp[default,curl-cffi]" curl_cffi

WORKDIR /app
COPY . /app
RUN chmod +x /app/hq/bin/gh /app/hq/hooks/post-receive && git config --system --add safe.directory '*' \
 && git config --system user.name factory-hq && git config --system user.email factory@hq.local

ENV HQ_DATA=/data HQ_WORK=/work HQ_WCACHE=/opt/wcache HQ_OWN_TMP=1 PYTHONUNBUFFERED=1 CPU_LIMIT=8
CMD ["python3", "/app/hq/server.py"]

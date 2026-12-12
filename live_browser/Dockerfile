FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update && apt-get install -y --no-install-recommends chromium chromium-driver chromium-sandbox pipewire pipewire-pulse wireplumber pulseaudio-utils dbus python3 ca-certificates xvfb xauth x11vnc novnc websockify && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home --uid 11000 dotcall
RUN mkdir -p /app /profile && chown dotcall:dotcall /profile
COPY worker.py desktop test_worker.py /app/
USER dotcall

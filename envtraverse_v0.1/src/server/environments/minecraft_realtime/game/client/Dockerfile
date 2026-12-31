FROM eclipse-temurin:21-jre-jammy@sha256:dff6eb46527bd293a3c06bbbe9e64e8c9f91f01905b5abbdad31761c03059d2c AS base

# Match LWJGL's GLFW 3.4 backends while fixing X11 key presses across timestamp rollover.
FROM base AS glfw
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl patch cmake gcc libc6-dev make pkg-config \
    libx11-dev libxrandr-dev libxinerama-dev libxcursor-dev libxi-dev libxext-dev \
    libwayland-dev libxkbcommon-dev \
    && rm -rf /var/lib/apt/lists/*
RUN curl --retry 3 --retry-all-errors -fsSL https://codeload.github.com/glfw/glfw/tar.gz/refs/tags/3.4 -o glfw.tar.gz \
    && echo "c038d34200234d071fae9345bc455e4a8f2f544ab60150765d7704e08f3dac01  glfw.tar.gz" | sha256sum -c - \
    && tar -xzf glfw.tar.gz --strip-components=1
COPY client/glfw-x11-rollover.patch .
RUN patch -p1 --fuzz=0 --forward < glfw-x11-rollover.patch \
    && cmake -S . -B out -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=ON \
       -DGLFW_BUILD_EXAMPLES=OFF -DGLFW_BUILD_TESTS=OFF -DGLFW_BUILD_DOCS=OFF \
    && cmake --build out --parallel 4

FROM gradle:8.10.2-jdk21@sha256:963d59f7f22767da4efbcf46b661361b61af5fb88b0309da1071c4234c647eba AS menu-guard
WORKDIR /build
COPY client/menu_guard/ ./
RUN --mount=type=cache,target=/build-cache,sharing=locked gradle --gradle-user-home /build-cache --no-daemon build

FROM base AS assets

ENV DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99 \
    LIBGL_ALWAYS_SOFTWARE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app \
    WIDTH=960 HEIGHT=540 \
    MINECRAFT_VERSION=1.21.1 \
    PLAYER_NAME=AgentPlayer AUTH_MODE=offline \
    SERVER_HOST=server SERVER_PORT=25565

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-venv ca-certificates xvfb xauth x11-utils xdotool \
    openbox libgl1-mesa-dri libglx-mesa0 libglu1-mesa libasound2 \
    libxrandr2 libxinerama1 libxcursor1 libxi6 libxtst6 libgtk-3-0 \
    fonts-dejavu-core procps \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/venv \
    && useradd --create-home --uid 1000 minecraft \
    && mkdir -p /app /data/client /run/client \
    && chown -R minecraft:minecraft /data/client /run/client

WORKDIR /app
COPY bridge/requirements.txt /app/bridge/requirements.txt
COPY client/requirements.lock.txt /opt/minecraft-realtime/requirements.lock.txt
RUN pip install --no-cache-dir -c /opt/minecraft-realtime/requirements.lock.txt portablemc==5.0.6 -r /app/bridge/requirements.txt

# This layer depends on the pinned installer, not on capture/runtime source.
# Docker populates each new client data volume from this pristine snapshot.
COPY client/install_assets.py /opt/minecraft-realtime/install_assets.py
USER minecraft
RUN python /opt/minecraft-realtime/install_assets.py

FROM assets
ENV CAPTURE_FPS=10
COPY --from=menu-guard /build/build/libs/minecraft-realtime-menu-guard-1.0.0.jar /opt/envtraverse/menu-guard.jar
COPY --from=glfw /build/out/src/libglfw.so.3.4 /opt/envtraverse/libglfw.so
COPY client/*.py client/openbox.xml /app/client/
COPY bridge/*.py /app/bridge/

LABEL io.envtraverse.minecraft_realtime.prepared="1"
EXPOSE 8000
ENTRYPOINT ["python", "-m", "client.runtime"]

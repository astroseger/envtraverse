FROM python:3.11-slim-bookworm

ARG FREEHAND_VERSION=0.1.5
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git bash \
    && rm -rf /var/lib/apt/lists/* \
    && python3 -m venv /opt/freehand \
    && /opt/freehand/bin/pip install --no-cache-dir "freehand-ai==${FREEHAND_VERSION}" \
    && ln -s /opt/freehand/bin/freehand /usr/local/bin/freehand \
    && freehand --version

ARG USER_ID=1000
ARG GROUP_ID=1000
RUN if ! getent group "${GROUP_ID}" >/dev/null; then groupadd -g "${GROUP_ID}" user; fi \
    && if ! getent passwd "${USER_ID}" >/dev/null; then \
         useradd -m -u "${USER_ID}" -g "${GROUP_ID}" -s /bin/bash user; \
       fi \
    && mkdir -p /home/user/.freehand /home/user/run \
    && chown -R "${USER_ID}:${GROUP_ID}" /home/user

ENV HOME=/home/user FREEHAND_HOME=/home/user/.freehand
USER ${USER_ID}:${GROUP_ID}
WORKDIR /home/user/run
CMD ["/bin/bash"]

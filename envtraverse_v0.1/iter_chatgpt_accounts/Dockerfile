FROM python:3.12-slim-bookworm

# Keep this in sync with src/agents/iter_agent_native_v1/Dockerfile.
ARG ITER_COMMIT=f1f208c4a0cc791c90ba274a47407faaa301243d
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/* \
    && git clone --single-branch --branch chatgpt-subscription-pr https://github.com/astroseger/iter.git /opt/iter \
    && git -C /opt/iter checkout --detach "${ITER_COMMIT}" \
    && test "$(git -C /opt/iter rev-parse HEAD)" = "${ITER_COMMIT}" \
    && rm -rf /opt/iter/.git \
    && python3 -m venv /opt/iter-venv \
    && /opt/iter-venv/bin/python -m pip install --no-cache-dir -r /opt/iter/requirements-chatgpt.txt

ARG USER_ID=1000
ARG GROUP_ID=1000
RUN if ! getent group "${GROUP_ID}" >/dev/null; then groupadd -g "${GROUP_ID}" user; fi \
    && if ! getent passwd "${USER_ID}" >/dev/null; then \
         useradd -m -u "${USER_ID}" -g "${GROUP_ID}" -s /bin/bash user; \
       fi \
    && mkdir -p /home/user/.config/iter /home/user/run \
    && chown -R "${USER_ID}:${GROUP_ID}" /home/user

ENV HOME=/home/user ITER_CHATGPT_HOME=/home/user/.config/iter
USER ${USER_ID}:${GROUP_ID}
WORKDIR /home/user/run

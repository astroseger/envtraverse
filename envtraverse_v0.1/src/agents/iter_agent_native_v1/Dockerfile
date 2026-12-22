# Native Iter experiment image. Keep ITER_COMMIT aligned with the account image.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y \
    ca-certificates \
    curl \
    git \
    bash \
    sudo \
    nodejs \
    npm \
    python3-venv \
    && rm -rf /var/lib/apt/lists/*

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3-numpy \
    python3-scipy \
    python3-sympy \
    python3-mpmath \
    python3-networkx \
    python3-mpi4py \
    python3-jsonschema \
    python3-json-pointer \
    python3-jsonpatch \
    python3-pydantic \
    python3-pyrsistent \
    python3-attr \
    python3-typeguard \
    python3-typing-extensions \
    python3-lark \
    python3-protobuf \
    python3-yaml \
    python3-matplotlib \
    python-matplotlib-data \
    python3-contourpy \
    python3-cycler \
    python3-kiwisolver \
    python3-pyparsing \
    python3-dateutil \
    python3-pil \
    python3-pydot \
    python3-fonttools \
    python3-ufolib2 \
    python3-olefile \
    python3-requests \
    python3-opencv \
    python3-skimage \
    python3-imageio \
    python3-tifffile \
    python3-pandas \
    python3-sklearn \
    python3-joblib \
    python3-tqdm \
    python3-rich \
    python3-z3 \
    python3-pycosat \
    python3-pulp \
    python3-shapely \
    python3-rtree \
    python3-pygraphviz \
    graphviz \
    python3-statsmodels \
    python3-numexpr \
    python3-h5py \
    python3-tables \
    && rm -rf /var/lib/apt/lists/*

# Share Ubuntu's scientific packages with Iter's virtual environment.
ARG ITER_COMMIT=cba9f383e51ed73abae7a9ea2fa34a286108cf13
RUN git clone --single-branch --branch chatgpt-subscription-pr https://github.com/astroseger/iter.git /opt/iter \
    && git -C /opt/iter checkout --detach "${ITER_COMMIT}" \
    && test "$(git -C /opt/iter rev-parse HEAD)" = "${ITER_COMMIT}" \
    && rm -rf /opt/iter/.git \
    && python3 -m venv --system-site-packages /opt/iter-venv \
    && /opt/iter-venv/bin/python -m pip install --no-cache-dir -r /opt/iter/requirements-chatgpt.txt \
    && /opt/iter-venv/bin/python -c "import openai, jwt, filelock, numpy, scipy, sympy, sklearn, cv2, z3"

ARG USER_ID=1000
ARG GROUP_ID=1000

# Ubuntu 24.04 images may already contain user "ubuntu" with UID 1000.
# Remove it to avoid UID/name conflicts.
RUN if id ubuntu >/dev/null 2>&1; then userdel -r ubuntu || true; fi \
    && if getent group ubuntu >/dev/null 2>&1; then groupdel ubuntu || true; fi \
    && if getent group ${GROUP_ID} >/dev/null 2>&1; then \
         existing_group="$(getent group ${GROUP_ID} | cut -d: -f1)"; \
       else \
         groupadd -g ${GROUP_ID} user; \
         existing_group="user"; \
       fi \
    && useradd -m -u ${USER_ID} -g ${GROUP_ID} -s /bin/bash user \
    && echo "user ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/user \
    && chmod 0440 /etc/sudoers.d/user \
    && mkdir -p /home/user/.config/iter \
    && chown -R ${USER_ID}:${GROUP_ID} /home/user/.config

USER user
WORKDIR /home/user/run

ENV ITER_CHATGPT_HOME=/home/user/.config/iter
# Use the same environment for Iter, its native Python tool and shell commands.
ENV PATH="/opt/iter-venv/bin:${PATH}"

CMD ["/bin/bash"]

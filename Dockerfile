# =============================================================================
# IPPBX 自动化测试平台 — 多阶段 Dockerfile
# 阶段 1: pjsua2 编译层（编译 PJSIP 2.17 + Python SWIG 绑定）
# 阶段 2: 前端构建层（Vue 3 + Vite）
# 阶段 3: 运行时层（Python + pjsua2 + 应用代码）
# =============================================================================

# ----------------------------------------------------------------------------
# 阶段 1: pjsua2 编译层
# ----------------------------------------------------------------------------
FROM python:3.12-slim AS pjsua2-builder

ENV DEBIAN_FRONTEND=noninteractive \
    PJSIP_VERSION=2.17

# 安装编译依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    gcc \
    g++ \
    make \
    swig \
    libssl-dev \
    libopus-dev \
    libspeex-dev \
    libspeexdsp-dev \
    libsrtp2-dev \
    libffmpeg-dev \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /tmp

# 下载并编译 PJSIP
RUN curl -L --connect-timeout 30 --max-time 300 \
    -o pjproject.tar.gz \
    https://github.com/pjsip/pjproject/archive/refs/tags/${PJSIP_VERSION}.tar.gz \
    && tar xzf pjproject.tar.gz \
    && rm pjproject.tar.gz \
    && mv pjproject-${PJSIP_VERSION} pjproject

WORKDIR /tmp/pjproject

# 配置编译选项（启用共享库、视频，禁用声卡）
RUN ./configure \
    --prefix=/usr/local \
    --enable-shared \
    --enable-video \
    --disable-sound \
    --with-ssl \
    --with-opus \
    --with-speex \
    --with-srtp \
    && make dep -j$(nproc) \
    && make -j$(nproc) \
    && make install

# 编译并安装 Python SWIG 绑定
RUN cd pjsip-apps/src/swig \
    && make -j$(nproc) \
    && make install

# 验证
RUN ldconfig && python3 -c "from pjsua2 import Endpoint; print('pjsua2 build OK')"

# ----------------------------------------------------------------------------
# 阶段 2: 前端构建层
# ----------------------------------------------------------------------------
FROM node:18-slim AS frontend-builder

WORKDIR /build

# 先复制 package 文件以利用 Docker 缓存
COPY web/package.json web/package-lock.json ./

RUN npm ci

# 复制前端源码并构建
COPY web/ ./
RUN npm run build

# ----------------------------------------------------------------------------
# 阶段 3: 运行时层
# ----------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

LABEL maintainer="IPPBX Test Platform Team" \
      description="IPPBX 自动化测试平台 — FastAPI + Vue3 + PJSIP"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/opt/AutoTestForIPPBX \
    LD_LIBRARY_PATH=/usr/local/lib \
    PATH="/opt/AutoTestForIPPBX/venv/bin:${PATH}"

# 安装运行时系统依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    libssl3 \
    libopus0 \
    libspeex1 \
    libspeexdsp1 \
    libsrtp2-1 \
    libpq5 \
    libmariadb3 \
    tcpdump \
    tshark \
    iputils-ping \
    ntpsec \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 从 pjsua2-builder 复制编译产物
COPY --from=pjsua2-builder /usr/local/lib/libpj*.so* /usr/local/lib/
COPY --from=pjsua2-builder /usr/local/lib/python3.12/site-packages/pjsua2.py /usr/local/lib/python3.12/site-packages/
COPY --from=pjsua2-builder /usr/local/lib/python3.12/site-packages/_pjsua2*.so /usr/local/lib/python3.12/site-packages/
RUN ldconfig

# 创建非 root 用户
RUN useradd -r -m -u 1000 -s /bin/bash ippbx

# 创建应用目录
WORKDIR /opt/AutoTestForIPPBX

# 创建虚拟环境并安装 Python 依赖
RUN python3 -m venv /opt/AutoTestForIPPBX/venv
COPY requirements.txt /tmp/requirements.txt
RUN /opt/AutoTestForIPPBX/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt

# 安装 Playwright Chromium
RUN /opt/AutoTestForIPPBX/venv/bin/python -m playwright install chromium --with-deps

# 复制应用代码
COPY --chown=ippbx:ippbx app/ ./app/
COPY --chown=ippbx:ippbx alembic/ ./alembic/
COPY --chown=ippbx:ippbx alembic.ini ./
COPY --chown=ippbx:ippbx config/ ./config/
COPY --chown=ippbx:ippbx scripts/ ./scripts/
COPY --chown=ippbx:ippbx pytest.ini ./

# 从 frontend-builder 复制前端构建产物
COPY --from=frontend-builder --chown=ippbx:ippbx /build/dist/ ./web/dist/

# 创建数据目录（与 scripts/deploy.sh 的 data/logs、data/pbx_log 布局对齐）
RUN mkdir -p data/pcap data/screenshots data/reports data/logs \
    data/pbx_log/spool data/pbx_log/evidence /run/sipp \
    && chown -R ippbx:ippbx data/ /run/sipp

# 切换到非 root 用户
USER ippbx

# 暴露端口
EXPOSE 8003

# 健康检查
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD curl -f http://localhost:8003/health || exit 1

# 默认启动 API 服务（与 scripts/systemd/ippbx-test-api.service 及 docker-compose api 对齐；
# 可通过 docker-compose 覆盖 command）
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8003", "--workers", "4", "--log-level", "info"]

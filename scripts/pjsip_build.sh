#!/bin/bash
# PJSIP 2.14 编译脚本
# 用于 Ubuntu 22.04+ 环境
# 启用视频、SRTP、OPUS、T.38传真支持

set -e

PJSIP_VERSION="2.14"
PREFIX="/usr/local"
BUILD_DIR="/tmp/pjsip-build"
PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')

echo "=========================================="
echo "PJSIP ${PJSIP_VERSION} 编译脚本"
echo "Python: ${PYTHON_VERSION}"
echo "安装路径: ${PREFIX}"
echo "=========================================="

# 安装依赖
echo "[1/6] 安装编译依赖..."
apt-get update
apt-get install -y \
    build-essential \
    python3-dev \
    swig \
    libasound2-dev \
    libssl-dev \
    libopus-dev \
    libspeex-dev \
    libspeexdsp-dev \
    libsrtp2-dev \
    libv4l-dev \
    libavcodec-dev \
    libavformat-dev \
    libavutil-dev \
    libswscale-dev \
    pkg-config \
    cmake \
    git

# 创建构建目录
echo "[2/6] 下载 PJSIP ${PJSIP_VERSION}..."
mkdir -p ${BUILD_DIR}
cd ${BUILD_DIR}

if [ ! -d "pjproject-${PJSIP_VERSION}" ]; then
    wget -q https://github.com/pjsip/pjproject/archive/refs/tags/${PJSIP_VERSION}.tar.gz
    tar xzf ${PJSIP_VERSION}.tar.gz
    rm -f ${PJSIP_VERSION}.tar.gz
fi

cd pjproject-${PJSIP_VERSION}

# 配置编译选项
echo "[3/6] 配置编译选项..."
./configure \
    --prefix=${PREFIX} \
    --enable-shared \
    --enable-video \
    --disable-sound \
    --with-ffmpeg \
    --with-ssl \
    --with-opus=/usr \
    --with-speex=/usr \
    --with-srtp=/usr

# 编译
echo "[4/6] 编译 PJSIP..."
make dep
make -j$(nproc)

# 安装
echo "[5/6] 安装 PJSIP..."
make install
ldconfig

# 编译 Python SWIG 绑定
echo "[6/6] 编译 Python SWIG 绑定 (pjsua2)..."
cd pjsip-apps/src/swig
make -j$(nproc)
make install

# 验证安装
echo ""
echo "=========================================="
echo "验证安装"
echo "=========================================="

# 检查 pjsua2 模块
if python3 -c "from pjsua2 import Endpoint, AccountConfig, MediaConfig; print('pjsua2 Python SWIG 绑定编译成功')" 2>/dev/null; then
    echo "[OK] pjsua2 Python 绑定可用"
else
    echo "[WARNING] pjsua2 Python 绑定可能需要手动配置 PYTHONPATH"
    echo "尝试: export PYTHONPATH=${PREFIX}/lib/python${PYTHON_VERSION}/site-packages:\$PYTHONPATH"
fi

# 检查 pjsua 命令行工具
if command -v pjsua &> /dev/null; then
    echo "[OK] pjsua 命令行工具: $(which pjsua)"
else
    echo "[WARNING] pjsua 命令行工具未找到"
fi

echo ""
echo "=========================================="
echo "编译完成!"
echo "=========================================="
echo ""
echo "安装位置:"
echo "  库文件: ${PREFIX}/lib/"
echo "  头文件: ${PREFIX}/include/"
echo "  Python 绑定: ${PREFIX}/lib/python${PYTHON_VERSION}/site-packages/"
echo ""
echo "如需清理构建文件: rm -rf ${BUILD_DIR}"

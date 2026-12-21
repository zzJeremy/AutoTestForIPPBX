#!/bin/bash
# 编译 PJSIP 2.14 Python SWIG 绑定（pjsua2）
# 依赖：系统已安装 libpjsua2（通过 pjsip_build.sh 安装）
# 
# 使用: sudo ./build_pjsua2.sh
# 验证: python3 -c "from pjsua2 import Endpoint; print('OK')"

set -e

PJSIP_VERSION="2.14"
BUILD_DIR="/tmp/pjproject-${PJSIP_VERSION}"
PREFIX="/usr/local"
PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')

echo "=========================================="
echo "编译 pjsua2 Python SWIG 绑定"
echo "PJSIP: ${PJSIP_VERSION}"
echo "Python: ${PYTHON_VERSION}"
echo "=========================================="

# 1. 下载源码（如果不存在）
if [ ! -d "${BUILD_DIR}" ]; then
    echo "[1/4] 下载 PJSIP ${PJSIP_VERSION}..."
    cd /tmp
    curl -L --connect-timeout 30 --max-time 120 \
        -o pjproject-${PJSIP_VERSION}.tar.gz \
        https://github.com/pjsip/pjproject/archive/refs/tags/${PJSIP_VERSION}.tar.gz
    tar xzf pjproject-${PJSIP_VERSION}.tar.gz
    rm -f pjproject-${PJSIP_VERSION}.tar.gz
fi

# 2. 配置
echo "[2/4] 配置编译选项..."
cd ${BUILD_DIR}
if [ ! -f "Makefile" ]; then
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
fi

# 3. 编译 PJSIP 核心库（如果尚未编译）
echo "[3/4] 编译 PJSIP 核心库..."
make dep -j$(nproc) 2>/dev/null || true
make -j$(nproc)

# 4. 编译并安装 Python SWIG 绑定
echo "[4/4] 编译 Python SWIG 绑定..."
cd pjsip-apps/src/swig
make -j$(nproc)
make install

# 5. 验证
echo ""
echo "=========================================="
echo "验证安装"
echo "=========================================="

# 检查 Python 模块
SITE_PACKAGES="${PREFIX}/lib/python${PYTHON_VERSION}/site-packages"
if [ -f "${SITE_PACKAGES}/pjsua2.py" ]; then
    echo "[OK] pjsua2 Python 模块已安装到: ${SITE_PACKAGES}"
else
    echo "[WARNING] 模块未找到，尝试添加 PYTHONPATH"
    echo "export PYTHONPATH=${SITE_PACKAGES}:\$PYTHONPATH"
fi

if python3 -c "from pjsua2 import Endpoint, AccountConfig, MediaConfig, Call, CallOpParam; print('pjsua2 OK')" 2>/dev/null; then
    echo "[OK] pjsua2 导入成功"
else
    echo "[WARNING] 导入失败，尝试设置 LD_LIBRARY_PATH"
    echo "export LD_LIBRARY_PATH=${PREFIX}/lib:\$LD_LIBRARY_PATH"
fi

echo ""
echo "完成！"
echo ""
echo "运行集成测试:"
echo "  cd /opt/AutoTestForIPPBX && python3 -m pytest tests/integration/ -v"

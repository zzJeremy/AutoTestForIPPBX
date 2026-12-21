"""
批量 UA 注册基准测试
验证 100 UA 批量注册性能提升

注意：此测试在 mock 模式下运行，模拟真实的 SIP 注册延迟。
实际生产环境的性能可能因网络延迟和 SIP 服务器负载而有所不同。
"""

import asyncio
import os
import sys
import time
from unittest.mock import patch

# 添加项目根目录到 Python 路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.protocol.sip.sip_account import SipAccount
from app.protocol.sip.sip_endpoint import EndpointConfig, SipEndpoint
from app.protocol.sip.sip_ua_registry import AccountConfig, SipUaRegistry

# 模拟真实的 SIP 注册延迟（毫秒）
MOCK_REGISTER_DELAY_MS = 50  # 50ms 模拟网络延迟


def patch_sip_account_register():
    """补丁 SipAccount.register 方法，添加模拟延迟"""

    async def mock_register(self):
        """模拟真实的 SIP 注册过程"""
        # 模拟网络延迟
        await asyncio.sleep(MOCK_REGISTER_DELAY_MS / 1000.0)
        # 设置为已注册状态
        from app.protocol.sip.sip_account import AccountState

        self._state = AccountState.REGISTERED
        self._notify_callbacks(
            AccountState.REGISTERED,
            {
                "ua_id": self._ua_id,
                "code": 200,
                "reason": "OK",
            },
        )

    return patch.object(SipAccount, "register", mock_register)


async def benchmark_single_register(count: int = 100) -> float:
    """基准测试：逐个注册 UA（串行）"""
    print(f"\n=== 单个注册基准测试 ({count} UA, 串行) ===")

    # 重置单例
    SipEndpoint._instance = None

    # 创建 Endpoint
    ep_cfg = EndpointConfig()
    endpoint = await SipEndpoint.get_instance(ep_cfg)

    # 创建注册表
    registry = SipUaRegistry(endpoint=endpoint)

    # 准备配置
    configs = [
        AccountConfig(
            ua_id=f"bench_single_{i}",
            registrar="198.51.100.1:5060",
            username=f"633{i:04d}",
            password="ExampleSipPass01",
        )
        for i in range(count)
    ]

    # 使用模拟延迟的注册
    with patch_sip_account_register():
        # 逐个注册（串行）
        start_time = time.monotonic()
        success_count = 0

        for config in configs:
            try:
                await registry.create(config)
                success_count += 1
            except Exception as e:
                print(f"  注册失败 {config.ua_id}: {e}")

        elapsed = time.monotonic() - start_time

    print(f"  成功: {success_count}/{count}")
    print(f"  耗时: {elapsed:.2f}s")
    print(f"  平均: {elapsed/count*1000:.1f}ms/UA")
    print(f"  吞吐: {count/elapsed:.1f} UA/s")

    # 清理
    await registry.shutdown_all()

    return elapsed


async def benchmark_batch_register(count: int = 100, concurrency: int = 50) -> float:
    """基准测试：批量注册 UA（并行）"""
    print(f"\n=== 批量注册基准测试 ({count} UA, concurrency={concurrency}) ===")

    # 重置单例
    SipEndpoint._instance = None

    # 创建 Endpoint
    ep_cfg = EndpointConfig()
    endpoint = await SipEndpoint.get_instance(ep_cfg)

    # 创建注册表
    registry = SipUaRegistry(endpoint=endpoint)

    # 准备配置
    configs = [
        AccountConfig(
            ua_id=f"bench_batch_{i}",
            registrar="198.51.100.1:5060",
            username=f"633{i:04d}",
            password="ExampleSipPass01",
        )
        for i in range(count)
    ]

    # 使用模拟延迟的注册
    with patch_sip_account_register():
        # 批量注册（并行）
        start_time = time.monotonic()
        ua_ids = await registry.create_batch(configs, concurrency=concurrency)
        elapsed = time.monotonic() - start_time

    print(f"  成功: {len(ua_ids)}/{count}")
    print(f"  耗时: {elapsed:.2f}s")
    print(f"  平均: {elapsed/count*1000:.1f}ms/UA")
    print(f"  吞吐: {count/elapsed:.1f} UA/s")

    # 清理
    await registry.shutdown_all()

    return elapsed


async def benchmark_batch_destroy(count: int = 100, concurrency: int = 50) -> float:
    """基准测试：批量销毁 UA"""
    print(f"\n=== 批量销毁基准测试 ({count} UA, concurrency={concurrency}) ===")

    # 重置单例
    SipEndpoint._instance = None

    # 创建 Endpoint
    ep_cfg = EndpointConfig()
    endpoint = await SipEndpoint.get_instance(ep_cfg)

    # 创建注册表
    registry = SipUaRegistry(endpoint=endpoint)

    # 准备配置
    configs = [
        AccountConfig(
            ua_id=f"bench_destroy_{i}",
            registrar="198.51.100.1:5060",
            username=f"633{i:04d}",
            password="ExampleSipPass01",
        )
        for i in range(count)
    ]

    # 先批量创建
    with patch_sip_account_register():
        ua_ids = await registry.create_batch(configs, concurrency=concurrency)
        print(f"  已创建: {len(ua_ids)} UA")

        # 批量销毁
        start_time = time.monotonic()
        destroyed = await registry.destroy_batch(ua_ids, concurrency=concurrency)
        elapsed = time.monotonic() - start_time

    print(f"  销毁: {destroyed}/{count}")
    print(f"  耗时: {elapsed:.2f}s")
    print(f"  平均: {elapsed/count*1000:.1f}ms/UA")

    return elapsed


async def benchmark_concurrency_levels(count: int = 100):
    """测试不同并发级别的性能"""
    print(f"\n=== 并发级别基准测试 ({count} UA) ===")
    print(f"  模拟注册延迟: {MOCK_REGISTER_DELAY_MS}ms")

    concurrency_levels = [1, 10, 20, 50, 100]
    results = []

    for concurrency in concurrency_levels:
        # 重置单例
        SipEndpoint._instance = None

        # 创建 Endpoint
        ep_cfg = EndpointConfig()
        endpoint = await SipEndpoint.get_instance(ep_cfg)

        # 创建注册表
        registry = SipUaRegistry(endpoint=endpoint)

        # 准备配置
        configs = [
            AccountConfig(
                ua_id=f"bench_conc_{concurrency}_{i}",
                registrar="198.51.100.1:5060",
                username=f"633{i:04d}",
                password="ExampleSipPass01",
            )
            for i in range(count)
        ]

        # 使用模拟延迟的注册
        with patch_sip_account_register():
            # 批量注册
            start_time = time.monotonic()
            ua_ids = await registry.create_batch(configs, concurrency=concurrency)
            elapsed = time.monotonic() - start_time

        results.append(
            {
                "concurrency": concurrency,
                "success": len(ua_ids),
                "elapsed": elapsed,
                "throughput": count / elapsed if elapsed > 0 else 0,
            }
        )

        # 清理
        await registry.shutdown_all()

    # 打印结果表格
    print("\n  并发级别 | 成功数 | 耗时(s) | 吞吐量(UA/s) | 加速比")
    print("  ---------|--------|---------|-------------|-------")
    baseline_time = results[0]["elapsed"] if results[0]["elapsed"] > 0 else 1
    for r in results:
        speedup = baseline_time / r["elapsed"] if r["elapsed"] > 0 else float("inf")
        print(
            f"  {r['concurrency']:>9} | {r['success']:>6} | {r['elapsed']:>7.2f} | {r['throughput']:>11.1f} | {speedup:>5.1f}x"
        )

    return results


async def main():
    """主测试函数"""
    print("=" * 60)
    print("IPPBX 批量 UA 注册性能基准测试")
    print("=" * 60)

    # 测试数量
    count = 100

    # 1. 单个注册基准
    single_time = await benchmark_single_register(count)

    # 2. 批量注册基准
    batch_time = await benchmark_batch_register(count, concurrency=50)

    # 3. 计算性能提升
    speedup = single_time / batch_time if batch_time > 0 else float("inf")
    print("\n=== 性能对比 ===")
    print(f"  单个注册: {single_time:.2f}s")
    print(f"  批量注册: {batch_time:.2f}s")
    print(f"  性能提升: {speedup:.1f}x")

    # 4. 批量销毁基准
    await benchmark_batch_destroy(count, concurrency=50)

    # 5. 不同并发级别测试
    await benchmark_concurrency_levels(count)

    print("\n" + "=" * 60)
    print("基准测试完成")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())

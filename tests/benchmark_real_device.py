"""
真实设备批量 UA 注册基准测试
连接到 SIP Manager 进程，测试真实 IPPBX 设备的批量注册性能
"""

import asyncio
import os
import sys
import time

# 添加项目根目录到 Python 路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.protocol.sip.sip_client import SipClient

# IPPBX 设备配置
REGISTRAR = "198.51.100.1"  # 不带端口，与 settings.yaml 一致
PASSWORD = "ExampleSipPass01"

# 测试账号范围（使用 7633xxx 系列）
ACCOUNT_START = 7633000
ACCOUNT_END = 7633099  # 100 个账号


async def cleanup_uas(client: SipClient, ua_ids: list[str]):
    """清理已创建的 UA"""
    if not ua_ids:
        return
    try:
        await client.destroy_terminal_batch(ua_ids, concurrency=50)
    except Exception as e:
        print(f"  清理失败: {e}")


async def benchmark_real_single_register(count: int = 10) -> dict:
    """基准测试：逐个注册 UA（串行）"""
    print(f"\n=== 单个注册基准测试 ({count} UA, 串行) ===")

    client = SipClient()
    await client.connect()

    ua_ids = []
    success_count = 0
    fail_count = 0

    start_time = time.monotonic()

    for i in range(count):
        account = str(ACCOUNT_START + i)
        try:
            ua_id = await client.create_terminal(account, PASSWORD, REGISTRAR)
            ua_ids.append(ua_id)
            success_count += 1
        except Exception as e:
            print(f"  注册失败 {account}: {e}")
            fail_count += 1

    elapsed = time.monotonic() - start_time

    print(f"  成功: {success_count}/{count}")
    print(f"  失败: {fail_count}")
    print(f"  耗时: {elapsed:.2f}s")
    if success_count > 0:
        print(f"  平均: {elapsed/success_count*1000:.1f}ms/UA")
        print(f"  吞吐: {success_count/elapsed:.1f} UA/s")

    # 清理
    await cleanup_uas(client, ua_ids)
    await client.disconnect()

    return {
        "mode": "single",
        "count": count,
        "success": success_count,
        "fail": fail_count,
        "elapsed": elapsed,
        "throughput": success_count / elapsed if elapsed > 0 else 0,
    }


async def benchmark_real_batch_register(
    count: int = 100, concurrency: int = 50
) -> dict:
    """基准测试：批量注册 UA（并行）"""
    print(f"\n=== 批量注册基准测试 ({count} UA, concurrency={concurrency}) ===")

    client = SipClient()
    await client.connect()

    # 准备终端配置
    terminals = [
        {
            "extension": str(ACCOUNT_START + i),
            "password": PASSWORD,
            "registrar": REGISTRAR,
        }
        for i in range(count)
    ]

    start_time = time.monotonic()
    result = await client.create_terminal_batch(terminals, concurrency=concurrency)
    elapsed = time.monotonic() - start_time

    ua_ids = result.get("ua_ids", [])
    success_count = result.get("success_count", 0)
    fail_count = result.get("fail_count", 0)

    print(f"  成功: {success_count}/{count}")
    print(f"  失败: {fail_count}")
    print(f"  耗时: {elapsed:.2f}s")
    if success_count > 0:
        print(f"  平均: {elapsed/success_count*1000:.1f}ms/UA")
        print(f"  吞吐: {success_count/elapsed:.1f} UA/s")

    # 清理
    await cleanup_uas(client, ua_ids)
    await client.disconnect()

    return {
        "mode": "batch",
        "count": count,
        "concurrency": concurrency,
        "success": success_count,
        "fail": fail_count,
        "elapsed": elapsed,
        "throughput": success_count / elapsed if elapsed > 0 else 0,
    }


async def benchmark_real_concurrency_levels(count: int = 50) -> list[dict]:
    """测试不同并发级别的性能"""
    print(f"\n=== 并发级别基准测试 ({count} UA) ===")

    concurrency_levels = [1, 10, 20, 50]
    results = []

    for concurrency in concurrency_levels:
        client = SipClient()
        await client.connect()

        # 准备终端配置（每个测试使用不同的账号范围）
        offset = concurrency * 1000  # 避免账号冲突
        terminals = [
            {
                "extension": str(ACCOUNT_START + offset + i),
                "password": PASSWORD,
                "registrar": REGISTRAR,
            }
            for i in range(count)
        ]

        start_time = time.monotonic()
        result = await client.create_terminal_batch(terminals, concurrency=concurrency)
        elapsed = time.monotonic() - start_time

        ua_ids = result.get("ua_ids", [])
        success_count = result.get("success_count", 0)

        results.append(
            {
                "concurrency": concurrency,
                "success": success_count,
                "elapsed": elapsed,
                "throughput": count / elapsed if elapsed > 0 else 0,
            }
        )

        # 清理
        await cleanup_uas(client, ua_ids)
        await client.disconnect()

        print(
            f"  concurrency={concurrency:>3}: {success_count}/{count} 成功, {elapsed:.2f}s"
        )

    return results


async def main():
    """主测试函数"""
    print("=" * 60)
    print("IPPBX 真实设备批量 UA 注册性能基准测试")
    print(f"设备: {REGISTRAR}")
    print("=" * 60)

    # 1. 单个注册基准（10 UA）
    single_result = await benchmark_real_single_register(count=10)

    # 2. 批量注册基准（100 UA）
    batch_result = await benchmark_real_batch_register(count=100, concurrency=50)

    # 3. 计算性能提升
    if single_result["elapsed"] > 0 and batch_result["elapsed"] > 0:
        single_per_ua = single_result["elapsed"] / single_result["success"]
        batch_per_ua = batch_result["elapsed"] / batch_result["success"]
        speedup = single_per_ua / batch_per_ua

        print("\n=== 性能对比 ===")
        print(f"  单个注册: {single_per_ua*1000:.1f}ms/UA")
        print(f"  批量注册: {batch_per_ua*1000:.1f}ms/UA")
        print(f"  性能提升: {speedup:.1f}x")

    # 4. 并发级别测试（50 UA）
    concurrency_results = await benchmark_real_concurrency_levels(count=50)

    # 打印结果表格
    print("\n" + "=" * 60)
    print("并发级别测试结果")
    print("=" * 60)
    print("\n并发级别 | 成功数 | 耗时(s) | 吞吐量(UA/s)")
    print("---------|--------|---------|-------------")
    for r in concurrency_results:
        print(
            f"{r['concurrency']:>9} | {r['success']:>6} | {r['elapsed']:>7.2f} | {r['throughput']:>11.1f}"
        )

    print("\n" + "=" * 60)
    print("基准测试完成")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())

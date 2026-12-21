#!/usr/bin/env python3
"""
验证修复效果的脚本
重新运行EXEC-20260722101345-39e549任务中的测试用例
"""

import asyncio
from datetime import datetime

import httpx

# API 基础URL
BASE_URL = "http://localhost:8003"

# 之前测试执行中使用的测试用例ID（109个）
TEST_CASE_IDS = list(range(1, 111))  # 1-110，但实际只有109个

async def run_verification():
    """运行验证测试"""
    print(f"开始验证修复效果 - {datetime.now()}")
    print(f"测试用例数量: {len(TEST_CASE_IDS)}")
    
    # 准备请求数据
    request_data = {
        "test_case_ids": TEST_CASE_IDS,
        "triggered_by": "verification_script",
        "notes": f"验证 FUNC-EXEC-001~009 修复效果 - {datetime.now().isoformat()}"
    }
    
    try:
        # 调用 API 触发测试执行
        async with httpx.AsyncClient() as client:
            response = await client.post(
                f"{BASE_URL}/api/test/run",
                json=request_data,
                timeout=30.0
            )
            
            if response.status_code == 200:
                result = response.json()
                if result.get("success"):
                    print("✅ 测试执行已提交")
                    print(f"批次号: {result['data']['batch_id']}")
                    print(f"执行ID: {result['data']['execution_id']}")
                    print(f"状态: {result['data']['status']}")
                    
                    # 等待一段时间让测试开始执行
                    print("\n等待测试开始执行...")
                    await asyncio.sleep(5)
                    
                    # 查询执行状态
                    execution_id = result['data']['execution_id']
                    status_response = await client.get(
                        f"{BASE_URL}/api/test/status/{execution_id}",
                        timeout=10.0
                    )
                    
                    if status_response.status_code == 200:
                        status_data = status_response.json()
                        print(f"\n当前执行状态: {status_data.get('data', {}).get('status', 'unknown')}")
                        print(f"已用时: {status_data.get('data', {}).get('duration', 'N/A')}秒")
                    else:
                        print(f"查询状态失败: {status_response.status_code}")
                    
                    return result['data']['execution_id']
                else:
                    print(f"❌ 测试执行提交失败: {result.get('message')}")
                    return None
            else:
                print(f"❌ API 请求失败: {response.status_code}")
                print(f"响应内容: {response.text}")
                return None
                
    except httpx.ConnectError:
        print("❌ 无法连接到API服务，请确认服务已启动")
        print("尝试使用备用方法...")
        return await run_verification_fallback()
    except Exception as e:
        print(f"❌ 发生错误: {e}")
        return None

async def run_verification_fallback():
    """备用方法：直接调用 Celery 任务"""
    print("\n使用备用方法：直接调用 Celery 任务")
    
    try:
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

        from app.config import get_settings
        from app.models.test_execution import ExecutionStatus, TriggerType
        from app.repositories import Repositories
        from app.workers.test_tasks import execute_test_suite
        
        settings = get_settings()
        
        # 创建数据库连接
        engine = create_async_engine(
            settings.database_url,
            pool_size=5,
            max_overflow=10,
            pool_pre_ping=True,
        )
        session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        
        async with session_factory() as session:
            repos = Repositories(session)
            
            # 生成批次号
            batch_id = f"VERIFY-{datetime.now().strftime('%Y%m%d%H%M%S')}"
            
            # 创建执行记录
            execution = await repos.test_execution.create(
                batch_id=batch_id,
                status=ExecutionStatus.PENDING,
                trigger_type=TriggerType.MANUAL,
                triggered_by="verification_script",
                total_cases=len(TEST_CASE_IDS),
                notes=f"验证 FUNC-EXEC-001~009 修复效果 - {datetime.now().isoformat()}"
            )
            
            print(f"✅ 创建执行记录: {batch_id} (ID: {execution.id})")
            
            # 调用 Celery 任务
            task = execute_test_suite.delay(
                execution_id=execution.id,
                test_case_ids=TEST_CASE_IDS,
                device_config=None
            )
            
            print(f"✅ Celery 任务已提交: {task.id}")
            print(f"执行ID: {execution.id}")
            
            await session.close()
            await engine.dispose()
            
            return execution.id
            
    except Exception as e:
        print(f"❌ 备用方法失败: {e}")
        import traceback
        traceback.print_exc()
        return None

async def monitor_execution(execution_id: int, duration: int = 300):
    """监控测试执行状态"""
    print(f"\n开始监控执行状态 (ID: {execution_id})")
    print(f"监控时长: {duration}秒")
    
    try:
        import httpx
        async with httpx.AsyncClient() as client:
            start_time = asyncio.get_event_loop().time()
            
            while (asyncio.get_event_loop().time() - start_time) < duration:
                response = await client.get(
                    f"{BASE_URL}/api/test/status/{execution_id}",
                    timeout=10.0
                )
                
                if response.status_code == 200:
                    data = response.json().get("data", {})
                    status = data.get("status", "unknown")
                    passed = data.get("passed_count", 0)
                    failed = data.get("failed_count", 0)
                    errors = data.get("error_count", 0)
                    total = data.get("total_cases", 0)
                    
                    print(f"\r状态: {status} | 进度: {passed + failed + errors}/{total} | 通过: {passed} | 失败: {failed} | 错误: {errors}", end="", flush=True)
                    
                    if status in ["passed", "failed", "error", "cancelled"]:
                        print(f"\n\n✅ 执行完成: {status}")
                        print(f"通过: {passed}/{total}")
                        print(f"失败: {failed}/{total}")
                        print(f"错误: {errors}/{total}")
                        return data
                else:
                    print(f"\n⚠️ 查询状态失败: {response.status_code}")
                
                await asyncio.sleep(10)  # 每10秒查询一次
            
            print(f"\n⏰ 监控超时 ({duration}秒)")
            return None
            
    except Exception as e:
        print(f"\n❌ 监控失败: {e}")
        return None

async def main():
    """主函数"""
    print("=" * 60)
    print("验证 FUNC-EXEC-001~009 修复效果")
    print("=" * 60)
    
    # 运行验证测试
    execution_id = await run_verification()
    
    if execution_id:
        print("\n" + "=" * 60)
        print("开始监控执行状态")
        print("=" * 60)
        
        # 监控执行状态（最多5分钟）
        result = await monitor_execution(execution_id, duration=300)
        
        if result:
            print("\n" + "=" * 60)
            print("验证完成")
            print("=" * 60)
            
            # 对比之前的结果
            print("\n对比修复前后的结果:")
            print("修复前 (EXEC-20260722101345-39e549):")
            print("  总用例: 109")
            print("  通过: 3")
            print("  失败: 86")
            print("  错误: 20")
            print("\n修复后 (当前执行):")
            print(f"  总用例: {result.get('total_cases', 'N/A')}")
            print(f"  通过: {result.get('passed_count', 0)}")
            print(f"  失败: {result.get('failed_count', 0)}")
            print(f"  错误: {result.get('error_count', 0)}")
            
            # 计算改进
            old_passed = 3
            new_passed = result.get('passed_count', 0)
            if new_passed > old_passed:
                print(f"\n✅ 通过率提升: {old_passed} -> {new_passed} (+{new_passed - old_passed})")
            elif new_passed == old_passed:
                print(f"\n⚠️ 通过率无变化: {new_passed}")
            else:
                print(f"\n❌ 通过率下降: {old_passed} -> {new_passed}")
        else:
            print("\n⚠️ 无法获取最终结果")
    else:
        print("\n❌ 无法启动测试执行")

if __name__ == "__main__":
    asyncio.run(main())
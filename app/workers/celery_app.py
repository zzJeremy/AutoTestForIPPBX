"""
Celery 应用配置
"""

import os
from pathlib import Path

from celery import Celery

from app.config import BASE_DIR, get_settings

settings = get_settings()

# 创建 Celery 应用
app = Celery(
    "ippbx_test",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

# Celery 配置
app.conf.update(
    # 序列化
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",

    # 时区
    timezone="UTC",
    enable_utc=True,

    # 任务结果过期时间 (1小时)
    result_expires=3600,

    # 任务确认
    task_acks_late=True,

    # Redis broker 可见性超时：ack_late 任务必须小于该值才会被重投递。
    # 全量用例执行可达 60-100 分钟，默认 3600s 会导致同一执行被双 worker 并发重跑。
    broker_transport_options={
        "visibility_timeout": max(3600, int(settings.celery_visibility_timeout)),
    },

    # 预取数量
    worker_prefetch_multiplier=1,

    # 任务路由
    task_routes={
        "app.workers.test_tasks.*": {"queue": "test"},
    },

    # 默认队列
    task_default_queue="default",

    # 定时任务持久化文件（与 systemd unit CELERY_BEAT_SCHEDULE_FILENAME 对齐）
    # 存放在 data/ 下，避免 /opt 只读根目录导致只能重启
    beat_schedule_filename=str(
        Path(os.environ.get("CELERY_BEAT_SCHEDULE_FILENAME", BASE_DIR / "data" / "celerybeat-schedule"))
    ),

    # 定时任务 (Celery Beat)
    beat_schedule={
        "health-check": {
            "task": "app.workers.test_tasks.health_check",
            "schedule": 60.0,  # 每 60 秒
        },
        "reap-stale-executions": {
            "task": "app.workers.test_tasks.reap_stale_executions",
            "schedule": 300.0,  # 每 300 秒收敛孤儿/卡死执行
        },
        "evidence-gc": {
            # 任务内部以 IPPBX_EVIDENCE_GC_ENABLED 门控（默认 false），
            # 开启后默认 dry-run，避免未配置时误删对象。
            "task": "app.workers.evidence_tasks.gc_evidence_objects",
            "schedule": 21600.0,  # 每 6 小时扫描一次
        },
    },

    # 显式导入任务模块
    include=["app.workers.test_tasks", "app.workers.evidence_tasks"],
)

# 自动发现任务
app.autodiscover_tasks(["app.workers"])

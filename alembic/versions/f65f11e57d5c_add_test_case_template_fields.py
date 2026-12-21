"""add_test_case_template_fields

Revision ID: f65f11e57d5c
Revises: 36c490a0215e
Create Date: 2026-06-29 02:10:44.717630

"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f65f11e57d5c'
down_revision: Union[str, Sequence[str], None] = '36c490a0215e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ---- 创建枚举类型 ----
    module_enum = postgresql.ENUM(
        'BASIC_CALL', 'SUPPLEMENTARY', 'TRUNK', 'ROUTE', 'NUMBER_TRANSFORM',
        'DEVICE_MGMT', 'ALARM', 'SECURITY', 'AUTO_ATTENDANT', 'SYSTEM',
        'REPORT', 'AUXILIARY', name='module', create_type=True
    )
    module_enum.create(op.get_bind(), checkfirst=True)

    casetype_enum = postgresql.ENUM(
        'FUNCTION', 'PERFORMANCE', 'RELIABILITY', 'EXCEPTION',
        'REGRESSION', 'COMPATIBILITY', name='casetype', create_type=True
    )
    casetype_enum.create(op.get_bind(), checkfirst=True)

    devicemodel_enum = postgresql.ENUM(
        'IPPBX100', 'IPPBX200', 'IPPBX600', 'IPPBX1200', 'ALL',
        name='devicemodel', create_type=True
    )
    devicemodel_enum.create(op.get_bind(), checkfirst=True)

    boardtype_enum = postgresql.ENUM(
        'CSU', 'TEU', 'SIU', 'MIU', 'DTU', 'MULTI',
        name='boardtype', create_type=True
    )
    boardtype_enum.create(op.get_bind(), checkfirst=True)

    interfacetype_enum = postgresql.ENUM(
        'FXS', 'IP_SIP', 'FXO', 'E1', 'SIP_TRUNK', 'NONE',
        name='interfacetype', create_type=True
    )
    interfacetype_enum.create(op.get_bind(), checkfirst=True)

    trunkdirection_enum = postgresql.ENUM(
        'LOCAL', 'OUTBOUND', 'INBOUND', 'TRANSIT', 'NONE',
        name='trunkdirection', create_type=True
    )
    trunkdirection_enum.create(op.get_bind(), checkfirst=True)

    protocoltype_enum = postgresql.ENUM(
        'SIP', 'SS7', 'PRI', 'CHINA1', 'RTP', 'DTMF', 'MULTI',
        name='protocoltype', create_type=True
    )
    protocoltype_enum.create(op.get_bind(), checkfirst=True)

    accessmode_enum = postgresql.ENUM(
        'SIP_REG', 'SIP_TRUNK', 'SSH', 'WEB', 'MIXED',
        name='accessmode', create_type=True
    )
    accessmode_enum.create(op.get_bind(), checkfirst=True)

    dtmfmode_enum = postgresql.ENUM(
        'INBAND', 'RFC2833', 'SIP_INFO', 'NA',
        name='dtmfmode', create_type=True
    )
    dtmfmode_enum.create(op.get_bind(), checkfirst=True)

    yesno_enum = postgresql.ENUM(
        'YES', 'NO', name='yesno', create_type=True
    )
    yesno_enum.create(op.get_bind(), checkfirst=True)

    casestatus_enum = postgresql.ENUM(
        'DRAFT', 'REVIEW', 'ACTIVE', 'DEPRECATED',
        name='casestatus', create_type=True
    )
    casestatus_enum.create(op.get_bind(), checkfirst=True)

    # ---- 添加列（全部 nullable，数据迁移后再设 NOT NULL） ----
    op.add_column('test_cases', sa.Column('case_name', sa.String(length=200), nullable=True, comment='用例名称'))
    op.add_column('test_cases', sa.Column('module', module_enum, nullable=True, comment='所属模块'))
    op.add_column('test_cases', sa.Column('sub_function', sa.String(length=200), nullable=True, comment='子功能'))
    op.add_column('test_cases', sa.Column('case_type', casetype_enum, nullable=True, comment='用例类型'))
    op.add_column('test_cases', sa.Column('req_product_id', sa.String(length=200), nullable=True, comment='产品需求ID'))
    op.add_column('test_cases', sa.Column('req_test_id', sa.String(length=200), nullable=True, comment='测试需求ID'))
    op.add_column('test_cases', sa.Column('device_model', devicemodel_enum, nullable=True, comment='被测设备型号'))
    op.add_column('test_cases', sa.Column('board_type', boardtype_enum, nullable=True, comment='被测单板'))
    op.add_column('test_cases', sa.Column('caller_interface', interfacetype_enum, nullable=True, comment='主叫接口类型'))
    op.add_column('test_cases', sa.Column('callee_interface', interfacetype_enum, nullable=True, comment='被叫接口类型'))
    op.add_column('test_cases', sa.Column('trunk_direction', trunkdirection_enum, nullable=True, comment='中继方向'))
    op.add_column('test_cases', sa.Column('protocol', protocoltype_enum, nullable=True, comment='协议类型'))
    op.add_column('test_cases', sa.Column('access_mode', accessmode_enum, nullable=True, comment='接入方式'))
    op.add_column('test_cases', sa.Column('dtmf_mode', dtmfmode_enum, nullable=True, comment='DTMF模式'))
    op.add_column('test_cases', sa.Column('caller_number', sa.String(length=50), nullable=True, comment='主叫号码'))
    op.add_column('test_cases', sa.Column('callee_number', sa.String(length=50), nullable=True, comment='被叫号码'))
    op.add_column('test_cases', sa.Column('precondition', sa.Text(), nullable=True, comment='前置条件（编号文本）'))
    op.add_column('test_cases', sa.Column('test_steps', sa.Text(), nullable=True, comment='测试步骤（编号文本）'))
    op.add_column('test_cases', sa.Column('verify_points', sa.Text(), nullable=True, comment='验证点'))
    op.add_column('test_cases', sa.Column('verify_method', sa.String(length=500), nullable=True, comment='验证方式（逗号分隔多选）'))
    op.add_column('test_cases', sa.Column('timeout_sec', sa.Integer(), nullable=True, comment='超时时间(秒)'))
    op.add_column('test_cases', sa.Column('is_concurrent', yesno_enum, nullable=True, comment='是否并发'))
    op.add_column('test_cases', sa.Column('need_capture', yesno_enum, nullable=True, comment='关联抓包'))
    op.add_column('test_cases', sa.Column('status', casestatus_enum, nullable=True, comment='用例状态'))
    op.add_column('test_cases', sa.Column('designer', sa.String(length=100), nullable=True, comment='设计者'))
    op.add_column('test_cases', sa.Column('create_date', sa.String(length=10), nullable=True, comment='创建日期 YYYY-MM-DD'))
    op.add_column('test_cases', sa.Column('update_date', sa.String(length=10), nullable=True, comment='最后修改 YYYY-MM-DD'))
    op.add_column('test_cases', sa.Column('remark', sa.Text(), nullable=True, comment='备注'))

    # 修改旧列注释
    op.alter_column('test_cases', 'case_id',
               existing_type=sa.VARCHAR(length=50),
               comment='用例ID TC-模块-序号',
               existing_comment='用例编号 如 TC_BASIC_001',
               existing_nullable=False)
    op.alter_column('test_cases', 'name',
               existing_type=sa.VARCHAR(length=200),
               nullable=True,
               comment='[旧] 用例名称 → case_name',
               existing_comment='用例名称')
    op.alter_column('test_cases', 'domain',
               existing_type=postgresql.ENUM('BASIC_CALL', 'SUPPLEMENTARY', 'TRUNK', 'DEVICE_MGMT', 'ALARM', 'SECURITY', 'AUTO_ATTENDANT', 'STATUS', 'SYSTEM', 'REPORT', 'AUXILIARY', name='testdomain'),
               type_=sa.String(length=50),
               nullable=True,
               comment='[旧] 功能域 → module',
               existing_comment='功能域')
    op.alter_column('test_cases', 'description',
               existing_type=sa.TEXT(),
               comment='[旧] 描述',
               existing_comment='用例描述',
               existing_nullable=True)
    op.alter_column('test_cases', 'preconditions',
               existing_type=sa.TEXT(),
               comment='[旧] 前置条件 → precondition',
               existing_comment='前置条件',
               existing_nullable=True)
    op.alter_column('test_cases', 'steps',
               existing_type=postgresql.JSON(astext_type=sa.Text()),
               comment='[旧] 测试步骤JSON → test_steps',
               existing_comment='测试步骤 JSON',
               existing_nullable=True)
    op.alter_column('test_cases', 'tags',
               existing_type=postgresql.JSON(astext_type=sa.Text()),
               comment='[旧] 标签JSON',
               existing_comment='标签列表 JSON',
               existing_nullable=True)
    op.alter_column('test_cases', 'feature',
               existing_type=sa.VARCHAR(length=100),
               comment='[旧] 关联功能 → sub_function',
               existing_comment='关联功能',
               existing_nullable=True)
    op.alter_column('test_cases', 'timeout',
               existing_type=sa.INTEGER(),
               nullable=True,
               comment='[旧] 超时 → timeout_sec',
               existing_comment='超时时间(秒)')
    op.alter_column('test_cases', 'parameters',
               existing_type=postgresql.JSON(astext_type=sa.Text()),
               comment='[旧] 参数JSON → caller_number/callee_number',
               existing_comment='测试参数 JSON',
               existing_nullable=True)

    # ---- 数据迁移：旧字段 → 新字段 ----
    conn = op.get_bind()

    # domain → module 映射
    domain_to_module = {
        'basic_call': 'BASIC_CALL',
        'supplementary': 'SUPPLEMENTARY',
        'trunk': 'TRUNK',
        'device_mgmt': 'DEVICE_MGMT',
        'alarm': 'ALARM',
        'security': 'SECURITY',
        'auto_attendant': 'AUTO_ATTENDANT',
        'status': 'DEVICE_MGMT',
        'system': 'SYSTEM',
        'report': 'REPORT',
        'auxiliary': 'AUXILIARY',
    }
    for domain_val, module_val in domain_to_module.items():
        conn.execute(sa.text(
            "UPDATE test_cases SET module = :module WHERE domain = :domain AND module IS NULL"
        ), {"module": module_val, "domain": domain_val})

    # name → case_name
    conn.execute(sa.text(
        "UPDATE test_cases SET case_name = name WHERE case_name IS NULL AND name IS NOT NULL"
    ))

    # preconditions → precondition
    conn.execute(sa.text(
        "UPDATE test_cases SET precondition = preconditions WHERE precondition IS NULL AND preconditions IS NOT NULL"
    ))

    # timeout → timeout_sec
    conn.execute(sa.text(
        "UPDATE test_cases SET timeout_sec = COALESCE(timeout, 60) WHERE timeout_sec IS NULL"
    ))

    # feature → sub_function
    conn.execute(sa.text(
        "UPDATE test_cases SET sub_function = feature WHERE sub_function IS NULL AND feature IS NOT NULL"
    ))

    # parameters JSON → caller_number/callee_number
    conn.execute(sa.text(
        "UPDATE test_cases SET caller_number = parameters::jsonb->>'from_extension' WHERE caller_number IS NULL AND parameters::jsonb ? 'from_extension'"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET callee_number = parameters::jsonb->>'to_extension' WHERE callee_number IS NULL AND parameters::jsonb ? 'to_extension'"
    ))

    # 设置默认值
    conn.execute(sa.text(
        "UPDATE test_cases SET case_name = '未命名用例' WHERE case_name IS NULL"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET module = 'BASIC_CALL' WHERE module IS NULL"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET case_type = 'FUNCTION' WHERE case_type IS NULL"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET device_model = 'ALL' WHERE device_model IS NULL"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET caller_interface = 'NONE' WHERE caller_interface IS NULL"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET callee_interface = 'NONE' WHERE callee_interface IS NULL"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET protocol = 'SIP' WHERE protocol IS NULL"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET access_mode = 'SIP_REG' WHERE access_mode IS NULL"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET is_concurrent = 'NO' WHERE is_concurrent IS NULL"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET need_capture = 'NO' WHERE need_capture IS NULL"
    ))
    conn.execute(sa.text(
        "UPDATE test_cases SET status = 'ACTIVE' WHERE status IS NULL"
    ))

    # 设置 NOT NULL 约束
    op.alter_column('test_cases', 'case_name', nullable=False)
    op.alter_column('test_cases', 'module', nullable=False)
    op.alter_column('test_cases', 'case_type', nullable=False)
    op.alter_column('test_cases', 'device_model', nullable=False)
    op.alter_column('test_cases', 'caller_interface', nullable=False)
    op.alter_column('test_cases', 'callee_interface', nullable=False)
    op.alter_column('test_cases', 'protocol', nullable=False)
    op.alter_column('test_cases', 'access_mode', nullable=False)
    op.alter_column('test_cases', 'timeout_sec', nullable=False)
    op.alter_column('test_cases', 'is_concurrent', nullable=False)
    op.alter_column('test_cases', 'need_capture', nullable=False)
    op.alter_column('test_cases', 'status', nullable=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('test_cases', 'remark')
    op.drop_column('test_cases', 'update_date')
    op.drop_column('test_cases', 'create_date')
    op.drop_column('test_cases', 'designer')
    op.drop_column('test_cases', 'status')
    op.drop_column('test_cases', 'need_capture')
    op.drop_column('test_cases', 'is_concurrent')
    op.drop_column('test_cases', 'timeout_sec')
    op.drop_column('test_cases', 'verify_method')
    op.drop_column('test_cases', 'verify_points')
    op.drop_column('test_cases', 'test_steps')
    op.drop_column('test_cases', 'precondition')
    op.drop_column('test_cases', 'callee_number')
    op.drop_column('test_cases', 'caller_number')
    op.drop_column('test_cases', 'dtmf_mode')
    op.drop_column('test_cases', 'access_mode')
    op.drop_column('test_cases', 'protocol')
    op.drop_column('test_cases', 'trunk_direction')
    op.drop_column('test_cases', 'callee_interface')
    op.drop_column('test_cases', 'caller_interface')
    op.drop_column('test_cases', 'board_type')
    op.drop_column('test_cases', 'device_model')
    op.drop_column('test_cases', 'req_test_id')
    op.drop_column('test_cases', 'req_product_id')
    op.drop_column('test_cases', 'case_type')
    op.drop_column('test_cases', 'sub_function')
    op.drop_column('test_cases', 'module')
    op.drop_column('test_cases', 'case_name')

    # 删除枚举类型
    for enum_name in ['casestatus', 'yesno', 'dtmfmode', 'accessmode',
                       'protocoltype', 'trunkdirection', 'interfacetype',
                       'boardtype', 'devicemodel', 'casetype', 'module']:
        op.execute(f"DROP TYPE IF EXISTS {enum_name}")

    # 恢复旧列
    op.alter_column('test_cases', 'domain',
               existing_type=sa.String(length=50),
               type_=postgresql.ENUM('BASIC_CALL', 'SUPPLEMENTARY', 'TRUNK', 'DEVICE_MGMT', 'ALARM', 'SECURITY', 'AUTO_ATTENDANT', 'STATUS', 'SYSTEM', 'REPORT', 'AUXILIARY', name='testdomain'),
               nullable=False,
               comment='功能域',
               existing_comment='[旧] 功能域 → module')
    op.alter_column('test_cases', 'name',
               existing_type=sa.VARCHAR(length=200),
               nullable=False,
               comment='用例名称',
               existing_comment='[旧] 用例名称 → case_name')
    op.alter_column('test_cases', 'case_id',
               existing_type=sa.VARCHAR(length=50),
               comment='用例编号 如 TC_BASIC_001',
               existing_comment='用例ID TC-模块-序号',
               existing_nullable=False)
    op.alter_column('test_cases', 'parameters',
               existing_type=postgresql.JSON(astext_type=sa.Text()),
               comment='测试参数 JSON',
               existing_comment='[旧] 参数JSON → caller_number/callee_number',
               existing_nullable=True)
    op.alter_column('test_cases', 'timeout',
               existing_type=sa.INTEGER(),
               nullable=False,
               comment='超时时间(秒)',
               existing_comment='[旧] 超时 → timeout_sec')
    op.alter_column('test_cases', 'feature',
               existing_type=sa.VARCHAR(length=100),
               comment='关联功能',
               existing_comment='[旧] 关联功能 → sub_function',
               existing_nullable=True)
    op.alter_column('test_cases', 'tags',
               existing_type=postgresql.JSON(astext_type=sa.Text()),
               comment='标签列表 JSON',
               existing_comment='[旧] 标签JSON',
               existing_nullable=True)
    op.alter_column('test_cases', 'steps',
               existing_type=postgresql.JSON(astext_type=sa.Text()),
               comment='测试步骤 JSON',
               existing_comment='[旧] 测试步骤JSON → test_steps',
               existing_nullable=True)
    op.alter_column('test_cases', 'preconditions',
               existing_type=sa.TEXT(),
               comment='前置条件',
               existing_comment='[旧] 前置条件 → precondition',
               existing_nullable=True)
    op.alter_column('test_cases', 'description',
               existing_type=sa.TEXT(),
               comment='用例描述',
               existing_comment='[旧] 描述',
               existing_nullable=True)

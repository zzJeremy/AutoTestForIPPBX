"""
设备 Repository
"""

from typing import List, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device import Device, DeviceStatus, DeviceType
from app.repositories.base import BaseRepository
from app.security.device_credentials import (
    DeviceCredentialsError,
    decrypt_device_credentials,
    encrypt_device_secret,
    set_device_db_password,
    set_device_ssh_password,
    set_device_web_password,
)
from app.security.passwords import hash_password, stored_password_is_hashed


class DeviceRepository(BaseRepository[Device]):

    def __init__(self, session: AsyncSession):
        super().__init__(Device, session)

    async def get_by_name(self, name: str) -> Optional[Device]:
        return await self.get_by(name=name)

    async def list_by_type(self, device_type: DeviceType, page: int = 1, page_size: int = 20) -> tuple[List[Device], int]:
        return await self.list(page=page, page_size=page_size, device_type=device_type)

    async def list_by_status(self, status: DeviceStatus, page: int = 1, page_size: int = 20) -> tuple[List[Device], int]:
        return await self.list(page=page, page_size=page_size, status=status)

    async def update_status(self, id: int, status: DeviceStatus) -> Optional[Device]:
        return await self.update(id, status=status)

    @staticmethod
    def _hash_password_fields(kwargs: dict) -> dict:
        """处理明文密码字段：校验哈希 + 可逆密文，清空明文兼容列。

        - ``sip_password``：明文 → ``password_hash`` + ``sip_password_encrypted``
        - ``web_password``：明文 → ``web_password_encrypted``
        - ``ssh_password`` / ``db_password``：明文 → 对应 ``*_encrypted``
          （SSH/DB 凭据供自动化取回明文，不保留单向哈希）
        - 已哈希 SIP 值仅保留在 ``password_hash``，运行解密会明确报不可恢复
        - 已哈希 Web 值无法恢复明文，禁止伪装成可执行凭据
        """
        sip_pwd = kwargs.get("sip_password")
        if sip_pwd:
            if stored_password_is_hashed(sip_pwd):
                kwargs["password_hash"] = sip_pwd
            else:
                kwargs["password_hash"] = hash_password(sip_pwd)
                kwargs["sip_password_encrypted"] = encrypt_device_secret(
                    sip_pwd,
                    field="SIP password",
                )
            kwargs["sip_password"] = None

        web_pwd = kwargs.get("web_password")
        if web_pwd:
            if stored_password_is_hashed(web_pwd):
                raise DeviceCredentialsError(
                    "Hashed Web password cannot be written through web_password; provide plaintext"
                )
            set_device_web_password(kwargs, web_pwd)

        ssh_pwd = kwargs.get("ssh_password")
        if ssh_pwd:
            set_device_ssh_password(kwargs, ssh_pwd)

        db_pwd = kwargs.get("db_password")
        if db_pwd:
            set_device_db_password(kwargs, db_pwd)
        return kwargs

    @staticmethod
    def decrypt_credentials(
        device: Device,
        *,
        include_sip: bool = True,
        include_web: bool = True,
        include_ssh: bool = False,
        include_db: bool = False,
    ) -> dict[str, Optional[str]]:
        """供 services 层取回运行明文，保持 services → repositories → security 分层。"""
        return decrypt_device_credentials(
            device,
            include_sip=include_sip,
            include_web=include_web,
            include_ssh=include_ssh,
            include_db=include_db,
        )

    async def create(self, **kwargs) -> Device:
        """创建设备记录 — 自动加密明文密码并保留 SIP 校验哈希。"""
        kwargs = self._hash_password_fields(kwargs)
        return await super().create(**kwargs)

    async def update(self, id: int, **kwargs) -> Optional[Device]:
        """更新设备记录 — 自动加密明文密码并保留 SIP 校验哈希。"""
        kwargs = self._hash_password_fields(kwargs)
        return await super().update(id, **kwargs)

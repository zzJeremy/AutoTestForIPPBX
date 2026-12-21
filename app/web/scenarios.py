"""
PBX 网管场景编排层
提供高层组合动作，内置配置依赖链，封装常见端到端配置场景
"""
import logging

from app.config import setting_or
from app.web.session import PBXSession

logger = logging.getLogger(__name__)


class PBXScenarioOrchestrator:
    """高层场景编排，内置依赖链

    依赖链参考 01_模块联系与限制说明.md：
        部件 → 网络(重启) → 信令网关 → 中继 → 号码 → 路由 → 数图 → 重启
    """

    def __init__(self, session: PBXSession, selectors: dict):
        self.session = session
        self.selectors = selectors

    def _page(self, page_cls_name: str):
        """按类名实例化页面对象"""
        from app.web.pages import get_page_class

        cls = get_page_class(page_cls_name)
        return cls(self.session, self.selectors)

    # ===== 标准组网 =====
    async def standard_setup(
        self,
        chassis_type: str = "1U1S",
        wan_ip: str = "198.51.100.14",
        wan_mask: str = "255.255.255.0",
        lan_ip: str = "198.51.100.18",
        lan_mask: str = "255.255.255.0",
        oam_ip: str = "198.51.100.19",
        oam_mask: str = "255.255.255.0",
    ) -> dict:
        """
        标准组网配置（依赖链）：
        部件 → 网络(重启) → 信令网关 → 中继(可选) → 号码 → 路由 → 数图 → 重启
        """
        results: list[dict] = []

        # 1. 部件配置（无重启）
        try:
            comp = self._page("ComponentConfigPage")
            results.append(
                await comp.set_chassis(chassis_type)
            )
            await comp.apply()
            results.append({"step": "component", "status": "ok"})
        except Exception as e:
            logger.error(f"standard_setup: component failed: {e}")
            results.append({"step": "component", "error": str(e)})

        # 2. 网络配置（需重启）
        try:
            net = self._page("NetworkConfigPage")
            await net.set_wan(wan_ip, wan_mask)
            await net.set_lan(lan_ip, lan_mask)
            await net.set_oam(oam_ip, oam_mask)
            await net.apply(needs_reboot=True)  # 触发重启+等待+重登录
            results.append({"step": "network", "status": "ok", "rebooted": True})
        except Exception as e:
            logger.error(f"standard_setup: network failed: {e}")
            results.append({"step": "network", "error": str(e)})

        # 3. 信令网关（数字中继网关/IMS网关/点对点中继网关）
        try:
            gw = self._page("CallGatewayPage")
            await gw.setup_default_gateway()
            await gw.apply()
            results.append({"step": "call_gateway", "status": "ok"})
        except Exception as e:
            logger.error(f"standard_setup: call_gateway failed: {e}")
            results.append({"step": "call_gateway", "error": str(e)})

        # 4-7. 中继/号码/路由/数图 由调用方按需补充
        results.append({"step": "middle_steps", "note": "see setup_route/batch_provision"})

        # 8. 最终一键应用 + 重启
        try:
            page = self._page("LoginPage")
            await page.click_one_key_apply()
            results.append({"step": "one_key_apply", "status": "ok"})
        except Exception as e:
            logger.error(f"standard_setup: one_key_apply failed: {e}")
            results.append({"step": "one_key_apply", "error": str(e)})

        return {"standard_setup": "ok", "steps": results}

    # ===== 清理 =====
    async def cleanup_all(self) -> dict:
        """逆序删除所有配置

        删除顺序（参考依赖链逆序）：
            路由计划 → 路由组 → 路由 → 号码 → 中继电路群 → 数字中继信令 → 信令网关
        """
        steps: list[dict] = []
        delete_order = [
            "RoutePlanPage",
            "RouteGroupPage",
            "RouteConfigPage",
            "BlackWhiteListPage",
            "NumberConfigPage",
            "CallBarringPage",
            "TrunkCicGroupPage",
            "DtTrunkSignallingPage",
            "TrunkFxoPage",
            "TrunkSs7OpcPage",
            "CallGatewayPage",
        ]
        for page_name in delete_order:
            try:
                page = self._page(page_name)
                if hasattr(page, "delete_all"):
                    result = await page.delete_all()
                    steps.append({"page": page_name, "result": result})
                else:
                    steps.append({"page": page_name, "skipped": "no delete_all"})
            except Exception as e:
                logger.warning(f"Cleanup {page_name} failed: {e}")
                steps.append({"page": page_name, "error": str(e)})
        return {"cleanup": "done", "steps": steps}

    # ===== 批量开户 =====
    async def batch_provision_numbers(
        self,
        start: int,
        count: int,
        password: str | None = None,
        prefix: str = "6330",
        user_type: str = "FXS",
    ) -> dict:
        """批量开户：prefix + start*100 + i 形式

        例：start=0, count=10, prefix="6330" → 633000, 633001, ..., 633009
        """
        password = setting_or(password, "provision_default_password")
        page = self._page("NumberConfigPage")
        added: list[str] = []
        failed: list[dict] = []
        for i in range(count):
            phone = f"{prefix}{start + i:02d}"
            try:
                await page.add(
                    phone=phone, password=password, user_type=user_type
                )
                added.append(phone)
            except Exception as e:
                logger.error(f"batch_provision: add {phone} failed: {e}")
                failed.append({"phone": phone, "error": str(e)})

        try:
            await page.apply()
        except Exception as e:
            logger.error(f"batch_provision: apply failed: {e}")

        return {
            "added": added,
            "failed": failed,
            "added_count": len(added),
            "failed_count": len(failed),
        }

    # ===== 路由三级配置 =====
    async def setup_route(
        self,
        route_name: str,
        prefix: str,
        trunk_name: str,
        priority: int = 1,
    ) -> dict:
        """路由三级配置：路由 → 路由组 → 路由计划"""
        results: list[dict] = []

        # 1. 路由
        r = self._page("RouteConfigPage")
        await r.add(name=route_name, prefix=prefix,
                    trunk=trunk_name, priority=priority)
        results.append({"step": "route", "name": route_name})

        # 2. 路由组
        group_name = f"{route_name}_group"
        rg = self._page("RouteGroupPage")
        await rg.add(name=group_name, routes=[route_name])
        results.append({"step": "route_group", "name": group_name})

        # 3. 路由计划
        plan_name = f"{route_name}_plan"
        rp = self._page("RoutePlanPage")
        await rp.add(name=plan_name, groups=[group_name])
        await rp.apply()
        results.append({"step": "route_plan", "name": plan_name})

        return {
            "route": route_name,
            "route_group": group_name,
            "route_plan": plan_name,
            "steps": results,
        }

    # ===== SS7 五级配置 =====
    async def setup_ss7_trunk(
        self,
        opc: str,
        dpc: str,
        linkset: str,
        cic_start: int,
        cic_end: int,
    ) -> dict:
        """SS7 五级配置：信令点 → 链路组 → 链路 → 电路群 → 局向"""
        results: list[dict] = []

        # 1. 信令点（OPC + DPC + 链路组）
        opc_page = self._page("TrunkSs7OpcPage")
        await opc_page.add(opc=opc, dpc=dpc, linkset=linkset)
        results.append({"step": "ss7_opc", "opc": opc, "dpc": dpc})

        # 2. 中继电路群
        cic_name = f"CIC_{opc}_{dpc}"
        cic_page = self._page("TrunkCicGroupPage")
        await cic_page.add(
            name=cic_name,
            signalling="SS7",
            range_start=cic_start,
            range_end=cic_end,
        )
        results.append({"step": "ss7_cic_group", "name": cic_name})

        # 3. 数字中继信令（局向）
        dt_page = self._page("DtTrunkSignallingPage")
        await dt_page.add_ss7_office(
            opc=opc, dpc=dpc, cic_group=cic_name
        )
        await dt_page.apply()
        results.append({"step": "ss7_office", "opc": opc, "dpc": dpc})

        return {
            "ss7_trunk": f"{opc}-{dpc}",
            "cic_group": cic_name,
            "steps": results,
        }

    # ===== AA 全套配置 =====
    async def setup_aa(
        self,
        aa_number: str,
        script_name: str,
        greeting_voice: str = "",
        time_strategy: str = "workday",
    ) -> dict:
        """AA 全套配置：脚本 → AA 号码"""
        results: list[dict] = []

        # 1. 脚本
        script = self._page("ScriptConfigPage")
        script_id = await script.add(name=script_name)
        results.append({"step": "script", "name": script_name, "id": script_id})

        # 2. 添加问候节点（可选）
        if greeting_voice:
            await script.add_node(
                script_id=script_id,
                action="greeting",
                params={"voice": greeting_voice},
            )
            results.append({"step": "script_node", "action": "greeting"})

        # 3. AA 号码
        aa = self._page("AaConfigPage")
        await aa.add(
            aa_number=aa_number,
            script_id=script_id,
            time_strategy=time_strategy,
        )
        await aa.apply()
        results.append({"step": "aa_number", "number": aa_number})

        return {
            "aa_number": aa_number,
            "script": script_name,
            "script_id": script_id,
            "steps": results,
        }

    # ===== 安全配置 =====
    async def setup_security(
        self,
        admin_username: str = "",
        admin_password: str = "",
        group_name: str = "",
        http_port: int = 80,
        https_port: int = 443,
        ssh_enable: bool = True,
        ssh_port: int = 22,
    ) -> dict:
        """安全配置场景：用户组 → 用户 → 远程管理"""
        results: list[dict] = []

        if group_name:
            try:
                group = self._page("AdminGroupPage")
                await group.add(name=group_name, menus=[])
                results.append({"step": "admin_group", "name": group_name})
            except Exception as e:
                results.append({"step": "admin_group", "error": str(e)})

        if admin_username and admin_password:
            try:
                user = self._page("AdminUserPage")
                await user.add(
                    username=admin_username,
                    password=admin_password,
                    group=group_name or "default",
                    enable=True,
                )
                results.append({"step": "admin_user", "name": admin_username})
            except Exception as e:
                results.append({"step": "admin_user", "error": str(e)})

        try:
            remote = self._page("RemoteConfigPage")
            await remote.set_http_port(http_port)
            await remote.set_https_port(https_port)
            await remote.set_ssh(enable=ssh_enable, port=ssh_port)
            await remote.apply(needs_reboot=True)
            results.append({"step": "remote_config", "rebooted": True})
        except Exception as e:
            results.append({"step": "remote_config", "error": str(e)})

        return {"security_setup": "ok", "steps": results}

"""巡护路线领域服务：核心业务 - 路线发布时自动生成任务单，串联界桩途经点。

发布与自动生成任务单的联动已收拢到 ``confirmation.py`` 的现场确认流程；
这里只声明本模块的规则，具体办理、回执接续和下发由共享流程完成。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.confirmation import ConfirmationSpec, register_confirmation
from app.store import store


class PatrolRouteService(BaseModuleService):
    MODULE = "patrol_route"
    ENTITY = "路线"
    OPERATION_TERM = "发布路线"
    ACTION_HOLD = None
    LIST_FIELDS = ["路线名称", "起止点位", "巡护频次", "负责河段", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["路线名称", "起止点位", "巡护频次"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"发布路线": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def get_route_detail(self, route_id: int) -> dict[str, Any] | None:
        """获取路线详情，含关联的水样、物种、界桩途经点。"""
        route = store.find(self.MODULE, route_id)
        if route is None:
            return None
        return {
            "route": route,
            "samples": store.get_route_samples(route_id),
            "species": store.get_route_species(route_id),
            "waypoints": store.get_route_waypoints(route_id),
        }

    def get_dispatches(self, route_id: int) -> list[dict[str, Any]]:
        """获取此路线发布后自动派发的任务单（原派发单）。"""
        from app.services.confirmation import workflow

        return workflow.targets_for_source(PatrolRouteService.CONFIRMATION, route_id)

    def get_receipts(self, route_id: int) -> list[dict[str, Any]]:
        from app.services.confirmation import workflow

        return workflow.receipts_for_source(self.MODULE, route_id)


register_confirmation(
    PatrolRouteService,
    ConfirmationSpec(
        module="patrol_route",
        action="发布路线",
        target_module="dispatch",
        ref_type="auto_generate",
        child_message="已自动生成任务派发单",
        source_status="已确认",
        target_number_field="登记编号",
        generator=lambda db, route_id: db.auto_generate_dispatch(route_id),
    ),
)

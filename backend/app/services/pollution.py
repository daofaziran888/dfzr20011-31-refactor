"""污染事件领域服务：上报事件时自动创建整改督办单。

上报与自动创建整改单的联动同样收拢到 ``confirmation.py`` 的现场确认流程。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.confirmation import ConfirmationSpec, register_confirmation
from app.store import store


class PollutionService(BaseModuleService):
    MODULE = "pollution"
    ENTITY = "事件记录"
    OPERATION_TERM = "上报事件"
    ACTION_HOLD = None
    LIST_FIELDS = ["事件描述", "发现位置", "污染类型", "紧急程度", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["事件描述", "发现位置", "污染类型"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"上报事件": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def get_rectifications(self, pollution_id: int) -> list[dict[str, Any]]:
        """获取此污染事件关联的整改督办单（原整改号）。"""
        return store.get_pollution_rectifications(pollution_id)

    def get_receipts(self, pollution_id: int) -> list[dict[str, Any]]:
        from app.services.confirmation import workflow

        return workflow.receipts_for_source(self.MODULE, pollution_id)


register_confirmation(
    PollutionService,
    ConfirmationSpec(
        module="pollution",
        action="上报事件",
        target_module="rectify",
        ref_type="auto_rectify",
        child_message="已自动生成整改督办单",
        source_status="已确认",
        target_number_field="登记编号",
        generator=lambda db, pollution_id: db.create_rectify_from_pollution(pollution_id),
    ),
)

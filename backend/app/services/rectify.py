"""整改督办领域服务：自动生成的整改单需同时满足原事件已确认、整改单可验收才能接手。

验收与交接的流水由 ``confirmation.py`` 共享流程记录。
"""
from __future__ import annotations

from app.services.base import BaseModuleService


class RectifyService(BaseModuleService):
    MODULE = "rectify"
    ENTITY = "整改单"
    OPERATION_TERM = "验收整改"
    ACTION_HOLD = None
    LIST_FIELDS = ["整改事项", "责任单位", "整改期限", "验收结果", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["整改事项", "责任单位", "整改期限"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"验收整改": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    TARGET_FLOW = "rectify"
    ACCEPT_ACTION = "验收整改"
    CLAIM_ACTION = "领取整改"

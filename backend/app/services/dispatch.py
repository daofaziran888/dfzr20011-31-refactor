"""任务派发领域服务：自动生成的任务单需同时满足原路线已确认、任务单可领取才能接手。

领取、验收和交接的流水由 ``confirmation.py`` 共享流程记录。
"""
from __future__ import annotations

from app.services.base import BaseModuleService


class DispatchService(BaseModuleService):
    MODULE = "dispatch"
    ENTITY = "任务单"
    OPERATION_TERM = "派发任务"
    ACTION_HOLD = None
    LIST_FIELDS = ["任务内容", "指派人员", "执行时段", "完成状态", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["任务内容", "指派人员", "执行时段"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"派发任务": "已确认", "提交确认": "待确认", "撤回记录": "已撤回", "领取任务": "已确认"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    TARGET_FLOW = "dispatch"
    CLAIM_ACTION = "领取任务"

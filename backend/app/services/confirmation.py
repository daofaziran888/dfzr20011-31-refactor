"""现场确认回执：发布路线与上报污染共用的联动办理、中断接续和交接。

原先「发布路线→自动生成任务派发单」和「上报事件→自动生成整改督办单」两条联动
各写在 ``patrol_route.py``、``pollution.py`` 的 ``_run_action`` 里，现场确认回执
又只停留在手机内存里，手机退到后台、回执迟到或后台重启都会让这次办理失联。

这里把两边都需要的部分收拢成一份：

* 回执按客户端 ``request_id`` 落库；同一份请求重放时只接续原办理，不重复生成，
  重新发起（新的 ``request_id``）仍走原有规则。
* 原动作状态（路线/事件已确认）与下游单据资格（任务可领取 / 整改可验收）分两次
  写入并都记进回执；任何一半没落实，接手入口都不会先领取或验收。
* 下游单据的领取/验收和交接单独记录流水：交接后只有当前接手人能完成新的领取
  或验收，上一位仍能回查此前确实办理的结果。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

from app.store import Store, store

SOURCE_CONFIRMED_STATUS = "已确认"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True)
class ConfirmationSpec:
    """发布/上报动作要联动生成的单据：路线→任务单，污染事件→整改单。"""

    module: str
    action: str
    target_module: str
    ref_type: str
    child_message: str
    source_status: str
    target_number_field: str
    generator: Callable[[Store, int], dict[str, Any] | None]


@dataclass(frozen=True)
class TargetSpec:
    """下游单据侧的办理规则：等来源动作和现场确认回执都落实后才能领取/验收。"""

    module: str
    source_module: str
    ref_type: str
    claim_action: str
    signer_field: str
    status_field: str
    time_field: str
    complete_status: str
    completed_message: str


TARGET_SPECS: dict[str, TargetSpec] = {
    "dispatch": TargetSpec(
        module="dispatch",
        source_module="patrol_route",
        ref_type="auto_generate",
        claim_action="领取任务",
        signer_field="签收人",
        status_field="领取状态",
        time_field="领取时间",
        complete_status="已领取",
        completed_message="任务已领取",
    ),
    "rectify": TargetSpec(
        module="rectify",
        source_module="pollution",
        ref_type="auto_rectify",
        claim_action="验收整改",
        signer_field="签收人",
        status_field="验收状态",
        time_field="验收时间",
        complete_status="已验收",
        completed_message="整改单已验收",
    ),
}

# 下游模块既有动作名到办理动作的映射，方便从原入口直接办理。
CLAIM_ACTIONS = {
    "领取任务": "dispatch",
    "领取": "dispatch",
    "验收整改": "rectify",
    "验收": "rectify",
}
HANDOVER_ACTIONS = {"交接任务", "交接", "转交"}


class ConfirmationWorkflow:
    """发布/上报的现场确认回执，以及下游单据的领取、验收和交接。"""

    # ── 发布/上报：回执办理 ──

    def submit(
        self,
        service,
        entry_id: int,
        action: str,
        request_id: str | None,
        operator: str | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        spec: ConfirmationSpec | None = getattr(service, "CONFIRMATION", None)
        if spec is None or action != spec.action:
            with store.edit(service.MODULE):
                entry, message = service._run_action(entry_id, action)
            return entry, message, None

        request_id = (request_id or "").strip()
        if not request_id:
            # 没带现场确认回执编号时保持原有行为：每次动作都按原规则办理并新生成单据。
            receipt = self._new_receipt(spec, entry_id, "", operator)
            entry, message = self._apply(spec, service, receipt, persist=False, adopt=False)
            return entry, message, receipt

        existing = store.get_confirmation(request_id)
        if existing:
            if (
                existing.get("module") != spec.module
                or existing.get("action") != spec.action
                or existing.get("entry_id") != entry_id
            ):
                return None, "现场确认回执编号已用于另一笔动作", existing
            entry, message = self._resume(spec, service, existing, operator)
            return entry, message, existing

        receipt = self._new_receipt(spec, entry_id, request_id, operator)
        # 先单独落一份 pending 回执：随后即使单据写入失败或进程中断，
        # 手机也能凭 request_id 回来核对原动作是否已受理，页面关掉也不丢。
        store.save_confirmation(request_id, receipt)
        entry, message = self._apply(spec, service, receipt, persist=True, adopt=False)
        return entry, message, receipt

    @staticmethod
    def _new_receipt(
        spec: ConfirmationSpec, entry_id: int, request_id: str, operator: str | None
    ) -> dict[str, Any]:
        now = _now()
        return {
            "request_id": request_id,
            "module": spec.module,
            "action": spec.action,
            "entry_id": entry_id,
            "operator": (operator or "").strip(),
            "source_status": None,
            "source_half_done": False,
            "target_module": spec.target_module,
            "target_id": None,
            "target_number": None,
            "target_status": None,
            "target_half_done": False,
            "state": "pending",
            "message": f"{spec.module} {entry_id} 现场确认已受理，等待回执",
            "created_at": now,
            "updated_at": now,
        }

    def _resume(
        self,
        spec: ConfirmationSpec,
        service,
        receipt: dict[str, Any],
        operator: str | None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(spec.module, receipt.get("entry_id"))
        if entry is None:
            return None, f"{spec.module} {receipt.get('entry_id')} 不存在或已归档"
        if receipt.get("state") == "rejected":
            return None, receipt.get("message") or "现场确认未获受理"
        if operator and not receipt.get("operator"):
            receipt["operator"] = operator
        if receipt.get("state") == "complete":
            number = receipt.get("target_number") or ""
            detail = f"（{number}）" if number else ""
            return (
                entry,
                f"{receipt.get('message') or '现场确认已完成'}{detail}"
                f"，已按原现场确认回执接续，未重复生成",
            )
        # pending / partial：只补做还没落实的那一半，已经生成的单据直接接回。
        child_message = receipt.get("message") or ""
        entry, message = self._apply(spec, service, receipt, persist=True, adopt=True)
        if entry is not None and child_message and child_message not in message:
            message = f"{message}（接续原现场确认回执）"
        return entry, message

    def _apply(
        self,
        spec: ConfirmationSpec,
        service,
        receipt: dict[str, Any],
        *,
        persist: bool,
        adopt: bool,
    ) -> tuple[dict[str, Any] | None, str]:
        # 第一半：原动作状态。与回执一起在来源模块事务里提交。
        with store.edit(spec.module):
            entry = store.find(spec.module, receipt["entry_id"])
            if entry is None:
                message = f"{service.ENTITY} {receipt['entry_id']} 不存在或已归档"
                return self._reject(receipt, message, persist)
            if receipt.get("source_half_done"):
                message = f"{service.ENTITY}已{spec.action}"
            else:
                entry, message = service._run_action(entry_id=receipt["entry_id"], action=spec.action)
                if entry is None:
                    return self._reject(receipt, message, persist)
            receipt["source_status"] = entry.get("status")
            receipt["source_half_done"] = entry.get("status") == spec.source_status
            receipt["updated_at"] = _now()
            if persist:
                store.save_confirmation(receipt["request_id"], receipt)

        # 第二半：下游单据资格。单独写入，失败时来源动作已经受理，回执保持 partial，
        # 手机可凭原回执继续核对、重放，不会丢掉是否已受理的依据。
        if not receipt.get("target_half_done"):
            try:
                child = self._ensure_target(spec, entry, receipt, adopt=adopt)
            except Exception as error:  # noqa: BLE001 - 跟办写入失败要留给手机核对
                receipt["state"] = "partial"
                receipt["target_half_done"] = False
                receipt["message"] = (
                    f"{message}，下游{spec.target_module}单据暂未生成"
                    f"（{error}），原动作已受理，可凭现场确认回执继续核对"
                )
                receipt["updated_at"] = _now()
                if persist:
                    store.save_confirmation(receipt["request_id"], receipt)
                return entry, receipt["message"]
            if child is not None:
                self._remember_target(spec, child, receipt)
                receipt["target_half_done"] = child.get("status") not in ("已撤回", "已归档")

        if receipt.get("source_half_done") and receipt.get("target_half_done"):
            receipt["state"] = "complete"
            number = receipt.get("target_number") or ""
            receipt["message"] = (
                f"{message}，{spec.child_message}" + (f"（{number}）" if number else "")
            )
        else:
            receipt["state"] = "partial"
            receipt["message"] = f"{message}，下游单据尚未落实，等待原动作继续核对"
        receipt["updated_at"] = _now()
        if persist:
            store.save_confirmation(receipt["request_id"], receipt)
        return entry, receipt["message"]

    @staticmethod
    def _reject(
        receipt: dict[str, Any], message: str, persist: bool
    ) -> tuple[None, str]:
        receipt["state"] = "rejected"
        receipt["message"] = message
        receipt["updated_at"] = _now()
        if persist:
            store.save_confirmation(receipt["request_id"], receipt)
        return None, message

    def _ensure_target(
        self,
        spec: ConfirmationSpec,
        entry: dict[str, Any],
        receipt: dict[str, Any],
        *,
        adopt: bool,
    ) -> dict[str, Any] | None:
        """保证下游单据存在；接续时优先认回原单据，不重复生成。"""
        target_id = receipt.get("target_id")
        if target_id:
            child = store.find(spec.target_module, target_id)
            if child is not None:
                self._remember_target(spec, child, receipt)
                return child

        if adopt:
            children = self.targets_for_source(spec, receipt["entry_id"])
            if children:
                child = children[-1]
                self._remember_target(spec, child, receipt)
                return child

        child = spec.generator(store, entry["id"])
        if child is not None:
            self._remember_target(spec, child, receipt)
        return child

    @staticmethod
    def _remember_target(
        spec: ConfirmationSpec, child: dict[str, Any], receipt: dict[str, Any]
    ) -> None:
        receipt["target_id"] = child.get("id")
        receipt["target_number"] = child.get(spec.target_number_field)
        receipt["target_status"] = child.get("status")

    def targets_for_source(self, spec: ConfirmationSpec, entry_id: int) -> list[dict[str, Any]]:
        refs = store.get_refs_from(spec.module, entry_id, spec.ref_type)
        return [
            child
            for child in (
                store.find(spec.target_module, ref["target_id"]) for ref in refs
            )
            if child is not None
        ]

    def find_target(self, source_module: str, entry_id: int) -> dict[str, Any] | None:
        """查出某次发布/上报对应的原派发单或原整改单。"""
        spec = SPEC_BY_SOURCE.get(source_module)
        if spec is None:
            return None
        children = self.targets_for_source(spec, entry_id)
        return children[-1] if children else None

    # ── 回执查询 ──

    def get_receipt(self, request_id: str | None) -> dict[str, Any] | None:
        return store.get_confirmation(request_id) if request_id else None

    def receipts_for_source(self, module: str, entry_id: int) -> list[dict[str, Any]]:
        return store.get_confirmations_for(module, entry_id)

    def receipt_for_target(self, module: str, entry_id: int) -> dict[str, Any] | None:
        spec = TARGET_SPECS.get(module)
        if spec is None:
            return None
        for source_ref in store.get_refs_to(spec.module, entry_id, spec.ref_type):
            for receipt in store.get_confirmations_for(
                spec.source_module, source_ref["source_id"]
            ):
                if receipt.get("target_id") == entry_id:
                    return receipt
        return None

    # ── 下游单据：核对资格、领取/验收、交接 ──

    def inspect_target(self, module: str, entry_id: int) -> dict[str, Any]:
        """同时核对来源动作状态与下游单据资格，任何一半未落实都不放行。"""
        spec = TARGET_SPECS.get(module)
        if spec is None:
            return {"ok": False, "message": f"模块 {module} 没有领取/验收流程", "halves": {}}
        target = store.find(module, entry_id)
        if target is None:
            return {"ok": False, "message": f"单据 {entry_id} 不存在或已归档", "halves": {}}

        refs = store.get_refs_to(module, entry_id, spec.ref_type)
        source_status = None
        source_entry = None
        receipt = None
        for ref in refs:
            source_entry = store.find(spec.source_module, ref["source_id"])
            if source_entry is None:
                continue
            matching = [
                item
                for item in store.get_confirmations_for(
                    spec.source_module, ref["source_id"]
                )
                if item.get("target_id") == entry_id
            ]
            if matching:
                receipt = matching[-1]
            source_status = source_entry.get("status")
            if source_status == SOURCE_CONFIRMED_STATUS:
                break

        holder = self.current_holder(module, entry_id)
        source_half = source_status == SOURCE_CONFIRMED_STATUS
        target_open = target.get("status") not in ("已撤回", "已归档")
        receipt_complete = receipt is None or receipt.get("state") == "complete"

        if refs:
            ok = source_half and target_open and receipt_complete
            reasons = []
            if not source_half:
                reasons.append("来源动作尚未确认")
            if not target_open:
                reasons.append("下游单据不在可办理状态")
            if not receipt_complete:
                reasons.append("现场确认回执未完成，等待原动作重放核对")
            message = "可以办理" if ok else "；".join(reasons)
        else:
            # 人工登记或种子单据不来自现场确认，沿用原有规则。
            ok = target_open
            message = "可以办理" if ok else "下游单据不在可办理状态"

        return {
            "ok": ok,
            "message": message,
            "halves": {
                "source_module": spec.source_module,
                "source_status": source_status,
                "source_half_done": source_half,
                "target_status": target.get("status"),
                "target_half_done": target_open,
                "receipt_state": receipt.get("state") if receipt else None,
                "receipt_complete": receipt_complete,
            },
            "receipt": receipt,
            "target": target,
            "current_holder": holder,
        }

    def claim(
        self,
        module: str,
        entry_id: int,
        operator: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        spec = TARGET_SPECS.get(module)
        operator = (operator or "").strip()
        if spec is None:
            return None, f"模块 {module} 没有领取/验收流程"
        if not operator:
            return None, "缺少实际受理人，无法记录签收"

        previous = self.claims(module, entry_id, operator)
        if previous:
            target = store.find(module, entry_id)
            at = previous[-1].get("at", "")
            return target, f"{spec.completed_message}，签收人{operator}，办理时间{at}"

        other = self.claims(module, entry_id)
        holder = self.current_holder(module, entry_id)
        if other and not holder:
            last = other[-1]
            return None, (
                f"该单据已由{last.get('operator')}办理，{operator} 不能重复领取；"
                "如需换人请先办理交接"
            )

        inspection = self.inspect_target(module, entry_id)
        if not inspection["ok"]:
            return None, inspection["message"]

        if holder and operator != holder.get("to_operator"):
            return None, (
                f"该单据已由{holder.get('to_operator')}接手，"
                f"{operator} 没有当前接手权限"
            )

        now = _now()
        with store.edit(module):
            row = store.find(module, entry_id)
            if row is None:
                return None, f"单据 {entry_id} 不存在或已归档"
            row[spec.status_field] = spec.complete_status
            row[spec.signer_field] = operator
            row[spec.time_field] = now
            row["实际受理人"] = operator
            if module == "rectify":
                # 验收与原有「验收整改」动作的状态流转一致。
                row["status"] = "已确认"
                row["pending"] = False
            record = {
                "module": module,
                "entry_id": entry_id,
                "operator": operator,
                "action": spec.claim_action,
                "status": "办理完成",
                "target_number": row.get("登记编号"),
                "at": now,
            }
            store.add_claim(module, entry_id, record)
            row["办理流水"] = store.get_claims(module, entry_id)
            result = row
        return result, f"{spec.completed_message}，签收人{operator}"

    def handover(
        self,
        module: str,
        entry_id: int,
        from_operator: str | None,
        to_operator: str | None,
        reason: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        spec = TARGET_SPECS.get(module)
        to_operator = (to_operator or "").strip()
        from_operator = (from_operator or "").strip()
        if spec is None:
            return None, f"模块 {module} 没有交接流程"
        if not to_operator:
            return None, "缺少接手人，无法完成交接"
        target = store.find(module, entry_id)
        if target is None:
            return None, f"单据 {entry_id} 不存在或已归档"
        holder = self.current_holder(module, entry_id)
        if not from_operator and holder:
            from_operator = holder.get("to_operator", "")
        if not from_operator:
            from_operator = target.get("负责人", "")

        now = _now()
        with store.edit(module):
            row = store.find(module, entry_id)
            record = {
                "module": module,
                "entry_id": entry_id,
                "from_operator": from_operator,
                "to_operator": to_operator,
                "reason": reason or "",
                "at": now,
                "target_number": row.get("登记编号"),
            }
            store.add_handover(module, entry_id, record)
            row["当前接手人"] = to_operator
            row["实际受理人"] = to_operator
            row["交接时间"] = now
            row["交接记录"] = store.get_handovers(module, entry_id)
            result = row
        return result, f"已交接给{to_operator}，实际受理人已记录"

    def current_holder(self, module: str, entry_id: int) -> dict[str, Any] | None:
        return store.last_handover(module, entry_id)

    def claims(
        self, module: str, entry_id: int, operator: str | None = None
    ) -> list[dict[str, Any]]:
        claims = store.get_claims(module, entry_id)
        if operator:
            return [claim for claim in claims if claim.get("operator") == operator]
        return claims

    def claims_by_operator(self, operator: str) -> list[dict[str, Any]]:
        return store.get_claims_by_operator(operator)


SPEC_BY_SOURCE: dict[str, ConfirmationSpec] = {}

workflow = ConfirmationWorkflow()


def register_confirmation(service, spec: ConfirmationSpec) -> None:
    """把发布/上报动作的联动规则登记到共享流程里。"""
    service.CONFIRMATION = spec
    SPEC_BY_SOURCE[spec.module] = spec

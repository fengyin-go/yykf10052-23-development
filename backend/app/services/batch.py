"""批量签章领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

在通用批次动作之外，本模块把「封确认」流程委托给
``app.services.seal_flow``：封确认生成可持久保存的交付单与原回执，
按提交时点已确认成员做不可变快照，并保证重投幂等。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.seal_flow import seal_flow


class BatchService(BaseModuleService):
    MODULE = "batch"
    ENTITY = "批量签章"
    OPERATION_TERM = "批次确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["批次编号", "任务数量", "完成条数", "开始时间", "负责人", "附注"]
    REQUIRED_FIELDS = ["批次编号", "任务数量", "完成条数"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"批次确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # 封确认流程动作（走 seal_flow，不进入基类的简单状态翻转）。
    SEAL_CONFIRM_ACTIONS = {"封确认", "批量封确认", "提交封确认", "封确认提交", "批次封确认"}
    TIMEOUT_ACTIONS = {"封确认超时", "确认超时", "封确认回包超时", "超时"}

    def run_action(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        action = (action or "").strip()
        body = dict(payload or {})

        if action in self.SEAL_CONFIRM_ACTIONS:
            result = seal_flow.submit_confirmation(str(entry_id), body)
            if not result.get("ok"):
                return None, result["message"]
            # 以交付单作为动作回执 entry：内含交付单编号、原回执、生效成员快照与数量。
            return result["order"], result["message"]

        if action in self.TIMEOUT_ACTIONS:
            result = seal_flow.mark_timeout_for_batch(str(entry_id), body)
            if not result.get("ok"):
                return None, result["message"]
            batch = self.get_entry(entry_id)
            return batch or result["order"], result["message"]

        return super().run_action(entry_id, action, payload)

    # ---- 语义化直接入口（供验收脚本/其他模块以服务层方式调用）----
    def seal_confirm(self, batch_ref: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return seal_flow.submit_confirmation(str(batch_ref), payload or {})

    def add_member(self, batch_ref: Any, payload: dict[str, Any]) -> dict[str, Any]:
        return seal_flow.add_member(str(batch_ref), payload)

    def confirm_member(self, member_ref: Any, batch_ref: Any | None = None,
                       payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return seal_flow.confirm_member(ref=member_ref, batch_ref=batch_ref, body=payload or {})

    def list_members(self, batch_ref: Any) -> dict[str, Any]:
        return seal_flow.list_members(str(batch_ref))

    def seal_orders(self, batch_ref: Any | None = None) -> dict[str, Any]:
        return seal_flow.list_orders(str(batch_ref) if batch_ref is not None else None)

    def continuation(self, batch_ref: Any) -> dict[str, Any]:
        return seal_flow.continuation(str(batch_ref))

    def mark_seal_timeout(self, order_ref: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return seal_flow.mark_timeout(str(order_ref), payload or {})

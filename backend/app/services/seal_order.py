"""封确认交付单服务：交付单与原回执的通用查询入口。

交付单只由封确认流程创建（``seal_flow.submit_confirmation``），
其生效成员集合与用章数量是不可变快照；这里额外提供「封确认超时」
通用动作入口，超时只更新回包通道状态，不改写生效快照。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.seal_flow import seal_flow


class SealOrderService(BaseModuleService):
    MODULE = "seal_order"
    ENTITY = "封确认交付单"
    OPERATION_TERM = "封确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "交付单编号", "回执编号", "批次编号", "轮次", "成员数量",
        "用章数量合计", "受理状态", "回包状态", "提交时间", "附注",
    ]
    REQUIRED_FIELDS = []
    STATUS_ORDER = ["已封确认", "已受理", "已存证"]
    ACTION_RULES = {"封确认超时": "已封确认"}
    NEGATIVE_ACTIONS: list[str] = []

    def run_action(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        action = (action or "").strip()
        if action in {"封确认超时", "确认超时", "回包超时"}:
            result = seal_flow.mark_timeout(entry_id, payload or {})
            if not result.get("ok"):
                return None, result["message"]
            return result.get("order") or self.get_entry(entry_id), result["message"]
        return super().run_action(entry_id, action, payload)

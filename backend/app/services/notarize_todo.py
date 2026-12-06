"""存证待办服务：存证受理按生效成员明细驱动的待办队列。

「办理存证」动作联动 seal_flow 完成上链并回填交易哈希/区块高度。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.seal_flow import seal_flow


class NotarizeTodoService(BaseModuleService):
    MODULE = "notarize_todo"
    ENTITY = "存证待办"
    OPERATION_TERM = "办理存证"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "待办编号", "交付单编号", "批次编号", "成员编号", "用章数量",
        "状态", "受理编号", "存证编号", "创建时间",
    ]
    REQUIRED_FIELDS = []
    STATUS_ORDER = ["待存证", "已存证"]
    ACTION_RULES = {"办理存证": "已存证"}
    NEGATIVE_ACTIONS: list[str] = []

    def run_action(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        action = (action or "").strip()
        if action == "办理存证":
            result = seal_flow.process_todo(entry_id, payload or {})
            if not result.get("ok"):
                return None, result["message"]
            return result.get("todo") or self.get_entry(entry_id), result["message"]
        return super().run_action(entry_id, action, payload)

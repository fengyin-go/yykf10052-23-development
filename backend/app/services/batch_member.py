"""批量签章成员服务：R1、R2 等批次成员的登记、补录与确认。

成员的封确认流程编排（选择、资格过滤、交付快照）在 ``seal_flow`` 中；
本服务保留通用资源骨架，使成员也能通过统一的 /api/batch_member 接口登记与查询。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.seal_flow import seal_flow


class BatchMemberService(BaseModuleService):
    MODULE = "batch_member"
    ENTITY = "签章成员"
    OPERATION_TERM = "成员确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "成员编号", "批次编号", "成员名称", "确认状态", "用章数量",
        "来源", "补录时间", "确认时间", "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["批次编号", "成员编号"]
    STATUS_ORDER = ["待确认", "已确认", "已撤回"]
    ACTION_RULES = {"成员确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_create(self, entry: dict[str, Any]) -> None:
        entry["确认状态"] = entry.get("status") or "待确认"
        entry.setdefault("用章数量", 1)
        entry.setdefault("来源", "登记")
        entry.setdefault("补录标记", False)
        entry.setdefault("补录时间", "")
        entry.setdefault("确认时间", "")

    def run_action(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        action = (action or "").strip()
        if action == "成员确认":
            result = seal_flow.confirm_member(member_id=entry_id, body=payload or {})
            if not result.get("ok"):
                return None, result["message"]
            return result.get("entry") or self.get_entry(entry_id), result["message"]
        return super().run_action(entry_id, action, payload)

"""链上存证领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

封确认交付单受理后产生的存证记录带有 ``交付单编号/成员编号/用章数量`` 链接；
对这类记录执行「存证确认」会联动完成对应的存证待办并回填交易哈希。
「存证受理」动作也可从通用动作通道携带交付单引用进入受理流程。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.seal_flow import seal_flow

ACCEPT_ACTIONS = {"存证受理", "受理交付", "交付受理", "受理封确认交付"}


class NotarizeService(BaseModuleService):
    MODULE = "notarize"
    ENTITY = "存证"
    OPERATION_TERM = "存证确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "存证编号", "交易哈希", "存证时间", "区块高度", "负责人", "附注",
        "来源", "交付单编号", "回执编号", "批次编号", "成员编号", "用章数量", "待办编号",
    ]
    REQUIRED_FIELDS = ["存证编号", "交易哈希", "存证时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"存证确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        action = (action or "").strip()
        body = dict(payload or {})

        if action in ACCEPT_ACTIONS:
            ref = (
                body.get("delivery_no")
                or body.get("order_no")
                or body.get("receipt_no")
                or body.get("交付单编号")
                or body.get("回执编号")
                or body.get("封确认交付单")
            )
            if ref is not None:
                body.setdefault("order_no", ref)
                result = seal_flow.accept_delivery(body)
                if not result.get("ok"):
                    return None, result["message"]
                return result.get("order") or result.get("acceptance") or {}, result["message"]

        if action == "存证确认":
            row = self.get_entry(entry_id)
            if row is not None and row.get("待办编号"):
                result = seal_flow.confirm_notarize_row(entry_id, body)
                if not result.get("ok"):
                    return None, result["message"]
                return result.get("notarize") or row, result["message"]

        return super().run_action(entry_id, action, payload)

    # ---- 语义化直接入口（供验收脚本/其他模块以服务层方式调用）----
    def accept_delivery(self, payload: dict[str, Any]) -> dict[str, Any]:
        return seal_flow.accept_delivery(payload)

    def list_todos(self, filters: dict[str, str] | None = None) -> dict[str, Any]:
        return seal_flow.list_todos(filters)

    def process_todo(self, todo_ref: Any, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return seal_flow.process_todo(str(todo_ref), payload or {})

    def individual_notarize(self, payload: dict[str, Any]) -> dict[str, Any]:
        return seal_flow.individual_notarize(payload)

    def delivery_evidence(self, order_ref: Any) -> dict[str, Any]:
        return seal_flow.evidence_bundle(str(order_ref))

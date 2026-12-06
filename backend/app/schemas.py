"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None
    data: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    # 允许封确认流程携带中文别名载荷（members / 幂等键 / 回执号 等），
    # 路由层会把 model_dump()（含额外字段）整体交给领域服务。
    model_config = ConfigDict(extra="allow")

    action: str
    remark: str | None = None
    members: list[Any] | None = None
    member_ids: list[Any] | None = None
    idempotency_key: str | None = None
    receipt_no: str | None = None
    delivery_no: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)

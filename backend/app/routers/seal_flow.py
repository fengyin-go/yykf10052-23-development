"""批量签章封确认流程路由：成员、封确认回执、交付单、存证受理与待办。

路由在 ``resource`` 之前注册，因此 ``/api/notarize/todos`` 等固定路径
不会被通用的 ``/api/{module}/{entry_id}`` 动态路由抢先匹配。
所有业务校验失败沿用站点约定：HTTP 200 + ``{ok: false, message}``，
便于脚本与验收用例按统一信封判断；仅模拟「回包中断」时返回 504。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from app.services.seal_flow import seal_flow

router = APIRouter(prefix="/api", tags=["批量签章封确认流程"])


async def _body(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _fail(result: dict[str, Any]) -> dict[str, Any]:
    return result


# ---------------------------------------------------------------- 成员
@router.get("/batch/{batch_ref}/members")
async def list_batch_members(batch_ref: str) -> dict[str, Any]:
    return seal_flow.list_members(batch_ref)


@router.get("/batch/{batch_ref}/member")
async def list_batch_member_alias(batch_ref: str) -> dict[str, Any]:
    return seal_flow.list_members(batch_ref)


@router.post("/batch/{batch_ref}/members")
async def add_batch_member(batch_ref: str, request: Request) -> dict[str, Any]:
    body = await _body(request)
    return seal_flow.add_member(batch_ref, body)


@router.post("/batch/{batch_ref}/member")
async def add_batch_member_alias(batch_ref: str, request: Request) -> dict[str, Any]:
    body = await _body(request)
    return seal_flow.add_member(batch_ref, body)


@router.post("/batch/{batch_ref}/members/{member_ref}/confirm")
async def confirm_batch_member(batch_ref: str, member_ref: str, request: Request) -> dict[str, Any]:
    body = await _body(request)
    return seal_flow.confirm_member(ref=member_ref, batch_ref=batch_ref, body=body)


@router.post("/batch/{batch_ref}/member/{member_ref}/confirm")
async def confirm_batch_member_alias(batch_ref: str, member_ref: str, request: Request) -> dict[str, Any]:
    body = await _body(request)
    return seal_flow.confirm_member(ref=member_ref, batch_ref=batch_ref, body=body)


# ---------------------------------------------------------------- 封确认 / 交付单
@router.post("/batch/{batch_ref}/seal-confirm")
async def submit_seal_confirmation(batch_ref: str, request: Request) -> dict[str, Any]:
    body = await _body(request)
    result = seal_flow.submit_confirmation(batch_ref, body)
    # 演练「封确认回包中断」：服务端已提交留档，这里让传输层失败，
    # 客户端凭同一幂等键/原回执重试时必须取回原回执。
    if result.get("ok") and result.get("interrupted"):
        raise HTTPException(status_code=504, detail=result["message"] + "（回包中断，原回执已留档）")
    return _fail(result)


@router.post("/batch/{batch_ref}/seal")
async def submit_seal_confirmation_alias(batch_ref: str, request: Request) -> dict[str, Any]:
    return await submit_seal_confirmation(batch_ref, request)


@router.post("/seal-confirm")
async def submit_seal_confirmation_top(request: Request) -> dict[str, Any]:
    body = await _body(request)
    batch_ref = body.get("批次编号") or body.get("batch_no") or body.get("batch_ref") or body.get("batch_id")
    if not batch_ref:
        return {"ok": False, "message": "缺少批次引用（批次编号 / batch_no / batch_id）"}
    result = seal_flow.submit_confirmation(str(batch_ref), body)
    if result.get("ok") and result.get("interrupted"):
        raise HTTPException(status_code=504, detail=result["message"] + "（回包中断，原回执已留档）")
    return _fail(result)


@router.get("/batch/{batch_ref}/seal-orders")
async def list_batch_orders(batch_ref: str) -> dict[str, Any]:
    return seal_flow.list_orders(batch_ref)


@router.get("/batch/{batch_ref}/continuation")
async def batch_continuation(batch_ref: str) -> dict[str, Any]:
    return seal_flow.continuation(batch_ref)


@router.get("/batch/{batch_ref}/qualification")
async def batch_qualification_alias(batch_ref: str) -> dict[str, Any]:
    return seal_flow.continuation(batch_ref)


@router.get("/batch/{batch_ref}/continue")
async def batch_continue_alias(batch_ref: str) -> dict[str, Any]:
    return seal_flow.continuation(batch_ref)


@router.post("/batch/{batch_ref}/timeout")
async def batch_timeout_alias(batch_ref: str, request: Request) -> dict[str, Any]:
    return seal_flow.mark_timeout_for_batch(batch_ref, await _body(request))


@router.get("/seal-orders")
async def list_all_orders() -> dict[str, Any]:
    return seal_flow.list_orders(None)


@router.get("/seal-orders/{order_ref}")
async def get_seal_order(order_ref: str) -> dict[str, Any]:
    return seal_flow.get_order(order_ref)


@router.post("/seal-orders/{order_ref}/timeout")
async def timeout_seal_order(order_ref: str, request: Request) -> dict[str, Any]:
    body = await _body(request)
    return seal_flow.mark_timeout(order_ref, body)


@router.get("/seal-orders/{order_ref}/evidence")
async def order_evidence(order_ref: str) -> dict[str, Any]:
    return seal_flow.evidence_bundle(order_ref)


@router.post("/seal-orders/{order_ref}/accept")
async def accept_order_via_route(order_ref: str, request: Request) -> dict[str, Any]:
    body = await _body(request)
    body.setdefault("order_no", order_ref)
    body.setdefault("delivery_no", order_ref)
    return seal_flow.accept_delivery(body)


# ---------------------------------------------------------------- 链上存证受理 / 待办
@router.post("/notarize/accept-delivery")
async def accept_delivery(request: Request) -> dict[str, Any]:
    return seal_flow.accept_delivery(await _body(request))


@router.post("/notarize/accept")
async def accept_delivery_alias(request: Request) -> dict[str, Any]:
    return seal_flow.accept_delivery(await _body(request))


@router.post("/notarize/deliver")
async def deliver_delivery_alias(request: Request) -> dict[str, Any]:
    return seal_flow.accept_delivery(await _body(request))


@router.post("/notarize/delivery")
async def delivery_alias(request: Request) -> dict[str, Any]:
    return seal_flow.accept_delivery(await _body(request))


@router.get("/notarize/todos")
async def list_notarize_todos(request: Request) -> dict[str, Any]:
    filters = {key: value for key, value in request.query_params.items() if value}
    return seal_flow.list_todos(filters)


@router.post("/notarize/todos/{todo_ref}/process")
async def process_notarize_todo(todo_ref: str, request: Request) -> dict[str, Any]:
    return seal_flow.process_todo(todo_ref, await _body(request))


@router.post("/notarize/individual")
async def individual_notarize(request: Request) -> dict[str, Any]:
    return seal_flow.individual_notarize(await _body(request))

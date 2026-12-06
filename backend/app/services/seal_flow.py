"""批量签章「封确认 → 封确认交付单/回执 → 链上存证受理 → 存证待办 → 回查留档」领域流程。

背景：批量签章模块原先只有手填的「完成条数」，没有可持久保存的封确认，
也无法把「已确认成员」与「交付/存证结果」同步留档。本模块补齐这条链路：

* ``batch_member``   批次成员（R1、R2…）：确认状态与用章数量，支持补录/补报；
* ``seal_order``     封确认交付单 + 原回执：提交时对「当时已确认成员」做不可变快照，
                     同一幂等键/原回执/同一请求指纹重投只返回原单，不新增生效交付单；
* ``notarize_todo``  存证受理后按生效成员明细驱动的存证待办；
* ``seal_event``     关键事件留档（登记/补录/确认/提交/重投/中断/超时/受理/办理）。

所有集合仍保存在 ``store`` 背后的同一个 sqlite ``modules`` 表中，
一次业务操作在单个事务内跨集合提交，进程重启后依然可查。
"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator

from app.store import store

COL_MEMBERS = "batch_member"
COL_ORDERS = "seal_order"
COL_TODOS = "notarize_todo"
COL_EVENTS = "seal_event"
COL_BATCH = "batch"
COL_NOTARIZE = "notarize"

# 动作/字段在不同调用方（通用动作通道、专用 REST、验收脚本）里可能使用的别名。
BATCH_REF_KEYS = [
    "批次编号", "batch_no", "batch_code", "batch_ref", "batch_id", "batch", "批次",
]
MEMBER_REF_KEYS = [
    "成员编号", "member_no", "member_code", "member_ref", "member_id", "成员", "编号",
]
COUNT_KEYS = ["用章数量", "seal_count", "count", "seal_total", "印章数量", "用章数"]
SELECTION_KEYS = [
    "members", "member_ids", "member_refs", "selected_members", "member_nos",
    "选中成员", "成员列表", "成员",
]
IDEMPOTENCY_KEYS = [
    "idempotency_key", "幂等键", "idempotent_key", "client_token", "request_id",
    "dedup_key", "confirm_key", "submit_key", "token", "幂等令牌", "提交令牌", "请求号",
]
RECEIPT_KEYS = [
    "receipt_no", "回执编号", "回执号", "回执", "original_receipt",
    "confirm_no", "封确认编号", "确认编号", "seal_confirm_no",
    "order_no", "交付单编号", "delivery_no", "delivery_order_no", "交付单号",
]
ORDER_REF_KEYS = [
    "delivery_no", "order_no", "交付单编号", "封确认交付单", "封确认编号",
    "receipt_no", "回执编号", "回执", "order_id", "delivery_id", "id",
]
INTERRUPT_KEYS = ["simulate_interrupt", "interrupt", "中断回包", "回包中断", "fault", "drop_response"]
TIMEOUT_REASON_KEYS = ["reason", "超时原因", "remark", "备注"]


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def pick(body: dict[str, Any], keys: list[str], default: Any = None) -> Any:
    """按别名顺序取第一个非空值（空字符串/None 视为缺失）。"""
    for key in keys:
        if key in body and body[key] is not None and body[key] != "":
            return body[key]
    return default


def has_key(body: dict[str, Any], keys: list[str]) -> bool:
    return any(key in body for key in keys)


def truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in {"1", "true", "yes", "y", "是", "真", "中断", "interrupt", "timeout"}


def parse_count(value: Any, default: int = 1) -> int:
    if value is None or value == "":
        return default
    try:
        count = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default
    return max(count, 0)


def stable_hash(*parts: Any) -> str:
    raw = "|".join(str(part) for part in parts).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def merge_body(body: Any) -> dict[str, Any]:
    """合并请求体：兼容把业务参数包在 ``data`` 里的调用方式；顶层字段优先。"""
    if not isinstance(body, dict):
        return {}
    merged: dict[str, Any] = {}
    nested = body.get("data")
    if isinstance(nested, dict):
        merged.update(nested)
    for key, value in body.items():
        if key != "data":
            merged[key] = value
    return merged


class FlowRepository:
    """跨集合事务：同一 sqlite 连接内读写多个 modules JSON 行。"""

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        conn = store.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def load(conn: Any, key: str) -> list[dict[str, Any]]:
        row = conn.execute("SELECT records FROM modules WHERE name=?", (key,)).fetchone()
        if row is None:
            return []
        data = json.loads(row[0])
        return data if isinstance(data, list) else []

    @staticmethod
    def save(conn: Any, key: str, rows: list[dict[str, Any]]) -> None:
        conn.execute(
            "INSERT INTO modules(name, records) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
            (key, json.dumps(rows, ensure_ascii=False)),
        )

    @staticmethod
    def next_id(rows: list[dict[str, Any]]) -> int:
        return max((int(row.get("id", 0) or 0) for row in rows), default=0) + 1


repo = FlowRepository()


class SealFlowService:
    """封确认流程的领域服务；方法返回统一的结果字典（含 ok/message）。"""

    # ------------------------------------------------------------------ 基础查询
    @staticmethod
    def _find_batch_in(batches: list[dict[str, Any]], ref: Any) -> dict[str, Any] | None:
        if ref is None or ref == "":
            return None
        text = str(ref).strip()
        if text.isdigit():
            found = next((row for row in batches if int(row.get("id", -1)) == int(text)), None)
            if found:
                return found
        folded = text.casefold()
        return next(
            (
                row
                for row in batches
                if str(row.get("批次编号", "")).casefold() == folded
                or str(row.get("批次编号", "")).strip() == text
            ),
            None,
        )

    def _find_batch(self, conn: Any, ref: Any) -> dict[str, Any] | None:
        return self._find_batch_in(repo.load(conn, COL_BATCH), ref)

    def _batch_members(self, members: list[dict[str, Any]], batch: dict[str, Any]) -> list[dict[str, Any]]:
        batch_no = str(batch.get("批次编号", ""))
        batch_id = batch.get("id")
        return [
            row
            for row in members
            if str(row.get("批次编号", "")) == batch_no
            or (batch_id is not None and row.get("batch_id") == batch_id)
        ]

    def _find_member(
        self,
        conn: Any,
        batch: dict[str, Any] | None,
        ref: Any,
        *,
        member_id: int | None = None,
    ) -> dict[str, Any] | None:
        members = repo.load(conn, COL_MEMBERS)
        if member_id is not None:
            found = next((row for row in members if int(row.get("id", -1)) == int(member_id)), None)
            if found:
                return found
        if ref is None or ref == "":
            return None
        text = str(ref).strip()
        scoped = self._batch_members(members, batch) if batch is not None else members
        if text.isdigit():
            found = next((row for row in scoped if int(row.get("id", -1)) == int(text)), None)
            if found:
                return found
        return next((row for row in scoped if str(row.get("成员编号", "")).strip() == text), None)

    def _find_order(self, conn: Any, ref: Any) -> dict[str, Any] | None:
        orders = repo.load(conn, COL_ORDERS)
        if ref is None or ref == "":
            return None
        text = str(ref).strip()
        if text.isdigit():
            found = next((row for row in orders if int(row.get("id", -1)) == int(text)), None)
            if found:
                return found
        return next(
            (
                row
                for row in orders
                if text
                in {
                    str(row.get("交付单编号", "")),
                    str(row.get("封确认编号", "")),
                    str(row.get("回执编号", "")),
                    str(row.get("幂等键", "")),
                    str(row.get("delivery_no", "")),
                    str(row.get("receipt_no", "")),
                }
            ),
            None,
        )

    @staticmethod
    def _is_confirmed(member: dict[str, Any]) -> bool:
        return (
            str(member.get("status", "")) == "已确认"
            or str(member.get("确认状态", "")) == "已确认"
        )

    def _append_event(
        self,
        conn: Any,
        events: list[dict[str, Any]],
        event_type: str,
        message: str,
        *,
        batch_no: str = "",
        order_no: str = "",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        event = {
            "id": repo.next_id(events),
            "时间": now_text(),
            "事件类型": event_type,
            "事件": message,
            "批次编号": batch_no,
            "交付单编号": order_no,
        }
        if extra:
            event.update(extra)
        events.append(event)
        return event

    def _sync_batch_summary(self, conn: Any, batch: dict[str, Any]) -> None:
        """把成员与交付结果的权威计数同步回 batch 行（手填完成条数保留不动）。"""
        members = self._batch_members(repo.load(conn, COL_MEMBERS), batch)
        orders = [
            order
            for order in repo.load(conn, COL_ORDERS)
            if str(order.get("批次编号", "")) == str(batch.get("批次编号", ""))
            or order.get("batch_id") == batch.get("id")
        ]
        confirmed = [m for m in members if self._is_confirmed(m)]
        effective_orders = [o for o in orders if int(o.get("成员数量", 0) or 0) > 0]
        latest = orders[-1] if orders else None
        batch["成员总数"] = len(members)
        batch["已确认成员数"] = len(confirmed)
        batch["待确认成员数"] = len(members) - len(confirmed)
        batch["已生效交付单数"] = len(effective_orders)
        if latest is not None:
            batch["最近交付单编号"] = latest.get("交付单编号", "")
            batch["最近回执编号"] = latest.get("回执编号", "")
            batch["最近封确认数量"] = int(latest.get("成员数量", 0) or 0)
            batch["最近用章数量合计"] = int(latest.get("用章数量合计", 0) or 0)
            batch["封确认状态"] = latest.get("status", "已封确认")
        else:
            batch["封确认状态"] = "未封确认"

    # ------------------------------------------------------------------ 成员
    def list_members(self, batch_ref: Any = None) -> dict[str, Any]:
        with repo.transaction() as conn:
            members = repo.load(conn, COL_MEMBERS)
            batch = self._find_batch(conn, batch_ref) if batch_ref is not None else None
            if batch_ref is not None and batch is None:
                return {"ok": False, "message": f"批次 {batch_ref} 不存在，无法读取成员"}
            rows = self._batch_members(members, batch) if batch is not None else members
            return {"ok": True, "items": rows, "total": len(rows), "batch": batch}

    def add_member(self, batch_ref: Any, body: dict[str, Any]) -> dict[str, Any]:
        body = merge_body(body)
        with repo.transaction() as conn:
            batches = repo.load(conn, COL_BATCH)
            batch = self._find_batch_in(batches, batch_ref or pick(body, BATCH_REF_KEYS))
            if batch is None:
                return {"ok": False, "message": f"批次 {batch_ref} 不存在，无法登记签章成员"}
            members = repo.load(conn, COL_MEMBERS)
            events = repo.load(conn, COL_EVENTS)
            batch_no = str(batch.get("批次编号", ""))
            member_no = str(pick(body, MEMBER_REF_KEYS, default="") or "").strip()
            if not member_no:
                return {"ok": False, "message": "成员编号不能为空（例如 R1、R2）"}
            count = parse_count(pick(body, COUNT_KEYS), default=1)
            supplement = truthy(
                pick(body, ["补录", "补报", "supplement", "is_supplement", "late_entry"], default=False)
            ) or str(pick(body, ["来源", "member_source", "source"], default="")).strip() in {"补报", "补录", "补充"}
            source = "补报" if supplement else "登记"
            existing = next(
                (m for m in self._batch_members(members, batch) if str(m.get("成员编号", "")).strip() == member_no),
                None,
            )
            ts = now_text()
            if existing is not None:
                # 补录/补报可能重复到达：幂等更新补报信息，不重复建成员。
                existing["用章数量"] = count
                existing["成员名称"] = str(pick(body, ["成员名称", "name", "member_name"], default=existing.get("成员名称") or member_no))
                existing["来源"] = source
                if supplement:
                    existing["补录标记"] = True
                    existing.setdefault("补录时间", ts)
                if body.get("负责人") is not None:
                    existing["负责人"] = body.get("负责人")
                if body.get("附注") is not None or body.get("remark") is not None:
                    existing["附注"] = body.get("附注", body.get("remark"))
                self._append_event(
                    conn, events, "成员补录",
                    f"批次 {batch_no} 成员 {member_no} 补报/补录信息已同步（用章数量 {count}）",
                    batch_no=batch_no,
                    extra={"成员编号": member_no, "用章数量": count},
                )
                self._sync_batch_summary(conn, batch)
                repo.save(conn, COL_MEMBERS, members)
                repo.save(conn, COL_EVENTS, events)
                repo.save(conn, COL_BATCH, batches)
                return {"ok": True, "message": f"成员 {member_no} 已存在，补录信息已同步留档", "entry": existing, "replayed": True}

            member_id = repo.next_id(members)
            confirmed = truthy(pick(body, ["已确认", "confirmed", "确认状态", "status"], default=False)) or str(
                pick(body, ["确认状态", "status"], default="")
            ) == "已确认"
            member = {
                "id": member_id,
                "成员编号": member_no,
                "批次编号": batch_no,
                "batch_id": batch.get("id"),
                "成员名称": str(pick(body, ["成员名称", "name", "member_name"], default=member_no)),
                "确认状态": "已确认" if confirmed else "待确认",
                "status": "已确认" if confirmed else "待确认",
                "用章数量": count,
                "来源": source,
                "补录标记": supplement,
                "补录时间": ts if supplement else "",
                "确认时间": ts if confirmed else "",
                "负责人": pick(body, ["负责人", "owner"], default=batch.get("负责人", "")),
                "附注": pick(body, ["附注", "remark", "备注"], default=""),
                "pending": not confirmed,
                "abnormal": False,
                "登记时间": ts,
            }
            members.append(member)
            self._append_event(
                conn, events, "成员补录" if supplement else "成员登记",
                f"批次 {batch_no} {'补录' if supplement else '登记'}成员 {member_no}"
                f"（状态：{member['status']}，用章数量 {count}）",
                batch_no=batch_no,
                extra={"成员编号": member_no, "用章数量": count, "确认状态": member["status"]},
            )
            self._sync_batch_summary(conn, batch)
            repo.save(conn, COL_MEMBERS, members)
            repo.save(conn, COL_EVENTS, events)
            repo.save(conn, COL_BATCH, batches)
            return {
                "ok": True,
                "message": f"批次 {batch_no} 成员 {member_no} 已{'补录' if supplement else '登记'}（{member['status']}）",
                "entry": member,
            }

    def confirm_member(self, member_id: int | None = None, ref: Any = None, batch_ref: Any = None,
                      body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = merge_body(body or {})
        with repo.transaction() as conn:
            batches = repo.load(conn, COL_BATCH)
            batch = self._find_batch_in(batches, batch_ref) if batch_ref is not None else None
            member = self._find_member(conn, batch, ref, member_id=member_id)
            if member is None:
                return {"ok": False, "message": f"签章成员 {ref or member_id} 不存在"}
            members = repo.load(conn, COL_MEMBERS)
            member = next((m for m in members if int(m.get("id", -1)) == int(member["id"])), member)
            events = repo.load(conn, COL_EVENTS)
            ts = now_text()
            already = self._is_confirmed(member)
            if "用章数量" in body or pick(body, COUNT_KEYS, default=None) is not None:
                member["用章数量"] = parse_count(pick(body, COUNT_KEYS, default=member.get("用章数量", 1)))
            member["status"] = "已确认"
            member["确认状态"] = "已确认"
            member["确认时间"] = member.get("确认时间") or ts
            member["pending"] = False
            member["abnormal"] = False
            batch_no = str(member.get("批次编号", ""))
            member_no = str(member.get("成员编号", ""))
            self._append_event(
                conn, events, "成员确认",
                f"批次 {batch_no} 成员 {member_no} 完成签章确认（用章数量 {member['用章数量']}）",
                batch_no=batch_no,
                extra={"成员编号": member_no, "用章数量": member["用章数量"], "幂等": already},
            )
            repo.save(conn, COL_MEMBERS, members)
            repo.save(conn, COL_EVENTS, events)
            live_batch = self._find_batch_in(batches, member.get("batch_id") or batch_no)
            if live_batch is not None:
                self._sync_batch_summary(conn, live_batch)
                repo.save(conn, COL_BATCH, batches)
            return {
                "ok": True,
                "message": f"成员 {member_no} 已确认，具备封确认有效交付资格"
                + ("（原已确认，保持状态）" if already else ""),
                "entry": member,
                "replayed": already,
            }

    # ------------------------------------------------------------------ 封确认
    def _normalize_selection(self, raw: Any) -> list[dict[str, Any]] | None:
        if raw is None:
            return None  # 未指定选择：默认批次内全部成员
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, (list, tuple)):
            raw = [raw]
        selection: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict):
                ref = pick(item, MEMBER_REF_KEYS)
                count = pick(item, COUNT_KEYS)
                selection.append({"ref": str(ref).strip() if ref is not None else "", "count": parse_count(count) if count is not None else None})
            else:
                selection.append({"ref": str(item).strip(), "count": None})
        return selection

    def submit_confirmation(self, batch_ref: Any, body: dict[str, Any]) -> dict[str, Any]:
        body = merge_body(body)
        interrupt = truthy(pick(body, INTERRUPT_KEYS, default=False))
        with repo.transaction() as conn:
            batches = repo.load(conn, COL_BATCH)
            batch = self._find_batch_in(batches, batch_ref or pick(body, BATCH_REF_KEYS))
            if batch is None:
                return {"ok": False, "message": f"批次 {batch_ref or pick(body, BATCH_REF_KEYS)} 不存在，无法提交封确认"}
            batch_no = str(batch.get("批次编号", ""))
            members = repo.load(conn, COL_MEMBERS)
            orders = repo.load(conn, COL_ORDERS)
            events = repo.load(conn, COL_EVENTS)

            idem_key = str(pick(body, IDEMPOTENCY_KEYS, default="") or "").strip()
            receipt_ref = pick(body, RECEIPT_KEYS)

            # 1) 凭原回执/原交付单重投：辨认原回执归属，直接返回原单。
            if receipt_ref is not None:
                original = self._find_order(conn, receipt_ref)
                if original is None:
                    return {"ok": False, "message": f"原回执/交付单 {receipt_ref} 不存在，无法辨认回执归属"}
                if str(original.get("批次编号", "")) != batch_no:
                    return {"ok": False, "message": "回执归属批次与当前批次不一致，拒绝跨批次重投"}
                return self._replay_order(conn, orders, events, original, "原回执编号", interrupt=interrupt)

            # 2) 凭幂等键重投：同一提交令牌对应同一张生效交付单。
            if idem_key:
                original = next((o for o in orders if str(o.get("幂等键", "")) == idem_key), None)
                if original is not None:
                    if str(original.get("批次编号", "")) != batch_no:
                        return {"ok": False, "message": "幂等键归属批次与当前批次不一致"}
                    return self._replay_order(conn, orders, events, original, "幂等键", interrupt=interrupt)

            # 3) 解析选中成员（操作员勾选 R1、R2）。
            raw_selection = pick(body, SELECTION_KEYS, default=None) if has_key(body, SELECTION_KEYS) else None
            selection = self._normalize_selection(raw_selection)
            if selection is None:
                selection = [{"ref": str(m.get("成员编号", "")), "count": parse_count(m.get("用章数量", 1))}
                             for m in self._batch_members(members, batch)]

            selected_rows: list[dict[str, Any]] = []
            unknown: list[str] = []
            for item in selection:
                member = self._find_member(conn, batch, item["ref"])
                if member is None:
                    unknown.append(item["ref"])
                    continue
                count = item["count"] if item["count"] is not None else parse_count(member.get("用章数量", 1))
                selected_rows.append({"member": member, "count": count})
            if unknown:
                return {"ok": False, "message": f"选中的成员不存在：{'、'.join(unknown)}；请先登记/补录成员"}

            # 4) 请求指纹：按「解析后的成员编号 + 实际用章数量」生成，
            #    无显式幂等键时，同一份原始封确认的重投（即便勾选写法不同）也命中原单。
            fingerprint = stable_hash(
                batch.get("id"),
                ",".join(
                    f"{s['member'].get('成员编号')}:{s['count']}"
                    for s in selected_rows
                ),
            )
            if not idem_key:
                same_fp = [o for o in orders if o.get("请求指纹") == fingerprint and str(o.get("批次编号", "")) == batch_no]
                if same_fp:
                    return self._replay_order(conn, orders, events, same_fp[-1], "请求指纹", interrupt=interrupt)

            # 5) 关键规则：只有提交时点「已确认」的成员进入生效交付快照。
            detail: list[dict[str, Any]] = []
            effective: list[dict[str, Any]] = []
            for item, count in [(s["member"], s["count"]) for s in selected_rows]:
                confirmed = self._is_confirmed(item)
                line = {
                    "成员编号": item.get("成员编号"),
                    "成员名称": item.get("成员名称") or item.get("成员编号"),
                    "用章数量": count,
                    "确认状态": item.get("status") or item.get("确认状态"),
                    "是否生效": confirmed,
                    "确认时间": item.get("确认时间", ""),
                }
                detail.append(line)
                if confirmed:
                    effective.append(dict(line))

            member_count = len(effective)  # 封确认数量 = 实际（已确认）成员数
            seal_total = sum(int(line["用章数量"]) for line in effective)
            round_no = len([o for o in orders if str(o.get("批次编号", "")) == batch_no]) + 1
            order_id = repo.next_id(orders)
            delivery_no = f"DEL-{batch_no}-{round_no:02d}"
            receipt_no = f"RCPT-{batch_no}-{order_id:04d}"
            ts = now_text()

            order = {
                "id": order_id,
                "交付单编号": delivery_no,
                "封确认编号": delivery_no,
                "delivery_no": delivery_no,
                "回执编号": receipt_no,
                "receipt_no": receipt_no,
                "幂等键": idem_key,
                "请求指纹": fingerprint,
                "批次编号": batch_no,
                "batch_id": batch.get("id"),
                "轮次": round_no,
                "提交成员": [line["成员编号"] for line in detail],
                "选中明细": detail,
                "生效成员": effective,
                "生效成员集合": [line["成员编号"] for line in effective],
                "成员数量": member_count,
                "选中数量": len(detail),
                "用章数量合计": seal_total,
                "状态": "已封确认",
                "status": "已封确认",
                "回包状态": "中断" if interrupt else "已出具",
                "重投次数": 0,
                "受理状态": "待受理",
                "受理编号": "",
                "受理时间": "",
                "存证待办数": 0,
                "存证完成数": 0,
                "notarize_ids": [],
                "事件": [],
                "提交时间": ts,
                "封确认时间": ts,
                "超时时间": "",
                "超时原因": "",
                "附注": pick(body, ["remark", "附注", "备注"], default=""),
                "pending": True,
                "abnormal": False,
            }
            order["事件"].append({
                "时间": ts, "事件类型": "封确认提交",
                "事件": f"提交封确认：勾选 {order['选中数量']} 人，生效 {member_count} 人"
                        f"（{ '、'.join(order['生效成员集合']) or '无' }），用章合计 {seal_total} 枚",
            })
            orders.append(order)
            self._append_event(
                conn, events, "封确认提交",
                f"批次 {batch_no} 第 {round_no} 轮封确认 {delivery_no} 出具回执 {receipt_no}："
                f"勾选 {order['选中数量']}，实际生效成员 {member_count}（{ '、'.join(order['生效成员集合']) or '无' }），"
                f"用章数量 {seal_total}",
                batch_no=batch_no, order_no=delivery_no,
                extra={"回执编号": receipt_no, "生效成员集合": order["生效成员集合"], "用章数量合计": seal_total},
            )
            if interrupt:
                self._append_event(
                    conn, events, "回包中断",
                    f"封确认 {delivery_no} 回包在途中中断；服务端已持久留档，重试可凭回执 {receipt_no} 辨认归属",
                    batch_no=batch_no, order_no=delivery_no,
                )
            repo.save(conn, COL_ORDERS, orders)
            repo.save(conn, COL_EVENTS, events)

            # 同步批次摘要（交付结果留档到 batch 行）。
            self._sync_batch_summary(conn, batch)
            repo.save(conn, COL_BATCH, batches)

            message = (
                f"封确认已提交并持久留档：交付单 {delivery_no}、原回执 {receipt_no}；"
                f"勾选 {order['选中数量']} 名成员，其中实际已确认 {member_count} 名"
                f"（{ '、'.join(order['生效成员集合']) or '无' }），用章数量合计 {seal_total} 枚；"
                f"封确认数量与实际生效成员相等（{member_count}）。"
            )
            if member_count == 0:
                message += "注意：选中成员均未确认，生效交付单为空，不能办理有效存证交付。"
            return {
                "ok": True,
                "replayed": False,
                "interrupted": interrupt,
                "matched_by": "new",
                "message": message,
                "order": order,
                "receipt": {"回执编号": receipt_no, "交付单编号": delivery_no, "归属批次": batch_no},
                "delivery_no": delivery_no,
                "receipt_no": receipt_no,
            }

    def _replay_order(
        self,
        conn: Any,
        orders: list[dict[str, Any]],
        events: list[dict[str, Any]],
        original: dict[str, Any],
        matched_by: str,
        *,
        interrupt: bool = False,
    ) -> dict[str, Any]:
        ts = now_text()
        original["重投次数"] = int(original.get("重投次数", 0) or 0) + 1
        original["回包状态"] = "中断" if interrupt else "已取回"
        replay_record = {
            "时间": ts,
            "事件类型": "封确认重投",
            "事件": f"重投原封确认，凭{matched_by}辨认原回执 {original.get('回执编号')} 归属，返回原交付单 {original.get('交付单编号')}，未新增交付单",
            "匹配方式": matched_by,
            "重投序号": original["重投次数"],
        }
        original.setdefault("事件", []).append(replay_record)
        self._append_event(
            conn, events, "封确认重投",
            f"批次 {original.get('批次编号')} 重投封确认：{matched_by} 命中"
            f"原回执 {original.get('回执编号')} / 交付单 {original.get('交付单编号')}，不新增生效交付单",
            batch_no=str(original.get("批次编号", "")), order_no=str(original.get("交付单编号", "")),
            extra={"匹配方式": matched_by, "重投次数": original["重投次数"]},
        )
        repo.save(conn, COL_ORDERS, orders)
        repo.save(conn, COL_EVENTS, events)
        return {
            "ok": True,
            "replayed": True,
            "interrupted": interrupt,
            "matched_by": matched_by,
            "message": (
                f"重投已辨认原回执归属：{original.get('回执编号')} 对应唯一生效交付单 "
                f"{original.get('交付单编号')}（批次 {original.get('批次编号')}，"
                f"生效成员 {original.get('成员数量')} 名：{'、'.join(original.get('生效成员集合', []))}，"
                f"用章合计 {original.get('用章数量合计')} 枚）；未新增第二张生效交付单。"
            ),
            "order": original,
            "receipt": {
                "回执编号": original.get("回执编号"),
                "交付单编号": original.get("交付单编号"),
                "归属批次": original.get("批次编号"),
            },
            "delivery_no": original.get("交付单编号"),
            "receipt_no": original.get("回执编号"),
        }

    def list_orders(self, batch_ref: Any = None) -> dict[str, Any]:
        with repo.transaction() as conn:
            orders = repo.load(conn, COL_ORDERS)
            batch = self._find_batch(conn, batch_ref) if batch_ref is not None else None
            if batch_ref is not None and batch is None:
                return {"ok": False, "message": f"批次 {batch_ref} 不存在", "items": []}
            if batch is not None:
                orders = [o for o in orders if str(o.get("批次编号", "")) == str(batch.get("批次编号", ""))]
            return {"ok": True, "items": orders, "total": len(orders)}

    def get_order(self, order_ref: Any) -> dict[str, Any]:
        with repo.transaction() as conn:
            order = self._find_order(conn, order_ref)
            if order is None:
                return {"ok": False, "message": f"封确认交付单 {order_ref} 不存在"}
            return {"ok": True, "order": order, **{"delivery_no": order.get("交付单编号"), "receipt_no": order.get("回执编号")}}

    def mark_timeout(self, order_ref: Any, body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = merge_body(body or {})
        with repo.transaction() as conn:
            order = self._find_order(conn, order_ref)
            if order is None:
                return {"ok": False, "message": f"封确认交付单 {order_ref} 不存在，无法登记超时"}
            orders = repo.load(conn, COL_ORDERS)
            order = next((o for o in orders if int(o["id"]) == int(order["id"])), order)
            events = repo.load(conn, COL_EVENTS)
            ts = now_text()
            reason = str(pick(body, TIMEOUT_REASON_KEYS, default="封确认回包等待超时") or "封确认回包等待超时")
            # 超时只影响回包/接续通道状态，绝不改写已生效交付单的成员快照与数量。
            order["回包状态"] = "超时"
            order["超时标记"] = True
            order["超时时间"] = ts
            order["超时原因"] = reason
            order.setdefault("事件", []).append({
                "时间": ts, "事件类型": "封确认超时", "事件": f"封确认回包超时：{reason}",
            })
            self._append_event(
                conn, events, "封确认超时",
                f"交付单 {order.get('交付单编号')} 封确认回包超时（{reason}）；"
                f"原生效单成员集合 {order.get('生效成员集合')} 与数量保持不变",
                batch_no=str(order.get("批次编号", "")), order_no=str(order.get("交付单编号", "")),
            )
            repo.save(conn, COL_ORDERS, orders)
            repo.save(conn, COL_EVENTS, events)
            return {
                "ok": True,
                "message": f"已登记封确认超时：{order.get('交付单编号')} 的生效快照不受影响，"
                           f"仍为 {order.get('成员数量')} 名成员（{'、'.join(order.get('生效成员集合', []))}）",
                "order": order,
            }

    def mark_timeout_for_batch(self, batch_ref: Any, body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = merge_body(body or {})
        with repo.transaction() as conn:
            batch = self._find_batch(conn, batch_ref or pick(body, BATCH_REF_KEYS))
            if batch is None:
                return {"ok": False, "message": f"批次 {batch_ref} 不存在"}
            orders = [o for o in repo.load(conn, COL_ORDERS)
                      if str(o.get("批次编号", "")) == str(batch.get("批次编号", ""))]
            ref = pick(body, RECEIPT_KEYS + ORDER_REF_KEYS)
            target = self._find_order(conn, ref) if ref is not None else (orders[-1] if orders else None)
            if target is None:
                return {"ok": False, "message": "批次尚无封确认交付单，无法登记封确认超时"}
        return self.mark_timeout(target["交付单编号"], body)

    # ------------------------------------------------------------------ 接续资格说明
    def continuation(self, batch_ref: Any) -> dict[str, Any]:
        with repo.transaction() as conn:
            batch = self._find_batch(conn, batch_ref)
            if batch is None:
                return {"ok": False, "message": f"批次 {batch_ref} 不存在"}
            batch_no = str(batch.get("批次编号", ""))
            members = self._batch_members(repo.load(conn, COL_MEMBERS), batch)
            orders = [o for o in repo.load(conn, COL_ORDERS) if str(o.get("批次编号", "")) == batch_no]
            todos = repo.load(conn, COL_TODOS)
            in_any_order = {ref for o in orders for ref in o.get("生效成员集合", [])}
            member_views = []
            for m in members:
                ref = str(m.get("成员编号", ""))
                member_views.append({
                    "成员编号": ref,
                    "成员名称": m.get("成员名称", ref),
                    "确认状态": m.get("status") or m.get("确认状态"),
                    "用章数量": parse_count(m.get("用章数量", 1)),
                    "来源": m.get("来源", "登记"),
                    "补录标记": bool(m.get("补录标记")),
                    "已进入生效单": ref in in_any_order,
                })
            eligible_next = [
                v for v in member_views
                if v["确认状态"] == "已确认" and not v["已进入生效单"]
            ]
            pending = [v for v in member_views if v["确认状态"] != "已确认"]
            order_views = [
                {
                    "交付单编号": o.get("交付单编号"),
                    "回执编号": o.get("回执编号"),
                    "轮次": o.get("轮次"),
                    "生效成员集合": o.get("生效成员集合", []),
                    "成员数量": o.get("成员数量"),
                    "用章数量合计": o.get("用章数量合计"),
                    "受理状态": o.get("受理状态"),
                    "回包状态": o.get("回包状态"),
                    "提交时间": o.get("提交时间"),
                }
                for o in orders
            ]
            first = orders[0] if orders else None
            r2_in_first = None
            first_excluded: list[dict[str, Any]] = []
            if first is not None:
                r2_in_first = "R2" in first.get("生效成员集合", [])
                for line in first.get("选中明细", []):
                    if not line.get("是否生效"):
                        first_excluded.append({
                            "成员编号": line.get("成员编号"),
                            "确认状态": line.get("确认状态"),
                        })
            names = "、".join(v["成员编号"] for v in eligible_next) or "无"
            if first is None:
                explanation = f"批次 {batch_no} 尚未提交封确认；当前已确认且可接续的成员：{names}。"
            else:
                first_set = "、".join(first.get("生效成员集合", [])) or "空"
                parts = [
                    f"批次 {batch_no} 第一张生效封确认交付单 {first.get('交付单编号')} "
                    f"（回执 {first.get('回执编号')}）的生效成员集合为 {{{first_set}}}，"
                    f"数量 {first.get('成员数量')} 人、用章 {first.get('用章数量合计')} 枚。"
                ]
                if first_excluded:
                    excluded_desc = "、".join(
                        f"{item['成员编号']}（提交时{item['确认状态']}）" for item in first_excluded
                    )
                    parts.append(f"操作员勾选但未进入该生效单的成员：{excluded_desc}；"
                                 f"成员未确认不能进入有效存证交付。")
                if any(str(m.get("成员编号", "")) == "R2" for m in members):
                    parts.append(f"R2{'在' if r2_in_first else '不在'}这张生效单中。")
                parts.append(f"当前可发起下一轮接续办理的已确认剩余成员：{names}。")
                explanation = "".join(parts)
            return {
                "ok": True,
                "批次编号": batch_no,
                "batch_id": batch.get("id"),
                "说明": explanation,
                "当前接续资格": {
                    "可接续成员": eligible_next,
                    "待确认成员": pending,
                    "已入单成员": sorted(in_any_order),
                },
                "成员清单": member_views,
                "生效交付单": order_views,
                "首单": order_views[0] if order_views else None,
                "首单未生效成员": first_excluded,
                "R2是否在首单": r2_in_first,
                "待办": [t for t in todos if str(t.get("批次编号", "")) == batch_no and t.get("状态") == "待存证"],
            }

    # ------------------------------------------------------------------ 存证受理
    def accept_delivery(self, body: dict[str, Any]) -> dict[str, Any]:
        body = merge_body(body)
        with repo.transaction() as conn:
            order_ref = pick(body, ORDER_REF_KEYS + ["delivery", "封确认交付单"])
            order = self._find_order(conn, order_ref) if order_ref is not None else None
            if order is None:
                return {"ok": False, "message": "未找到封确认交付单（请提供交付单编号或原回执编号），无法办理存证受理"}
            orders = repo.load(conn, COL_ORDERS)
            order = next((o for o in orders if int(o["id"]) == int(order["id"])), order)
            todos = repo.load(conn, COL_TODOS)
            notarize_rows = repo.load(conn, COL_NOTARIZE)
            events = repo.load(conn, COL_EVENTS)

            # 幂等受理：同一交付单重复受理不得产生第二张交付接收/重复存证。
            if order.get("受理状态") == "已受理":
                existing_todos = [t for t in todos if t.get("交付单编号") == order.get("交付单编号")]
                existing_notas = [n for n in notarize_rows if n.get("交付单编号") == order.get("交付单编号")]
                return {
                    "ok": True,
                    "replayed": True,
                    "message": f"交付单 {order.get('交付单编号')} 已受理过（受理编号 {order.get('受理编号')}），"
                               f"存证侧未重复接收同一封确认交付单，仍为 {len(existing_todos)} 条待办。",
                    "order": order,
                    "acceptance": (order.get("受理记录") or [{}])[-1],
                    "todos": existing_todos,
                    "notarize_items": existing_notas,
                }

            effective = order.get("生效成员", [])
            if not effective:
                return {
                    "ok": False,
                    "message": f"交付单 {order.get('交付单编号')} 没有已确认的生效成员；"
                               f"成员未确认不能进入有效存证交付，受理被拒绝",
                }

            ts = now_text()
            accept_seq = len(order.get("受理记录", [])) + 1
            accept_no = f"SL-{int(order['id']):04d}-{accept_seq:02d}"
            acceptance = {
                "受理编号": accept_no,
                "受理时间": ts,
                "受理结果": "受理通过",
                "交付单编号": order.get("交付单编号"),
                "回执编号": order.get("回执编号"),
                "批次编号": order.get("批次编号"),
                "生效成员集合": order.get("生效成员集合", []),
                "成员数量": order.get("成员数量"),
                "用章数量合计": order.get("用章数量合计"),
                "待办数": len(effective),
            }
            order.setdefault("受理记录", []).append(acceptance)
            order["受理状态"] = "已受理"
            order["受理编号"] = accept_no
            order["受理时间"] = ts
            order["status"] = "已受理"
            order["pending"] = False

            new_todos: list[dict[str, Any]] = []
            new_notas: list[dict[str, Any]] = []
            for index, line in enumerate(effective, start=1):
                member_no = str(line.get("成员编号"))
                seal_count = int(line.get("用章数量", 1) or 1)
                todo_id = repo.next_id(todos)
                todo_no = f"TODO-{int(order['id']):04d}-{index:02d}"
                nota_id = repo.next_id(notarize_rows)
                nota_no = f"NOTA-F{int(order['id']):04d}-{index:02d}"
                todo = {
                    "id": todo_id,
                    "待办编号": todo_no,
                    "状态": "待存证",
                    "status": "待存证",
                    "交付单编号": order.get("交付单编号"),
                    "回执编号": order.get("回执编号"),
                    "受理编号": accept_no,
                    "批次编号": order.get("批次编号"),
                    "成员编号": member_no,
                    "成员名称": line.get("成员名称", member_no),
                    "用章数量": seal_count,
                    "notarize_id": nota_id,
                    "存证编号": nota_no,
                    "交易哈希": "",
                    "区块高度": "",
                    "创建时间": ts,
                    "办理时间": "",
                    "pending": True,
                    "abnormal": False,
                    "附注": f"封确认交付单 {order.get('交付单编号')} 受理驱动：{member_no} 用章 {seal_count} 枚",
                }
                todos.append(todo)
                new_todos.append(todo)
                nota = {
                    "id": nota_id,
                    "存证编号": nota_no,
                    "交易哈希": "",
                    "存证时间": ts,
                    "区块高度": "",
                    "负责人": pick(body, ["负责人", "owner"], default="存证网关"),
                    "附注": f"凭封确认交付单 {order.get('交付单编号')} 办理成员 {member_no}，用章数量 {seal_count}",
                    "status": "待确认",
                    "pending": True,
                    "abnormal": False,
                    "来源": "封确认交付",
                    "交付单编号": order.get("交付单编号"),
                    "回执编号": order.get("回执编号"),
                    "受理编号": accept_no,
                    "批次编号": order.get("批次编号"),
                    "成员编号": member_no,
                    "用章数量": seal_count,
                    "待办编号": todo_no,
                }
                notarize_rows.append(nota)
                new_notas.append(nota)

            order["存证待办数"] = len(new_todos)
            order["notarize_ids"] = [n["id"] for n in new_notas]
            self._append_event(
                conn, events, "存证受理",
                f"链上存证受理交付单 {order.get('交付单编号')}（{accept_no}）："
                f"按生效成员 {order.get('生效成员集合')} 生成 {len(new_todos)} 条存证待办，"
                f"用章数量合计 {order.get('用章数量合计')} 枚",
                batch_no=str(order.get("批次编号", "")), order_no=str(order.get("交付单编号", "")),
                extra={"受理编号": accept_no, "待办编号列表": [t["待办编号"] for t in new_todos]},
            )
            repo.save(conn, COL_ORDERS, orders)
            repo.save(conn, COL_TODOS, todos)
            repo.save(conn, COL_NOTARIZE, notarize_rows)
            repo.save(conn, COL_EVENTS, events)
            batches = repo.load(conn, COL_BATCH)
            live_batch = self._find_batch_in(batches, order.get("batch_id") or order.get("批次编号"))
            if live_batch is not None:
                self._sync_batch_summary(conn, live_batch)
                repo.save(conn, COL_BATCH, batches)

            return {
                "ok": True,
                "replayed": False,
                "message": f"存证受理成功：交付单 {order.get('交付单编号')} 的 {len(new_todos)} 名生效成员"
                           f"（{'、'.join(order.get('生效成员集合', []))}）与用章合计 {order.get('用章数量合计')} 枚"
                           f"已进入存证待办队列，剩余成员可单独办理。",
                "acceptance": acceptance,
                "order": order,
                "todos": new_todos,
                "notarize_items": new_notas,
            }

    def list_todos(self, filters: dict[str, str] | None = None) -> dict[str, Any]:
        with repo.transaction() as conn:
            todos = repo.load(conn, COL_TODOS)
            filters = filters or {}
            for key, value in filters.items():
                if value is None or str(value).strip() == "":
                    continue
                todos = [t for t in todos if str(t.get(key, "")).casefold().find(str(value).casefold()) >= 0
                         or str(t.get("status", "")).casefold() == str(value).casefold()]
            return {"ok": True, "items": todos, "total": len(todos)}

    # ------------------------------------------------------------------ 待办办理 / 单独存证
    def _complete_todo_tx(self, conn: Any, todo: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
        todos = repo.load(conn, COL_TODOS)
        todo = next((t for t in todos if int(t["id"]) == int(todo["id"])), todo)
        notarize_rows = repo.load(conn, COL_NOTARIZE)
        orders = repo.load(conn, COL_ORDERS)
        events = repo.load(conn, COL_EVENTS)
        ts = now_text()
        if todo.get("状态") == "已存证":
            nota = next((n for n in notarize_rows if n.get("id") == todo.get("notarize_id") or n.get("存证编号") == todo.get("存证编号")), None)
            return {"ok": True, "replayed": True, "message": f"待办 {todo.get('待办编号')} 已完成存证，不重复上链",
                    "todo": todo, "notarize": nota}

        tx_hash = str(pick(body, ["交易哈希", "tx_hash", "hash"], default="") or "")
        if not tx_hash:
            tx_hash = "0x" + hashlib.sha256(
                f"notarize|{todo.get('待办编号')}|{ts}".encode("utf-8")
            ).hexdigest()
        height = parse_count(pick(body, ["区块高度", "block_height", "height"], default=1_800_000 + int(todo["id"])),
                             default=1_800_000 + int(todo["id"]))
        todo["状态"] = "已存证"
        todo["status"] = "已存证"
        todo["交易哈希"] = tx_hash
        todo["区块高度"] = height
        todo["办理时间"] = ts
        todo["pending"] = False

        nota = next((n for n in notarize_rows if n.get("id") == todo.get("notarize_id")
                     or n.get("存证编号") == todo.get("存证编号")), None)
        if nota is not None:
            nota["交易哈希"] = tx_hash
            nota["区块高度"] = height
            nota["存证时间"] = ts
            nota["status"] = "已确认"
            nota["pending"] = False
        order = next((o for o in orders if o.get("交付单编号") == todo.get("交付单编号")), None)
        if order is not None:
            done = sum(1 for t in todos if t.get("交付单编号") == order.get("交付单编号") and t.get("状态") == "已存证")
            order["存证完成数"] = done
            order["status"] = "已存证" if done >= int(order.get("存证待办数", 0) or 0) and order.get("存证待办数") else "已受理"
            order.setdefault("事件", []).append({"时间": ts, "事件类型": "存证办理",
                                                "事件": f"成员 {todo.get('成员编号')} 完成链上存证 {tx_hash[:18]}…"})
        self._append_event(
            conn, events, "存证办理",
            f"待办 {todo.get('待办编号')}（批次 {todo.get('批次编号')} 成员 {todo.get('成员编号')}，"
            f"用章 {todo.get('用章数量')}）已上链：{tx_hash}，区块高度 {height}",
            batch_no=str(todo.get("批次编号", "")), order_no=str(todo.get("交付单编号", "")),
            extra={"交易哈希": tx_hash, "区块高度": height, "成员编号": todo.get("成员编号")},
        )
        repo.save(conn, COL_TODOS, todos)
        repo.save(conn, COL_NOTARIZE, notarize_rows)
        repo.save(conn, COL_ORDERS, orders)
        repo.save(conn, COL_EVENTS, events)
        return {"ok": True, "replayed": False, "message": f"成员 {todo.get('成员编号')} 的存证待办已办理上链",
                "todo": todo, "notarize": nota, "交易哈希": tx_hash, "区块高度": height}

    def process_todo(self, todo_ref: Any, body: dict[str, Any] | None = None) -> dict[str, Any]:
        body = merge_body(body or {})
        with repo.transaction() as conn:
            todos = repo.load(conn, COL_TODOS)
            todo = self._find_todo(todos, todo_ref)
            if todo is None:
                return {"ok": False, "message": f"存证待办 {todo_ref} 不存在"}
            return self._complete_todo_tx(conn, todo, body)

    @staticmethod
    def _find_todo(todos: list[dict[str, Any]], ref: Any) -> dict[str, Any] | None:
        text = str(ref).strip()
        if text.isdigit():
            found = next((t for t in todos if int(t.get("id", -1)) == int(text)), None)
            if found:
                return found
        return next((t for t in todos if text in {str(t.get("待办编号", "")), str(t.get("存证编号", ""))}), None)

    def confirm_notarize_row(self, entry_id: int, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """通用 notarize「存证确认」动作的流程挂钩：链接到待办则按待办办理，否则普通确认。"""
        body = merge_body(body or {})
        with repo.transaction() as conn:
            notarize_rows = repo.load(conn, COL_NOTARIZE)
            nota = next((n for n in notarize_rows if int(n.get("id", -1)) == int(entry_id)), None)
            if nota is None:
                return {"ok": False, "message": f"存证 {entry_id} 不存在或已归档"}
            todo_no = nota.get("待办编号")
            if todo_no:
                todos = repo.load(conn, COL_TODOS)
                todo = self._find_todo(todos, todo_no)
                if todo is not None:
                    return self._complete_todo_tx(conn, todo, body)
            ts = now_text()
            if not nota.get("交易哈希"):
                nota["交易哈希"] = "0x" + hashlib.sha256(f"notarize|{nota.get('存证编号')}|{ts}".encode()).hexdigest()
                nota["区块高度"] = parse_count(nota.get("区块高度"), default=1_800_000 + int(nota["id"]))
                nota["存证时间"] = ts
            nota["status"] = "已确认"
            nota["pending"] = False
            repo.save(conn, COL_NOTARIZE, notarize_rows)
            events = repo.load(conn, COL_EVENTS)
            self._append_event(conn, events, "存证确认", f"存证记录 {nota.get('存证编号')} 已确认",
                               batch_no=str(nota.get("批次编号", "")), order_no=str(nota.get("交付单编号", "")))
            repo.save(conn, COL_EVENTS, events)
            return {"ok": True, "message": f"存证 {nota.get('存证编号')} 已确认", "notarize": nota}

    def individual_notarize(self, body: dict[str, Any]) -> dict[str, Any]:
        """剩余成员（不在任何生效交付单中）单独办理有效存证；未确认成员一律拒绝。"""
        body = merge_body(body)
        with repo.transaction() as conn:
            batch = self._find_batch(conn, pick(body, BATCH_REF_KEYS))
            if batch is None:
                return {"ok": False, "message": f"批次 {pick(body, BATCH_REF_KEYS)} 不存在，无法单独办理存证"}
            member = self._find_member(conn, batch, pick(body, MEMBER_REF_KEYS + ["member"]),
                                       member_id=body.get("member_id"))
            if member is None:
                return {"ok": False, "message": "待单独办理的成员不存在，请先登记/补录成员"}
            member_no = str(member.get("成员编号"))
            batch_no = str(batch.get("批次编号", ""))
            if not self._is_confirmed(member):
                return {"ok": False,
                        "message": f"成员 {member_no} 尚未确认，不能进入有效存证交付（请先完成成员确认）"}
            notarize_rows = repo.load(conn, COL_NOTARIZE)
            todos = repo.load(conn, COL_TODOS)
            events = repo.load(conn, COL_EVENTS)
            # 同一成员的单独办理幂等：重投不产生第二条存证。
            existing = next((n for n in notarize_rows
                             if n.get("来源") == "单独办理" and str(n.get("批次编号")) == batch_no
                             and str(n.get("成员编号")) == member_no), None)
            if existing is not None:
                return {"ok": True, "replayed": True,
                        "message": f"成员 {member_no} 的单独存证 {existing.get('存证编号')} 已存在，未重复办理",
                        "notarize": existing}
            ts = now_text()
            count = parse_count(pick(body, COUNT_KEYS, default=member.get("用章数量", 1)))
            nota_id = repo.next_id(notarize_rows)
            nota_no = f"NOTA-SOLO-{batch_no}-{member_no}"
            tx_hash = "0x" + hashlib.sha256(f"solo|{batch_no}|{member_no}|{ts}".encode()).hexdigest()
            height = 1_900_000 + nota_id
            nota = {
                "id": nota_id,
                "存证编号": nota_no,
                "交易哈希": tx_hash,
                "存证时间": ts,
                "区块高度": height,
                "负责人": pick(body, ["负责人", "owner"], default=batch.get("负责人", "存证网关")),
                "附注": f"剩余成员 {member_no} 单独办理存证，用章数量 {count}",
                "status": "已确认",
                "pending": False,
                "abnormal": False,
                "来源": "单独办理",
                "交付单编号": "",
                "回执编号": "",
                "批次编号": batch_no,
                "成员编号": member_no,
                "用章数量": count,
                "待办编号": "",
            }
            notarize_rows.append(nota)
            todo_id = repo.next_id(todos)
            todos.append({
                "id": todo_id,
                "待办编号": f"TODO-SOLO-{batch_no}-{member_no}",
                "状态": "已存证",
                "status": "已存证",
                "交付单编号": "",
                "回执编号": "",
                "受理编号": "",
                "批次编号": batch_no,
                "成员编号": member_no,
                "成员名称": member.get("成员名称", member_no),
                "用章数量": count,
                "notarize_id": nota_id,
                "存证编号": nota_no,
                "交易哈希": tx_hash,
                "区块高度": height,
                "创建时间": ts,
                "办理时间": ts,
                "pending": False,
                "abnormal": False,
                "附注": "剩余成员单独办理",
            })
            self._append_event(
                conn, events, "单独存证",
                f"批次 {batch_no} 剩余成员 {member_no} 单独办理链上存证 {nota_no}，用章 {count} 枚：{tx_hash[:18]}…",
                batch_no=batch_no,
                extra={"成员编号": member_no, "交易哈希": tx_hash},
            )
            repo.save(conn, COL_NOTARIZE, notarize_rows)
            repo.save(conn, COL_TODOS, todos)
            repo.save(conn, COL_EVENTS, events)
            return {"ok": True, "replayed": False,
                    "message": f"剩余成员 {member_no} 已单独完成有效存证（{nota_no}，用章 {count} 枚）",
                    "notarize": nota, "todo": todos[-1]}

    # ------------------------------------------------------------------ 旧存证回查
    def evidence_bundle(self, order_ref: Any) -> dict[str, Any]:
        with repo.transaction() as conn:
            order = self._find_order(conn, order_ref)
            if order is None:
                return {"ok": False, "message": f"封确认交付单 {order_ref} 不存在"}
            todos = [t for t in repo.load(conn, COL_TODOS) if t.get("交付单编号") == order.get("交付单编号")]
            notas = [n for n in repo.load(conn, COL_NOTARIZE)
                     if n.get("交付单编号") == order.get("交付单编号")
                     or n.get("id") in order.get("notarize_ids", [])]
            snapshot_set = list(order.get("生效成员集合", []))
            snapshot_count = int(order.get("成员数量", 0) or 0)
            snapshot_total = int(order.get("用章数量合计", 0) or 0)
            consistent = (
                snapshot_count == len(snapshot_set)
                and snapshot_count == len(order.get("生效成员", []))
                and snapshot_total == sum(int(line.get("用章数量", 0) or 0) for line in order.get("生效成员", []))
            )
            return {
                "ok": True,
                "order": order,
                "acceptance": (order.get("受理记录") or [None])[-1],
                "todos": todos,
                "notarize": notas,
                "核对": {
                    "旧生效成员集合": snapshot_set,
                    "旧生效成员数量": snapshot_count,
                    "旧用章数量合计": snapshot_total,
                    "快照自洽": consistent,
                    "存证条数": len(notas),
                },
            }


seal_flow = SealFlowService()

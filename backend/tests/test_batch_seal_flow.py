"""S11 验收场景：批量签章封确认持久化、回执幂等归属、交付单驱动存证、
超时/补录/受理相交后的接续说明，以及第二轮对 R2 办理时旧存证快照不变。

同时覆盖服务层与 HTTP（TestClient）两条调用通道。
"""
from __future__ import annotations

import importlib.util
import os
import sqlite3
from pathlib import Path

import pytest

from app.services import SERVICES
from app.services.seal_flow import seal_flow
from app.store import store

HTTP_AVAILABLE = importlib.util.find_spec("httpx") is not None


def _create_batch(batch_no: str, task_count: int = 2, done: str = "2") -> int:
    svc = SERVICES["batch"]
    entry, missing = svc.create_entry({
        "批次编号": batch_no,
        "任务数量": task_count,
        "完成条数": done,
        "开始时间": "2026-12-06",
        "负责人": "操作员甲",
        "附注": "S11 场景",
    })
    assert entry is not None and not missing
    return int(entry["id"])


class TestS11SealFlowScenario:
    """完整脚本：B1 选 R1、R2 → 中断重试 → 受理 → 相交 → 接续 → R2 新一轮 → 回查旧证。"""

    def test_full_intersection_and_immutable_old_evidence(self):
        # ---- 建 B1，登记 R1（已确认，用章 2）与 R2（补报，待确认，用章 5）----
        _create_batch("B1")
        r1 = seal_flow.add_member("B1", {"成员编号": "R1", "用章数量": 2, "成员名称": "R1 成员"})
        assert r1["ok"]
        assert seal_flow.confirm_member(ref="R1", batch_ref="B1")["ok"]

        r2 = seal_flow.add_member(
            "B1", {"成员编号": "R2", "用章数量": 5, "来源": "补报", "补录": True}
        )
        assert r2["ok"] and r2["entry"]["status"] == "待确认"
        assert r2["entry"]["补录标记"] is True

        # ---- 操作员选中 R1、R2 提交封确认；模拟回包中断（服务端已留档）----
        first = seal_flow.submit_confirmation(
            "B1", {"members": ["R1", "R2"], "idempotency_key": "SEAL-B1-0001",
                   "simulate_interrupt": True}
        )
        assert first["ok"] and first["interrupted"] is True
        order1 = first["order"]
        receipt1 = order1["回执编号"]
        assert order1["交付单编号"] and receipt1
        # 关键：R2 待确认，只有实际具备资格的 R1 进入生效交付。
        assert order1["提交成员"] == ["R1", "R2"]
        assert order1["生效成员集合"] == ["R1"]
        assert order1["成员数量"] == 1            # 封确认数量 == 实际成员数
        assert order1["选中数量"] == 2
        assert order1["用章数量合计"] == 2        # 只算真正封好的 R1 的用章
        assert order1["回包状态"] == "中断"

        # ---- 回包中断后凭同一幂等键重试：辨认原回执归属，不新增交付单 ----
        retry_key = seal_flow.submit_confirmation(
            "B1", {"members": ["R1", "R2"], "idempotency_key": "SEAL-B1-0001"}
        )
        assert retry_key["ok"] and retry_key["replayed"] is True
        assert retry_key["matched_by"] == "幂等键"
        assert retry_key["order"]["id"] == order1["id"]
        assert retry_key["receipt_no"] == receipt1
        assert retry_key["order"]["重投次数"] == 1

        # 凭原回执号重试，同样回到原单。
        retry_receipt = seal_flow.submit_confirmation(
            "B1", {"members": ["R1", "R2"], "receipt_no": receipt1}
        )
        assert retry_receipt["replayed"] is True
        assert retry_receipt["matched_by"] == "原回执编号"
        assert retry_receipt["order"]["id"] == order1["id"]

        # 不带任何键、重投原始勾选（等价请求指纹），仍不得产生第二张生效交付单。
        retry_fp = seal_flow.submit_confirmation(
            "B1", {"members": ["R1", "R2"]}
        )
        assert retry_fp["replayed"] is True
        assert retry_fp["matched_by"] == "请求指纹"
        assert retry_fp["order"]["id"] == order1["id"]

        orders_b1 = seal_flow.list_orders("B1")["items"]
        assert len(orders_b1) == 1, "重投原封确认不得增加第二张生效交付单"

        # ---- 链上存证凭交付单受理：只办 R1，受理结果驱动 1 条存证待办 ----
        accepted = seal_flow.accept_delivery({"delivery_no": order1["交付单编号"]})
        assert accepted["ok"]
        assert len(accepted["todos"]) == 1
        todo_r1 = accepted["todos"][0]
        assert todo_r1["成员编号"] == "R1" and todo_r1["用章数量"] == 2
        assert todo_r1["状态"] == "待存证"
        nota_r1 = accepted["notarize_items"][0]
        assert nota_r1["成员编号"] == "R1" and nota_r1["用章数量"] == 2
        assert nota_r1["交付单编号"] == order1["交付单编号"]

        # 存证侧重复受理同一交付单：不接收第二张。
        accept_again = seal_flow.accept_delivery({"receipt_no": receipt1})
        assert accept_again["replayed"] is True
        assert len(accept_again["todos"]) == 1
        notas_for_order = [
            n for n in store.rows("notarize") if n.get("交付单编号") == order1["交付单编号"]
        ]
        assert len(notas_for_order) == 1

        # ---- 相交事件：R2 补录落档 + 封确认超时 + R1 待办办理 ----
        r2_supplement = seal_flow.add_member(
            "B1", {"成员编号": "R2", "用章数量": 5, "来源": "补报", "补录": True,
                   "附注": "补报材料与第一次受理相交"}
        )
        assert r2_supplement["ok"] and r2_supplement["replayed"] is True
        c2 = seal_flow.confirm_member(ref="R2", batch_ref="B1")
        assert c2["ok"] and c2["entry"]["status"] == "已确认"

        timeout = seal_flow.mark_timeout(order1["交付单编号"], {"reason": "封确认回包等待超时"})
        assert timeout["ok"] and timeout["order"]["回包状态"] == "超时"
        # 超时不得改写生效快照。
        assert timeout["order"]["生效成员集合"] == ["R1"]
        assert timeout["order"]["成员数量"] == 1
        assert timeout["order"]["用章数量合计"] == 2

        done = seal_flow.process_todo(todo_r1["待办编号"])
        assert done["ok"] and done["todo"]["状态"] == "已存证"
        assert done["交易哈希"].startswith("0x") and len(done["交易哈希"]) == 66
        assert done["notarize"]["status"] == "已确认"

        # ---- 继续办：说明 B1 当前接续资格，以及 R2 是否在首单 ----
        cont = seal_flow.continuation("B1")
        assert cont["ok"]
        assert cont["R2是否在首单"] is False
        eligible = [v["成员编号"] for v in cont["当前接续资格"]["可接续成员"]]
        assert eligible == ["R2"], "R2 已确认且不在旧生效单，是当前唯一可接续成员"
        assert "R2不在这张生效单中" in cont["说明"]
        assert order1["交付单编号"] in cont["说明"]

        # ---- 后续为 R2 办另一轮（新封确认 + 新受理）----
        round2 = seal_flow.submit_confirmation(
            "B1", {"members": ["R2"], "idempotency_key": "SEAL-B1-R2-ROUND2"}
        )
        assert round2["ok"] and not round2["replayed"]
        order2 = round2["order"]
        assert order2["id"] != order1["id"]
        assert order2["生效成员集合"] == ["R2"]
        assert order2["成员数量"] == 1
        assert order2["用章数量合计"] == 5

        accept2 = seal_flow.accept_delivery({"order_no": order2["交付单编号"]})
        assert accept2["ok"] and len(accept2["todos"]) == 1
        assert accept2["todos"][0]["成员编号"] == "R2"
        seal_flow.process_todo(accept2["todos"][0]["待办编号"])

        # ---- 回查旧存证：旧生效成员集合与数量仍一致，且未被新一轮改写 ----
        bundle = seal_flow.evidence_bundle(order1["交付单编号"])
        check = bundle["核对"]
        assert check["旧生效成员集合"] == ["R1"]
        assert check["旧生效成员数量"] == 1
        assert check["旧用章数量合计"] == 2
        assert check["快照自洽"] is True
        assert check["存证条数"] == 1
        old_nota = bundle["notarize"][0]
        assert old_nota["成员编号"] == "R1" and old_nota["用章数量"] == 2
        assert old_nota["status"] == "已确认" and old_nota["交易哈希"] == done["交易哈希"]

        # 旧交付单快照对象本身保持不变。
        old_order = seal_flow.get_order(order1["交付单编号"])["order"]
        assert old_order["生效成员集合"] == ["R1"]
        assert old_order["成员数量"] == 1 and old_order["用章数量合计"] == 2
        assert old_order["受理状态"] == "已受理"

        # 两张生效交付单并存且各自集合正确。
        final_orders = seal_flow.list_orders("B1")["items"]
        assert {o["交付单编号"]: (o["生效成员集合"], o["成员数量"], o["用章数量合计"])
                for o in final_orders} == {
            order1["交付单编号"]: (["R1"], 1, 2),
            order2["交付单编号"]: (["R2"], 1, 5),
        }

        # ---- 持久化：另开一个 Store 读取同一 sqlite 文件，留档仍在 ----
        db_path = Path(os.environ["WORKBENCH_DB"])
        assert db_path.exists()
        fresh = store.__class__()
        persisted_orders = fresh.rows("seal_order")
        persisted_members = fresh.rows("batch_member")
        persisted_todos = fresh.rows("notarize_todo")
        assert len(persisted_orders) == 2
        assert any(m["成员编号"] == "R2" for m in persisted_members)
        assert len(persisted_todos) == 2
        with sqlite3.connect(db_path) as db:
            names = {r[0] for r in db.execute("SELECT name FROM modules")}
        assert {"batch_member", "seal_order", "notarize_todo", "seal_event"} <= names


class TestQualificationGuards:
    def test_unconfirmed_member_cannot_enter_valid_delivery(self):
        _create_batch("B-Q")
        seal_flow.add_member("B-Q", {"成员编号": "Q1", "用章数量": 1})
        seal_flow.add_member("B-Q", {"成员编号": "Q2", "用章数量": 3})
        # Q1、Q2 均待确认：封确认可以留档，但生效快照为空。
        res = seal_flow.submit_confirmation("B-Q", {"members": ["Q1", "Q2"], "idempotency_key": "K-Q-1"})
        assert res["ok"]
        assert res["order"]["生效成员集合"] == []
        assert res["order"]["成员数量"] == 0
        # 空生效单不能受理有效存证。
        accept = seal_flow.accept_delivery({"delivery_no": res["delivery_no"]})
        assert not accept["ok"] and "未确认" in accept["message"]
        # 未确认成员也不能单独办理存证。
        solo = seal_flow.individual_notarize({"批次编号": "B-Q", "成员编号": "Q2"})
        assert not solo["ok"] and "尚未确认" in solo["message"]
        # 确认 Q2 后：单独办理成功，且重复办理幂等。
        assert seal_flow.confirm_member(ref="Q2", batch_ref="B-Q")["ok"]
        solo1 = seal_flow.individual_notarize({"批次编号": "B-Q", "成员编号": "Q2", "用章数量": 3})
        assert solo1["ok"] and solo1["notarize"]["用章数量"] == 3
        solo2 = seal_flow.individual_notarize({"批次编号": "B-Q", "成员编号": "Q2"})
        assert solo2["replayed"] is True
        q_notas = [n for n in store.rows("notarize") if n.get("批次编号") == "B-Q" and n.get("成员编号") == "Q2"]
        assert len(q_notas) == 1

    def test_unknown_batch_and_member_rejected(self):
        assert not seal_flow.submit_confirmation("NO-BATCH", {"members": ["X"]})["ok"]
        _create_batch("B-U")
        res = seal_flow.submit_confirmation("B-U", {"members": ["GHOST"]})
        assert not res["ok"] and "不存在" in res["message"]


@pytest.mark.skipif(not HTTP_AVAILABLE, reason="需要 httpx 才能使用 TestClient")
class TestHttpChannel:
    def test_http_rest_and_generic_actions(self):
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app)
        health = client.get("/api/health")
        assert health.status_code == 200 and health.json()["ok"] is True

        # 通用登记 B-H。
        created = client.post("/api/batch", json={"values": {
            "批次编号": "B-H", "任务数量": 2, "完成条数": "手填2",
            "开始时间": "2026-12-06", "负责人": "HTTP操作员",
        }})
        assert created.status_code == 200 and created.json()["ok"]
        batch_id = created.json()["entry"]["id"]

        # 成员登记 + 确认（专用路由）。
        r = client.post("/api/batch/B-H/members", json={"成员编号": "H1", "用章数量": 1})
        assert r.json()["ok"]
        r = client.post("/api/batch/B-H/members", json={"成员编号": "H2", "用章数量": 4, "来源": "补报"})
        h2_id = r.json()["entry"]["id"]
        assert client.post("/api/batch/B-H/members/H1/confirm").json()["ok"]

        # 固定路径 /api/notarize/todos 不能被动态路由吞掉。
        assert client.get("/api/notarize/todos").status_code == 200

        # 首次封确认模拟回包中断 -> 504，但服务端已留档。
        interrupted = client.post("/api/batch/B-H/seal-confirm", json={
            "members": ["H1", "H2"], "idempotency_key": "K-HI-1", "simulate_interrupt": True,
        })
        assert interrupted.status_code == 504
        # 重试同键 -> 200 原回执。
        retry = client.post("/api/batch/B-H/seal-confirm", json={
            "members": ["H1", "H2"], "idempotency_key": "K-HI-1",
        }).json()
        assert retry["ok"] and retry["replayed"] is True
        assert retry["order"]["生效成员集合"] == ["H1"]
        delivery_no = retry["delivery_no"]
        receipt_no = retry["receipt_no"]

        # 受理 + 待办查询。
        acc = client.post("/api/notarize/accept-delivery", json={"delivery_no": delivery_no}).json()
        assert acc["ok"] and len(acc["todos"]) == 1
        todo_no = acc["todos"][0]["待办编号"]
        nota_id = acc["notarize_items"][0]["id"]

        todos = client.get("/api/notarize/todos", params={"交付单编号": delivery_no}).json()
        assert todos["total"] == 1

        # 办理待办（专用路由）。
        proc = client.post(f"/api/notarize/todos/{todo_no}/process", json={}).json()
        assert proc["ok"] and proc["todo"]["状态"] == "已存证"

        # 通用动作通道：batch 封确认（无新键，同指纹重投）与成员确认、存证确认。
        gen1 = client.post(f"/api/batch/{batch_id}/actions", json={
            "action": "封确认", "members": ["H1", "H2"], "idempotency_key": "K-GEN-1",
        }).json()
        assert gen1["ok"] and gen1["entry"]["交付单编号"]
        gen2 = client.post(f"/api/batch/{batch_id}/actions", json={
            "action": "封确认", "members": ["H1", "H2"], "idempotency_key": "K-GEN-1",
        }).json()
        assert gen2["ok"] and "重投" in gen2["message"]
        assert gen2["entry"]["id"] == gen1["entry"]["id"]

        # H2 经通用成员动作确认后，可走通用存证受理动作（带交付单引用）的另一条链路：
        # 先为 H2 开第二轮。
        mact = client.post(f"/api/batch_member/{h2_id}/actions", json={"action": "成员确认"})
        assert mact.json()["ok"] and mact.json()["entry"]["status"] == "已确认"

        round2 = client.post("/api/batch/B-H/seal-confirm", json={
            "members": ["H2"], "idempotency_key": "K-H2",
        }).json()
        assert round2["ok"] and round2["order"]["生效成员集合"] == ["H2"]
        acc2 = client.post("/api/notarize/accept", json={"order_no": round2["delivery_no"]}).json()
        assert acc2["ok"]
        # 通用 notarize 存证确认联动待办完成。
        nota2_id = acc2["notarize_items"][0]["id"]
        conf = client.post(f"/api/notarize/{nota2_id}/actions", json={"action": "存证确认"}).json()
        assert conf["ok"] and conf["entry"]["status"] == "已确认"

        # 接续说明与旧证回查。
        cont = client.get("/api/batch/B-H/continuation").json()
        assert cont["ok"]
        assert cont["首单"]["生效成员集合"] == ["H1"]
        assert any(e["成员编号"] == "H2" for e in cont["首单未生效成员"])
        assert "H2" in cont["说明"] and "未进入该生效单" in cont["说明"]
        evidence = client.get(f"/api/seal-orders/{delivery_no}/evidence").json()
        assert evidence["ok"]
        assert evidence["核对"]["旧生效成员集合"] == ["H1"]
        assert evidence["核对"]["旧生效成员数量"] == 1
        # 交付单详情与列表接口。
        assert client.get(f"/api/seal-orders/{receipt_no}").json()["ok"]
        assert client.get("/api/seal-orders").json()["total"] >= 2
        # 通用模块列表能查到新集合。
        assert client.get("/api/batch_member?size=50").json()["total"] >= 2
        assert client.get("/api/seal_order?size=50").json()["total"] >= 2
        assert client.get("/api/notarize_todo?size=50").json()["total"] >= 2
        # notarize 列表可按交付单编号过滤。
        filtered = client.get("/api/notarize", params={"交付单编号": delivery_no}).json()
        assert filtered["total"] == 1 and filtered["items"][0]["成员编号"] == "H1"

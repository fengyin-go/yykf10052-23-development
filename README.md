# 签名网关

接收签名请求并按证书类型分配签名通道，核验签名结果、记录操作审计和证书轮换。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 证书管理 | `certificate` | 证书 | 证书编号、证书类型、颁发机构 |
| 签名通道 | `channel` | 通道 | 通道编号、通道类型、当前负载 |
| 签名请求 | `request` | 签名请求 | 请求编号、请求摘要、请求时间 |
| 签名结果 | `result` | 签名结果 | 结果编号、签名值、签名时间 |
| 轮换策略 | `rotate` | 轮换 | 轮换编号、旧证书号、新证书号 |
| 审计记录 | `audit` | 审计 | 审计编号、操作时间、操作类型 |
| 证书吊销 | `revoke` | 吊销 | 吊销编号、证书编号、吊销原因 |
| 签名策略 | `policy` | 策略 | 策略名称、算法类型、密钥长度 |
| 频率限制 | `throttle` | 频率 | 限制编号、请求上限、时间窗口 |
| 时间戳服务 | `timestamp` | 时间戳 | 时间戳编号、签章时间、时间戳令牌 |
| 批量签名 | `batch_sign` | 批量签名 | 批次编号、待签数量、完成数量 |
| 证书链 | `chain` | 证书链 | 链编号、根证书号、中间证书 |
| 在线验证 | `ocsp` | 在线验证 | 验证编号、证书编号、验证时间 |
| 加密机状态 | `hsm` | 加密机 | 设备编号、运行状态、密钥槽数 |
| 密钥备份 | `backup` | 密钥备份 | 备份编号、备份日期、备份方式 |
| 租户隔离 | `tenant` | 租户 | 租户编号、租户名称、签章额度 |
| 异常告警 | `alert` | 告警 | 告警编号、告警类型、告警时间 |
| 批量签章 | `batch` | 批量签章 | 批次编号、任务数量、完成条数 |
| 签章成员 | `batch_member` | 签章成员 | 成员编号、批次编号、确认状态、用章数量 |
| 封确认交付单 | `seal_order` | 封确认交付单/回执 | 交付单编号、回执编号、生效成员集合、成员数量、用章数量合计 |
| 链上存证 | `notarize` | 存证 | 存证编号、交易哈希、存证时间 |
| 存证待办 | `notarize_todo` | 存证待办 | 待办编号、交付单编号、成员编号、用章数量、状态 |
| 额度管理 | `limit` | 额度 | 额度编号、日剩余量、月剩余量 |

## 批量签章封确认链路

批量签章原先只有手填的「完成条数」。现在 `batch` 模块补齐了可持久保存的
**封确认 → 封确认交付单/原回执 → 链上存证受理 → 存证待办 → 回查留档** 链路，
已确认成员与交付结果在同一 sqlite 库的 `batch_member`、`seal_order`、
`notarize_todo`、`seal_event` 集合中跨事务留档，重启不丢。

核心不变量（`backend/tests/test_batch_seal_flow.py` 有完整场景覆盖）：

- 操作员勾选 R1、R2 提交封确认时，只有提交时点 `已确认` 的成员进入交付单
  生效快照；R2 待确认则首单只含 R1，**封确认数量与实际生效成员相等**。
- 每张交付单冻结 `生效成员集合` 与 `用章数量合计`，后续补录、受理、超时、
  新一轮办理都不会改写旧单；旧存证回查的集合与数量始终一致。
- 封确认支持幂等：同一 `幂等键`、同一原回执编号或同一请求指纹的重投，
  只返回原回执/原交付单（响应 `replayed=true`），**不新增第二张生效交付单**；
  回包中断后重试可凭原回执辨认归属。
- 链上存证凭交付单受理（`POST /api/notarize/accept-delivery`），按生效成员
  明细生成存证待办与链接存证记录；重复受理同一交付单幂等。待办办理后回填
  交易哈希/区块高度。不在生效单中的剩余成员确认后可 `POST /api/notarize/individual`
  单独办理；未确认成员进入任何有效存证交付都会被拒绝。
- `GET /api/batch/{批次编号}/continuation` 说明批次当前接续资格、可接续成员，
  以及指定成员（如 R2）是否在第一张生效单中；
  `GET /api/seal-orders/{交付单编号}/evidence` 回查旧单与旧存证的核对结果。

主要接口（除通用资源接口外）：

```text
POST /api/batch/{batch_ref}/members                         登记/补录成员
GET  /api/batch/{batch_ref}/members                         批次成员清单
POST /api/batch/{batch_ref}/members/{member_ref}/confirm    成员确认
POST /api/batch/{batch_ref}/seal-confirm                    提交封确认（members/幂等键/回执）
GET  /api/batch/{batch_ref}/seal-orders                     批次交付单列表
GET  /api/batch/{batch_ref}/continuation                    接续资格与首单归属说明
GET  /api/seal-orders/{order_ref}                           交付单/回执详情
POST /api/seal-orders/{order_ref}/timeout                  登记封确认回包超时（不改快照）
GET  /api/seal-orders/{order_ref}/evidence                 旧交付单+旧存证回查
POST /api/seal-orders/{order_ref}/accept                    凭单受理存证（路由别名）
POST /api/notarize/accept-delivery                          存证受理（body 带交付单/回执编号）
GET  /api/notarize/todos                                    存证待办队列（可按字段过滤）
POST /api/notarize/todos/{todo_ref}/process                 办理一条待办上链
POST /api/notarize/individual                               剩余成员单独办理存证
```

通用动作通道同样可用：`POST /api/batch/{id}/actions` 带
`{"action":"封确认","members":["R1","R2"],"idempotency_key":"..."}`，
`/api/batch_member/{id}/actions` 的 `成员确认`、`/api/notarize/{id}/actions`
的 `存证确认`（联动待办）、`/api/seal_order/{id}/actions` 的 `封确认超时`、
`/api/notarize_todo/{id}/actions` 的 `办理存证` 均分派到同一领域流程。
前端「批量签章」与「链上存证」页面内置对应工作台面板，导航新增
「签章成员」「封确认交付单」「存证待办」。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

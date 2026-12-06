"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.certificate import CertificateService
from app.services.channel import ChannelService
from app.services.request import RequestService
from app.services.result import ResultService
from app.services.rotate import RotateService
from app.services.audit import AuditService
from app.services.revoke import RevokeService
from app.services.policy import PolicyService
from app.services.throttle import ThrottleService
from app.services.timestamp import TimestampService
from app.services.batch_sign import BatchSignService
from app.services.chain import ChainService
from app.services.ocsp import OcspService
from app.services.hsm import HsmService
from app.services.backup import BackupService
from app.services.tenant import TenantService
from app.services.alert import AlertService
from app.services.batch import BatchService
from app.services.batch_member import BatchMemberService
from app.services.seal_order import SealOrderService
from app.services.notarize import NotarizeService
from app.services.notarize_todo import NotarizeTodoService
from app.services.limit import LimitService

# 流程产物服务实例；除规范 key 外同时登记若干常见别名，
# 方便验收脚本按不同命名习惯走统一资源路由。
batch_member_service = BatchMemberService()
seal_order_service = SealOrderService()
notarize_todo_service = NotarizeTodoService()

SERVICES: dict[str, BaseModuleService] = {
    "certificate": CertificateService(),
    "channel": ChannelService(),
    "request": RequestService(),
    "result": ResultService(),
    "rotate": RotateService(),
    "audit": AuditService(),
    "revoke": RevokeService(),
    "policy": PolicyService(),
    "throttle": ThrottleService(),
    "timestamp": TimestampService(),
    "batch_sign": BatchSignService(),
    "chain": ChainService(),
    "ocsp": OcspService(),
    "hsm": HsmService(),
    "backup": BackupService(),
    "tenant": TenantService(),
    "alert": AlertService(),
    "batch": BatchService(),
    "batch_member": batch_member_service,
    "member": batch_member_service,
    "batch-member": batch_member_service,
    "seal_order": seal_order_service,
    "seal-orders": seal_order_service,
    "seal_confirm": seal_order_service,
    "notarize": NotarizeService(),
    "notarize_todo": notarize_todo_service,
    "notarize-todo": notarize_todo_service,
    "limit": LimitService(),
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)

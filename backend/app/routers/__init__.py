"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import resource, seal_flow

# 封确认流程的固定路径（/api/notarize/todos 等）必须先于
# 通用动态路由 /api/{module}/{entry_id} 注册，否则会被整数路径参数拦截。
ROUTERS = [seal_flow, resource]

"""业务路由汇总：证据协议路由先注册，避免固定路径被通用资源 catch-all 匹配。"""
from __future__ import annotations

from app.routers import evidence, resource

# 顺序即匹配顺序：evidence 中的 /api/migration/...、/api/evidence/...
# 等两段以上固定路径必须先于 resource 的 /api/{module}/{entry_id} 注册。
ROUTERS = [evidence, resource]

"""动态资源管理子系统（零 OK-script 依赖，与固定路线彻底解耦）。"""
from core.contracts import ResourceNode, ResourceStatus
from core.resource.manager import ResourceManager

__all__ = ['ResourceStatus', 'ResourceNode', 'ResourceManager']

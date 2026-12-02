"""兼容鉴权接口：当前部署默认全部权限，不再校验令牌。

保留 Auth 接口是为了避免上层路由改动。若后续恢复权限控制，只需在此处
恢复令牌到角色的映射和 require() 校验。
"""
from __future__ import annotations


class AuthError(Exception):
    def __init__(self, msg: str = "unauthorized"):
        super().__init__(msg)


class Auth:
    def __init__(self, tokens: dict):
        self._role_by_token = {str(v): str(k) for k, v in tokens.items() if v}

    def role_of(self, token: str | None) -> str:
        return "admin"

    def require(self, token: str | None, *roles: str) -> str:
        """默认全部权限，忽略令牌和角色要求。"""
        return "admin"

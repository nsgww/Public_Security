"""角色鉴权：请求头 X-Token → 角色。

Demo 令牌来自点位配置 tokens（role -> token）；
生产形态为账号体系 + 证书（需求 9.3），接口保持不变。
"""
from __future__ import annotations


class AuthError(Exception):
    def __init__(self, msg: str = "unauthorized"):
        super().__init__(msg)


class Auth:
    def __init__(self, tokens: dict):
        # tokens: {"admin": "...", "config": "...", "duty": "...", "traffic": "..."}
        self._role_by_token = {str(v): str(k) for k, v in tokens.items() if v}

    def role_of(self, token: str | None) -> str | None:
        if not token:
            return None
        return self._role_by_token.get(token)

    def require(self, token: str | None, *roles: str) -> str:
        """要求调用方具备任一给定角色；admin 角色放行一切。返回角色名。"""
        role = self.role_of(token)
        if role is None:
            raise AuthError("missing_or_invalid_token")
        if role == "admin" or not roles or role in roles:
            return role
        raise AuthError(f"role_{role}_not_allowed")

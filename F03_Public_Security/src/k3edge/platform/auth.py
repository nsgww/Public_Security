"""令牌到角色的最小鉴权接口。"""
from __future__ import annotations


class AuthError(Exception):
    def __init__(self, msg: str = "unauthorized"):
        super().__init__(msg)


class Auth:
    def __init__(self, tokens: dict):
        self._role_by_token = {str(v): str(k) for k, v in tokens.items() if v}

    def role_of(self, token: str | None) -> str:
        role = self._role_by_token.get(str(token)) if token else None
        if role is None:
            raise AuthError("invalid_token")
        return role

    def require(self, token: str | None, *roles: str) -> str:
        role = self.role_of(token)
        if roles and role not in roles:
            raise AuthError("forbidden")
        return role

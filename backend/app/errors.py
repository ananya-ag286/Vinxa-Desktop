from __future__ import annotations


class ApiError(Exception):
    """Safe, user-presentable error. Never put transcript content or secrets in `message`."""

    def __init__(self, status: int, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable

    def detail(self) -> dict:
        return {"code": self.code, "message": self.message, "retryable": self.retryable, "request_id": None}


def invalid_state(message: str = "That action is not available in the current recording state.") -> ApiError:
    return ApiError(409, "INVALID_STATE", message)


def not_found() -> ApiError:
    return ApiError(404, "SESSION_NOT_FOUND", "Session not found.")

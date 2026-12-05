"""RFC 7807 problem+json errors in TBC's shape (§6.10)."""
from __future__ import annotations

from fastapi.responses import JSONResponse

_TITLES = {400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 409: "Conflict", 500: "Internal Server Error"}


class TpayError(Exception):
    def __init__(self, status: int, method: str, detail: str, nnn: int = 1, *, title: str | None = None,
                 result_code: str | None = None):
        super().__init__(detail)
        self.status = status
        self.method = method
        self.detail = detail
        self.nnn = nnn
        self.title = title or _TITLES.get(status, "Error")
        self.result_code = result_code

    def to_response(self) -> JSONResponse:
        body = {
            "type": f"https://developers.tbcbank.ge/docs/error-type-{self.status}",
            "title": self.title,
            "status": self.status,
            "detail": self.detail,
            "systemCode": f"{self.method}.{self.status}.{self.nnn:03d}",
        }
        if self.status == 400 and self.result_code:
            body["resultCode"] = self.result_code
        return JSONResponse(body, status_code=self.status, media_type="application/problem+json")

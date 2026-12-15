"""统一 API 响应信封定义。"""

from pydantic import BaseModel, Field

from alphalynx_shared.exceptions import ErrorCode


class ApiResponse[T](BaseModel):
    """平台标准 HTTP JSON 响应结构：{code, message, data}。"""

    code: int = Field(default=ErrorCode.OK, description="业务状态码，0 表示成功")
    message: str = Field(default="ok", description="状态描述信息")
    data: T | None = Field(default=None, description="响应载荷")


def success_response[T](data: T | None = None, *, message: str = "ok") -> ApiResponse[T]:
    """构造成功响应信封。"""
    return ApiResponse(code=ErrorCode.OK, message=message, data=data)


def error_response[T](
    *,
    code: int,
    message: str,
    data: T | None = None,
) -> ApiResponse[T]:
    """构造失败响应信封。"""
    return ApiResponse(code=code, message=message, data=data)

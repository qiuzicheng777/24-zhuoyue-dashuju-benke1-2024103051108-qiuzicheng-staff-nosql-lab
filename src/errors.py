"""业务异常类型，供服务层抛出、API 层转 HTTP 状态码。"""


class ValidationError(ValueError):
    """字段白名单 / 格式校验失败 → 400。"""


class NotFoundError(Exception):
    """资源不存在 → 404。"""


class ConflictError(Exception):
    """乐观锁版本冲突（并发修改相互覆盖）→ 409。"""

    def __init__(self, message, current_version=None):
        super().__init__(message)
        self.current_version = current_version

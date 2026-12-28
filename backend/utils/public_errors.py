"""例外原文只進 stderr 日誌；明確的業務驗證錯誤才可公開。"""
import logging

logger = logging.getLogger(__name__)
INTERNAL_MESSAGE = '系統暫時無法完成操作，請稍後再試或聯絡系統管理員。'


class UserFacingError(ValueError):
    """只用於程式刻意撰寫、可公開的欄位驗證與業務說明。"""


def public_error(error: Exception, *, code: str = 'INTERNAL_ERROR') -> dict:
    if isinstance(error, UserFacingError):
        return {'errorType': 'business', 'errorCode': 'VALIDATION_ERROR', 'error': str(error)}
    logger.error('Operation failed', exc_info=(type(error), error, error.__traceback__))
    return {'errorType': 'public', 'errorCode': code, 'error': INTERNAL_MESSAGE}


def public_reason(error: Exception) -> str:
    payload = public_error(error)
    return f"[{payload['errorCode']}] {payload['error']}"

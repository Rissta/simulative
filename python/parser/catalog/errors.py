class SourceError(RuntimeError):
    def __init__(self, message: str, http_status: int | None = None, *, retry_after: str | None = None):
        super().__init__(message)
        self.http_status = http_status
        self.retry_after = retry_after


class TemporarySourceError(SourceError):
    """Local retries are exhausted, but a new collector can resume later."""


class CardDetailsError(SourceError):
    """Некорректные данные отдельной карточки после успешного открытия страницы."""


class StorefrontPause(SourceError):
    """The storefront redirected a public request to a temporary access check."""

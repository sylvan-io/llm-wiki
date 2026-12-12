"""Platform adapter protocol shared by future crawlers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from ..models import AccountRef, ArticleRef


@dataclass
class ArticlePayload:
    article: ArticleRef
    content_html: str
    cover_url: str = ""
    warnings: list[str] = field(default_factory=list)


class PlatformAdapter(Protocol):
    def resolve_account(self, url: str, *, name_hint: str = "") -> AccountRef:
        ...

    def list_articles(self, account: AccountRef, *, limit: int) -> list[ArticleRef]:
        ...

    def fetch_article(self, account: AccountRef, article: ArticleRef) -> ArticlePayload:
        ...

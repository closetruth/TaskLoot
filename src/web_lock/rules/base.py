from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SiteRule:
    id: str
    name: str
    home_url: str
    allowed_hosts: tuple[str, ...]
    inject_js: str

    def matches(self, url: str) -> bool:
        u = (url or "").lower()
        return any(h in u for h in self.allowed_hosts)

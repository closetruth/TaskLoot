from __future__ import annotations

from .base import SiteRule

DOUYIN_RULE = SiteRule(
    id="douyin",
    name="抖音网页版",
    home_url="https://www.douyin.com/",
    allowed_hosts=("www.douyin.com",),
    inject_js="douyin_inject.js",
)

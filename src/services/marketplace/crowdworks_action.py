"""CrowdWorks の応募条件の値。"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt, model_validator


CURRENCY = "JPY"


class CrowdWorksPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    search_urls: list[str] = Field(min_length=1, max_length=20)
    scan_interval_minutes: StrictInt = Field(default=180, ge=30, le=1440)
    max_pages_per_scan: StrictInt = Field(default=3, ge=1, le=20)
    min_expected_profit: StrictFloat = Field(default=0.0, ge=0.0, le=1000000000.0)
    min_profit_per_hour: StrictFloat = Field(default=0.0, ge=0.0, le=1000000000.0)

    @model_validator(mode="after")
    def validate_urls(self):
        from urllib.parse import urlsplit

        normalized: list[str] = []
        for raw in self.search_urls:
            if not isinstance(raw, str):
                raise ValueError("search URL must be a string")
            value = raw.strip()
            parsed = urlsplit(value)
            host = (parsed.hostname or "").casefold()
            if parsed.scheme not in {"http", "https"} or host not in {"crowdworks.jp", "www.crowdworks.jp"}:
                raise ValueError("search URL must be a CrowdWorks URL")
            if value not in normalized:
                normalized.append(value)
        self.search_urls = normalized
        return self


def normalize_policy(value):
    return CrowdWorksPolicy.model_validate(value).model_dump()


__all__ = ["CURRENCY", "CrowdWorksPolicy", "normalize_policy"]

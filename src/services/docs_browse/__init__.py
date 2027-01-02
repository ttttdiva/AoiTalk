"""Read-only, authorized navigation of a Docs library."""

from .service import DocsBrowseError, browse, revisions

__all__ = ["DocsBrowseError", "browse", "revisions"]

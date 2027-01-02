"""Remove active, hidden, advertising and tracking content before extraction.

The result is still untrusted external data; this pass only reduces the
surface for hidden prompt injection and noise.  It runs on every backend's
input HTML so no backend's own cleaning is relied on alone.
"""
import re
from urllib.parse import urljoin, urlsplit
from bs4 import BeautifulSoup, Comment, NavigableString

SANITIZER_VERSION = "4"
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_DROP_TAGS = {"script", "style", "noscript", "template", "iframe", "object", "embed",
              "frame", "frameset", "applet", "canvas", "dialog"}
_HIDDEN_STYLE = re.compile(
    r"(?:^|;)(?:display:none|visibility:hidden|visibility:collapse|content-visibility:hidden"
    r"|opacity:0(?:\.0+)?(?:[;!]|$)|font-size:0(?:[a-z%]*)(?:[;!]|$)"
    r"|(?:width|height|max-width|max-height):0(?:px|em|rem|%)?(?:[;!]|$)"
    r"|clip:rect\(0(?:px)?,?0(?:px)?,?0(?:px)?,?0(?:px)?\)"
    r"|clip-path:inset\(50%\)"
    r"|(?:left|top|text-indent):-\d{3,}(?:px|em|rem)?)"
)
_AD_MARKER = re.compile(
    r"(?:^|[\s_-])(ad|ads|adsense|adslot|adunit|advert|adverts|advertisement|advertising"
    r"|sponsored|promoted|tracker|tracking-pixel|beacon|doubleclick|taboola|outbrain)"
    r"(?:$|[\s_-])")
_AD_ATTRS = ("data-ad", "data-ad-slot", "data-ad-client", "data-adunit", "data-google-query-id")
_TRACKER_HOSTS = re.compile(
    r"(?:doubleclick\.net|googlesyndication\.com|google-analytics\.com|googletagmanager\.com"
    r"|facebook\.com/tr|scorecardresearch\.com|taboola\.com|outbrain\.com|adservice\.)")


def _is_tracking_pixel(node) -> bool:
    if node.name != "img":
        return False
    width = str(node.attrs.get("width", "")).strip().rstrip("px")
    height = str(node.attrs.get("height", "")).strip().rstrip("px")
    if width in {"0", "1"} and height in {"0", "1"}:
        return True
    return bool(_TRACKER_HOSTS.search(str(node.attrs.get("src", ""))))


def sanitize(html: str, base_url: str = "") -> str:
    soup = BeautifulSoup(html or "", "html.parser")
    for comment in soup.find_all(string=lambda x: isinstance(x, Comment)):
        comment.extract()
    for node in list(soup.find_all(True)):
        if node.parent is None or node.attrs is None:
            continue
        attrs = node.attrs
        style = re.sub(r"\s+", "", str(attrs.get("style", "")).lower())
        markers = " ".join([str(attrs.get("id", "")), " ".join(attrs.get("class", []) or [])]).lower()
        if (node.name in _DROP_TAGS
            or "hidden" in attrs or str(attrs.get("aria-hidden", "")).strip().lower() == "true"
            or (node.name == "input" and str(attrs.get("type", "")).strip().lower() == "hidden")
            or _HIDDEN_STYLE.search(style)
            or _AD_MARKER.search(markers)
            or any(key in attrs for key in _AD_ATTRS)
            or _is_tracking_pixel(node)):
            node.decompose()
            continue
        for key in list(attrs):
            if key.lower().startswith("on") or key.lower() in {"srcdoc", "style"}:
                del attrs[key]
            elif key.lower() in {"href", "src", "action", "formaction", "poster", "xlink:href"}:
                value = _INVISIBLE.sub("", str(attrs[key])).strip()
                resolved = urljoin(base_url, value)
                if urlsplit(resolved).scheme.lower() not in {"http", "https"}:
                    del attrs[key]
    for string in soup.find_all(string=True):
        # Only plain text nodes: a Doctype/CData/declaration must keep its type
        # (rewriting it as text would inject e.g. "html" into the page body).
        if type(string) is NavigableString:
            cleaned = _INVISIBLE.sub("", str(string))
            if cleaned != str(string):
                string.replace_with(cleaned)
    return str(soup)

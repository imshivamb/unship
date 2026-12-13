"""Tag suggestions for newly saved items."""

from urllib.parse import urlsplit

KEYWORD_TAGS = {
    "python": "python",
    "postgres": "databases",
    "sqlite": "databases",
    "kubernetes": "infra",
    "docker": "infra",
    "llm": "ai",
    "security": "security",
}


# unship: keep (auto-tagging on save, planned in issue #14)
def suggest_tags(title: str, url: str) -> list[str]:
    """Suggest tags for an item from keywords in its title and the site it comes from."""
    text = title.lower()
    tags = {tag for word, tag in KEYWORD_TAGS.items() if word in text}
    host = urlsplit(url).netloc.lower().removeprefix("www.")
    if host.endswith("github.com"):
        tags.add("code")
    return sorted(tags)

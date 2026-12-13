"""Weekly reading digest."""

from collections.abc import Sequence

import markdown


def digest_markdown(user_name: str, items: Sequence[dict]) -> str:
    """Markdown body of the digest: a greeting and a list of unread links."""
    lines = [f"# Your reading digest, {user_name}", ""]
    if not items:
        lines.append("Nothing waiting. Enjoy the quiet week.")
    for item in items:
        lines.append(f"- [{item['title']}]({item['url']}) ({item['read_minutes']} min)")
    return "\n".join(lines)


def render_digest_html(user_name: str, items: Sequence[dict]) -> str:
    """The digest as HTML, ready for an email body."""
    return markdown.markdown(digest_markdown(user_name, items))

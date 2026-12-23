"""RSS 2.0 feeds of the daily picks and the weekly reports (used by build_site.py)."""
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime
from html import escape

ATOM = "http://www.w3.org/2005/Atom"
ET.register_namespace("atom", ATOM)


def clean(text):
    """Without the control characters that XML does not allow."""
    return re.sub("[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", text)


def rfc822(moment):
    """"2026-12-23T11:36:06Z" (or with an offset, or a plain date) as RSS wants it."""
    d = datetime.fromisoformat(moment.replace("Z", "+00:00"))
    return format_datetime(d.replace(tzinfo=d.tzinfo or timezone.utc).astimezone(timezone.utc), usegmt=True)


def paragraphs(*html):
    return "".join(f"<p>{h}</p>" for h in html if h)


def rss(url, home, title, description, items, updated):
    """items: dicts with title, link, date and html."""
    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")

    def add(parent, tag, text, **attributes):
        ET.SubElement(parent, tag, attributes).text = clean(text)
    add(channel, "title", title)
    add(channel, "link", home)
    add(channel, "description", description)
    add(channel, "language", "en")
    if updated:
        add(channel, "lastBuildDate", rfc822(updated))
    ET.SubElement(channel, f"{{{ATOM}}}link", href=url, rel="self", type="application/rss+xml")
    for item in items:
        x = ET.SubElement(channel, "item")
        add(x, "title", item["title"])
        add(x, "link", item["link"])
        add(x, "guid", item["link"], isPermaLink="true")
        add(x, "pubDate", rfc822(item["date"]))
        add(x, "description", item["html"])
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def paper_item(p, link, original):
    return {"title": p["title"], "link": link, "date": p.get("scored_at") or p["first_seen"],
            "html": paragraphs(escape(p.get("summary_en", "")), escape(p.get("summary_zh", "")),
                               f'<a href="{escape(original)}">Original paper</a> · '
                               'Summary written by AI; check the original paper.')}

import json
import os
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

MACRO_KEYWORDS = (
    "fed", "ecb", "bce", "rate", "rates", "taux", "inflation", "cpi", "pce",
    "payroll", "gdp", "pib", "oil", "petrole", "opec", "war", "guerre",
    "geopolit", "tariff", "tarif", "douane", "sanction", "central bank",
    "banque centrale", "treasury", "yield"
)

MACRO_FEEDS = [
    ("Macro / Marchés", "https://feeds.finance.yahoo.com/rss/2.0/headline?s=^GSPC,^FCHI,CL=F,GC=F&region=US&lang=en-US"),
    ("Monde / Économie", "https://feeds.bbci.co.uk/news/business/rss.xml"),
]


def fetch_rss(url: str) -> list[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        xml_data = resp.read()
    root = ET.fromstring(xml_data)
    items = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_date = (item.findtext("pubDate") or "").strip()
        if title:
            items.append({"titre": title, "lien": link, "date": pub_date})
    return items


def post_ntfy(server: str, topic: str, title: str, message: str, tags: str, priority: str = "default", click: str = "") -> None:
    url = f"{server.rstrip('/')}/{urllib.parse.quote(topic)}"
    headers = {
        "Title": title.encode("ascii", "ignore").decode("ascii") or "Alerte Bourse",
        "Priority": priority,
        "Tags": tags,
        "Content-Type": "text/plain; charset=utf-8",
    }
    if click.startswith("https://"):
        headers["Click"] = click
    req = urllib.request.Request(url, data=message.encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=15):
        pass


def main() -> None:
    wl_path = "watchlist.json"
    if not os.path.exists(wl_path):
        return
    with open(wl_path, "r", encoding="utf-8") as f:
        wl = json.load(f)

    topic = os.environ.get("NTFY_TOPIC") or wl.get("ntfy_topic", "")
    server = os.environ.get("NTFY_SERVER") or wl.get("ntfy_server", "https://ntfy.sh")
    if not topic:
        return

    seen_path = "data/ntfy_seen.json"
    seen = set(json.load(open(seen_path, "r", encoding="utf-8"))) if os.path.exists(seen_path) else set()

    stock_lines = []
    stock_click = ""
    for item in wl.get("valeurs", []):
        sym = (item.get("symbole") or "").strip()
        nom = (item.get("nom") or sym).strip()
        if not sym or sym.startswith("^") or sym.endswith("=X") or sym.endswith("=F"):
            continue
        url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={urllib.parse.quote(sym)}&region=US&lang=en-US"
        try:
            for art in fetch_rss(url)[:2]:
                key = f"stock:{sym}:{art['titre']}"
                if key not in seen:
                    seen.add(key)
                    stock_lines.append(f"• [{sym} / {nom}] {art['titre']}")
                    if not stock_click and art.get("lien"):
                        stock_click = art["lien"]
        except Exception:
            continue

    macro_lines = []
    macro_click = ""
    for label, feed_url in MACRO_FEEDS:
        try:
            for art in fetch_rss(feed_url)[:6]:
                low = art["titre"].lower()
                if any(k in low for k in MACRO_KEYWORDS):
                    key = f"macro:{art['titre']}"
                    if key not in seen:
                        seen.add(key)
                        macro_lines.append(f"• [{label}] {art['titre']}")
                        if not macro_click and art.get("lien"):
                            macro_click = art["lien"]
        except Exception:
            continue

    if stock_lines:
        post_ntfy(server, topic, "News Portfolio & Watchlist", "\n".join(stock_lines[:6]), "chart_with_upwards_trend,briefcase", "default", stock_click)

    if macro_lines:
        post_ntfy(server, topic, "Infos Macro & Geopolitique", "\n".join(macro_lines[:6]), "globe_with_meridians,warning", "high", macro_click)

    os.makedirs(os.path.dirname(seen_path), exist_ok=True)
    with open(seen_path, "w", encoding="utf-8") as f:
        json.dump(list(seen)[-400:], f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()

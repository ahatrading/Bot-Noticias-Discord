import feedparser
import requests
import json
import os
import re
import sys
import time
import html
from html.parser import HTMLParser
from datetime import datetime
from zoneinfo import ZoneInfo

WEBHOOK_URL = os.environ["DISCORD_WEBHOOK_URL"]
POSTED_FILE = "posted_links.json"
FUSO_BR = ZoneInfo("America/Sao_Paulo")
MAX_POR_FEED = 3    # notícias mais recentes verificadas por fonte a cada execução
MAX_LINKS = 1000    # tamanho máximo do histórico em posted_links.json

RSS_FEEDS = {
    "InfoMoney": "https://www.infomoney.com.br/feed/",
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Valor Econômico": "https://pox.globo.com/rss/valor/",
    "BeInCrypto": "https://br.beincrypto.com/feed/"
}

# Cores por fonte
CORES = {
    "InfoMoney": 0x2ecc71,       # verde
    "CoinDesk": 0xf39c12,        # laranja
    "Valor Econômico": 0xe74c3c, # vermelho
    "BeInCrypto": 0x9b59b6,      # roxo
}

class _TagStripper(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def get_text(self):
        return " ".join(self.parts).strip()

def strip_html(raw: str) -> str:
    """Remove todas as tags HTML, decodifica entidades e limpa boilerplate."""
    raw = html.unescape(raw or "")
    parser = _TagStripper()
    parser.feed(raw)
    text = parser.get_text()
    # Colapsa espaços múltiplos
    text = re.sub(r"\s+", " ", text).strip()
    # Remove boilerplate PT: "O artigo X apareceu primeiro em Y."
    text = re.sub(r"\s*O artigo .+? apareceu primeiro em .+?\.", "", text, flags=re.DOTALL).strip()
    # Remove boilerplate EN: "The post X appeared first on Y."
    text = re.sub(r"\s*The post .+? appeared first on .+?\.", "", text, flags=re.DOTALL).strip()
    # Remove boilerplate BeInCrypto PT: "X foi visto pela primeira vez em Y."
    text = re.sub(r"\s*\S.+? foi visto pela primeira vez em .+?\.", "", text, flags=re.DOTALL).strip()
    return text

def extract_image(entry) -> str | None:
    """Tenta extrair URL de imagem de diferentes campos do RSS."""
    # 1. media:thumbnail (YouTube, BeInCrypto, etc.)
    if hasattr(entry, "media_thumbnail") and entry.media_thumbnail:
        url = entry.media_thumbnail[0].get("url", "")
        if url:
            return html.unescape(url)

    # 2. media:content com tipo imagem
    if hasattr(entry, "media_content") and entry.media_content:
        for m in entry.media_content:
            if m.get("type", "").startswith("image"):
                url = m.get("url", "")
                if url:
                    return html.unescape(url)

    # 3. Enclosure (podcasts/feeds antigos)
    for link in getattr(entry, "links", []):
        if link.get("type", "").startswith("image"):
            return html.unescape(link.get("href", ""))

    # 4. Extrai src da primeira <img> no summary (InfoMoney, Valor, etc.)
    summary_raw = getattr(entry, "summary", "") or ""
    match = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', summary_raw, re.IGNORECASE)
    if match:
        url = html.unescape(match.group(1))
        # Ignora imagens de rastreamento (< 5px)
        if "1x1" not in url and "pixel" not in url.lower():
            return url

    return None

def enviar(payload) -> requests.Response:
    """Envia ao webhook respeitando o limite de envios do Discord (429)."""
    for _ in range(3):
        r = requests.post(WEBHOOK_URL, json=payload, timeout=20)
        if r.status_code != 429:
            return r
        espera = float(r.json().get("retry_after", 2))
        time.sleep(min(espera, 30))
    return r

# Carrega links já postados (persiste entre execuções via git).
# Lista em ordem de postagem (mais antigos primeiro) para o arquivo não ser
# reescrito inteiro a cada execução e para podermos descartar os mais antigos.
if os.path.exists(POSTED_FILE):
    with open(POSTED_FILE, "r") as f:
        postados_lista = list(dict.fromkeys(json.load(f)))
else:
    postados_lista = []
postados = set(postados_lista)
links_nos_feeds = set()  # tudo que os feeds mostram agora (nunca é descartado)

novos_count = 0
erros_envio = 0
feeds_vazios = []

for nome, url in RSS_FEEDS.items():
    feed = feedparser.parse(url)
    if not feed.entries:
        status = getattr(feed, "status", "?")
        print(f"⚠️ [{nome}] feed vazio ou inacessível (HTTP {status}): {url}")
        feeds_vazios.append(nome)
        continue

    links_nos_feeds.update(e.get("link", "") for e in feed.entries)

    for entry in feed.entries[:MAX_POR_FEED]:
        link = entry.get("link", "")
        if not link or link in postados:
            continue

        titulo = (entry.get("title") or "Sem título")[:256]
        descricao_raw = entry.get("summary") or entry.get("content", [{}])[0].get("value", "")
        descricao = strip_html(descricao_raw)[:300]
        if descricao:
            descricao += "..."

        image_url = extract_image(entry)

        embed = {
            "title": titulo,
            "url": link,
            "description": descricao or None,
            "color": CORES.get(nome, 0x3498db),
            "author": {"name": nome},
            "footer": {"text": f"🕒 {datetime.now(FUSO_BR).strftime('%d/%m/%Y %H:%M')} BRT"},
        }

        if image_url:
            embed["image"] = {"url": image_url}

        payload = {"embeds": [embed]}
        try:
            r = enviar(payload)
            status_code = r.status_code
        except requests.RequestException as e:
            status_code = f"exceção {e}"

        if status_code in (200, 204):
            print(f"✅ [{nome}] {titulo[:60]}")
            postados.add(link)
            postados_lista.append(link)
            novos_count += 1
        else:
            print(f"❌ [{nome}] erro {status_code}: {titulo[:60]}")
            erros_envio += 1

if novos_count == 0:
    print("Nenhuma notícia nova encontrada.")
else:
    print(f"\n✅ {novos_count} notícias postadas.")

# Mantém só os MAX_LINKS mais recentes, preservando qualquer link que ainda
# apareça nos feeds (assim nada já postado volta a ser postado).
if len(postados_lista) > MAX_LINKS:
    excesso = len(postados_lista) - MAX_LINKS
    antigos, recentes = postados_lista[:excesso], postados_lista[excesso:]
    postados_lista = [l for l in antigos if l in links_nos_feeds] + recentes

# Salva links atualizados para o próximo commit (ordem estável)
with open(POSTED_FILE, "w") as f:
    json.dump(postados_lista, f, indent=2, ensure_ascii=False)
    f.write("\n")

if feeds_vazios:
    print(f"⚠️ Feeds sem notícias nesta execução: {', '.join(feeds_vazios)}")

# Falha a execução (fica vermelha e o GitHub avisa por e-mail) se o Discord recusou algum envio
if erros_envio:
    print(f"❌ {erros_envio} envio(s) recusado(s) pelo Discord — verifique o webhook.")
    sys.exit(1)

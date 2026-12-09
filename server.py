import re
import os
import asyncio
import time
from urllib.parse import urljoin, urlparse, urldefrag
from collections import deque
import xml.etree.ElementTree as ET

import httpx
from bs4 import BeautifulSoup
from mcp.server.fastmcp import FastMCP

BASE_URL = "https://www.automatizanfe.com.br/ManualANFe/"
MANUAL_PATH = "/ManualANFe/"
ALLOWED_HOSTS = {"www.automatizanfe.com.br", "automatizanfe.com.br"}
MAX_PAGES = 300
BATCH_SIZE = 12
TIMEOUT = httpx.Timeout(7.0, connect=4.0)
CACHE_TTL = 900
MAX_CRAWL_SECONDS = 75
_cache = {"at": 0.0, "pages": []}

mcp = FastMCP(
    "alANFe",
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8000")),
    instructions=(
        "Consulte exclusivamente o manual oficial ANFe da Automatiza. Use pesquisar_manual "
        "para localizar informações e abrir_pagina_manual para ler uma página. Baseie as "
        "respostas no texto retornado, cite as URLs e declare quando a documentação não trouxer "
        "a resposta. Nunca invente códigos de telas, tabelas, parâmetros, portas ou procedimentos."
    ),
)

def allowed(url: str) -> bool:
    p = urlparse(url)
    return (
        p.scheme == "https"
        and p.hostname in ALLOWED_HOSTS
        and p.path.startswith(MANUAL_PATH)
        and not p.path.lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".gif", ".css", ".js", ".zip"))
    )

def extract(html: str):
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""

    # Capture links BEFORE removing navigation. The Dr.Explain menu/index can
    # contain links to sections that are not present in the visible article body.
    links = []
    for a in soup.find_all("a", href=True):
        href = a.get("href", "").strip()
        if href:
            links.append(href)

    for el in soup(["script", "style", "noscript", "header", "nav", "footer"]):
        el.decompose()
    for el in soup.find_all(attrs={"class": re.compile(r"menu|navigation|breadcrumb|searchbox", re.I)}):
        el.decompose()
    for el in soup.find_all(attrs={"id": re.compile(r"menu|navigation|breadcrumb|searchbox", re.I)}):
        el.decompose()

    root = soup.body or soup
    body = root.get_text("\n", strip=True)
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    ignored = {"ANFe - Manual", "Página anterior", "Próxima página", "Menu", "Índex", "Procurar"}
    lines = [line for line in lines if line not in ignored and not line.startswith("(c) DUO TI")]
    body = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return title, body[:30000], links

async def fetch_page(client, url):
    response = await client.get(url, follow_redirects=True)
    response.raise_for_status()
    final = str(response.url)
    if not allowed(final):
        raise ValueError("Redirecionamento para URL fora do manual autorizado.")
    title, body, links = extract(response.text)
    return final, title, body, links

async def sitemap_urls(client):
    found = []
    candidates = [
        urljoin(BASE_URL, "sitemap.xml"),
        "https://www.automatizanfe.com.br/sitemap.xml",
    ]
    for sitemap in candidates:
        try:
            response = await client.get(sitemap, follow_redirects=True)
            if response.status_code != 200 or "<" not in response.text[:100]:
                continue
            root = ET.fromstring(response.text)
            for node in root.iter():
                if node.tag.lower().endswith("loc") and node.text:
                    target = node.text.strip()
                    if allowed(target):
                        found.append(target)
        except Exception:
            continue
    return found

async def crawl():
    now = time.time()
    if _cache["pages"] and now - _cache["at"] < CACHE_TTL:
        return _cache["pages"], True

    pages = []
    seen = set()
    queue = deque([BASE_URL])
    limits = httpx.Limits(max_connections=BATCH_SIZE, max_keepalive_connections=6)
    started = time.monotonic()

    async with httpx.AsyncClient(
        timeout=TIMEOUT,
        limits=limits,
        headers={"User-Agent": "alANFe-MCP/1.2 (+manual documentation search)"}
    ) as client:
        # Prefer a sitemap when the publisher exposes one; otherwise discover
        # sections from all links in the manual's own HTML navigation.
        for target in await sitemap_urls(client):
            if target not in seen:
                queue.append(target)

        while queue and len(seen) < MAX_PAGES and time.monotonic() - started < MAX_CRAWL_SECONDS:
            batch = []
            while queue and len(batch) < BATCH_SIZE and len(seen) < MAX_PAGES:
                raw = queue.popleft()
                target = urldefrag(urljoin(BASE_URL, raw))[0]
                if target not in seen and allowed(target):
                    seen.add(target)
                    batch.append(target)
            if not batch:
                continue

            results = await asyncio.gather(
                *(fetch_page(client, url) for url in batch),
                return_exceptions=True
            )
            for result in results:
                if isinstance(result, Exception):
                    continue
                final, title, body, links = result
                pages.append((final, title, body))
                for href in links:
                    target = urldefrag(urljoin(final, href))[0]
                    if allowed(target) and target not in seen:
                        queue.append(target)

    if pages:
        _cache["pages"] = pages
        _cache["at"] = time.time()
    return pages, False

@mcp.tool()
async def pesquisar_manual(consulta: str, limite: int = 8) -> str:
    """Pesquisa termos no manual técnico oficial ANFe e retorna trechos com links."""
    consulta = (consulta or "").strip()
    if not consulta:
        return "Informe o assunto, código de tela, tabela ou parâmetro que deseja pesquisar."
    terms = [x.lower() for x in re.findall(r"[\wÀ-ÿ]+", consulta) if len(x) > 1]
    if not terms:
        return "Consulta sem termos pesquisáveis."
    limite = max(1, min(int(limite), 12))
    try:
        pages, cached = await crawl()
    except Exception as exc:
        return f"Falha ao consultar o índice do manual: {type(exc).__name__}: {exc}"

    ranked = []
    for url, title, body in pages:
        hay = (title + "\n" + body).lower()
        score = sum(hay.count(term) for term in terms)
        if score:
            positions = [hay.find(term) for term in terms if hay.find(term) >= 0]
            pos = min(positions) if positions else 0
            excerpt = body[max(0, pos - 300):pos + 1800]
            ranked.append((score, title, url, excerpt))
    ranked.sort(key=lambda x: x[0], reverse=True)

    if not ranked:
        return (
            f"Nenhuma correspondência encontrada nas {len(pages)} páginas alcançadas. "
            f"Limite técnico: {MAX_PAGES} páginas; tempo máximo de indexação: "
            f"{MAX_CRAWL_SECONDS}s. Cache: {'sim' if cached else 'não'}. "
            "A pesquisa pode ser parcial se o manual tiver mais páginas; tente termos "
            "mais específicos ou use abrir_pagina_manual com o link oficial da seção."
        )

    out = [
        f"Consulta: {consulta}",
        f"Páginas analisadas: {len(pages)} (limite técnico {MAX_PAGES})",
        f"Resultado reutilizado do cache: {'sim' if cached else 'não'}",
    ]
    for score, title, url, excerpt in ranked[:limite]:
        out.append(f"\n## {title or url}\nRelevância: {score}\nFonte: {url}\n{excerpt}")
    return "\n".join(out)

@mcp.tool()
async def abrir_pagina_manual(url: str) -> str:
    """Lê uma página HTTPS pertencente ao manual oficial da Automatiza."""
    if not allowed(url):
        return "URL inválida: informe uma página HTTPS dentro de automatizanfe.com.br/ManualANFe/."
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": "alANFe-MCP/1.2"}) as client:
            final, title, body, _ = await fetch_page(client, url)
        if not body.strip():
            return f"A página foi acessada, mas não foi encontrado texto HTML extraível. Fonte: {final}"
        return f"# {title or 'Manual ANFe'}\nFonte: {final}\n\n{body}"
    except Exception as exc:
        return f"Falha ao consultar a documentação: {type(exc).__name__}: {exc}"

if __name__ == "__main__":
    mcp.run(transport="streamable-http")

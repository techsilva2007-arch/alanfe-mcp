import re
import os
import asyncio
import time
from urllib.parse import urljoin, urlparse
from collections import deque

import httpx
from bs4 import BeautifulSoup
from mcp.server.fastmcp import FastMCP

BASE_URL = "https://www.automatizanfe.com.br/ManualANFe/"
ALLOWED_HOSTS = {"www.automatizanfe.com.br", "automatizanfe.com.br"}
MAX_PAGES = 40
TIMEOUT = httpx.Timeout(8.0, connect=5.0)
CACHE_TTL = 600
_cache = {"at": 0.0, "pages": []}

mcp = FastMCP(
    "alANFe",
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8000")),
    instructions=(
        "Consulte o manual oficial ANFe da Automatiza. Use pesquisar_manual para localizar "
        "informações e abrir_pagina_manual para ler uma página. Baseie as respostas no texto "
        "retornado, cite as URLs e declare quando a documentação não trouxer a resposta. "
        "Nunca invente códigos de telas, tabelas, parâmetros, portas ou procedimentos."
    ),
)

def allowed(url: str) -> bool:
    p = urlparse(url)
    return p.scheme == "https" and p.hostname in ALLOWED_HOSTS

def extract(html: str):
    soup = BeautifulSoup(html, "html.parser")

    # Preserve the full document body: Dr.Explain pages can place the article
    # outside generic elements whose IDs contain words such as "content".
    for el in soup(["script", "style", "noscript", "header", "nav", "footer"]):
        el.decompose()

    for el in soup.find_all(attrs={"class": re.compile(r"menu|navigation|breadcrumb|searchbox", re.I)}):
        el.decompose()
    for el in soup.find_all(attrs={"id": re.compile(r"menu|navigation|breadcrumb|searchbox", re.I)}):
        el.decompose()

    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    root = soup.body or soup
    body = root.get_text("\\n", strip=True)

    # Remove repeated navigation-only labels while keeping article text.
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    ignored = {"ANFe - Manual", "Página anterior", "Próxima página", "Menu", "Índex", "Procurar"}
    lines = [line for line in lines if line not in ignored and not line.startswith("(c) DUO TI")]
    body = re.sub(r"\\n{3,}", "\\n\\n", "\\n".join(lines))
    links = [a["href"] for a in soup.find_all("a", href=True)]
    return title, body[:24000], links

async def fetch_page(client, url):
    response = await client.get(url, follow_redirects=True)
    response.raise_for_status()
    final = str(response.url)
    if not allowed(final):
        raise ValueError("Redirecionamento para domínio não autorizado.")
    title, body, links = extract(response.text)
    return final, title, body, links

async def crawl():
    now = time.time()
    if _cache["pages"] and now - _cache["at"] < CACHE_TTL:
        return _cache["pages"], True

    pages = []
    seen = set()
    queue = deque([BASE_URL])
    limits = httpx.Limits(max_connections=10, max_keepalive_connections=5)
    async with httpx.AsyncClient(
        timeout=TIMEOUT,
        limits=limits,
        headers={"User-Agent": "alANFe-MCP/1.1"}
    ) as client:
        while queue and len(seen) < MAX_PAGES:
            batch = []
            while queue and len(batch) < 10 and len(seen) + len(batch) < MAX_PAGES:
                url = queue.popleft().split("#", 1)[0]
                if url not in seen and allowed(url):
                    seen.add(url)
                    batch.append(url)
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
                    target = urljoin(final, href).split("#", 1)[0]
                    if allowed(target) and target not in seen:
                        queue.append(target)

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
            excerpt = body[max(0, pos - 300):pos + 1600]
            ranked.append((score, title, url, excerpt))
    ranked.sort(key=lambda x: x[0], reverse=True)
    if not ranked:
        return (
            f"Nenhuma correspondência encontrada nas {len(pages)} páginas alcançadas "
            f"de até {MAX_PAGES} páginas. Cache: {'sim' if cached else 'não'}. "
            "A pesquisa é parcial; tente termos mais específicos ou abra uma página do índice."
        )
    out = [
        f"Consulta: {consulta}",
        f"Páginas analisadas: {len(pages)} (limite {MAX_PAGES})",
        f"Resultado reutilizado do cache: {'sim' if cached else 'não'}"
    ]
    for score, title, url, excerpt in ranked[:limite]:
        out.append(f"\\n## {title or url}\\nRelevância: {score}\\nFonte: {url}\\n{excerpt}")
    return "\\n".join(out)

@mcp.tool()
async def abrir_pagina_manual(url: str) -> str:
    """Lê uma página HTTPS do domínio oficial da Automatiza."""
    if not allowed(url):
        return "URL inválida: informe uma página HTTPS do domínio automatizanfe.com.br."
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": "alANFe-MCP/1.1"}) as client:
            final, title, body, _ = await fetch_page(client, url)
        if not body.strip():
            return f"A página foi acessada, mas não foi encontrado texto HTML extraível. Fonte: {final}"
        return f"# {title or 'Manual ANFe'}\\nFonte: {final}\\n\\n{body}"
    except Exception as exc:
        return f"Falha ao consultar a documentação: {type(exc).__name__}: {exc}"

if __name__ == "__main__":
    mcp.run(transport="streamable-http")

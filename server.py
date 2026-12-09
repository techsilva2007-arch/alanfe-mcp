import re
import os
from urllib.parse import urljoin, urlparse
from collections import deque

import httpx
from bs4 import BeautifulSoup
from mcp.server.fastmcp import FastMCP

# URL inicial a validar contra a estrutura atual do manual.
BASE_URL = "https://www.automatizanfe.com.br/ManualANFe/"
ALLOWED_HOSTS = {"www.automatizanfe.com.br", "automatizanfe.com.br"}
MAX_PAGES = 250
TIMEOUT = 25.0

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
    for el in soup(["script", "style", "noscript"]):
        el.decompose()
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    root = soup.find("main") or soup.find(id=re.compile("content|main", re.I)) or soup.body or soup
    body = re.sub(r"\n{3,}", "\n\n", root.get_text("\n", strip=True))
    links = []
    for a in soup.find_all("a", href=True):
        links.append(a["href"])
    return title, body[:24000], links

def get_page(client, url):
    r = client.get(url, follow_redirects=True)
    r.raise_for_status()
    final = str(r.url)
    if not allowed(final):
        raise ValueError("Redirecionamento para domínio não autorizado.")
    title, body, links = extract(r.text)
    return final, title, body, links

def crawl(client, start_url, cap=MAX_PAGES):
    queue = deque([start_url])
    seen, pages = set(), []
    while queue and len(seen) < cap:
        url = queue.popleft().split("#", 1)[0]
        if url in seen or not allowed(url):
            continue
        seen.add(url)
        try:
            final, title, body, links = get_page(client, url)
            pages.append((final, title, body))
            for href in links:
                target = urljoin(final, href).split("#", 1)[0]
                if allowed(target) and target not in seen:
                    queue.append(target)
        except Exception:
            continue
    return pages

@mcp.tool()
def pesquisar_manual(consulta: str, limite: int = 8) -> str:
    """Pesquisa termos no manual técnico oficial ANFe e retorna trechos com links."""
    consulta = (consulta or "").strip()
    if not consulta:
        return "Informe o assunto, código de tela, tabela ou parâmetro que deseja pesquisar."
    terms = [x.lower() for x in re.findall(r"[\wÀ-ÿ]+", consulta) if len(x) > 1]
    if not terms:
        return "Consulta sem termos pesquisáveis."
    limite = max(1, min(int(limite), 12))
    with httpx.Client(timeout=TIMEOUT, headers={"User-Agent": "alANFe-MCP/1.0"}) as client:
        pages = crawl(client, BASE_URL)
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
            f"Nenhuma correspondência encontrada nas {len(pages)} páginas alcançadas. "
            "O manual pode exigir JavaScript, autenticação ou ter outra URL inicial. "
            "Tente abrir uma página diretamente com abrir_pagina_manual."
        )
    out = [f"Consulta: {consulta}\nPáginas analisadas: {len(pages)}"]
    for score, title, url, excerpt in ranked[:limite]:
        out.append(f"\n## {title or url}\nRelevância: {score}\nFonte: {url}\n{excerpt}")
    return "\n".join(out)

@mcp.tool()
def abrir_pagina_manual(url: str) -> str:
    """Lê uma página HTTPS do domínio oficial da Automatiza."""
    if not allowed(url):
        return "URL inválida: informe uma página HTTPS do domínio automatizanfe.com.br."
    try:
        with httpx.Client(timeout=TIMEOUT, headers={"User-Agent": "alANFe-MCP/1.0"}) as client:
            final, title, body, _ = get_page(client, url)
        return f"# {title or 'Manual ANFe'}\nFonte: {final}\n\n{body}"
    except Exception as exc:
        return f"Falha ao consultar a documentação: {type(exc).__name__}: {exc}"

if __name__ == "__main__":
    mcp.run(transport="streamable-http")

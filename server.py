import re
import os
import asyncio
import time
import sqlite3
from io import BytesIO
from urllib.parse import urljoin, urlparse, urldefrag
from collections import deque
import xml.etree.ElementTree as ET

import httpx
from bs4 import BeautifulSoup
from mcp.server.fastmcp import FastMCP

try:
    from PIL import Image, ImageOps
    import pytesseract
    OCR_AVAILABLE = True
except Exception:
    OCR_AVAILABLE = False

BASE_URL = "https://www.automatizanfe.com.br/ManualANFe/"
MANUAL_PATH = "/ManualANFe/"
ALLOWED_HOSTS = {"www.automatizanfe.com.br", "automatizanfe.com.br"}
MAX_PAGES = 300
BATCH_SIZE = 12
TIMEOUT = httpx.Timeout(8.0, connect=5.0)
CACHE_TTL = 900
MAX_CRAWL_SECONDS = 75
MAX_PAGE_CHARS = 100000
MAX_IMAGE_BYTES = 5 * 1024 * 1024
_cache = {"at": 0.0, "pages": []}
OCR_DB_PATH = os.environ.get("OCR_DB_PATH", "/tmp/alanfe_ocr.sqlite3")
_ocr_index_meta = {"at": 0.0, "pages": 0, "images": 0, "errors": 0}

mcp = FastMCP(
    "alANFe",
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8000")),
    instructions=(
        "Consulte exclusivamente o manual oficial ANFe da Automatiza. Use pesquisar_manual "
        "para assuntos, pesquisar_codigo_manual para identificadores exatos, "
        "abrir_pagina_manual para leitura paginada, indexar_ocr_manual para indexar imagens "
        "e extrair_imagens_pagina para OCR pontual. Pesquisas consultam texto HTML e OCR "
        "armazenado em SQLite local. O OCR automático é acionado em buscas sem resultado. Cite sempre as URLs. Diferencie texto da documentação de OCR "
        "e informe quando não localizar algo. Nunca invente códigos ou procedimentos."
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

def allowed_asset(url: str) -> bool:
    p = urlparse(url)
    return p.scheme == "https" and p.hostname in ALLOWED_HOSTS and p.path.startswith(MANUAL_PATH)

def extract(html: str):
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    links = [a.get("href", "").strip() for a in soup.find_all("a", href=True) if a.get("href", "").strip()]
    images = []
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or ""
        if src:
            images.append({
                "url": src,
                "alt": (img.get("alt") or "").strip(),
                "title": (img.get("title") or "").strip()
            })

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
    return title, body[:MAX_PAGE_CHARS], links, images

async def fetch_page(client, url):
    response = await client.get(url, follow_redirects=True)
    response.raise_for_status()
    final = str(response.url)
    if not allowed(final):
        raise ValueError("Redirecionamento para URL fora do manual autorizado.")
    title, body, links, images = extract(response.text)
    return final, title, body, links, images

async def sitemap_urls(client):
    found = []
    candidates = [urljoin(BASE_URL, "sitemap.xml"), "https://www.automatizanfe.com.br/sitemap.xml"]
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
        timeout=TIMEOUT, limits=limits,
        headers={"User-Agent": "alANFe-MCP/2.0 (+official manual search)"}
    ) as client:
        for target in await sitemap_urls(client):
            if target not in seen:
                queue.append(target)
        while queue and len(seen) < MAX_PAGES and time.monotonic() - started < MAX_CRAWL_SECONDS:
            batch = []
            while queue and len(batch) < BATCH_SIZE and len(seen) < MAX_PAGES:
                target = urldefrag(urljoin(BASE_URL, queue.popleft()))[0]
                if target not in seen and allowed(target):
                    seen.add(target)
                    batch.append(target)
            if not batch:
                continue
            results = await asyncio.gather(
                *(fetch_page(client, url) for url in batch), return_exceptions=True
            )
            for result in results:
                if isinstance(result, Exception):
                    continue
                final, title, body, links, images = result
                pages.append({"url": final, "title": title, "body": body, "images": images})
                for href in links:
                    target = urldefrag(urljoin(final, href))[0]
                    if allowed(target) and target not in seen:
                        queue.append(target)
    if pages:
        _cache["pages"] = pages
        _cache["at"] = time.time()
    return pages, False


def init_ocr_db():
    folder = os.path.dirname(OCR_DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)
    with sqlite3.connect(OCR_DB_PATH, timeout=10) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS ocr_images (
            image_url TEXT PRIMARY KEY, page_url TEXT NOT NULL, label TEXT NOT NULL,
            text TEXT NOT NULL, updated_at REAL NOT NULL)""")
        db.commit()

def get_cached_ocr(image_url):
    init_ocr_db()
    with sqlite3.connect(OCR_DB_PATH, timeout=10) as db:
        row = db.execute("SELECT page_url,image_url,label,text FROM ocr_images WHERE image_url=?",
                         (image_url,)).fetchone()
    return ({"page_url":row[0],"image_url":row[1],"label":row[2],"text":row[3]}
            if row else None)

def load_ocr_cache():
    init_ocr_db()
    with sqlite3.connect(OCR_DB_PATH, timeout=10) as db:
        rows = db.execute("SELECT page_url,image_url,label,text FROM ocr_images").fetchall()
    return [{"page_url":r[0],"image_url":r[1],"label":r[2],"text":r[3]} for r in rows]

def save_ocr_result(item):
    init_ocr_db()
    with sqlite3.connect(OCR_DB_PATH, timeout=10) as db:
        db.execute("""INSERT INTO ocr_images VALUES (?,?,?,?,?)
            ON CONFLICT(image_url) DO UPDATE SET page_url=excluded.page_url,
            label=excluded.label,text=excluded.text,updated_at=excluded.updated_at""",
            (item["image_url"],item["page_url"],item["label"],item["text"],time.time()))
        db.commit()

async def auto_ocr_relevant_pages(pages, max_images=32):
    if not OCR_AVAILABLE:
        return 0, "OCR indisponível"
    terms=("anfe.ini","banco de dados","configura","instala","serviço",
           "certificado","parâmetro","conexão","webservice","servidor")
    candidates=[]
    for page in pages:
        if page.get("images"):
            hay=(page.get("title","")+" "+page.get("body","")).lower()
            candidates.append((sum(hay.count(t) for t in terms),page))
    candidates.sort(key=lambda x:x[0],reverse=True)
    selected=[p for score,p in candidates if score>0][:12]
    used={p["url"] for p in selected}
    for _,p in candidates:
        if len(selected)>=16: break
        if p["url"] not in used:
            selected.append(p); used.add(p["url"])
    jobs=[]
    for page in selected:
        for item in page.get("images",[]):
            asset=urljoin(page["url"],item.get("url",""))
            if allowed_asset(asset) and not get_cached_ocr(asset):
                jobs.append((page["url"],item))
                if len(jobs)>=max(1,min(int(max_images),48)): break
        if len(jobs)>=max(1,min(int(max_images),48)): break
    if not jobs: return 0,"imagens candidatas já indexadas"
    sem=asyncio.Semaphore(4)
    async with httpx.AsyncClient(timeout=TIMEOUT,follow_redirects=True,
        headers={"User-Agent":"alANFe-MCP/4.0"}) as client:
        async def one(url,item):
            async with sem:
                try: return await recognize_image(client,url,item)
                except Exception: return None
        results=await asyncio.gather(*(one(u,i) for u,i in jobs))
    return sum(x is not None for x in results),f"{len(jobs)} imagens candidatas processadas"

async def recognize_image(client, page_url, item):
    """Baixa uma imagem autorizada, executa OCR e guarda o resultado em cache."""
    asset_url = urljoin(page_url, item.get("url", ""))
    if not allowed_asset(asset_url):
        return None
    cached = get_cached_ocr(asset_url)
    if cached:
        return cached
    response = await client.get(asset_url)
    response.raise_for_status()
    if len(response.content) > MAX_IMAGE_BYTES:
        return None
    image = Image.open(BytesIO(response.content))
    image = ImageOps.exif_transpose(image).convert("RGB")
    if image.width > 2400:
        ratio = 2400 / image.width
        image = image.resize((2400, max(1, int(image.height * ratio))))
    text = pytesseract.image_to_string(image, lang="por+eng", config="--psm 6").strip()
    result = {
        "page_url": page_url,
        "image_url": asset_url,
        "label": item.get("alt") or item.get("title") or "Imagem sem descrição",
        "text": text,
    }
    save_ocr_result(result)
    return result

async def build_ocr_index(limite_paginas=80, max_imagens=160):
    """Indexa imagens do manual com limites explícitos para controlar tempo e recursos."""
    if not OCR_AVAILABLE:
        return [], "OCR indisponível nesta implantação."
    pages, _ = await crawl()
    selected = pages[:max(1, min(int(limite_paginas), 120))]
    jobs = []
    for page in selected:
        for item in page.get("images", []):
            if len(jobs) >= max(1, min(int(max_imagens), 240)):
                break
            jobs.append((page["url"], item))
        if len(jobs) >= max(1, min(int(max_imagens), 240)):
            break

    semaphore = asyncio.Semaphore(4)
    errors = 0
    async def run_one(page_url, item):
        nonlocal errors
        async with semaphore:
            try:
                return await recognize_image(client, page_url, item)
            except Exception:
                errors += 1
                return None

    async with httpx.AsyncClient(
        timeout=TIMEOUT, follow_redirects=True,
        headers={"User-Agent": "alANFe-MCP/3.0 (+official manual OCR index)"}
    ) as client:
        results = await asyncio.gather(*(run_one(url, item) for url, item in jobs))
    valid = [r for r in results if r is not None]
    _ocr_index_meta.update({
        "at": time.time(), "pages": len(selected),
        "images": len(valid), "errors": errors
    })
    return valid, None

def terms_for(query: str):
    return [x.lower() for x in re.findall(r"[\wÀ-ÿ]+", query or "") if len(x) > 1]


@mcp.tool()
async def indexar_ocr_manual(limite_paginas: int = 80, max_imagens: int = 160) -> str:
    """Cria/atualiza o índice OCR das imagens do manual para permitir pesquisa por texto nelas."""
    if not OCR_AVAILABLE:
        return "OCR indisponível nesta implantação. Verifique Pillow, pytesseract e Tesseract."
    try:
        results, error = await build_ocr_index(limite_paginas, max_imagens)
        if error:
            return error
        readable = sum(1 for item in results if item["text"])
        return (
            f"Índice OCR atualizado. Páginas consideradas: {_ocr_index_meta['pages']}; "
            f"imagens processadas: {_ocr_index_meta['images']}; imagens com texto reconhecido: {readable}; "
            f"falhas: {_ocr_index_meta['errors']}. "
            "O índice é mantido em memória até reinício do serviço ou expiração do processo. "
            "Limites aplicados: até 120 páginas e 240 imagens por execução."
        )
    except Exception as exc:
        return f"Falha ao indexar OCR: {type(exc).__name__}: {exc}"

@mcp.tool()
async def status_indice_ocr() -> str:
    """Mostra quantas imagens estão armazenadas no índice OCR local."""
    try:
        init_ocr_db()
        with sqlite3.connect(OCR_DB_PATH,timeout=10) as db:
            total=db.execute("SELECT COUNT(*) FROM ocr_images").fetchone()[0]
            readable=db.execute("SELECT COUNT(*) FROM ocr_images WHERE TRIM(text)<>''").fetchone()[0]
        return (f"Índice OCR: {total} imagens; {readable} com texto. Banco: {OCR_DB_PATH}. "
                "Persistência após implantação exige volume persistente montado nesse caminho.")
    except Exception as exc:
        return f"Falha ao consultar índice OCR: {type(exc).__name__}: {exc}"

@mcp.tool()
async def pesquisar_manual(consulta: str, limite: int = 8) -> str:
    """Pesquisa assuntos no texto indexado do manual e retorna trechos com links."""
    consulta = (consulta or "").strip()
    terms = terms_for(consulta)
    if not terms:
        return "Informe o assunto, código de tela, tabela ou parâmetro que deseja pesquisar."
    limite = max(1, min(int(limite), 12))
    try:
        pages, cached = await crawl()
    except Exception as exc:
        return f"Falha ao consultar o índice do manual: {type(exc).__name__}: {exc}"

    ranked = []
    for page in pages:
        hay = (page["title"] + "\n" + page["body"]).lower()
        score = sum(hay.count(term) for term in terms)
        if score:
            positions = [hay.find(term) for term in terms if hay.find(term) >= 0]
            pos = min(positions) if positions else 0
            excerpt = page["body"][max(0, pos - 350):pos + 2200]
            ranked.append((score, page["title"], page["url"], excerpt))
    ranked.sort(key=lambda x: x[0], reverse=True)
    # Acrescenta resultados provenientes do OCR já armazenado.
    for item in load_ocr_cache():
        hay = (item["label"] + "\\n" + item["text"]).lower()
        score = sum(hay.count(term) for term in terms)
        if score:
            positions = [hay.find(term) for term in terms if hay.find(term) >= 0]
            pos = min(positions) if positions else 0
            excerpt = item["text"][max(0, pos - 350):pos + 2200]
            ranked.append((score, item["label"], item["page_url"], excerpt,
                           item["image_url"], "OCR"))
    ranked.sort(key=lambda x: x[0], reverse=True)
    auto_count=0
    auto_note="não necessário"
    if not any(len(item) > 4 for item in ranked):
        try:
            auto_count,auto_note=await auto_ocr_relevant_pages(pages)
            for item in load_ocr_cache():
                hay=(item["label"]+" "+item["text"]).lower()
                score=sum(hay.count(term) for term in terms)
                if score:
                    positions=[hay.find(term) for term in terms if hay.find(term)>=0]
                    pos=min(positions) if positions else 0
                    excerpt=item["text"][max(0,pos-350):pos+2200]
                    ranked.append((score,item["label"],item["page_url"],excerpt,item["image_url"],"OCR"))
            ranked.sort(key=lambda x:x[0],reverse=True)
        except Exception as exc: auto_note=f"falha: {type(exc).__name__}"
    if not ranked:
        return (f"Nenhuma correspondência encontrada nas {len(pages)} páginas e imagens verificadas. "
                f"OCR automático: {auto_note}. A ausência não prova inexistência no manual.")
    out = [
        f"Consulta: {consulta}",
        f"Páginas analisadas: {len(pages)} (limite técnico {MAX_PAGES})",
        f"Cache HTML: {'sim' if cached else 'não'}",
        f"OCR automático: {auto_note}; novas imagens: {auto_count}"
    ]
    ranked = [item + (None, "HTML") if len(item) == 4 else item for item in ranked]
    for score, title, url, excerpt, image_url, origin in ranked[:limite]:
        out.append(f"\n## {title or url}\nOrigem: {origin}\nRelevância: {score}\nFonte: {url}")
        if image_url:
            out.append(f"Imagem: {image_url}")
        out.append(excerpt)
    return "\n".join(out)

@mcp.tool()
async def pesquisar_codigo_manual(codigo: str, limite: int = 20) -> str:
    """Busca um identificador exato (código de tela, tabela, parâmetro ou serviço) no manual."""
    codigo = (codigo or "").strip()
    if not codigo or len(codigo) > 100:
        return "Informe um identificador válido, com até 100 caracteres."
    try:
        pages, cached = await crawl()
    except Exception as exc:
        return f"Falha ao consultar o índice do manual: {type(exc).__name__}: {exc}"

    pattern = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(codigo) + r"(?![A-Za-z0-9_])", re.I)
    matches = []
    for page in pages:
        text = page["title"] + "\n" + page["body"]
        found = list(pattern.finditer(text))
        if found:
            contexts = []
            for match in found[:5]:
                contexts.append(text[max(0, match.start()-450):min(len(text), match.end()+900)])
            matches.append((len(found), page["title"], page["url"], contexts))
    matches.sort(key=lambda item: item[0], reverse=True)
    # Busca o mesmo identificador no texto reconhecido por OCR.
    for item in load_ocr_cache():
        found = list(pattern.finditer(item["text"]))
        if found:
            contexts = [
                item["text"][max(0, m.start()-450):min(len(item["text"]), m.end()+900)]
                for m in found[:5]
            ]
            matches.append((len(found), item["label"], item["page_url"], contexts,
                            item["image_url"], "OCR"))
    auto_count=0
    auto_note="não necessário"
    if not any(len(item) > 4 for item in matches):
        try:
            auto_count,auto_note=await auto_ocr_relevant_pages(pages)
            for item in load_ocr_cache():
                found=list(pattern.finditer(item["text"]))
                if found:
                    contexts=[item["text"][max(0,m.start()-450):min(len(item["text"]),m.end()+900)] for m in found[:5]]
                    matches.append((len(found),item["label"],item["page_url"],contexts,item["image_url"],"OCR"))
        except Exception as exc: auto_note=f"falha: {type(exc).__name__}"
    if not matches:
        return (f'O identificador "{codigo}" não apareceu nas {len(pages)} páginas nem nas imagens verificadas. '
                f"OCR automático: {auto_note}. A ausência não comprova que esteja ausente de todo o manual.")
    out = [
        f'Busca exata: {codigo}',
        f"Páginas analisadas: {len(pages)}; cache HTML: {'sim' if cached else 'não'}",
        f"OCR automático: {auto_note}; novas imagens: {auto_count}"
    ]
    matches = [item + (None, "HTML") if len(item) == 4 else item for item in matches]
    for count, title, url, contexts, image_url, origin in matches[:max(1, min(int(limite), 30))]:
        out.append(f"\n## {title or url}\nOrigem: {origin}\nOcorrências: {count}\nFonte: {url}")
        if image_url:
            out.append(f"Imagem: {image_url}")
        out.extend(contexts)
    return "\n".join(out)

@mcp.tool()
async def abrir_pagina_manual(url: str, inicio: int = 0, max_chars: int = 16000) -> str:
    """Lê o texto integral de uma página em blocos; use inicio para continuar."""
    if not allowed(url):
        return "URL inválida: informe uma página HTTPS dentro de automatizanfe.com.br/ManualANFe/."
    inicio = max(0, int(inicio))
    max_chars = max(1000, min(int(max_chars), 18000))
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": "alANFe-MCP/2.0"}) as client:
            final, title, body, _, images = await fetch_page(client, url)
        total = len(body)
        trecho = body[inicio:inicio + max_chars]
        prox = inicio + len(trecho)
        image_note = f"\n\nImagens encontradas na página: {len(images)}. Use extrair_imagens_pagina para tentar ler o texto nelas."
        status = f"Caracteres {inicio+1 if total else 0}-{prox} de {total}."
        if prox < total:
            status += f" Para continuar, chame novamente com inicio={prox}."
        else:
            status += " Fim da página."
        return f"# {title or 'Manual ANFe'}\nFonte: {final}\n{status}\n\n{trecho}{image_note}"
    except Exception as exc:
        return f"Falha ao consultar a documentação: {type(exc).__name__}: {exc}"

@mcp.tool()
async def extrair_imagens_pagina(url: str, max_imagens: int = 8) -> str:
    """Baixa imagens da página oficial e tenta extrair texto por OCR (português e inglês)."""
    if not allowed(url):
        return "URL inválida: informe uma página HTTPS dentro de automatizanfe.com.br/ManualANFe/."
    if not OCR_AVAILABLE:
        return "OCR indisponível nesta implantação. O serviço precisa das bibliotecas Pillow/pytesseract e do mecanismo Tesseract OCR."
    max_imagens = max(1, min(int(max_imagens), 12))
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=True,
            headers={"User-Agent": "alANFe-MCP/2.0"}) as client:
            final, title, _, _, images = await fetch_page(client, url)
            out = [f"# OCR das imagens — {title or final}", f"Fonte: {final}"]
            processed = 0
            for item in images:
                if processed >= max_imagens:
                    break
                asset_url = urljoin(final, item["url"])
                if not allowed_asset(asset_url):
                    continue
                try:
                    result = await recognize_image(client, final, item)
                    if result is None:
                        out.append(f"Imagem ignorada, fora do escopo autorizado ou acima de 5 MB: {asset_url}")
                        continue
                    processed += 1
                    label = result["label"] if result else (item["alt"] or item["title"] or f"Imagem {processed}")
                    out.append(f"\n## {label}\nArquivo: {asset_url}\nOrigem: OCR\n")
                    out.append((result["text"] if result else "") or "[Nenhum texto reconhecível por OCR.]")
                except Exception as exc:
                    out.append(f"Falha ao processar imagem {asset_url}: {type(exc).__name__}")
            if processed == 0:
                out.append("Nenhuma imagem elegível foi processada.")
            out.append("\nObservação: OCR pode cometer erros. Confira códigos, senhas, URLs e parâmetros na imagem original.")
            return "\n".join(out)
    except Exception as exc:
        return f"Falha ao processar imagens da página: {type(exc).__name__}: {exc}"

if __name__ == "__main__":
    mcp.run(transport="streamable-http")

# alANFe — assistente MCP para o manual ANFe

Servidor MCP para consultar a documentação técnica oficial do ANFe da Automatiza.

## Ferramentas MCP

- `pesquisar_manual(consulta, limite=8)`: pesquisa assuntos no HTML e no índice OCR.
- `pesquisar_codigo_manual(codigo, limite=20)`: procura identificadores exatos no HTML e no OCR.
- `abrir_pagina_manual(url, inicio=0, max_chars=16000)`: lê uma página em blocos.
- `extrair_imagens_pagina(url, max_imagens=8)`: executa OCR pontual nas imagens de uma página.
- `indexar_ocr_manual(limite_paginas=80, max_imagens=160)`: cria/atualiza o índice OCR em lote.
- `status_indice_ocr()`: informa quantas imagens estão no índice OCR local.

## OCR automático

Quando uma pesquisa ainda não encontra correspondência no índice OCR, mesmo que existam resultados HTML, o servidor seleciona páginas com indícios de configuração e executa OCR automaticamente em até 32 imagens por pesquisa (limite interno configurável no código). Os resultados são armazenados em SQLite e reutilizados nas próximas pesquisas.

O OCR pode cometer erros. Respostas devem identificar claramente a origem como HTML ou OCR, citar a página e, quando aplicável, o arquivo de imagem. Não se deve tratar texto OCR como confirmação infalível nem inventar significados para parâmetros que o manual não explica.

## Persistência do índice OCR

O caminho do banco SQLite é definido pela variável de ambiente `OCR_DB_PATH`. O padrão é:

```text
/tmp/alanfe_ocr.sqlite3
```

Esse caminho permite reutilizar o índice entre chamadas e enquanto o arquivo permanecer no mesmo sistema de arquivos. **O armazenamento local padrão não garante retenção após reinicializações, recriações ou novas implantações do serviço.**

Para persistência durável, configure `OCR_DB_PATH` para um caminho dentro de um volume/disco persistente montado no serviço de hospedagem, por exemplo:

```text
/var/data/alanfe_ocr.sqlite3
```

A persistência só estará ativa se a hospedagem realmente montar um volume nesse caminho. Não configure o caminho para uma pasta comum e suponha que ela seja persistente.

## Manual oficial

`https://www.automatizanfe.com.br/ManualANFe/`

O servidor só acessa páginas HTTPS autorizadas dentro do manual oficial.

## Execução local

```bash
pip install -r requirements.txt
python server.py
```

O transporte MCP é Streamable HTTP, com endpoint padrão `/mcp`.

## Hospedagem

Inclui configuração Docker/Render. O plano gratuito pode suspender serviços após períodos de inatividade; o índice OCR local também depende das características de armazenamento oferecidas pelo plano.

## Segurança

Não solicita nem armazena senhas, certificados digitais ou credenciais do ERP.

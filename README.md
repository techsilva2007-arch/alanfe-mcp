# alANFe — assistente MCP para o manual ANFe

Servidor MCP para consultar a documentação técnica oficial do ANFe da Automatiza.

## Ferramentas
- `pesquisar_manual(consulta, limite=8)`: localiza páginas e trechos relevantes.
- `abrir_pagina_manual(url)`: abre uma página específica do manual oficial.

O assistente deve responder com base no conteúdo recuperado, indicar as fontes e não inventar telas, tabelas, parâmetros ou procedimentos.

## Manual
A URL inicial do manual será validada durante a implementação. O servidor só deverá acessar páginas HTTPS do domínio oficial da Automatiza.

## Execução
```bash
pip install -r requirements.txt
python server.py
```

O transporte MCP será Streamable HTTP, com endpoint padrão `/mcp`.

## Hospedagem
Inclui configuração Docker/Render para facilitar o deploy. O plano gratuito pode suspender serviços após períodos de inatividade.

## Segurança
Não solicita nem armazena senhas, certificados digitais ou credenciais do ERP.

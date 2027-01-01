<div align="center">

# 🧾 apuracao-cbs

**Portal onde profissionais associados enviam as NFS-e que emitiram; o sistema lê a nota, confere a CBS destacada e fecha a apuração do mês com memória de cálculo.**

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![TypeScript](https://img.shields.io/badge/React-Vite%20%2B%20TS-61DAFB?logo=react&logoColor=black)
![Supabase](https://img.shields.io/badge/Supabase-Postgres%20%2B%20RLS-3ECF8E?logo=supabase&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-compose-2496ED?logo=docker&logoColor=white)
![pytest](https://img.shields.io/badge/pytest-97%20testes-0A9EDC?logo=pytest&logoColor=white)
![Licença MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-yellow)
![Dados fictícios](https://img.shields.io/badge/dados-100%25%20fict%C3%ADcios-orange)

</div>

> [!NOTE]
> **Versão de portfólio.** Este é um projeto real que construí, publicado sem nenhum dado ou configuração
> de quem o usa: notas, CPFs, valores e pessoas são **fictícios** (gerados por `tools/gerar_pdfs_sinteticos.py`),
> e IDs de tenant, domínios e e-mails foram trocados por exemplos. Roda de ponta a ponta na sua máquina.

---

## O problema

Com a reforma tributária, a **CBS** (Contribuição sobre Bens e Serviços) passa a ser destacada na NFS-e a partir
de 2027, e a Receita oferece uma **apuração assistida** até o dia 15 do mês seguinte. Numa organização com dezenas
de profissionais associados que emitem nota como pessoa física, alguém precisa, todo mês:

- juntar as notas de cada um (PDF ou XML), conferir se a CBS veio certa e se a nota é mesmo daquela pessoa;
- saber quem não mandou, quem mandou fora do prazo e quem mandou a nota da competência errada;
- fechar um número por pessoa **antes** da Receita, para comparar — sem que ninguém de dentro fique lendo
  nota alheia sem motivo.

Fazer isso por e-mail e planilha é lento, inseguro e não deixa rastro.

## A solução

```
 associado ──► portal (React) ──► Supabase Storage (bucket privado, só a própria pasta)
                                        │
                                        ▼
                     worker (Python) ── fila com SKIP LOCKED ── antivírus (ClamAV)
                        │  valida o arquivo · lê o PDF em subprocesso isolado · extrai a DANFSe/XML
                        │  confere chave de acesso (DV) · dono da nota · CBS (tolerância R$ 0,01)
                        ▼
                Postgres (RLS forçado, auditoria só-inserção) ──► apuração mensal com memória de cálculo
```

O **valor oficial é sempre o da Receita**: o sistema não gera guia, ele dá a cada pessoa (e a quem administra)
um número conferido para bater com a apuração assistida.

## Funcionalidades

**Para o associado**
- Login Microsoft (Entra ID, single-tenant, atribuição obrigatória) e termo de adesão.
- Envio arrastando PDFs (DANFSe) ou XMLs da NFS-e; situação de cada nota: OK, divergente, em revisão, rejeitada.
- Abrir o PDF ao lado do motivo da divergência e corrigir a nota em revisão pelo próprio portal.
- Apuração do mês: totais, campo para o valor da Receita, marcar como paga, baixar a memória de cálculo.
- Aviso do valor esperado no mês e botão "Solicitar revisão do valor".

**Para a administração (três papéis separados, fora da API)**
- `admin_regras`: alíquota, redutor e classificações com **vigência sem sobreposição** (nada é apagado).
- `admin_valores`: lança o valor de cada associado no mês e vê "Envios do mês" — **sem** acesso às notas.
- `admin_notas`: vê todas as notas; abrir um PDF exige **motivo de uma lista fechada** e fica na auditoria.

**Rotinas automáticas (worker + agendador)**
- Prazo de envio em dias úteis (feriados editáveis na tela); envio atrasado é aceito e sinalizado.
- Lembrete no período de envio, cobrança de quem não enviou e alerta de "worker sem sinal há 10 min".
- Fechamento mensal (reabrir gera **nova versão**, preservando a anterior) e retenção com exclusão definitiva.
- Cópia de segurança dos PDFs num site SharePoint dedicado (`Sites.Selected` + certificado), com restauração
  automática conferindo o sha256.

## Decisões de engenharia

- **Segurança no banco, não no front.** Toda regra de acesso é RLS forçado + RPCs `security definer`; o teste de
  aceite é "o associado A não lê, não altera e não baixa nada do B" (`tests/db/test_rls.py`), rodado num
  Postgres descartável em Docker com um stub mínimo do Supabase.
- **PDF é entrada hostil.** Antes de abrir: cabeçalho `%PDF-`, ≤ 5 MB, sha256 conferido, antivírus, sem senha,
  ≤ 10 páginas; a leitura roda em **subprocesso com tempo limite** (e limite de memória no Linux). XML com
  `DOCTYPE`/`ENTITY` é recusado e nunca é renderizado.
- **Minimização (LGPD).** Não se extrai nome/CPF do tomador nem a descrição do serviço; o CPF do prestador é
  usado só para conferir o dono e não é gravado. A auditoria nunca guarda dado pessoal.
- **Download por link de 60 s.** Uma Edge Function confere quem pede, audita e devolve um link assinado curto;
  não existe leitura direta do bucket.
- **Cálculo determinístico.** Arredondamento parametrizável, memória de cálculo com hash, parâmetros por vigência.
- **Integrações desligáveis.** SharePoint, e-mail e Entra ficam inertes sem configuração, então a demo roda
  só com o Supabase local.

## Quickstart (demo local, dados fictícios)

Pré-requisitos: Docker Desktop, Node 20+, Python 3.12.

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest                     # 97 testes (os de banco sobem um Postgres em Docker; CBS_SKIP_DB=1 pula)

npx supabase start -x realtime,imgproxy,logflare,vector,supavisor
.venv\Scripts\python tools\demo_setup.py            # usuários de teste (.env.demo) + PDFs fictícios
# terminal 1 — worker
cd worker && (carregar .env.demo) && ..\.venv\Scripts\python -m cbs.servico rodar
# terminal 2 — portal
cd portal && npm install && npx vite                # http://127.0.0.1:5173
```

- Entre com `DEMO_USUARIO_A` / `DEMO_SENHA_A` do `.env.demo` e arraste os PDFs de `amostra-sintetica/advogado-a`
  (há notas certas, com CBS errada, com chave inválida e até a nota de outra pessoa, para ver as rejeições).
- `DEMO_USUARIO_ADMIN` tem os papéis de administração.
- Fechar o mês: `python -m cbs.servico fechar 2027-01` (na pasta `worker`, com o `.env.demo`).
- O antivírus da demo é simulado (reconhece só o EICAR); produção usa ClamAV (`CLAMAV_HOST`).

## Estrutura

| Pasta | Conteúdo |
|---|---|
| `supabase/migrations/` | modelo de dados, RLS, auditoria imutável, RPCs do associado, da administração e do worker, bucket privado |
| `supabase/functions/baixar-documento/` | Edge Function: confere quem pede, audita e entrega o PDF por link de 60 s |
| `worker/cbs/` | validação, leitura isolada do PDF, extração (DANFSe/XML), cálculo, apuração, loop, agendador, Graph |
| `portal/` | React + Vite + TypeScript: login, termo, envio, minhas notas, apuração e telas de administração |
| `deploy/` | docker compose (Caddy + worker + agendador + ClamAV), Caddyfile com CSP/HSTS, `.env.exemplo` |
| `tests/db/`, `worker/tests/` | testes de RLS/permissões e do worker (ponta a ponta com PDFs sintéticos) |
| `tools/` | gerador de DANFSe/XML fictícios e scripts da demo |
| `docs/` | passo a passo do Entra ID e da cópia de segurança no SharePoint |

## Roadmap

- "Meus dados": exportar tudo em zip e encerrar a adesão.
- OCR local (Tesseract) para PDF escaneado — hoje vai para revisão manual.
- Ajustar o extrator com uma amostra maior de layouts municipais de DANFSe.

## Licença

MIT — veja [LICENSE](LICENSE).

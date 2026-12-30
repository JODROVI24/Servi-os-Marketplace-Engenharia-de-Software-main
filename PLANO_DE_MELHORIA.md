# Plano de Melhoria – PertoJá Marketplace

## 1. Diagnóstico do Estado Atual

Após inspeção da estrutura do projeto (`README.md`, `pyproject.toml`, `package.json`, `pertoja/`, `public/` e `tests/`) e execução da suíte de testes e linters:

- **Arquitetura:** Backend Flask modularizado sob `pertoja/` (Application Factory em `pertoja/__init__.py`, blueprints em `pertoja/blueprints/`, repositórios em `pertoja/repositories/`, serviços em `pertoja/services/`, adaptadores de pagamento em `pertoja/payments/`).
- **Qualidade Python:** `ruff check .` e `ruff format --check .` passam sem erros (79 arquivos formatados).
- **Testes Python:** `pytest` executou **159 testes passando** (`159 passed, 1 warning`), com cobertura mínima configurada em `80%` no `pyproject.toml`.
- **Frontend & Segurança JS:** `node scripts/check_xss_lint.js` passou com 0 violações em 17 arquivos JS.

Apesar da boa base arquitetural e de testes, a análise do código revelou pontos concretos de melhoria em confiabilidade de banco de dados, validação de entrada, consistência de filtros e ergonomia de testes/CI.

---

## 2. Plano Priorizado de Melhorias

| Prioridade | Categoria | Item | Localização | Impacto Esperado | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **P0** | Validação & Confiabilidade | Validar `agendado_para` (ISO-8601 obrigatório quando `modalidade == "agendado"`) e garantir fechamento de conexão (`try...finally: conn.close()`) | `pertoja/blueprints/orders.py` | Impede persistência de pedidos agendados sem data/hora válida e evita vazamento de conexões PostgreSQL em exceções | Concluído (`21d4a7a`) |
| **P0** | Bug Fix (API) | Corrigir bypass do filtro geoespacial quando `radius=0` com coordenadas explícitas (`if radius is not None and (radius > 0 or has_user_coords) and dist_km > radius`), mantendo `?radius=0` sem coordenadas como "sem limite de raio", e adicionar `try...finally: conn.close()` | `pertoja/blueprints/services.py` | Garante que `?lat=...&lng=...&radius=0` filtre corretamente sem quebrar o contrato legado `?radius=0` | Concluído |
| **P0** | Confiabilidade (DB) | Padronizar fechamento seguro de conexões (`try...finally: conn.close()` ou context manager) nas rotas restantes | `pertoja/blueprints/providers.py`, `pertoja/blueprints/services.py`, `pertoja/blueprints/auth.py`, `pertoja/blueprints/profile_routes.py`, `pertoja/blueprints/pages.py` | Reduz risco de esgotamento de conexões em ambiente serverless (Vercel + Neon) | Concluído |
| **P1** | Segurança (Defense-in-Depth) | Usar `hmac.compare_digest` na validação do PIN de 4 dígitos (`codigo_confirmacao`) | `pertoja/blueprints/orders_lifecycle.py` | Comparação em tempo constante alinhada às boas práticas de autenticação | Concluído |
| **P1** | DX / CI | Adicionar script `"test"` em `package.json` (`"npm run lint:js && npm run test:routing"`) | `package.json` | Permite executar a validação JS padrão com `npm test` | Concluído |
| **P1** | Manutenibilidade | Substituir `datetime.utcnow()` por `datetime.now(timezone.utc)` | `tests/test_app.py` | Elimina `DeprecationWarning` e prepara a suíte para Python 3.13+ | Concluído |
| **P2** | Escalabilidade | Adicionar paginação (`limit`/`offset` ou cursor) e cabeçalho `X-Total-Count` mantendo payload em array compatível em `GET /api/orders` e `GET /api/services` | `pertoja/blueprints/orders.py`, `pertoja/blueprints/services.py`, `pertoja/extensions.py` | Evita payloads excessivos e degradação de latência com o crescimento da base | Concluído (16/12/2026) |
| **P0** | Segurança (CI / npm audit) | Corrigir vulnerabilidades reportadas pelo job `security` do GitHub Actions (`cross-spawn` `7.0.0 - 7.1.0` crítico: `GHSA-ghv9-86vm-4v8m`, `GHSA-m6qr-m48x-3xhh`, `GHSA-w3gc-668g-rf8f`; `minimatch` `11.0.6 - 11.0.9` baixo: `GHSA-3924-r96c-gp9w`) executando `npm audit fix` | `package-lock.json` | Restaura aprovação do job `security` (`npm audit --audit-level=moderate`) no CI | Bloqueado neste ambiente (proxy bloqueia `registry.npmjs.org` com HTTP 403 / CA TLS); executar `npm audit fix` em ambiente com acesso ao registry npm |
| **P1** | Cobertura Unitária | Cobrir `pertoja/services/payments_logic.py` (validação PCI recursiva, hash canônico SHA-256, extração/consulta/corrida de idempotência, lookup e mascaramento de segredos ao prestador) | `tests/test_payments_logic_unit.py` | Eleva cobertura de `payments_logic.py` e protege invariantes críticas PCI/Escrow | Concluído (23/12/2026) |
| **P1** | Validação Geográfica & Testes | Validar formato de 8 dígitos de CEP e limites WGS-84 finitos em `geocode_address` / `lookup_cep_and_coords`; cobrir `settle_payment_and_sync_escrow` e `geo.py` com testes unitários | `pertoja/services/geo.py`, `tests/test_geo_service_unit.py`, `tests/test_payments_logic_unit.py` | Rejeita CEPs malformados sem I/O externo, evita cache de coordenadas inválidas (`NaN`/`Inf`/fora de faixa) e protege liquidação atômica de Escrow | Concluído (30/12/2026) |
| **P2** | Cobertura E2E | Incluir testes E2E automatizados (Playwright) para fluxos principais (busca no mapa, checkout escrow e portais) | `tests/` | Valida integração real entre módulos ES (`public/js/modules/`) e API Flask | Pendente |

---

## 3. Critérios de Aceitação

1. Todas as validações e correções devem manter **100% de compatibilidade** com os 159 testes existentes.
2. Cada correção de bug ou nova validação deve ser acompanhada de testes unitários/integração dedicados em `tests/`.
3. `ruff check .`, `ruff format --check .` e `pytest` devem passar integralmente após cada alteração.

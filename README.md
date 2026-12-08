# Helpdesk TI — Sistema de Gerenciamento de Chamados

TCC: central de serviços (service desk) de TI voltada a um ambiente hospitalar, com abertura e
atendimento de chamados, SLA, catálogo de serviços, gestão de ativos e painel de indicadores,
seguindo práticas do ITIL 4.

**Demonstração online:** hospedada no Render (plano gratuito) com banco no Neon; veja
[Deploy](#deploy-render--neon). No plano gratuito o site "dorme" sem uso, e o primeiro acesso depois
disso leva cerca de um minuto.

Django 5.2 full-stack (templates renderizados no servidor + Bootstrap 5), PostgreSQL, sem API REST
nem frontend separado.

## Funcionalidades

**Chamados**
- Abertura pelo catálogo de serviços (categoria → subcategoria) num seletor único: busca pelo nome
  (sem diferenciar acentos) ou clique numa categoria, que expande a lista dos serviços dela ("Todas"
  mostra o catálogo inteiro); escolher o serviço preenche categoria e subcategoria e leva direto aos detalhes. Cada subcategoria define a
  **prioridade** e o **tipo** ITIL do chamado: *incidente* (algo parou de funcionar) ou
  *requisição* (pedido de algo previsto). O usuário nunca escolhe a prioridade diretamente; setores
  marcados como **críticos** (UTI, Emergência...) sobem um nível.
- Nos **incidentes**, o solicitante informa o **impacto** (só eu / meu setor / vários setores);
  impacto em vários setores sobe a prioridade um nível (somando com o setor crítico, até crítica).
- Código legível por tipo: `INC000001`, `REQ000001`.
- **SLA** por prioridade (horas editáveis pelo administrador), desconto para solicitantes VIP,
  barra de consumo e alerta de estouro. O SLA **pausa** enquanto o chamado aguarda o solicitante.
- Fila da equipe com filtros, busca, seis ordenações (urgência, % do SLA consumido, prioridade...)
  e **atualização automática** quando chega algo novo. "Atribuir a mim" é seguro contra dois
  técnicos clicando ao mesmo tempo.
- **Pedido de novo usuário por chamado**: só gestores (solicitantes VIP) pedem, informando os dados do
  funcionário; a TI cria o usuário a partir do chamado e o gestor recebe um **link de ativação** de uso
  único (48h) para o funcionário criar a própria senha — ninguém vê senha. A **exclusão de usuário**
  também é só de gestores (com nome completo e matrícula); a **alteração de usuário** qualquer um pede.
- Cada técnico escolhe as **colunas da fila** (mostrar/ocultar e arrastar para reordenar); a escolha
  fica salva no usuário.
- Fluxo: aberto → em andamento → (aguardando solicitante ou aguardando fornecedor) → fechado. Esperar
  o solicitante pausa o SLA; esperar um fornecedor (com motivo e protocolo externo) não pausa. Só o técnico
  responsável interage com o chamado. Depois de fechado, o solicitante pode **reabrir** em até 1 dia (a tela mostra quanto
  tempo falta) e **avaliar** o atendimento (1 a 5 estrelas, com comentário opcional).
- Detalhe do chamado num painel do tamanho da tela (a página não rola): no cabeçalho, quem atende e
  todas as ações (assumir/encerrar, colocar em espera, atribuir); à esquerda o SLA em destaque
  ("Dentro do SLA" / "SLA violado" ao fechar), o solicitante, datas e tempo de resolução; à direita o
  histórico em formato de **chat** (relato do solicitante, procedimentos e notas em balões, eventos e
  o vencimento do SLA como avisos), com rolagem própria, e o campo de registro.
- Linha do tempo com procedimentos públicos, notas internas (só a equipe vê) e o **log de eventos**
  de todo o ciclo de vida (quem fez o quê e quando).
- Notificações dentro do sistema: aviso ao solicitante quando precisam dele e avisos ao técnico
  quando o solicitante responde.
- **Histórico** de chamados fechados com busca e filtros (período de fechamento, tipo, prioridade,
  categoria, setor e técnico).

**Ativos**
- Cadastro com número de patrimônio automático; cada ativo fica em um setor **ou** com um funcionário.
- Marca e modelo padronizados (listas pesquisáveis com cascata marca → modelo); só administradores
  cadastram marcas/modelos novos.
- **Importação de planilha** (administrador): envie a base de ativos em .xlsx ou .csv, veja a prévia
  com os erros por linha ou o resumo (marcas e modelos novos incluídos) e confirme. Tudo ou nada;
  há uma planilha modelo para baixar.
- **Cadastro em lote**: informe a quantidade (e, se quiser, os números de série) e todos entram no
  estoque da TI com patrimônios em sequência.
- Movimentação pelo chamado: transferência, empréstimo, manutenção, recolhimento ou substituição por um
  equipamento do estoque, sempre com motivo. Vale quando o chamado é encerrado.
- **Empréstimo**: o solicitante pede com a data de devolução e o chamado fecha na entrega. A lista de
  empréstimos mostra os prazos, com aviso ao solicitante na véspera e ao técnico no atraso.
- **Trilha de auditoria** completa de toda mudança de lotação (origem, destino, quem e quando).
- O chamado aponta o **equipamento afetado**, escolhido numa busca por patrimônio, série, modelo ou
  setor, com o número de outros chamados em que ele já apareceu.
- Busca de ativos por marca/modelo/patrimônio/nº de série, tipo, situação, setor e funcionário.

**Indicadores** (`/indicadores/`)
- **Visão executiva** (administrador): volume, nível de serviço, tempo até a primeira resposta,
  tempos de atendimento e resolução, resolução no primeiro contato, taxa de reabertura, satisfação
  (CSAT), comparação incidentes × requisições e desempenho por técnico, setor e categoria.
- **Visão operacional** (técnicos): fila agora, chamados sem técnico, SLA estourado, carga e
  chamados parados por técnico.
- Filtros por período, técnico, setor, categoria e tipo.

**Usuários e segurança**
- Perfis: solicitante, técnico e administrador (detalhes abaixo).
- Entrada com matrícula (gerada pelo sistema) e senha.
- Senha temporária gerada pelo sistema e troca obrigatória no primeiro acesso.
- Bloqueio de login por 15 minutos após 5 senhas erradas seguidas.
- Menor privilégio na gestão de contas: técnicos só cadastram e alteram solicitantes; perfis de
  técnico e administrador só são concedidos (e essas contas só são alteradas) por um administrador.
- Log de auditoria das contas (criação, mudança de perfil, reset/troca de senha, link de ativação,
  ativação/desativação e tentativas negadas) no console, sem nunca registrar senhas.
- Sessão encerrada após 30 minutos sem uso e ao fechar o navegador.
- Em produção: HTTPS com HSTS, cookies seguros e logs de erro.

## Perfis de usuário

| Perfil | O que pode fazer |
|---|---|
| **Solicitante** | Abre chamados e acompanha apenas os próprios; responde, reabre e avalia |
| **Técnico** | Atende a fila, gerencia ativos, cadastra e gerencia solicitantes, vê a visão operacional dos indicadores |
| **Administrador** | Tudo do técnico + contas de técnicos e administradores, catálogo de serviços, SLA, setores, exclusão de ativos e visão executiva |

Existe ainda o **superadministrador** (concedido apenas pelo admin do Django), que não aparece na
lista de usuários e não pode ser alterado pela aplicação.

## Estrutura do projeto

```
backend/
├── config/        # settings, urls raiz, wsgi
├── core/          # mixins de permissão (RBAC), middlewares (troca de senha, sessão inativa), filtros de template
├── usuarios/      # usuário customizado (perfil, matrícula, setor), setores, login e gestão de usuários
├── chamados/      # catálogo, SLA, chamados, procedimentos, log de eventos e todo o fluxo de atendimento
├── ativos/        # ativos e movimentações (trilha de auditoria)
├── indicadores/   # painel de gestão; todas as fórmulas em metricas.py
├── templates/     # templates HTML por app
├── static/        # CSS próprio
└── tests/         # testes automatizados, separados por área
docs/melhorias-itil.md   # análise ITIL: o que já atende e melhorias propostas
```

## Rodando localmente

Pré-requisito: **Python 3.11+**. Localmente o banco é um arquivo SQLite (`backend/db.sqlite3`), criado
pelo `migrate`; para usar um PostgreSQL, preencha as variáveis `DB_*` no `.env`.

```bash
# na raiz do projeto
python -m venv venv
venv\Scripts\activate          # Windows (cmd/PowerShell)
source venv/Scripts/activate   # Windows (Git Bash)
source venv/bin/activate       # Linux/Mac

cd backend
pip install -r requirements-dev.txt   # dependências da aplicação + ferramentas de teste
cp .env.example .env
python manage.py migrate              # cria o db.sqlite3 com os dados iniciais
python manage.py createsuperuser      # escolha uma matrícula livre de 6 números (ex.: 100100)
python manage.py runserver
```

No Windows, depois da instalação, basta dar duplo clique em `run.bat`, na raiz do projeto.

Acesse http://127.0.0.1:8000/usuarios/login/. Técnicos e administradores entram na fila de
chamados e solicitantes vão direto para a abertura de chamado. O admin do Django fica em `/admin/`.

As migrations já criam dados iniciais: catálogo de serviços, prazos de SLA, setores e alguns
chamados e usuários de demonstração.

### Variáveis do `.env`

| Variável | Para que serve | Padrão |
|---|---|---|
| `SECRET_KEY` | Chave secreta do Django. Com `DEBUG=False` é obrigatória e forte (50+ caracteres), senão o Django não sobe | valor de desenvolvimento (só com `DEBUG=True`) |
| `DEBUG` | Modo de desenvolvimento | `True` |
| `ALLOWED_HOSTS` / `CSRF_TRUSTED_ORIGINS` | Domínios aceitos | `localhost,127.0.0.1` / vazio |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | PostgreSQL local (sem `DB_NAME`, usa SQLite) | vazio, `postgres`, `postgres`, `localhost`, `5432` |
| `DATABASE_URL` | Banco de produção; tem prioridade sobre as `DB_*` | — |
| `LOGIN_RAPIDO` | Só para testes locais: botões "Entrar como..." sem senha. Só funciona com `DEBUG=True` | `False` |
| `SESSAO_INATIVIDADE_MINUTOS` | Minutos sem uso até a sessão expirar | `30` |
| `LOG_LEVEL` | Nível dos logs do Django | `WARNING` |
| `DEMO` | Libera a simulação de demonstração (`simular_demo`) | `False` |

## Testes

```bash
cd backend
python manage.py test                              # suíte completa
python manage.py test tests.chamados.test_sla      # um módulo
coverage run manage.py test && coverage report     # com cobertura
```

São cerca de 290 testes em `backend/tests/`, separados por área (SLA, códigos, fluxo de
atendimento, fechamento, atribuição concorrente, permissões, fila, catálogo, ativos, usuários,
indicadores e segurança), com cobertura de 99%. As fórmulas dos indicadores são conferidas contra
um cenário com resultados calculados à mão.

A cada push na `master` e em cada pull request, o **GitHub Actions** sobe um PostgreSQL, verifica
o projeto e as migrations e roda a suíte com cobertura (`.github/workflows/testes.yml`).

## Deploy (Render + Neon)

A demonstração online usa só planos gratuitos: o site no [Render](https://render.com) e o banco
PostgreSQL no [Neon](https://neon.tech). O arquivo `render.yaml`, na raiz, descreve o serviço; todo
push na `master` gera um deploy automático.

1. **Banco (Neon):** crie um projeto e copie, em *Connection Details*, a connection string
   **direta** (com *Connection pooling* desligado), que termina em `?sslmode=require`.
2. **Site (Render):** *New > Blueprint*, escolha este repositório e preencha as variáveis pedidas:

| Variável de ambiente | Valor |
|---|---|
| `DATABASE_URL` | a connection string do Neon |
| `SECRET_KEY` | valor aleatório (obrigatório; chave ausente ou fraca impede a subida): `python -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `DJANGO_SUPERUSER_USERNAME` / `_PASSWORD` / `_EMAIL` | administrador inicial (usado só para criá-lo; a matrícula dele aparece no log da inicialização) |

`DEBUG=False` e a versão do Python já vêm do `render.yaml`. O domínio `*.onrender.com` do serviço
é aceito automaticamente (variável `RENDER_EXTERNAL_HOSTNAME`, definida pelo próprio Render), então
`ALLOWED_HOSTS` e `CSRF_TRUSTED_ORIGINS` só são necessárias para um domínio próprio. O IP do cliente,
usado no bloqueio de login, vem do cabeçalho `X-Forwarded-For` (mude com `CABECALHO_IP_CLIENTE` em
outra hospedagem).

A cada inicialização, `backend/start.sh` roda `collectstatic`, aplica as migrations, cria o
administrador inicial **apenas se ele ainda não existir** (`python manage.py garantir_admin_inicial`;
uma conta existente nunca é alterada, então a senha trocada depois pelo sistema é preservada) e sobe
o gunicorn. Para recuperar o acesso a essa conta, use `python manage.py changepassword <matrícula>` no
*Shell* do serviço. Os logs de erro e de auditoria das contas aparecem na aba **Logs** do serviço.

No plano gratuito o serviço "dorme" depois de uns 15 minutos sem acesso; o primeiro acesso seguinte
leva cerca de um minuto para acordar. Para uma apresentação, abra o link um pouco antes.

### Simulação para demonstração

O comando `python manage.py simular_demo` executa um "passo" de um dia de trabalho simulado:
solicitantes fictícios (login `demo.*`) abrem chamados e técnicos fictícios os atendem, pedem
informação, fecham; os solicitantes respondem, avaliam e às vezes reabrem. A simulação nunca mexe em
chamados de pessoas reais e só roda com `DEMO=True` ou `--forcar` (ex.:
`python manage.py simular_demo --forcar --passos 20`). Não fica agendada: rode quando quiser
movimentar a fila e o painel de indicadores.

**Cenários de validação.** `python manage.py simular_cenario --chamados 100 --repeticoes 3 --csv resultado.csv`
simula cada cenário do início ao fim com um relógio simulado (10 minutos por passo, poucos segundos
de execução), calcula os indicadores com o mesmo código do painel e mostra uma tabela com as
repetições, a média e o desvio padrão. Roda dentro de uma transação desfeita no final: nada fica
gravado. Só roda localmente (`DEBUG=True`).

**Fila do sistema × FIFO.** `python manage.py comparar_filas --chamados 100 --repeticoes 3 --cargas 0.8,1.0,1.2 --csv filas.csv`
compara a ordenação da fila do sistema (prazo de SLA mais próximo primeiro) com FIFO (ordem de
chegada): uma equipe de 3 técnicos atende, um chamado por vez, exatamente os mesmos chamados nas duas
políticas, em várias cargas de trabalho (utilização da equipe; acima de 100% a fila cresce, como num
pico). Mostra nível de serviço e espera por prioridade. Com `--tecnicos 5 --expediente 8-17`, a equipe
só atende em horário comercial (segunda a sexta) enquanto os chamados continuam chegando 24 h, e a tabela
separa os críticos abertos dentro e fora do expediente. Também só roda localmente e não grava nada.

### Backup do banco de produção

`backup_banco.bat`, na raiz do projeto, salva um `.dump` de um banco Postgres hospedado em
`Documents\tcc_backups`. O script pede a URL de conexão do banco (no Neon, em *Connection Details*).
Para restaurar num banco local ou levar os dados para outro banco (como o Neon):

```bash
createdb tcc_restaurado
pg_restore --no-owner --no-acl -d tcc_restaurado caminho\do\arquivo.dump
pg_restore --no-owner --no-acl -d "URL_DO_NEON" caminho\do\arquivo.dump
```

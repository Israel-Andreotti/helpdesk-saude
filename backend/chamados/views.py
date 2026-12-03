import re

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import models, transaction
from django.db.models import (
    Case, DateTimeField, DurationField, ExpressionWrapper, F, FloatField, Func, IntegerField, ProtectedError,
    Value, When,
)
from django.db.models.functions import Coalesce, NullIf
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.generic import CreateView, DetailView, ListView, UpdateView, View

from ativos.models import Ativo, MovimentacaoAtivo
from core.mixins import AdministradorRequiredMixin, AtendenteRequiredMixin, BuscaObrigatoriaMixin
from usuarios.ativacao import gerar_link_ativacao
from usuarios.models import Setor, Usuario, padronizar_nome

from .forms import (
    CategoriaForm,
    ChamadoCreateForm,
    ProcedimentoEntryForm,
    SLAPrioridadeForm,
    SubcategoriaForm,
)
from .models import (
    PREFIXO_CODIGO, Categoria, Chamado, EventoChamado, Impacto, Prioridade, ProcedimentoEntry, SLAPrioridade,
    SolicitacaoUsuario, Subcategoria, TipoChamado, formatar_codigo,
)

# Ordem de urgência (mais urgente primeiro) e descrição curta de cada prioridade,
# usadas na tela do catálogo de serviços.
PRIORIDADE_ORDEM = {'critica': 0, 'alta': 1, 'media': 2, 'baixa': 3}
PRIORIDADE_DESCRICOES = {
    'critica': 'Sistema fora do ar ou impacto crítico no atendimento',
    'alta': 'Funcionalidade essencial comprometida',
    'media': 'Impacto moderado no trabalho do solicitante',
    'baixa': 'Sem impacto imediato na operação',
}


class ChamadoEditavelMixin:
    """Bloqueia ações em chamados já fechados, mesmo via POST direto."""

    def dispatch(self, request, *args, **kwargs):
        chamado = get_object_or_404(Chamado, pk=kwargs['pk'])
        if chamado.encerrado:
            messages.error(request, 'Este chamado já foi fechado e não pode mais ser alterado.')
            return redirect('chamados:detail', pk=chamado.pk)
        return super().dispatch(request, *args, **kwargs)


# Urgência do SLA: SLA correndo antes de pausado (aguardando o solicitante vai pro fim) e, depois,
# o prazo mais próximo — estourados ficam no topo e a prioridade entra por tabela (crítico tem
# prazo bem menor que baixa). Também é o desempate das demais ordenações.
ORDEM_URGENCIA = ('sla_pausado_ordem', F('prazo_sla').asc(nulls_last=True), 'criado_em')

# Opções do seletor "Ordenar por" da fila: chave -> (rótulo, ordenação).
ORDENACOES_CHAMADO = {
    'urgencia': ('Urgência do SLA', ORDEM_URGENCIA),
    'consumido': ('Prazo SLA (% consumido)', (F('sla_consumido').desc(nulls_last=True),) + ORDEM_URGENCIA),
    'categoria': ('Categoria', ('categoria__nome', 'subcategoria__nome') + ORDEM_URGENCIA),
    'prioridade': ('Prioridade', ('prioridade_ordem',) + ORDEM_URGENCIA),
    'recentes': ('Mais recentes', ('-criado_em',)),
    'antigos': ('Mais antigos', ('criado_em',)),
}


# Colunas da fila da equipe, na ordem padrão: chave -> rótulo. Cada técnico pode ocultar e reordenar
# (menu "Colunas" e arrastando o cabeçalho), salvo em Usuario.colunas_fila; o código do chamado é fixo.
COLUNAS_FILA = {
    'codigo': 'Chamado',
    'prioridade': 'Prioridade',
    'impacto': 'Impacto',
    'status': 'Status',
    'titulo': 'Título',
    'setor': 'Setor',
    'solicitante': 'Solicitante',
    'tecnico': 'Técnico',
    'criado_em': 'Criado em',
    'prazo_sla': 'Prazo SLA',
}
COLUNA_FILA_FIXA = 'codigo'


def preferencia_colunas_fila(ordem=(), ocultas=()):
    """Normaliza uma escolha de colunas: ignora chaves desconhecidas e repetidas, completa as que
    faltarem na posição padrão e mantém a coluna fixa visível e em primeiro lugar."""
    ordem = [c for c in dict.fromkeys(ordem) if c in COLUNAS_FILA and c != COLUNA_FILA_FIXA]
    padrao = [c for c in COLUNAS_FILA if c != COLUNA_FILA_FIXA]
    for i, coluna in enumerate(padrao):
        if coluna in ordem:
            continue
        # Coluna que falta: entra logo após a que a antecede no padrão, se esta estiver na ordem (ex.:
        # coluna criada depois que o usuário salvou a ordem); senão, no fim.
        anterior = padrao[i - 1] if i else None
        ordem.insert(ordem.index(anterior) + 1 if anterior in ordem else len(ordem), coluna)
    ocultas = [c for c in dict.fromkeys(ocultas) if c in COLUNAS_FILA and c != COLUNA_FILA_FIXA]
    return {'ordem': ordem, 'ocultas': ocultas}


def colunas_fila(usuario=None):
    """Colunas da fila na ordem escolhida pelo usuário (padrão se ele não escolheu ou é None)."""
    preferencia = (usuario.colunas_fila if usuario else None) or {}
    preferencia = preferencia_colunas_fila(preferencia.get('ordem', ()), preferencia.get('ocultas', ()))
    return [
        {'chave': chave, 'rotulo': COLUNAS_FILA[chave], 'visivel': chave not in preferencia['ocultas'],
         'fixa': chave == COLUNA_FILA_FIXA}
        for chave in [COLUNA_FILA_FIXA] + preferencia['ordem']
    ]


class Segundos(Func):
    """Duração (interval do PostgreSQL) em segundos."""

    template = 'EXTRACT(EPOCH FROM %(expressions)s)'
    output_field = FloatField()


def anotacao_sla_consumido():
    """Fração do SLA já consumida (1.0 = 100%), calculada no banco com a mesma regra de
    Chamado.sla_percentual: descontando as pausas e congelada enquanto o chamado está pausado."""
    referencia = Coalesce('sla_pausado_em', Value(timezone.now(), output_field=DateTimeField()))
    decorrido = Segundos(ExpressionWrapper(referencia - F('criado_em'), output_field=DurationField()))
    total = Segundos(ExpressionWrapper(F('prazo_sla') - F('criado_em'), output_field=DurationField()))
    pausado = Segundos(F('sla_tempo_pausado'))
    return ExpressionWrapper((decorrido - pausado) / NullIf(total - pausado, 0), output_field=FloatField())


def versao_fila():
    """Identificador do estado da fila da equipe (chamados em aberto): muda quando um chamado entra,
    sai ou é alterado (atribuído, status...). A página da fila compara periodicamente e recarrega."""
    dados = Chamado.objects.exclude(status=Chamado.Status.FECHADO).aggregate(
        total=models.Count('pk'), ultimo=models.Max('atualizado_em'), maior_id=models.Max('pk')
    )
    ultimo = dados['ultimo'].timestamp() if dados['ultimo'] else 0
    return f"{dados['total']}-{dados['maior_id'] or 0}-{ultimo:.6f}"


def filtro_busca_chamado(termo):
    """Busca pelo título ou pelo código: aceita "INC000007", "inc7", "REQ12" ou só o número
    ("7" encontra INC000007 e REQ000007)."""
    filtro = models.Q(titulo__icontains=termo)
    codigo = re.fullmatch(r'#?\s*(INC|REQ)?\s*0*(\d+)', termo, re.IGNORECASE)
    if codigo:
        prefixo, numero = (codigo.group(1) or '').upper(), int(codigo.group(2))
        tipos = [t for t, p in PREFIXO_CODIGO.items() if not prefixo or p == prefixo]
        filtro |= models.Q(codigo__in=[formatar_codigo(t, numero) for t in tipos])
    return filtro


class ChamadoListView(LoginRequiredMixin, ListView):
    model = Chamado
    template_name = 'chamados/chamado_list.html'
    context_object_name = 'chamados'
    paginate_by = 20

    CHAVE_SESSAO_ORDEM = 'fila_chamados_ordem'

    def get_aba(self):
        """Solicitante vê "Meus chamados" em duas abas: em aberto (padrão) e fechados."""
        if not self.request.user.is_solicitante():
            return None
        return 'fechados' if self.request.GET.get('aba') == 'fechados' else 'abertos'

    def get_ordem(self):
        """Ordenação da fila. A escolhida pelo usuário fica guardada na sessão, para continuar valendo
        ao recarregar a página ou voltar para a fila (até o logout). Sem escolha, o padrão é urgência
        para a equipe e mais recentes para o solicitante."""
        sessao = self.request.session
        ordem = self.request.GET.get('ordem', '')
        if ordem in ORDENACOES_CHAMADO:
            if sessao.get(self.CHAVE_SESSAO_ORDEM) != ordem:
                sessao[self.CHAVE_SESSAO_ORDEM] = ordem
            return ordem
        ordem = sessao.get(self.CHAVE_SESSAO_ORDEM, '')
        if ordem in ORDENACOES_CHAMADO:
            return ordem
        return 'recentes' if self.request.user.is_solicitante() else 'urgencia'

    def get_queryset(self):
        usuario = self.request.user
        qs = Chamado.objects.select_related(
            'solicitante', 'solicitante__setor', 'atendente', 'atendente__setor', 'categoria', 'subcategoria', 'setor'
        )
        if usuario.is_solicitante():
            qs = qs.filter(solicitante=usuario)
            if self.get_aba() == 'fechados':
                qs = qs.filter(status=Chamado.Status.FECHADO)
            else:
                qs = qs.exclude(status=Chamado.Status.FECHADO)
        else:
            # Fila de trabalho do técnico: só chamados ainda em aberto.
            qs = qs.exclude(status=Chamado.Status.FECHADO)

        qs = qs.annotate(
            sla_pausado_ordem=Case(When(sla_pausado_em__isnull=False, then=1), default=0, output_field=IntegerField()),
            prioridade_ordem=Case(
                *[When(prioridade=valor, then=posicao) for valor, posicao in PRIORIDADE_ORDEM.items()],
                default=99,
                output_field=IntegerField(),
            ),
            sla_consumido=anotacao_sla_consumido(),
        ).order_by(*ORDENACOES_CHAMADO[self.get_ordem()][1])

        termo = self.request.GET.get('q', '').strip()
        if termo:
            qs = qs.filter(filtro_busca_chamado(termo))

        status = self.request.GET.get('status', '').strip()
        if status:
            qs = qs.filter(status=status)

        categoria_id = self.request.GET.get('categoria', '').strip()
        if categoria_id:
            qs = qs.filter(categoria_id=categoria_id)

        tipo = self.request.GET.get('tipo', '').strip()
        if tipo in TipoChamado.values:
            qs = qs.filter(tipo=tipo)

        if not usuario.is_solicitante():
            impacto = self.request.GET.get('impacto', '').strip()
            if impacto in Impacto.values:
                qs = qs.filter(impacto=impacto)
            atendente_id = self.request.GET.get('atendente', '').strip()
            if atendente_id:
                qs = qs.filter(atendente_id=atendente_id)

        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        usuario = self.request.user
        context['q'] = self.request.GET.get('q', '')
        context['status_selecionado'] = self.request.GET.get('status', '')
        context['categoria_selecionada'] = self.request.GET.get('categoria', '')
        context['tipo_selecionado'] = self.request.GET.get('tipo', '')
        context['tipo_choices'] = TipoChamado.choices
        context['impacto_selecionado'] = self.request.GET.get('impacto', '')
        context['impacto_choices'] = Impacto.choices
        # A fila da equipe não mostra fechados (eles ficam no histórico), então o filtro também não
        # oferece essa opção; o solicitante vê os próprios fechados em "Meus chamados".
        # Fechados ficam no histórico (equipe) ou na aba "Fechados" (solicitante): o filtro de status
        # só oferece os status em aberto.
        context['status_choices'] = [
            (valor, rotulo) for valor, rotulo in Chamado.Status.choices if valor != Chamado.Status.FECHADO
        ]
        context['aba'] = self.get_aba()
        if usuario.is_solicitante():
            meus = Chamado.objects.filter(solicitante=usuario)
            context['total_fechados'] = meus.filter(status=Chamado.Status.FECHADO).count()
            context['total_abertos'] = meus.exclude(status=Chamado.Status.FECHADO).count()
        context['categorias'] = Categoria.objects.order_by('ordem', 'nome')
        context['ordem_selecionada'] = self.get_ordem()
        context['ordenacoes'] = [(chave, rotulo) for chave, (rotulo, _) in ORDENACOES_CHAMADO.items()]
        # Filtros atuais (sem a página) para os links de paginação não perderem a busca/ordem.
        parametros = self.request.GET.copy()
        parametros.pop('page', None)
        context['filtros_querystring'] = parametros.urlencode()
        if not usuario.is_solicitante():
            context['versao_fila'] = versao_fila()
        if usuario.is_solicitante():
            # Independe de filtro/paginação: alimenta o pop-up e o aviso de "precisa da sua resposta".
            context['pendencias_solicitante'] = list(
                Chamado.objects.filter(
                    solicitante=usuario, status=Chamado.Status.AGUARDANDO_SOLICITANTE
                ).order_by('sla_pausado_em')
            )
            context['fechados_para_avaliar'] = list(Chamado.fechados_para_avaliar(usuario))
            context['acessos_prontos'] = list(SolicitacaoUsuario.links_prontos(usuario))
            context['prazo_reabertura'] = Chamado.prazo_reabertura_display()
        # O solicitante sempre vê as colunas padrão; só a equipe personaliza.
        context['colunas'] = colunas_fila(None if usuario.is_solicitante() else usuario)
        if usuario.is_solicitante():  # o impacto é informação para a equipe; o solicitante já sabe o que informou
            context['colunas'] = [c for c in context['colunas'] if c['chave'] != 'impacto']
        context['colunas_padrao'] = list(COLUNAS_FILA.items())
        if not usuario.is_solicitante():
            context['atendente_selecionado'] = self.request.GET.get('atendente', '')
            context['tecnicos'] = usuario.__class__.objects.filter(
                perfil__in=[usuario.Perfil.ATENDENTE, usuario.Perfil.ADMINISTRADOR]
            ).order_by('first_name', 'username')
        return context


class ChamadoColunasFilaView(AtendenteRequiredMixin, View):
    """Salva as colunas da fila do técnico (chamado pelo JS da fila, sem recarregar a página).
    POST: `ordem` e `ocultas` (listas de chaves) ou `restaurar=1` para voltar ao padrão."""

    def post(self, request):
        usuario = request.user
        if request.POST.get('restaurar'):
            usuario.colunas_fila = {}
        else:
            usuario.colunas_fila = preferencia_colunas_fila(
                request.POST.getlist('ordem'), request.POST.getlist('ocultas')
            )
        usuario.save(update_fields=['colunas_fila'])
        return JsonResponse({'colunas': colunas_fila(usuario)})


class ChamadoNovoLinkAtivacaoView(AtendenteRequiredMixin, ChamadoEditavelMixin, View):
    """Pedido de novo usuário: gera um novo link de ativação (ex.: o anterior expirou). O link antigo
    deixa de valer na hora."""

    @transaction.atomic
    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk)
        solicitacao = SolicitacaoUsuario.objects.select_related('usuario').filter(chamado=chamado).first()
        if not solicitacao or not solicitacao.usuario:
            messages.error(request, 'Este chamado não tem um usuário criado para ativar.')
        elif solicitacao.ativado_em:
            messages.info(request, 'Esta conta já foi ativada.')
        else:
            solicitacao.link_ativacao = gerar_link_ativacao(solicitacao.usuario, por=request.user)
            solicitacao.link_gerado_em = timezone.now()
            solicitacao.save(update_fields=['link_ativacao', 'link_gerado_em'])
            chamado.registrar_evento(
                EventoChamado.Tipo.USUARIO_CRIADO, request.user,
                f'Gerou um novo link de ativação para "{solicitacao.usuario.username}" (o anterior deixou de valer).',
            )
            messages.success(request, 'Novo link de ativação gerado. O gestor já pode copiá-lo no chamado.')
        return redirect('chamados:detail', pk=pk)


class ChamadoHistoricoView(AtendenteRequiredMixin, BuscaObrigatoriaMixin, ListView):
    template_name = 'chamados/chamado_historico.html'
    context_object_name = 'chamados'
    paginate_by = 20
    queryset = Chamado.objects.select_related(
        'solicitante', 'solicitante__setor', 'atendente', 'atendente__setor', 'categoria', 'subcategoria'
    ).filter(status=Chamado.Status.FECHADO).order_by('-atualizado_em')

    def filtrar(self, qs):
        termo = self.filtro('q')
        if termo:
            qs = qs.filter(
                filtro_busca_chamado(termo)
                | models.Q(descricao__icontains=termo)
                | models.Q(solicitante__username__icontains=termo)
                | models.Q(solicitante__first_name__icontains=termo)
                | models.Q(solicitante__last_name__icontains=termo)
            )
        if self.filtro('tipo') in TipoChamado.values:
            qs = qs.filter(tipo=self.filtro('tipo'))
        if self.filtro('prioridade') in Prioridade.values:
            qs = qs.filter(prioridade=self.filtro('prioridade'))
        for campo in ('categoria', 'setor', 'atendente'):
            valor = self.filtro_id(campo)
            if valor:
                qs = qs.filter(**{f'{campo}_id': valor})
        de, ate = self.filtro_data('de'), self.filtro_data('ate')
        if de:
            qs = qs.filter(fechado_em__date__gte=de)
        if ate:
            qs = qs.filter(fechado_em__date__lte=ate)
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['tipo_choices'] = TipoChamado.choices
        context['prioridade_choices'] = Prioridade.choices
        context['categorias'] = Categoria.objects.order_by('ordem', 'nome')
        context['setores'] = Setor.objects.order_by('nome')
        context['tecnicos'] = Usuario.objects.filter(
            perfil__in=[Usuario.Perfil.ATENDENTE, Usuario.Perfil.ADMINISTRADOR]
        ).order_by('first_name', 'username')
        return context


class ChamadoDetailView(LoginRequiredMixin, DetailView):
    model = Chamado
    template_name = 'chamados/chamado_detail.html'
    context_object_name = 'chamado'

    def get_queryset(self):
        usuario = self.request.user
        qs = Chamado.objects.select_related('solicitante', 'atendente', 'categoria', 'subcategoria')
        if usuario.is_solicitante():
            return qs.filter(solicitante=usuario)
        return qs

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        # O técnico responsável abriu o chamado: a resposta do solicitante deixa de ser "nova".
        # update() direto para não mexer em atualizado_em.
        if self.object.resposta_solicitante_em and self.object.atendente_id == request.user.pk:
            Chamado.objects.filter(pk=self.object.pk).update(resposta_solicitante_em=None)
        return response

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['pode_gerenciar'] = self.request.user.is_authenticated and not self.request.user.is_solicitante()
        context['pode_editar'] = context['pode_gerenciar'] and not self.object.encerrado
        # Pedido de novo usuário: dados do funcionário e o link de ativação (visível ao gestor e à equipe).
        solicitacao = SolicitacaoUsuario.objects.select_related('usuario', 'setor').filter(chamado=self.object).first()
        context['solicitacao_usuario'] = solicitacao
        if solicitacao and solicitacao.link_ativacao and not solicitacao.link_expirado:
            context['link_ativacao'] = self.request.build_absolute_uri(solicitacao.link_ativacao)
        context['dias_reabertura'] = Chamado.prazo_reabertura_display()
        if self.object.encerrado and not self.object.atendente_id:
            # Só chamados antigos (hoje não se encerra sem técnico): mostra quem fechou no lugar do
            # "Não atribuído" — o sistema (fechamento automático) ou quem encerrou.
            evento = self.object.eventos.filter(
                tipo__in=[EventoChamado.Tipo.FECHADO, EventoChamado.Tipo.RESOLVIDO]
            ).select_related('autor').order_by('-criado_em').first()
            context['fechado_sem_tecnico'] = {
                'automatico': evento is not None and evento.autor is None,
                'por': evento.autor_display if evento and evento.autor else '',
            }
        if context['pode_gerenciar']:
            context['procedimento_form'] = ProcedimentoEntryForm(initial={'tipo': 'publico'})
            context['procedimentos'] = self.object.procedimentos.select_related('autor')
            Usuario = self.request.user.__class__
            # Só técnicos ativos podem receber chamados (usuário desativado não entra no sistema).
            context['tecnicos'] = Usuario.objects.filter(
                perfil__in=[Usuario.Perfil.ATENDENTE, Usuario.Perfil.ADMINISTRADOR], is_active=True
            ).order_by('first_name', 'username')
            context['movimentacoes_pendentes'] = self.object.movimentacoes_ativo.filter(
                status=MovimentacaoAtivo.Status.PENDENTE
            ).select_related('ativo', 'setor_destino', 'funcionario_destino')
            context['movimentacoes_efetivadas'] = self.object.movimentacoes_ativo.filter(
                status=MovimentacaoAtivo.Status.EFETIVADA
            ).select_related('ativo', 'setor_origem', 'setor_destino', 'funcionario_origem', 'funcionario_destino')
            context['funcionarios_atribuiveis'] = funcionarios_atribuiveis(self.object.setor)
        else:
            # Solicitante vê procedimentos públicos e as próprias respostas, nunca as notas internas.
            context['procedimentos'] = self.object.procedimentos.exclude(
                tipo=ProcedimentoEntry.Tipo.INTERNO
            ).select_related('autor')
            context['pode_responder'] = self.object.status == Chamado.Status.AGUARDANDO_SOLICITANTE
            context['pode_reabrir'] = self.object.pode_reabrir
            context['pode_avaliar'] = self.object.status == Chamado.Status.FECHADO and self.object.avaliacao is None
            context['abrir_avaliacao'] = context['pode_avaliar'] and self.request.GET.get('avaliar') == '1'
            if context['pode_responder']:
                # Última orientação pública da equipe: é o que o solicitante precisa responder.
                context['pedido_tecnico'] = self.object.procedimentos.filter(
                    tipo=ProcedimentoEntry.Tipo.PUBLICO
                ).select_related('autor').last()

        # Linha do tempo: procedimentos (conteúdo) + eventos do ciclo de vida, em ordem cronológica.
        # A abertura vira o cabeçalho da descrição (primeira mensagem), não um item separado.
        eventos = list(self.object.eventos.select_related('autor'))
        if not context['pode_gerenciar']:
            eventos = [e for e in eventos if e.publico]
        aberturas = [e for e in eventos if e.tipo == EventoChamado.Tipo.ABERTURA]
        context['evento_abertura'] = aberturas[0] if aberturas else None
        itens = [('procedimento', p) for p in context['procedimentos']]
        itens += [('evento', e) for e in eventos if e.tipo != EventoChamado.Tipo.ABERTURA]
        # Momento em que o prazo de SLA venceu, como marco na linha do tempo.
        vencido_em = self.object.momento_sla_vencido
        if vencido_em:
            # Se venceu esperando um fornecedor, o item diz qual (o SLA não pausa nessa espera).
            na_espera = self.object.sla_vencido_aguardando_fornecedor
            itens.append(('sla_vencido', {'criado_em': vencido_em, 'fornecedor': na_espera[0] if na_espera else ''}))
        context['linha_do_tempo'] = sorted(itens, key=lambda item: (
            item[1]['criado_em'] if isinstance(item[1], dict) else item[1].criado_em
        ))
        return context


class ChamadoCreateView(LoginRequiredMixin, CreateView):
    model = Chamado
    form_class = ChamadoCreateForm
    template_name = 'chamados/chamado_form.html'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['usuario'] = self.request.user
        return kwargs

    def form_valid(self, form):
        form.instance.solicitante = self.request.user
        form.instance.titulo = form.instance.subcategoria.nome
        response = super().form_valid(form)
        chamado = self.object
        chamado.registrar_evento(EventoChamado.Tipo.ABERTURA, self.request.user, chamado.descricao_abertura())
        if form.pede_usuario:
            dados = form.cleaned_data
            SolicitacaoUsuario.objects.create(
                chamado=chamado,
                first_name=padronizar_nome(dados['novo_first_name']),
                last_name=padronizar_nome(dados['novo_last_name'], continuacao=True),
                email=dados['novo_email'],
                telefone=dados['novo_telefone'],
                # O funcionário entra no setor do gestor que pediu (ou no setor do chamado, se o gestor não tiver).
                setor=self.request.user.setor or chamado.setor,
            )
        messages.success(self.request, 'Chamado aberto com sucesso.')
        return response

    def get_success_url(self):
        return reverse_lazy('chamados:detail', kwargs={'pk': self.object.pk})


class ChamadoPegarView(AtendenteRequiredMixin, ChamadoEditavelMixin, View):
    """"Atribuir a mim": só vale para chamado sem técnico. A linha é travada (select_for_update) para
    que dois técnicos clicando ao mesmo tempo não troquem o dono um do outro; para mudar o técnico
    de propósito existe o "Reatribuir"."""

    @transaction.atomic
    def post(self, request, pk):
        # Sem select_related: se a requisição esperou a trava, o PostgreSQL relê a linha do chamado já
        # atualizada, mas os dados do técnico vindos no JOIN seriam os da leitura antiga (vazios).
        # Buscando o técnico depois (acesso a chamado.atendente), ele vem atualizado.
        chamado = get_object_or_404(Chamado.objects.select_for_update(of=('self',)), pk=pk)
        if chamado.atendente_id == request.user.pk:
            messages.info(request, 'Este chamado já está com você.')
            return redirect('chamados:detail', pk=pk)
        if chamado.atendente_id:
            nome = chamado.atendente.get_full_name() or chamado.atendente.username
            messages.error(request, f'Este chamado já foi atribuído a {nome}. A fila foi atualizada.')
            return redirect('chamados:list')
        chamado.atribuir(request.user)
        chamado.save()
        chamado.registrar_evento(EventoChamado.Tipo.ATRIBUICAO, request.user, 'Assumiu o chamado.')
        messages.success(request, 'Chamado atribuído a você.')
        return redirect('chamados:detail', pk=pk)


class ProcedimentoEntryCreateView(AtendenteRequiredMixin, ChamadoEditavelMixin, View):
    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk)
        form = ProcedimentoEntryForm(request.POST)
        if form.is_valid():
            entrada = form.save(commit=False)
            entrada.chamado = chamado
            entrada.autor = request.user
            entrada.save()
            if entrada.tipo == ProcedimentoEntry.Tipo.PUBLICO and chamado.primeira_resposta_em is None:
                chamado.registrar_primeira_resposta()
                chamado.save(update_fields=['primeira_resposta_em', 'atualizado_em'])
            messages.success(request, 'Procedimento registrado.')
        else:
            messages.error(request, 'Não foi possível registrar o procedimento.')
        return redirect('chamados:detail', pk=pk)


class ChamadoFecharView(AtendenteRequiredMixin, ChamadoEditavelMixin, View):
    """Técnico terminou o atendimento e encerra o chamado, registrando (obrigatório) as anotações de
    encerramento — o que foi feito —, públicas para o solicitante. Ele ainda pode reabri-lo durante
    Chamado.DIAS_REABERTURA dias e avaliar o atendimento."""

    @transaction.atomic
    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk)
        # Todo chamado fechado tem um responsável: sem técnico atribuído, não encerra.
        if not chamado.atendente_id:
            messages.error(request, 'Atribua o chamado a um técnico antes de encerrá-lo.')
            return redirect('chamados:detail', pk=pk)
        notas = (request.POST.get('notas') or '').strip()
        if not notas:
            messages.error(request, 'Escreva as anotações de encerramento (o que foi feito) para encerrar o chamado.')
            return redirect('chamados:detail', pk=pk)
        ProcedimentoEntry.objects.create(
            chamado=chamado, autor=request.user, tipo=ProcedimentoEntry.Tipo.ENCERRAMENTO, texto=notas
        )
        chamado.fechar()
        chamado.save()
        prazo = 'dentro do prazo de SLA' if chamado.fechado_no_prazo else 'fora do prazo de SLA'
        chamado.registrar_evento(EventoChamado.Tipo.FECHADO, request.user, f'Encerrou o chamado ({prazo}).')

        pendentes = chamado.movimentacoes_ativo.filter(status=MovimentacaoAtivo.Status.PENDENTE).select_related('ativo')
        efetivadas = 0
        for movimentacao in pendentes:
            movimentacao.efetivar()
            chamado.registrar_evento(
                EventoChamado.Tipo.MOVIMENTACAO, request.user,
                f'Efetivou a movimentação de {movimentacao.ativo}: {movimentacao.origem_display} → '
                f'{movimentacao.destino_display}.',
                publico=False,
            )
            efetivadas += 1

        aviso = (
            f'Chamado encerrado. O solicitante pode reabri-lo em até {Chamado.prazo_reabertura_display()}.'
        )
        if efetivadas:
            aviso += f' {efetivadas} movimentação(ões) de ativo efetivada(s).'
        messages.success(request, aviso)
        return redirect('chamados:detail', pk=pk)


class ChamadoReatribuirView(AtendenteRequiredMixin, ChamadoEditavelMixin, View):
    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk)
        Usuario = request.user.__class__
        tecnico_id = request.POST.get('atendente')
        tecnico = Usuario.objects.filter(
            pk=tecnico_id, perfil__in=[Usuario.Perfil.ATENDENTE, Usuario.Perfil.ADMINISTRADOR], is_active=True
        ).first()
        if not tecnico:
            messages.error(request, 'Selecione um técnico válido para atribuir o chamado.')
            return redirect('chamados:detail', pk=pk)
        nome = tecnico.get_full_name() or tecnico.username
        anterior = chamado.atendente
        if anterior and anterior.pk == tecnico.pk:
            messages.info(request, f'{nome} já é o responsável por este chamado.')
            return redirect('chamados:detail', pk=pk)
        chamado.atribuir(tecnico)
        chamado.save()
        # Sem responsável antes é uma atribuição; trocar o responsável é uma reatribuição.
        if anterior:
            chamado.registrar_evento(
                EventoChamado.Tipo.REATRIBUICAO, request.user,
                f'Reatribuiu o chamado de {anterior.get_full_name() or anterior.username} para {nome}.',
            )
            messages.success(request, f'Chamado reatribuído para {nome}.')
        else:
            chamado.registrar_evento(EventoChamado.Tipo.ATRIBUICAO, request.user, f'Atribuiu o chamado a {nome}.')
            messages.success(request, f'Chamado atribuído a {nome}.')
        return redirect('chamados:detail', pk=pk)


class ChamadoAvaliarView(LoginRequiredMixin, View):
    """Avaliação do atendimento pelo solicitante (1 a 5, CSAT), depois que o técnico fechou o
    chamado. Opcional e uma vez por fechamento (reabrir descarta a nota); o comentário, se houver,
    vai para a linha do tempo."""

    @transaction.atomic
    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk, solicitante=request.user)
        if chamado.status != Chamado.Status.FECHADO or chamado.avaliacao is not None:
            messages.info(request, 'Este chamado não pode ser avaliado.')
            return redirect('chamados:detail', pk=pk)
        nota = request.POST.get('avaliacao', '')
        if nota not in {'1', '2', '3', '4', '5'}:
            messages.error(request, 'Escolha de 1 a 5 estrelas para avaliar.')
            return redirect(f"{reverse('chamados:detail', kwargs={'pk': pk})}?avaliar=1")
        comentario = request.POST.get('comentario', '').strip()[:500]
        chamado.avaliacao = int(nota)
        chamado.avaliacao_comentario = comentario
        chamado.save(update_fields=['avaliacao', 'avaliacao_comentario', 'atualizado_em'])
        classificacao = Chamado.CLASSIFICACAO_AVALIACAO[int(nota)][0]
        chamado.registrar_evento(
            EventoChamado.Tipo.AVALIADO, request.user, f'Avaliou o atendimento: {nota} de 5 estrelas ({classificacao}).'
        )
        if comentario:
            ProcedimentoEntry.objects.create(
                chamado=chamado, autor=request.user, tipo=ProcedimentoEntry.Tipo.RESPOSTA,
                texto=f'Comentário da avaliação: {comentario}',
            )
        messages.success(request, 'Obrigado pela avaliação!')
        return redirect('chamados:detail', pk=pk)


class ChamadoReabrirView(LoginRequiredMixin, View):
    """Solicitante informa que o problema não foi resolvido, dentro do prazo de reabertura: o
    chamado volta para o técnico (em andamento), o SLA é retomado e o técnico recebe o aviso de
    nova resposta."""

    @transaction.atomic
    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk, solicitante=request.user)
        if not chamado.pode_reabrir:
            messages.info(
                request,
                f'Este chamado não pode mais ser reaberto (prazo de {Chamado.prazo_reabertura_display()} '
                'após o fechamento). Abra um novo chamado.',
            )
            return redirect('chamados:detail', pk=pk)
        motivo = request.POST.get('texto', '').strip()
        if not motivo:
            messages.error(request, 'Conte o que ainda não foi resolvido antes de reabrir.')
            return redirect('chamados:detail', pk=pk)
        ProcedimentoEntry.objects.create(
            chamado=chamado, autor=request.user, tipo=ProcedimentoEntry.Tipo.RESPOSTA,
            texto=f'Não foi resolvido: {motivo}',
        )
        chamado.reabrir()
        chamado.save()
        chamado.registrar_evento(
            EventoChamado.Tipo.REABERTO, request.user,
            f'Informou que não foi resolvido; chamado reaberto (reabertura nº {chamado.reaberturas}).',
        )
        messages.success(request, 'Chamado reaberto. O técnico vai continuar o atendimento.')
        return redirect('chamados:detail', pk=pk)


class ChamadoAguardarSolicitanteView(AtendenteRequiredMixin, ChamadoEditavelMixin, View):
    """Coloca o chamado em "aguardando solicitante": exige uma mensagem pública dizendo o que
    falta (o solicitante vê) e pausa o SLA até o atendimento ser retomado."""

    @transaction.atomic
    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk)
        if chamado.em_espera:
            messages.info(request, f'Este chamado já está em espera ({chamado.get_status_display().lower()}). '
                                   'Retome o atendimento antes de mudar a espera.')
            return redirect('chamados:detail', pk=pk)
        texto = request.POST.get('texto', '').strip()
        if not texto:
            messages.error(request, 'Descreva o que o solicitante precisa informar ou fazer.')
            return redirect('chamados:detail', pk=pk)

        ProcedimentoEntry.objects.create(
            chamado=chamado, autor=request.user, tipo=ProcedimentoEntry.Tipo.PUBLICO, texto=texto
        )
        if not chamado.atendente_id:
            chamado.atribuir(request.user)
        chamado.registrar_primeira_resposta()
        chamado.pediu_info = True
        chamado.status = Chamado.Status.AGUARDANDO_SOLICITANTE
        chamado.pausar_sla()
        chamado.save()
        chamado.registrar_evento(
            EventoChamado.Tipo.AGUARDANDO, request.user, 'Pausou o atendimento aguardando o solicitante (SLA pausado).'
        )
        messages.success(request, 'Chamado aguardando o solicitante. O SLA está pausado.')
        return redirect('chamados:detail', pk=pk)


class ChamadoAguardarFornecedorView(AtendenteRequiredMixin, ChamadoEditavelMixin, View):
    """Coloca o chamado em "aguardando fornecedor" (operadora, fabricante, prestador). Fornecedor e
    motivo são obrigatórios, o protocolo externo é opcional. O SLA continua contando: o fornecedor
    faz parte da entrega da TI. O evento (público) diz só o fornecedor; motivo e protocolo vão numa
    nota interna."""

    @transaction.atomic
    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk)
        if chamado.em_espera:
            messages.info(request, f'Este chamado já está em espera ({chamado.get_status_display().lower()}). '
                                   'Retome o atendimento antes de mudar a espera.')
            return redirect('chamados:detail', pk=pk)
        fornecedor = request.POST.get('fornecedor', '').strip()[:100]
        motivo = request.POST.get('motivo', '').strip()
        protocolo = request.POST.get('protocolo', '').strip()[:60]
        if not fornecedor or not motivo:
            messages.error(request, 'Informe o fornecedor e o motivo da espera.')
            return redirect('chamados:detail', pk=pk)

        if not chamado.atendente_id:
            chamado.atribuir(request.user)
        chamado.aguardar_fornecedor(fornecedor, protocolo)
        chamado.save()
        nota = f'Aguardando o fornecedor {fornecedor}'
        if protocolo:
            nota += f' (protocolo {protocolo})'
        ProcedimentoEntry.objects.create(
            chamado=chamado, autor=request.user, tipo=ProcedimentoEntry.Tipo.INTERNO,
            texto=f'{nota}. Motivo: {motivo}',
        )
        chamado.registrar_evento(
            EventoChamado.Tipo.AGUARDANDO_FORNECEDOR, request.user,
            f'Colocou o chamado aguardando o fornecedor {fornecedor} (o SLA continua contando).',
        )
        messages.success(request, f'Chamado aguardando o fornecedor {fornecedor}. O SLA continua contando.')
        return redirect('chamados:detail', pk=pk)


class ChamadoRetomarView(AtendenteRequiredMixin, ChamadoEditavelMixin, View):
    """Técnico encerra a espera (pelo solicitante ou por um fornecedor) e volta para "em andamento".
    Se a espera era do solicitante, o SLA volta a contar com o prazo estendido pela pausa."""

    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk)
        if not chamado.em_espera:
            messages.info(request, 'Este chamado não está em espera.')
            return redirect('chamados:detail', pk=pk)
        era_solicitante = chamado.status == Chamado.Status.AGUARDANDO_SOLICITANTE
        fornecedor = chamado.fornecedor_espera
        chamado.retomar_atendimento()
        chamado.save()
        if era_solicitante:
            descricao, aviso = 'Retomou o atendimento (SLA retomado).', 'Atendimento retomado. O SLA voltou a contar.'
        else:
            de = f' do fornecedor {fornecedor}' if fornecedor else ' do fornecedor'
            descricao, aviso = f'Retomou o atendimento após a espera{de}.', 'Atendimento retomado.'
        chamado.registrar_evento(EventoChamado.Tipo.RETOMADO, request.user, descricao)
        messages.success(request, aviso)
        return redirect('chamados:detail', pk=pk)


class ChamadoResponderView(LoginRequiredMixin, ChamadoEditavelMixin, View):
    """Resposta do solicitante a um chamado que aguarda informação dele: registra a resposta na
    linha do tempo, devolve o chamado para "em andamento" e retoma o SLA."""

    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk, solicitante=request.user)
        if chamado.status != Chamado.Status.AGUARDANDO_SOLICITANTE:
            messages.info(request, 'Este chamado não está aguardando uma resposta sua.')
            return redirect('chamados:detail', pk=pk)
        texto = request.POST.get('texto', '').strip()
        if not texto:
            messages.error(request, 'Escreva sua resposta antes de enviar.')
            return redirect('chamados:detail', pk=pk)

        with transaction.atomic():
            ProcedimentoEntry.objects.create(
                chamado=chamado, autor=request.user, tipo=ProcedimentoEntry.Tipo.RESPOSTA, texto=texto
            )
            chamado.status = Chamado.Status.EM_ANDAMENTO
            chamado.retomar_sla()
            chamado.resposta_solicitante_em = timezone.now()  # notifica o técnico responsável
            chamado.save()
            chamado.registrar_evento(
                EventoChamado.Tipo.RESPONDIDO, request.user, 'Respondeu; o chamado voltou para atendimento (SLA retomado).'
            )
        messages.success(request, 'Resposta enviada. O chamado voltou para atendimento.')
        return redirect('chamados:detail', pk=pk)


def validar_movimentacao_ativo(chamado, patrimonio, funcionario_id=None):
    """Regra única da movimentação via chamado, usada tanto na verificação ao vivo quanto no registro.

    Com funcionário informado: ativo disponível na TI -> atribuído ao funcionário (ex.: notebook, celular).
    Sem funcionário:
    - ativo lotado na TI -> entrada no setor do chamado.
    - ativo lotado no setor do chamado, ou atribuído a um funcionário -> devolvido à TI.
    Retorna (ativo, setor_destino, funcionario_destino, erro); `erro` é None quando é permitida."""
    if not patrimonio:
        return None, None, None, 'Informe o número de patrimônio do ativo.'

    ativo = Ativo.objects.select_related('setor', 'funcionario').filter(patrimonio__iexact=patrimonio).first()
    if not ativo:
        return None, None, None, f'Nenhum ativo encontrado com o patrimônio "{patrimonio}".'

    pendente = ativo.movimentacao_pendente
    if pendente:
        if pendente.chamado_id == chamado.pk:
            onde = 'neste chamado'
        elif pendente.chamado:
            onde = f'no chamado {pendente.chamado.codigo}'
        else:
            onde = 'em outro chamado'
        return ativo, None, None, (
            f'O ativo "{ativo}" já tem uma movimentação pendente {onde}, aguardando o fechamento dele.'
        )

    setor_ti = Setor.objects.filter(nome='TI').first()
    if not setor_ti:
        return ativo, None, None, 'Setor "TI" não está cadastrado no sistema.'

    if ativo.funcionario_id:
        lotacao = f'atribuído a {ativo.funcionario.get_full_name() or ativo.funcionario.username}'
    elif ativo.setor_id:
        lotacao = f'lotado em {ativo.setor}'
    else:
        lotacao = 'sem lotação'

    if funcionario_id:
        funcionario = (
            funcionarios_atribuiveis(chamado.setor).filter(pk=funcionario_id).first()
            if str(funcionario_id).isdigit() else None
        )
        if not funcionario:
            return ativo, None, None, f'Selecione na lista um funcionário lotado em {chamado.setor}.'
        if ativo.funcionario_id or ativo.setor_id != setor_ti.pk:
            return ativo, None, None, (
                f'O ativo "{ativo}" está {lotacao}. Para atribuir a um funcionário, ele precisa estar '
                'disponível na TI — devolva-o à TI primeiro.'
            )
        return ativo, None, funcionario, None

    if ativo.funcionario_id:
        return ativo, setor_ti, None, None
    if ativo.setor_id == chamado.setor_id:
        return ativo, setor_ti, None, None
    if ativo.setor_id == setor_ti.pk:
        return ativo, chamado.setor, None, None
    return ativo, None, None, (
        f'O ativo "{ativo}" está {lotacao}, não é possível movimentar por este chamado.'
    )


def funcionarios_atribuiveis(setor):
    """Usuários que podem receber um ativo atribuído por um chamado: só os lotados no setor do
    chamado (ativos e visíveis no sistema)."""
    return Usuario.objects.filter(setor=setor, is_active=True, super_admin=False).order_by(
        'first_name', 'last_name', 'username'
    )


def destino_display(setor, funcionario):
    if funcionario:
        return f'{funcionario.get_full_name() or funcionario.username} (funcionário)'
    return str(setor)


class ChamadoFilaVersaoView(AtendenteRequiredMixin, View):
    """JSON consultado pela página da fila para saber se precisa recarregar."""

    def get(self, request):
        return JsonResponse({'versao': versao_fila()})


class ChamadoNotificacoesView(AtendenteRequiredMixin, View):
    """JSON consultado periodicamente pelo navegador do técnico (base.html) para avisar, sem
    recarregar a página, quando um solicitante respondeu um chamado dele."""

    def get(self, request):
        chamados = Chamado.respostas_nao_vistas(request.user).select_related('solicitante').order_by(
            '-resposta_solicitante_em'
        )
        return JsonResponse({
            'total': len(chamados),
            'itens': [
                {
                    'id': ch.pk,
                    'codigo': ch.codigo,
                    'titulo': ch.titulo,
                    'solicitante': ch.solicitante.get_full_name() or ch.solicitante.username,
                    'em': ch.resposta_solicitante_em.isoformat(),
                    'url': reverse('chamados:detail', kwargs={'pk': ch.pk}),
                }
                for ch in chamados[:10]
            ],
        })


class ChamadoVerificarAtivoView(AtendenteRequiredMixin, ChamadoEditavelMixin, View):
    """Verificação ao vivo (JSON) do patrimônio digitado, antes de registrar a movimentação."""

    def get(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk)
        ativo, setor, funcionario, erro = validar_movimentacao_ativo(
            chamado, request.GET.get('patrimonio', '').strip(), request.GET.get('funcionario', '').strip()
        )
        if erro:
            resposta = {'ok': False, 'mensagem': erro}
            # Movimentação pendente em outro chamado: link para o técnico abrir esse chamado.
            pendente = ativo.movimentacao_pendente if ativo else None
            if pendente and pendente.chamado_id and pendente.chamado_id != chamado.pk:
                resposta['link'] = {
                    'url': reverse('chamados:detail', args=[pendente.chamado_id]),
                    'texto': f'Abrir {pendente.chamado.codigo}',
                }
            return JsonResponse(resposta)
        if ativo.funcionario_id:
            # Devolução: deixa claro que o vínculo com a pessoa será desfeito.
            nome = ativo.funcionario.get_full_name() or ativo.funcionario.username
            mensagem = f'{ativo} será desatribuído de {nome} e devolvido à {setor}.'
        else:
            mensagem = f'{ativo} — {ativo.lotacao_display} → {destino_display(setor, funcionario)}.'
        return JsonResponse({'ok': True, 'mensagem': f'{mensagem} Será efetivada ao encerrar o chamado.'})


class ChamadoMovimentarAtivoView(AtendenteRequiredMixin, ChamadoEditavelMixin, View):
    """Registra a movimentação como PENDENTE a partir só do número de patrimônio (regra em
    validar_movimentacao_ativo). Nada muda de fato até o chamado ser fechado (ver ChamadoFecharView)."""

    def post(self, request, pk):
        chamado = get_object_or_404(Chamado, pk=pk)
        ativo, setor, funcionario, erro = validar_movimentacao_ativo(
            chamado, request.POST.get('patrimonio', '').strip(), request.POST.get('funcionario', '').strip()
        )
        if erro:
            messages.error(request, erro)
            return redirect('chamados:detail', pk=pk)

        MovimentacaoAtivo.objects.create(
            ativo=ativo,
            chamado=chamado,
            setor_origem=ativo.setor,
            funcionario_origem=ativo.funcionario,
            setor_destino=setor,
            funcionario_destino=funcionario,
            realizado_por=request.user,
            status=MovimentacaoAtivo.Status.PENDENTE,
        )
        desatribuir = ''
        if ativo.funcionario_id:
            desatribuir = f' (será desatribuído de {ativo.funcionario.get_full_name() or ativo.funcionario.username})'
        chamado.registrar_evento(
            EventoChamado.Tipo.MOVIMENTACAO, request.user,
            f'Registrou a movimentação de {ativo} para {destino_display(setor, funcionario)} (pendente até o fechamento).',
            publico=False,
        )
        messages.success(
            request,
            f'Movimentação de "{ativo}" para {destino_display(setor, funcionario)}{desatribuir} registrada como '
            'pendente — só será efetivada quando este chamado for fechado.',
        )
        return redirect('chamados:detail', pk=pk)


class CatalogoServicosView(AtendenteRequiredMixin, ListView):
    model = Categoria
    template_name = 'chamados/catalogo_list.html'
    context_object_name = 'categorias'

    def get_queryset(self):
        return Categoria.objects.prefetch_related('subcategorias').order_by('ordem', 'nome')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        slas = sorted(SLAPrioridade.objects.all(), key=lambda sla: PRIORIDADE_ORDEM.get(sla.prioridade, 99))
        for sla in slas:
            sla.descricao = PRIORIDADE_DESCRICOES.get(sla.prioridade, '')
        context['slas'] = slas
        return context


class SLAEditarView(AdministradorRequiredMixin, UpdateView):
    model = SLAPrioridade
    form_class = SLAPrioridadeForm
    template_name = 'chamados/sla_form.html'
    success_url = reverse_lazy('chamados:catalogo')

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, f'SLA de {self.object.get_prioridade_display()} atualizado para {self.object.horas}h.')
        return response


class CategoriaCadastroView(AdministradorRequiredMixin, CreateView):
    model = Categoria
    form_class = CategoriaForm
    template_name = 'chamados/categoria_form.html'

    def form_valid(self, form):
        # A ordem não é mais editável na tela: categoria nova entra no fim do catálogo.
        maior_ordem = Categoria.objects.aggregate(maior=models.Max('ordem'))['maior']
        form.instance.ordem = 0 if maior_ordem is None else maior_ordem + 1
        response = super().form_valid(form)
        messages.success(self.request, f'Categoria "{self.object}" cadastrada. Agora adicione as subcategorias.')
        return response

    def get_success_url(self):
        return reverse('chamados:categoria_editar', kwargs={'pk': self.object.pk})


class CategoriaEditarView(AdministradorRequiredMixin, UpdateView):
    """Edição de uma categoria do catálogo: nome e subcategorias (adicionar, excluir, renomear e trocar
    tipo/prioridade, cada alteração salva na hora) — tudo concentrado aqui, fora da listagem do catálogo."""

    model = Categoria
    form_class = CategoriaForm
    template_name = 'chamados/categoria_editar.html'
    context_object_name = 'categoria'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['subcategorias'] = self.object.subcategorias.order_by('nome')
        context['prioridade_choices'] = Prioridade.choices
        context['tipo_choices'] = TipoChamado.choices
        context.setdefault('subcategoria_form', SubcategoriaForm(categoria=self.object))
        return context

    def form_valid(self, form):
        response = super().form_valid(form)
        messages.success(self.request, f'Categoria "{self.object}" atualizada.')
        return response

    def get_success_url(self):
        return reverse('chamados:categoria_editar', kwargs={'pk': self.object.pk})


class SubcategoriaAdicionarView(AdministradorRequiredMixin, View):
    def post(self, request, pk):
        categoria = get_object_or_404(Categoria, pk=pk)
        form = SubcategoriaForm(request.POST, categoria=categoria)
        if form.is_valid():
            subcategoria = form.save()
            messages.success(request, f'Subcategoria "{subcategoria.nome}" adicionada.')
            return redirect('chamados:categoria_editar', pk=pk)
        # Volta para a tela de edição mostrando os erros e mantendo o que foi digitado.
        return render(request, CategoriaEditarView.template_name, {
            'categoria': categoria,
            'object': categoria,
            'form': CategoriaForm(instance=categoria),
            'subcategorias': categoria.subcategorias.order_by('nome'),
            'prioridade_choices': Prioridade.choices,
            'tipo_choices': TipoChamado.choices,
            'subcategoria_form': form,
        })


class SubcategoriaPrioridadeView(AdministradorRequiredMixin, View):
    """Troca a prioridade padrão de uma subcategoria. Vale para os chamados abertos a partir de
    agora; os já abertos mantêm a prioridade e o SLA com que foram abertos."""

    def post(self, request, pk):
        subcategoria = get_object_or_404(Subcategoria, pk=pk)
        prioridade = request.POST.get('prioridade', '')
        if prioridade not in Prioridade.values:
            messages.error(request, 'Prioridade inválida.')
        elif prioridade != subcategoria.prioridade:
            subcategoria.prioridade = prioridade
            subcategoria.save(update_fields=['prioridade'])
            messages.success(
                request,
                f'Prioridade de "{subcategoria.nome}" alterada para {subcategoria.get_prioridade_display()} '
                '(vale para os próximos chamados).',
            )
        return redirect('chamados:categoria_editar', pk=subcategoria.categoria_id)


class SubcategoriaRenomearView(AdministradorRequiredMixin, View):
    """Corrige o nome de uma subcategoria (campo editável direto na lista da tela da categoria).
    Chamados já abertos mantêm o título com que foram abertos (copiado do nome na abertura)."""

    def post(self, request, pk):
        subcategoria = get_object_or_404(Subcategoria, pk=pk)
        nome = request.POST.get('nome', '').strip()
        tamanho_maximo = Subcategoria._meta.get_field('nome').max_length
        repetido = Subcategoria.objects.filter(
            categoria_id=subcategoria.categoria_id, nome__iexact=nome
        ).exclude(pk=subcategoria.pk).exists()
        if not nome:
            messages.error(request, 'O nome da subcategoria não pode ficar vazio.')
        elif len(nome) > tamanho_maximo:
            messages.error(request, f'O nome da subcategoria pode ter no máximo {tamanho_maximo} caracteres.')
        elif repetido:
            messages.error(request, f'Já existe a subcategoria "{nome}" nesta categoria.')
        elif nome != subcategoria.nome:
            antigo = subcategoria.nome
            subcategoria.nome = nome
            subcategoria.save(update_fields=['nome'])
            messages.success(request, f'Subcategoria "{antigo}" renomeada para "{nome}".')
        return redirect('chamados:categoria_editar', pk=subcategoria.categoria_id)


class SubcategoriaTipoView(AdministradorRequiredMixin, View):
    """Troca o tipo (incidente/requisição) de uma subcategoria. Vale para os chamados abertos a
    partir de agora; os já abertos mantêm o tipo com que foram abertos."""

    def post(self, request, pk):
        subcategoria = get_object_or_404(Subcategoria, pk=pk)
        tipo = request.POST.get('tipo', '')
        if tipo not in TipoChamado.values:
            messages.error(request, 'Tipo inválido.')
        elif tipo != subcategoria.tipo:
            subcategoria.tipo = tipo
            subcategoria.save(update_fields=['tipo'])
            messages.success(
                request,
                f'"{subcategoria.nome}" agora é {subcategoria.get_tipo_display().lower()} (vale para os próximos chamados).',
            )
        return redirect('chamados:categoria_editar', pk=subcategoria.categoria_id)


class SubcategoriaExcluirView(AdministradorRequiredMixin, View):
    def post(self, request, pk):
        subcategoria = get_object_or_404(Subcategoria, pk=pk)
        nome = subcategoria.nome
        try:
            subcategoria.delete()
            messages.success(request, f'Subcategoria "{nome}" excluída.')
        except ProtectedError:
            messages.error(
                request,
                f'Não é possível excluir "{nome}": existem chamados vinculados a ela.',
            )
        return redirect('chamados:categoria_editar', pk=subcategoria.categoria_id)

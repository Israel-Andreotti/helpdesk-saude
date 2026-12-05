from django.contrib import messages
from django.db import transaction
from django.db.models import F, OuterRef, ProtectedError, Q, Subquery
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.generic import CreateView, DetailView, ListView, UpdateView, View

from core.mixins import AdministradorRequiredMixin, AtendenteRequiredMixin, BuscaObrigatoriaMixin
from usuarios.models import Setor

from .forms import AtivoCadastroForm, AtivoEditarForm
from .models import Ativo, Modelo, MovimentacaoAtivo
from .servicos import MovimentacaoInvalida, buscar, cadastrar, devolver, prorrogar


class AtivoListView(AtendenteRequiredMixin, BuscaObrigatoriaMixin, ListView):
    template_name = 'ativos/ativo_list.html'
    context_object_name = 'ativos'
    paginate_by = 25
    queryset = Ativo.objects.select_related('modelo__marca', 'setor', 'funcionario').annotate(
        emprestado_ate=Subquery(MovimentacaoAtivo.emprestimos().filter(ativo=OuterRef('pk')).values('devolver_ate')[:1])
    )
    MARCA_MODELO = ('modelo__marca__nome', 'modelo__nome', 'patrimonio')
    ordenacoes = {
        'marca': ('Marca e modelo', MARCA_MODELO),
        'patrimonio': ('Patrimônio', ('patrimonio',)),
        'tipo': ('Tipo', ('tipo',) + MARCA_MODELO),
        'status': ('Situação', ('status',) + MARCA_MODELO),
        'lotacao': ('Lotação', (
            F('setor__nome').asc(nulls_last=True), 'funcionario__first_name', 'funcionario__last_name',
        ) + MARCA_MODELO),
        'recentes': ('Cadastro mais recente', ('-criado_em', '-pk')),  # pk desempata cadastros no mesmo instante
    }
    ordem_padrao = 'marca'

    def filtrar(self, qs):
        termo = self.filtro('q')
        if termo:
            qs = buscar(qs, termo)
        if self.filtro('tipo') in Ativo.Tipo.values:
            qs = qs.filter(tipo=self.filtro('tipo'))
        if self.filtro('status') in Ativo.Status.values:
            qs = qs.filter(status=self.filtro('status'))
        setor = self.filtro_id('setor')
        if setor:
            qs = qs.filter(setor_id=setor)
        funcionario = self.filtro('funcionario')
        if funcionario:
            qs = qs.filter(
                Q(funcionario__first_name__icontains=funcionario)
                | Q(funcionario__last_name__icontains=funcionario)
                | Q(funcionario__username__icontains=funcionario)
                | Q(funcionario__matricula__icontains=funcionario)
            )
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['status_choices'] = Ativo.Status.choices
        context['tipo_choices'] = Ativo.Tipo.choices
        context['setores'] = Setor.objects.order_by('nome')
        return context


class MarcaModeloViewMixin:
    """Formulário com marca/modelo: só administradores cadastram marca ou modelo novos; o template
    recebe os modelos de cada marca para a cascata Marca → Modelo."""

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['pode_criar'] = self.request.user.is_administrador()
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        modelos_por_marca = {}
        for modelo in Modelo.objects.all():
            modelos_por_marca.setdefault(str(modelo.marca_id), []).append({'value': str(modelo.pk), 'text': modelo.nome})
        context['modelos_por_marca'] = modelos_por_marca
        context['pode_criar_marca_modelo'] = self.request.user.is_administrador()
        return context


class AtivoCadastroView(AtendenteRequiredMixin, MarcaModeloViewMixin, CreateView):
    model = Ativo
    form_class = AtivoCadastroForm
    template_name = 'ativos/ativo_form.html'
    success_url = reverse_lazy('ativos:list')

    @transaction.atomic
    def form_valid(self, form):
        dados = form.cleaned_data
        ativos = cadastrar(form.gravar_modelo(), dados['tipo'], dados['quantidade'], dados['numeros_serie'])
        if len(ativos) == 1:
            messages.success(self.request, f'Ativo "{ativos[0]}" cadastrado.')
            return redirect(self.success_url)
        # Fica fixo na tela (info): a faixa de patrimônios é usada para etiquetar.
        messages.info(
            self.request, f'{len(ativos)} ativos cadastrados: patrimônios {ativos[0].patrimonio} a {ativos[-1].patrimonio}.'
        )
        return redirect(f'{self.success_url}?buscar=1&ordem=recentes')


class AtivoEditarView(AtendenteRequiredMixin, MarcaModeloViewMixin, UpdateView):
    model = Ativo
    form_class = AtivoEditarForm
    template_name = 'ativos/ativo_form.html'
    success_url = reverse_lazy('ativos:list')

    @transaction.atomic
    def form_valid(self, form):
        # Lotação como está no banco, antes da edição (form.instance já tem os valores novos).
        anterior = Ativo.objects.get(pk=self.object.pk)
        mudou_lotacao = (anterior.setor_id, anterior.funcionario_id) != (self.object.setor_id, self.object.funcionario_id)
        if mudou_lotacao and anterior.tem_movimentacao_pendente:
            form.add_error(
                None,
                'Este ativo tem uma movimentação pendente em um chamado. Conclua o chamado antes de alterar a lotação.',
            )
            return self.form_invalid(form)
        response = super().form_valid(form)
        if mudou_lotacao:
            agora = timezone.now()
            MovimentacaoAtivo.objects.create(
                ativo=self.object,
                setor_origem=anterior.setor,
                funcionario_origem=anterior.funcionario,
                setor_destino=self.object.setor,
                funcionario_destino=self.object.funcionario,
                realizado_por=self.request.user,
                status=MovimentacaoAtivo.Status.EFETIVADA,
                efetivada_em=agora,
            )
            messages.success(self.request, f'Ativo "{self.object}" atualizado. Movimentação registrada no histórico.')
        else:
            messages.success(self.request, f'Ativo "{self.object}" atualizado.')
        return response


class AtivoHistoricoView(AtendenteRequiredMixin, DetailView):
    model = Ativo
    template_name = 'ativos/ativo_historico.html'
    context_object_name = 'ativo'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['movimentacoes'] = self.object.movimentacoes.select_related(
            'chamado', 'setor_origem', 'setor_destino', 'funcionario_origem', 'funcionario_destino', 'realizado_por'
        ).order_by(Coalesce('efetivada_em', 'criado_em').desc())
        return context


class EmprestimoListView(AtendenteRequiredMixin, ListView):
    """Equipamentos emprestados, do prazo mais próximo (ou mais atrasado) ao mais distante."""

    template_name = 'ativos/emprestimo_list.html'
    context_object_name = 'emprestimos'

    def get_queryset(self):
        return MovimentacaoAtivo.emprestimos().select_related(
            'ativo__modelo__marca', 'ativo__setor', 'ativo__funcionario', 'chamado__solicitante', 'realizado_por'
        )

    def get_context_data(self, **kwargs):
        # Import aqui: chamados.forms importa ativos.models.
        from chamados.forms import DevolverForm, ProrrogarForm

        return super().get_context_data(devolver_form=DevolverForm(), prorrogar_form=ProrrogarForm(), **kwargs)


class EmprestimoAcaoView(AtendenteRequiredMixin, View):
    """Base de devolver e prorrogar: aplica a ação e registra no chamado do empréstimo."""

    form_class = ''

    @transaction.atomic
    def post(self, request, pk):
        from chamados import forms
        from chamados.models import EventoChamado

        get_object_or_404(MovimentacaoAtivo, pk=pk)
        form = getattr(forms, self.form_class)(request.POST)
        if not form.is_valid():
            messages.error(request, next(iter(form.errors.values()))[0])
            return redirect('ativos:emprestimos')
        try:
            emprestimo, descricao, aviso = self.executar(pk, form.cleaned_data)
        except MovimentacaoInvalida as erro:
            messages.error(request, str(erro))
            return redirect('ativos:emprestimos')
        if emprestimo.chamado:
            emprestimo.chamado.registrar_evento(EventoChamado.Tipo.MOVIMENTACAO, request.user, descricao)
        messages.success(request, aviso)
        return redirect('ativos:emprestimos')


class EmprestimoDevolverView(EmprestimoAcaoView):
    form_class = 'DevolverForm'

    def executar(self, pk, dados):
        emprestimo = devolver(pk, self.request.user, dados['status'])
        return emprestimo, f'Registrou a devolução de {emprestimo.ativo}.', f'{emprestimo.ativo} devolvido.'


class EmprestimoProrrogarView(EmprestimoAcaoView):
    form_class = 'ProrrogarForm'

    def executar(self, pk, dados):
        emprestimo = prorrogar(pk, dados['devolver_ate'])
        if emprestimo.chamado:
            emprestimo.chamado.devolver_ate = dados['devolver_ate']
            emprestimo.chamado.save(update_fields=['devolver_ate'])
        data = f"{dados['devolver_ate']:%d/%m/%Y}"
        return (
            emprestimo, f"Mudou a devolução de {emprestimo.ativo} para {data}. Motivo: {dados['observacao']}",
            f'Devolução mudada para {data}.',
        )


class AtivoExcluirView(AdministradorRequiredMixin, View):
    def post(self, request, pk):
        ativo = get_object_or_404(Ativo, pk=pk)
        nome = str(ativo)
        try:
            ativo.delete()
            messages.success(request, f'Ativo "{nome}" excluído.')
        except ProtectedError:
            messages.error(
                request,
                f'Não é possível excluir "{nome}": ele tem histórico de movimentações, que precisa ser mantido. '
                'Se o equipamento saiu de uso, altere a situação para "Danificado".',
            )
        return redirect('ativos:list')

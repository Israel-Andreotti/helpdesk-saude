"""Equipamento do chamado: buscar, vincular, movimentar e substituir. As movimentações ficam pendentes até o
encerramento (regras em ativos/servicos.py). Erros usam extra_tags='equipamento' e aparecem na própria seção."""

from django.contrib import messages
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View

from ativos import servicos
from ativos.models import MovimentacaoAtivo
from core.mixins import AtendenteRequiredMixin

from .forms import MovimentarAtivoForm, SubstituirAtivoForm
from .models import Chamado, EventoChamado
from .views import ChamadoResponsavelMixin


class EquipamentoView(AtendenteRequiredMixin, ChamadoResponsavelMixin, View):
    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        self.chamado = get_object_or_404(
            Chamado.objects.select_related('ativo__modelo__marca', 'setor', 'solicitante'), pk=kwargs['pk']
        )

    def voltar(self, erro=None, sucesso=None):
        if erro:
            messages.error(self.request, erro, extra_tags='equipamento')
        if sucesso:
            messages.success(self.request, sucesso)
        url = reverse('chamados:detail', args=[self.chamado.pk])
        # Movimentação aberta a partir do modal de encerramento: volta para ele.
        return redirect(f'{url}?encerrar=1' if self.request.POST.get('encerrar') and not erro else url)

    def registrar(self, descricao, tipo=EventoChamado.Tipo.MOVIMENTACAO):
        self.chamado.registrar_evento(tipo, self.request.user, descricao, publico=False)


class BuscarAtivoView(EquipamentoView):
    """JSON da busca, a partir de 2 caracteres. `estoque=1`: só os que podem ser entregues."""

    def get(self, request, pk):
        termo = request.GET.get('q', '').strip()
        if len(termo) < 2:
            return JsonResponse({'ativos': []})
        ativos = servicos.estoque() if request.GET.get('estoque') else servicos.ativos_do_chamado(self.chamado)
        if self.chamado.ativo_id:
            ativos = ativos.exclude(pk=self.chamado.ativo_id)
        return JsonResponse({'ativos': [
            {
                'id': a.pk, 'nome': str(a), 'patrimonio': a.patrimonio, 'modelo': f'{a.marca} {a.modelo}',
                'tipo': a.get_tipo_display(), 'local': a.lotacao_display, 'status': a.get_status_display(),
            }
            for a in servicos.por_relevancia(servicos.buscar(ativos, termo), termo, self.chamado)[:10]
        ]})


class InformarAtivoView(EquipamentoView):
    """Vincula o equipamento ao chamado ou, com `remover`, desvincula. Não move nada."""

    @transaction.atomic
    def post(self, request, pk):
        anterior = self.chamado.ativo
        ativo = None
        if not request.POST.get('remover'):
            escolhido = request.POST.get('ativo', '')
            if escolhido.isdigit():
                ativo = servicos.ativos_do_chamado(self.chamado).filter(pk=escolhido).first()
            if not ativo:
                return self.voltar(erro='Escolha um equipamento da lista.')
        if ativo != anterior:
            self.chamado.ativo = ativo
            self.chamado.save(update_fields=['ativo', 'atualizado_em'])
            self.registrar(
                f'Vinculou o equipamento {ativo}.' if ativo else f'Desvinculou o equipamento {anterior}.',
                EventoChamado.Tipo.EQUIPAMENTO,
            )
        return self.voltar()


class AcaoComFormView(EquipamentoView):
    form_class = None

    def post(self, request, pk):
        if not self.chamado.ativo:
            return self.voltar(erro='Vincule o equipamento primeiro.')
        form = self.form_class(request.POST)
        if not form.is_valid():
            return self.voltar(erro=next(iter(form.errors.values()))[0])
        try:
            with transaction.atomic():
                self.executar(form.cleaned_data)
        except servicos.MovimentacaoInvalida as erro:
            return self.voltar(erro=str(erro))
        return self.voltar(sucesso='Movimentação registrada.')


class MovimentarAtivoView(AcaoComFormView):
    form_class = MovimentarAtivoForm

    def executar(self, dados):
        mov = servicos.movimentar(self.chamado, self.chamado.ativo, usuario=self.request.user, **dados)
        tipo = mov.tipo_rotulo[0].lower() + mov.tipo_rotulo[1:]  # mantém "TI" em maiúsculas
        self.registrar(f'Registrou {tipo} de {mov.ativo}: {mov.origem_display} → '
                       f'{mov.destino_display}. Motivo: {mov.observacao}')


class SubstituirAtivoView(AcaoComFormView):
    form_class = SubstituirAtivoForm

    def executar(self, dados):
        recolhida, entregue = servicos.substituir(self.chamado, self.chamado.ativo, usuario=self.request.user, **dados)
        self.registrar(f'Registrou a troca de {recolhida.ativo} por {entregue.ativo}. Motivo: {entregue.observacao}')


class CancelarMovimentacaoView(EquipamentoView):
    @transaction.atomic
    def post(self, request, pk, movimentacao):
        mov = get_object_or_404(MovimentacaoAtivo, pk=movimentacao, chamado=self.chamado)
        canceladas = servicos.cancelar(mov)
        if canceladas:
            self.registrar('Cancelou a movimentação de ' + ' e '.join(str(m.ativo) for m in canceladas) + '.')
        return self.voltar()

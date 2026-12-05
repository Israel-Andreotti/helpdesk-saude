"""Movimentação de ativos por um chamado. Registrar só cria movimentações PENDENTES; elas valem quando o
chamado é encerrado (MovimentacaoAtivo.efetivar). Os ativos são travados (select_for_update), então dois
técnicos não registram movimentações do mesmo ativo ao mesmo tempo."""

from django.db import transaction
from django.db.models import Case, IntegerField, Q, When

from usuarios.models import Setor

from .models import Ativo, MovimentacaoAtivo


class MovimentacaoInvalida(Exception):
    """Movimentação recusada; a mensagem é mostrada ao técnico."""


def setor_ti():
    return Setor.objects.get_or_create(nome='TI')[0]


def estoque():
    """Disponíveis na TI e sem movimentação pendente: podem ser entregues."""
    pendentes = MovimentacaoAtivo.objects.filter(status=MovimentacaoAtivo.Status.PENDENTE).values('ativo')
    return Ativo.objects.filter(
        setor__nome='TI', funcionario=None, status=Ativo.Status.DISPONIVEL
    ).exclude(pk__in=pendentes)


def ativos_do_chamado(chamado):
    """Os que podem ser vinculados: do setor do chamado, com alguém dele (ou com o solicitante) e o estoque."""
    filtro = Q(funcionario=chamado.solicitante_id) | Q(pk__in=estoque())
    if chamado.setor_id:
        filtro |= Q(setor=chamado.setor_id) | Q(funcionario__setor=chamado.setor_id)
    return Ativo.objects.filter(filtro)


def buscar(ativos, termo):
    """Cada palavra do termo precisa aparecer no patrimônio, série, hostname, marca, modelo ou setor."""
    for palavra in termo.split():
        ativos = ativos.filter(
            Q(patrimonio__icontains=palavra) | Q(numero_serie__icontains=palavra) | Q(hostname__icontains=palavra)
            | Q(modelo__nome__icontains=palavra) | Q(modelo__marca__nome__icontains=palavra)
            | Q(setor__nome__icontains=palavra)
        )
    return ativos.select_related('modelo__marca', 'setor', 'funcionario')


def por_relevancia(ativos, termo, chamado):
    """Patrimônio ou série que começa pelo termo, depois os do solicitante, os do setor dele e o resto."""
    return ativos.annotate(relevancia=Case(
        When(Q(patrimonio__istartswith=termo) | Q(numero_serie__istartswith=termo), then=0),
        When(funcionario=chamado.solicitante_id, then=1),
        When(setor=chamado.setor_id, then=2),
        default=3, output_field=IntegerField(),
    )).order_by('relevancia', 'patrimonio')


@transaction.atomic
def cadastrar(modelo, tipo, quantidade, series=()):
    """Cadastra um lote de ativos iguais no estoque da TI. O setor fica travado para dois cadastros
    simultâneos não gerarem os mesmos patrimônios."""
    ti = Setor.objects.select_for_update().get(pk=setor_ti().pk)
    primeiro = int(Ativo._gerar_patrimonio())
    return Ativo.objects.bulk_create([
        Ativo(modelo=modelo, tipo=tipo, setor=ti, patrimonio=str(primeiro + i), numero_serie=series[i] if series else '')
        for i in range(quantidade)
    ])


def _travar(*ids):
    """Trava os ativos (sempre na mesma ordem, para não haver deadlock) e recusa os já em movimentação."""
    ativos = {a.pk: a for a in Ativo.objects.select_for_update().filter(pk__in=ids).order_by('pk')}
    for ativo in ativos.values():
        pendente = ativo.movimentacao_pendente
        if pendente:
            onde = f' no {pendente.chamado.codigo}' if pendente.chamado else ''
            raise MovimentacaoInvalida(f'{ativo} já tem movimentação pendente{onde}.')
    return [ativos[pk] for pk in ids]


def _criar(chamado, ativo, tipo, usuario, observacao, setor, funcionario, status='', **extra):
    return MovimentacaoAtivo.objects.create(
        chamado=chamado, ativo=ativo, tipo=tipo, realizado_por=usuario, observacao=observacao,
        setor_origem=ativo.setor, funcionario_origem=ativo.funcionario,
        setor_destino=None if funcionario else setor, funcionario_destino=funcionario, status_destino=status, **extra,
    )


@transaction.atomic
def movimentar(chamado, ativo, tipo, usuario, observacao, setor=None, funcionario=None, status='', devolver_ate=None):
    Tipo = MovimentacaoAtivo.Tipo
    ativo, = _travar(ativo.pk)
    if tipo == Tipo.MANUTENCAO:
        setor, funcionario, status = setor_ti(), None, Ativo.Status.EM_MANUTENCAO
    elif tipo == Tipo.RECOLHIMENTO:
        setor, funcionario, status = setor_ti(), None, status or Ativo.Status.DISPONIVEL
    else:
        status = ''  # definida pelo destino ao efetivar
    destino = (None, funcionario.pk) if funcionario else (setor.pk, None)
    if destino == (ativo.setor_id, ativo.funcionario_id) and status in ('', ativo.status):
        raise MovimentacaoInvalida(f'{ativo} já está em {ativo.lotacao_display}.')
    return _criar(
        chamado, ativo, tipo, usuario, observacao, setor, funcionario, status,
        devolver_ate=devolver_ate if tipo == Tipo.EMPRESTIMO else None,
    )


@transaction.atomic
def substituir(chamado, atual, novo, usuario, observacao, status=''):
    """Troca 1 para 1: recolhe o atual para a TI e entrega o novo no lugar dele. Ou as duas
    movimentações são registradas, ou nenhuma."""
    atual, novo = _travar(atual.pk, novo.pk)
    if not estoque().filter(pk=novo.pk).exists():
        raise MovimentacaoInvalida(f'{novo} não está disponível no estoque.')
    ti = setor_ti()
    if not atual.funcionario_id and atual.setor_id in (None, ti.pk):
        raise MovimentacaoInvalida(f'{atual} não está em uso.')
    Tipo = MovimentacaoAtivo.Tipo
    recolhida = _criar(
        chamado, atual, Tipo.SUBSTITUICAO, usuario, observacao, ti, None, status or Ativo.Status.DISPONIVEL
    )
    emprestimo = MovimentacaoAtivo.emprestimos().filter(ativo=atual).first()
    entregue = _criar(
        chamado, novo, Tipo.SUBSTITUICAO, usuario, observacao, atual.setor, atual.funcionario, substitui=recolhida,
        devolver_ate=emprestimo.devolver_ate if emprestimo else None,  # o novo herda o prazo de devolução
    )
    return recolhida, entregue


def _emprestimo(pk):
    """O empréstimo, com o ativo travado; recusa se o equipamento já voltou."""
    ativo_id = MovimentacaoAtivo.objects.values_list('ativo', flat=True).get(pk=pk)
    ativo, = _travar(ativo_id)
    emprestimo = MovimentacaoAtivo.emprestimos().filter(pk=pk).first()
    if not emprestimo:
        raise MovimentacaoInvalida(f'{ativo} já foi devolvido.')
    return emprestimo, ativo


@transaction.atomic
def devolver(pk, usuario, status=''):
    """Devolução do empréstimo: o equipamento volta para a TI na hora, sem outro chamado."""
    emprestimo, ativo = _emprestimo(pk)
    devolucao = _criar(
        None, ativo, MovimentacaoAtivo.Tipo.RECOLHIMENTO, usuario, 'Devolução do empréstimo', setor_ti(), None,
        status or Ativo.Status.DISPONIVEL,
    )
    devolucao.efetivar()
    return emprestimo


@transaction.atomic
def prorrogar(pk, devolver_ate):
    emprestimo, _ = _emprestimo(pk)
    emprestimo.devolver_ate = devolver_ate
    emprestimo.save(update_fields=['devolver_ate'])
    return emprestimo


@transaction.atomic
def cancelar(movimentacao):
    """Cancela uma pendente; numa troca, cancela os dois lados. Devolve as canceladas."""
    par = movimentacao.substitui_id or movimentacao.pk
    lado = MovimentacaoAtivo.objects.select_for_update(of=('self',)).filter(
        Q(pk=par) | Q(substitui=par), status=MovimentacaoAtivo.Status.PENDENTE
    )
    canceladas = list(lado)
    for mov in canceladas:
        mov.status = MovimentacaoAtivo.Status.CANCELADA
        mov.save(update_fields=['status'])
    return canceladas

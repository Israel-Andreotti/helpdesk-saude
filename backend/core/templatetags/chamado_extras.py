from django import template

register = template.Library()

STATUS_CLASSES = {
    'aberto': 'status-aberto',
    'em_andamento': 'status-andamento',
    'aguardando_solicitante': 'status-aguardando',
    'aguardando_fornecedor': 'status-fornecedor',
    'fechado': 'status-fechado',
}

PRIORIDADE_CLASSES = {
    'baixa': 'prioridade-baixa',
    'media': 'prioridade-media',
    'alta': 'prioridade-alta',
    'critica': 'prioridade-critica',
}


@register.filter
def status_badge(status):
    return STATUS_CLASSES.get(status, 'status-aberto')


@register.filter
def prioridade_badge(prioridade):
    return PRIORIDADE_CLASSES.get(prioridade, 'prioridade-media')


@register.simple_tag
def chamados_aguardando_resposta(usuario):
    """Quantos chamados do solicitante precisam de uma ação dele (badge do menu): responder um
    chamado pausado aguardando a sua informação, ou avaliar/reabrir um chamado recém-fechado."""
    from chamados.models import Chamado

    if not getattr(usuario, 'is_authenticated', False) or not usuario.is_solicitante():
        return 0
    aguardando = Chamado.objects.filter(solicitante=usuario, status=Chamado.Status.AGUARDANDO_SOLICITANTE).count()
    from ativos.models import MovimentacaoAtivo
    from chamados.models import SolicitacaoUsuario

    return (
        aguardando + Chamado.fechados_para_avaliar(usuario).count()
        + SolicitacaoUsuario.links_prontos(usuario).count()
        + MovimentacaoAtivo.emprestimos_a_devolver(usuario).count()
    )


@register.simple_tag
def emprestimos_atrasados(usuario):
    """Empréstimos que o técnico entregou e não voltaram no prazo (badge do menu de ativos e aviso na fila)."""
    from ativos.models import MovimentacaoAtivo

    return list(MovimentacaoAtivo.emprestimos_atrasados(usuario).select_related('ativo__modelo__marca', 'chamado'))


@register.simple_tag
def respostas_nao_vistas(usuario):
    """Quantas respostas de solicitante o técnico ainda não viu (badge do menu da fila)."""
    from chamados.models import Chamado

    if not getattr(usuario, 'is_authenticated', False) or usuario.is_solicitante():
        return 0
    return Chamado.respostas_nao_vistas(usuario).count()


@register.filter
def iniciais(nome):
    partes = (nome or '').split()
    if not partes:
        return '?'
    if len(partes) == 1:
        return partes[0][:2].upper()
    return (partes[0][0] + partes[-1][0]).upper()


@register.filter
def duracao(valor):
    """timedelta -> texto curto ("45min", "3h 20min", "2d 5h"); vazio vira "—"."""
    if valor is None:
        return '—'
    minutos = int(valor.total_seconds() // 60)
    dias, resto = divmod(minutos, 60 * 24)
    horas, minutos = divmod(resto, 60)
    if dias:
        return f'{dias}d {horas}h'
    if horas:
        return f'{horas}h {minutos}min'
    return f'{minutos}min'


@register.inclusion_tag('chamados/_tipo_badge.html')
def tipo_badge(tipo, rotulo=None):
    """Selo "Incidente"/"Requisição" (ícone + texto, nunca só cor)."""
    return {'tipo': tipo, 'rotulo': rotulo}


@register.inclusion_tag('chamados/_impacto_badge.html')
def impacto_badge(impacto, prefixo=False, vazio=False, equipe=False):
    """Selo do impacto do incidente (ícone + texto + cor por nível; "Vários setores" em destaque).
    `prefixo` escreve "Impacto: ..."; `vazio` mostra "—" quando não há impacto (requisições, antigos);
    `equipe` usa o ponto de vista de quem atende ("Setor" em vez de "Meu setor")."""
    from chamados.models import (
        DESCRICAO_IMPACTO, DESCRICAO_IMPACTO_EQUIPE, ICONE_IMPACTO, ROTULO_IMPACTO_EQUIPE, Impacto,
    )

    if impacto not in Impacto.values:
        return {'impacto': '', 'vazio': vazio, 'vazio_titulo': 'Sem impacto informado (requisição ou chamado antigo)'}
    if equipe:
        rotulo, descricao = ROTULO_IMPACTO_EQUIPE[impacto], DESCRICAO_IMPACTO_EQUIPE[impacto]
    else:
        rotulo, descricao = Impacto(impacto).label, DESCRICAO_IMPACTO[impacto]
    return {
        'impacto': impacto, 'rotulo': rotulo, 'descricao': descricao, 'icone': ICONE_IMPACTO[impacto],
        'prefixo': prefixo,
    }



@register.filter
def sla_distancia(chamado):
    """Distância até o prazo do SLA em texto curto ("2h 15min", "3d 4h", "12min"), para a fila.
    Só formata: se o prazo já passou, é o tempo desde o estouro."""
    from django.utils import timezone

    if not chamado.prazo_sla:
        return ''
    referencia = chamado.sla_pausado_em or timezone.now()
    minutos = int(abs((chamado.prazo_sla - referencia).total_seconds()) // 60)
    dias, resto = divmod(minutos, 24 * 60)
    horas, minutos = divmod(resto, 60)
    if dias:
        return f'{dias}d {horas}h' if horas else f'{dias}d'
    if horas:
        return f'{horas}h {minutos}min' if minutos else f'{horas}h'
    return f'{minutos}min'


@register.filter
def sla_distancia_extenso(chamado):
    """Como sla_distancia, mas por extenso e arredondado para leitura rápida no resumo do chamado:
    "43 dias", "1 dia", "5h 20min", "12 min"."""
    from django.utils import timezone

    if not chamado.prazo_sla:
        return ''
    referencia = chamado.sla_pausado_em or timezone.now()
    minutos = int(abs((chamado.prazo_sla - referencia).total_seconds()) // 60)
    dias = minutos // (24 * 60)
    if dias:
        return f'{dias} dia{"s" if dias != 1 else ""}'
    horas, minutos = divmod(minutos, 60)
    if horas:
        return f'{horas}h {minutos}min' if minutos else f'{horas}h'
    return f'{minutos} min'


@register.filter
def tempo_ate(data):
    """Tempo que falta até `data` em horas e minutos ("23h 58min", "24h", "5min"), sem dias,
    para frases como "nas próximas 23h 58min". Vazio se não houver data ou ela já passou."""
    from django.utils import timezone

    if not data:
        return ''
    segundos = (data - timezone.now()).total_seconds()
    if segundos <= 0:
        return ''
    minutos = max(1, int(segundos // 60))
    horas, minutos = divmod(minutos, 60)
    if horas:
        return f'{horas}h {minutos}min' if minutos else f'{horas}h'
    return f'{minutos}min'

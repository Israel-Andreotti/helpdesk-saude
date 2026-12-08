from datetime import timedelta

from django.conf import settings
from django.db import connection, models
from django.utils import timezone


class Prioridade(models.TextChoices):
    BAIXA = 'baixa', 'Baixa'
    MEDIA = 'media', 'Média'
    ALTA = 'alta', 'Alta'
    CRITICA = 'critica', 'Crítica'


class TipoChamado(models.TextChoices):
    """ITIL: incidente = interrupção ou degradação de um serviço ("a internet caiu");
    requisição de serviço = pedido de algo padrão e previsto ("instalar o leitor de PDF")."""

    INCIDENTE = 'incidente', 'Incidente'
    REQUISICAO = 'requisicao', 'Requisição'


class Impacto(models.TextChoices):
    """ITIL: alcance de um incidente, informado pelo solicitante na abertura (requisições não têm).
    Só o maior impacto (vários setores) sobe a prioridade — ver prioridade_do_chamado()."""

    INDIVIDUAL = 'individual', 'Só eu'
    SETOR = 'setor', 'Meu setor'
    VARIOS_SETORES = 'varios_setores', 'Vários setores'


# Frase de ajuda de cada impacto, mostrada na abertura do chamado.
DESCRICAO_IMPACTO = {
    Impacto.INDIVIDUAL: 'Atrapalha só o meu trabalho.',
    Impacto.SETOR: 'Afeta o meu setor ou vários colegas.',
    Impacto.VARIOS_SETORES: 'Afeta outros setores ou o atendimento a pacientes.',
}
ICONE_IMPACTO = {Impacto.INDIVIDUAL: 'bi-person', Impacto.SETOR: 'bi-people', Impacto.VARIOS_SETORES: 'bi-buildings'}
# Os rótulos acima são escritos por quem abre ("Só eu", "Meu setor"); para a equipe, a mesma
# informação do ponto de vista de quem atende (fila e detalhe do chamado).
ROTULO_IMPACTO_EQUIPE = {Impacto.INDIVIDUAL: 'Individual', Impacto.SETOR: 'Setor', Impacto.VARIOS_SETORES: 'Vários setores'}
DESCRICAO_IMPACTO_EQUIPE = {
    Impacto.INDIVIDUAL: 'Afeta só o solicitante.',
    Impacto.SETOR: 'Afeta o setor do solicitante ou vários colegas.',
    Impacto.VARIOS_SETORES: 'Afeta outros setores ou o atendimento a pacientes.',
}


# Código de exibição do chamado: prefixo do tipo + número sequencial próprio de cada tipo
# (INC000001, REQ000001...). No PostgreSQL os números vêm de sequências (criadas na migration
# 0021), seguras para aberturas simultâneas; no SQLite local, do maior código já usado. O id interno (pk) continua sendo usado em URLs e FKs.
PREFIXO_CODIGO = {TipoChamado.INCIDENTE: 'INC', TipoChamado.REQUISICAO: 'REQ'}
SEQUENCIA_CODIGO = {TipoChamado.INCIDENTE: 'chamados_codigo_inc_seq', TipoChamado.REQUISICAO: 'chamados_codigo_req_seq'}
DIGITOS_CODIGO = 6


def formatar_codigo(tipo, numero):
    return f'{PREFIXO_CODIGO[tipo]}{numero:0{DIGITOS_CODIGO}d}'


def proximo_codigo(tipo):
    if connection.vendor != 'postgresql':
        ultimo = (Chamado.objects.filter(codigo__startswith=PREFIXO_CODIGO[tipo])
                  .aggregate(m=models.Max('codigo'))['m'])
        return formatar_codigo(tipo, int(ultimo[len(PREFIXO_CODIGO[tipo]):]) + 1 if ultimo else 1)
    with connection.cursor() as cursor:
        cursor.execute('SELECT nextval(%s)', [SEQUENCIA_CODIGO[tipo]])
        return formatar_codigo(tipo, cursor.fetchone()[0])


# Da menor para a maior: usado para subir um nível de prioridade.
NIVEIS_PRIORIDADE = [Prioridade.BAIXA, Prioridade.MEDIA, Prioridade.ALTA, Prioridade.CRITICA]


def motivos_elevacao(setor, impacto=''):
    """O que sobe a prioridade de um chamado novo, um nível cada: setor crítico e impacto em vários setores."""
    motivos = []
    if setor is not None and setor.critico:
        motivos.append('setor crítico')
    if impacto == Impacto.VARIOS_SETORES:
        motivos.append('impacto em vários setores')
    return motivos


def prioridade_do_chamado(prioridade_subcategoria, setor, impacto=''):
    """Prioridade de um chamado novo: a da subcategoria, um nível acima para cada motivo de
    motivos_elevacao() (setor crítico, impacto em vários setores). Crítica é o teto."""
    indice = NIVEIS_PRIORIDADE.index(prioridade_subcategoria) + len(motivos_elevacao(setor, impacto))
    return NIVEIS_PRIORIDADE[min(indice, len(NIVEIS_PRIORIDADE) - 1)]


class Categoria(models.Model):
    nome = models.CharField(max_length=100, unique=True)
    ordem = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['ordem', 'nome']
        verbose_name = 'Categoria'
        verbose_name_plural = 'Categorias'

    def __str__(self):
        return self.nome


class Subcategoria(models.Model):
    categoria = models.ForeignKey(Categoria, on_delete=models.PROTECT, related_name='subcategorias')
    nome = models.CharField(max_length=100)
    # Prioridade padrão de qualquer chamado aberto nessa subcategoria — é ela quem
    # define a prioridade do chamado, nenhum usuário escolhe isso manualmente.
    prioridade = models.CharField(max_length=10, choices=Prioridade.choices, default=Prioridade.MEDIA)
    # Incidente ou requisição de serviço: herdado pelos chamados abertos nessa subcategoria.
    tipo = models.CharField(max_length=10, choices=TipoChamado.choices, default=TipoChamado.INCIDENTE)
    class PedidoUsuario(models.TextChoices):
        NENHUM = '', 'Não'
        CRIACAO = 'criacao', 'Criação de usuário'
        EXCLUSAO = 'exclusao', 'Exclusão de usuário'

    # Pedidos de conta que só gestores (solicitantes VIP) abrem. Criação: informa os dados do funcionário
    # (SolicitacaoUsuario); a TI cria o usuário e entrega um link de ativação. Exclusão: informa nome
    # completo e matrícula de quem sai; a TI desativa o usuário.
    pedido_usuario = models.CharField(
        'Pedido de usuário (só gestores)',
        max_length=10, choices=PedidoUsuario.choices, default=PedidoUsuario.NENHUM, blank=True,
        help_text='Criação: pede os dados do funcionário e gera um link de ativação. '
                  'Exclusão: pede nome completo e matrícula. Ambos só para gestores (solicitantes VIP).',
    )

    emprestimo = models.BooleanField(
        'Empréstimo', default=False, help_text='O solicitante informa a data de devolução do equipamento.',
    )

    class Meta:
        ordering = ['nome']
        unique_together = ('categoria', 'nome')
        verbose_name = 'Subcategoria'
        verbose_name_plural = 'Subcategorias'

    def __str__(self):
        return f'{self.categoria} > {self.nome}'

    @property
    def so_gestor(self):
        return bool(self.pedido_usuario)

    @property
    def cria_usuario(self):
        return self.pedido_usuario == self.PedidoUsuario.CRIACAO

    @property
    def exclui_usuario(self):
        return self.pedido_usuario == self.PedidoUsuario.EXCLUSAO


class SLAPrioridade(models.Model):
    """Prazo de SLA (em horas) configurável por prioridade. Editável apenas por administradores."""

    prioridade = models.CharField(max_length=10, choices=Prioridade.choices, unique=True)
    horas = models.PositiveIntegerField(help_text='Prazo, em horas, para resolver um chamado dessa prioridade.')

    class Meta:
        ordering = ['prioridade']
        verbose_name = 'SLA por prioridade'
        verbose_name_plural = 'SLAs por prioridade'

    def __str__(self):
        return f'{self.get_prioridade_display()} — {self.horas}h'


def proporcao_fornecedor(consumido, fornecedor):
    """Parte do SLA consumido que foi espera por fornecedor, para um chamado ou para a soma de vários
    (indicadores). None se não houve espera."""
    if not fornecedor or consumido <= timedelta(0):
        return None
    fornecedor = min(fornecedor, consumido)
    percentual = round(fornecedor / consumido * 100)
    return {
        'consumido': consumido, 'fornecedor': fornecedor, 'percentual': percentual,
        'rotulo': f'{percentual}%' if percentual else '<1%',
    }


class Chamado(models.Model):
    class Status(models.TextChoices):
        ABERTO = 'aberto', 'Aberto'
        EM_ANDAMENTO = 'em_andamento', 'Em andamento'
        AGUARDANDO_SOLICITANTE = 'aguardando_solicitante', 'Aguardando solicitante'
        # Espera por terceiro (operadora, fabricante, prestador). O SLA NÃO pausa: o fornecedor faz
        # parte da entrega da TI; só esperar o próprio solicitante pausa o relógio.
        AGUARDANDO_FORNECEDOR = 'aguardando_fornecedor', 'Aguardando fornecedor'
        FECHADO = 'fechado', 'Fechado'

    Prioridade = Prioridade
    Tipo = TipoChamado

    # Prazo de SLA (em horas) por prioridade, usado para calcular `prazo_sla`.
    SLA_HORAS = {
        Prioridade.CRITICA: 4,
        Prioridade.ALTA: 8,
        Prioridade.MEDIA: 24,
        Prioridade.BAIXA: 72,
    }

    # Solicitantes marcados como VIP têm o prazo de SLA reduzido nesse percentual.
    VIP_SLA_MULTIPLICADOR = 0.75

    # Avaliação do atendimento (1 a 5) -> classificação e grupo usados no pop-up, na linha do tempo e no CSAT.
    CLASSIFICACAO_AVALIACAO = {
        5: ('Muito satisfeito', 'satisfeitos'),
        4: ('Satisfeito', 'satisfeitos'),
        3: ('Neutro', 'neutros'),
        2: ('Insatisfeito', 'insatisfeitos'),
        1: ('Muito insatisfeito', 'insatisfeitos'),
    }

    # Depois que o técnico fecha o chamado, o solicitante tem esse prazo para reabri-lo; passado o
    # prazo, o fechamento é definitivo.
    DIAS_REABERTURA = 1

    titulo = models.CharField(max_length=150)
    descricao = models.TextField()
    status = models.CharField(max_length=25, choices=Status.choices, default=Status.ABERTO)
    # Incidente ou requisição: copiado da subcategoria na abertura (ver save()).
    tipo = models.CharField(max_length=10, choices=TipoChamado.choices, default=TipoChamado.INCIDENTE)
    # Código mostrado ao usuário (INC000001 / REQ000001), gerado na abertura conforme o tipo.
    codigo = models.CharField(max_length=12, unique=True, editable=False)
    # Nunca escolhida pelo usuário: vem da subcategoria na abertura, um nível acima se o setor do
    # chamado for crítico e outro se o impacto for em vários setores (ver save() e prioridade_do_chamado).
    prioridade = models.CharField(max_length=10, choices=Prioridade.choices, default=Prioridade.MEDIA)
    # Só incidentes: alcance informado pelo solicitante na abertura (vazio em requisições e chamados antigos).
    impacto = models.CharField(max_length=20, choices=Impacto.choices, blank=True)

    categoria = models.ForeignKey(
        Categoria,
        on_delete=models.PROTECT,
        related_name='chamados',
        null=True,
        blank=True,
    )
    subcategoria = models.ForeignKey(
        Subcategoria,
        on_delete=models.PROTECT,
        related_name='chamados',
        null=True,
        blank=True,
    )

    solicitante = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='chamados_solicitados',
    )
    setor = models.ForeignKey(
        'usuarios.Setor',
        on_delete=models.PROTECT,
        related_name='chamados',
        null=True,
        blank=True,
        help_text='Setor padrão é o de lotação do solicitante, mas pode ser alterado.',
    )
    atendente = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='chamados_atendidos',
        null=True,
        blank=True,
    )
    ativo = models.ForeignKey(
        'ativos.Ativo',
        on_delete=models.SET_NULL,
        related_name='chamados',
        null=True,
        blank=True,
    )
    # Empréstimo: quando o equipamento volta. Pedida pelo solicitante; acompanha a data combinada na entrega.
    devolver_ate = models.DateField('Devolver até', null=True, blank=True)

    criado_em = models.DateTimeField(auto_now_add=True)
    atualizado_em = models.DateTimeField(auto_now=True)
    prazo_sla = models.DateTimeField(null=True, blank=True)
    # Quando o técnico fechou o chamado (o último fechamento, se foi reaberto). Vazio enquanto aberto.
    fechado_em = models.DateTimeField(null=True, blank=True)
    # Pausa do SLA enquanto o chamado aguarda o solicitante: ao retomar, o tempo parado é
    # somado em `sla_tempo_pausado` e o `prazo_sla` é estendido na mesma medida.
    sla_pausado_em = models.DateTimeField(null=True, blank=True)
    sla_tempo_pausado = models.DurationField(default=timedelta(0))
    # Quando o prazo de SLA venceu, congelado ao retomar uma pausa: a pausa estende prazo_sla, mas o
    # vencimento que já tinha acontecido continua registrado no horário em que aconteceu.
    sla_vencido_em = models.DateTimeField(null=True, blank=True)
    # Espera por fornecedor em andamento (status AGUARDANDO_FORNECEDOR); limpos ao retomar ou fechar.
    fornecedor_espera = models.CharField('Fornecedor', max_length=100, blank=True, default='')
    protocolo_fornecedor = models.CharField('Protocolo externo', max_length=60, blank=True, default='')
    aguardando_fornecedor_em = models.DateTimeField(null=True, blank=True)
    # O SLA não pausa esperando fornecedor, mas o atraso fica explicado: tempo total já esperando
    # fornecedores (esperas encerradas) e, se o prazo venceu durante uma espera, por qual fornecedor.
    tempo_aguardando_fornecedor = models.DurationField(default=timedelta(0))
    sla_vencido_fornecedor = models.CharField(max_length=100, blank=True, default='')
    sla_vencido_protocolo = models.CharField(max_length=60, blank=True, default='')
    # Quando o solicitante respondeu e o técnico responsável ainda não abriu o chamado (notificação).
    resposta_solicitante_em = models.DateTimeField(null=True, blank=True)

    # ---- Dados para os indicadores de gestão (app indicadores) ----
    # Primeira atribuição a um técnico (tempo médio de atendimento = atribuição -> resolução).
    atribuido_em = models.DateTimeField(null=True, blank=True)
    # Primeira comunicação pública da equipe com o solicitante (FTR = abertura -> primeira resposta).
    primeira_resposta_em = models.DateTimeField(null=True, blank=True)
    # O último fechamento foi dentro do prazo de SLA? (nível de serviço)
    fechado_no_prazo = models.BooleanField(null=True, blank=True)
    # Quantas vezes o solicitante disse que não foi resolvido (taxa de reabertura).
    reaberturas = models.PositiveIntegerField(default=0)
    # O técnico precisou pedir informação ao solicitante (não conta como resolução no primeiro contato).
    pediu_info = models.BooleanField(default=False)
    # Avaliação do solicitante depois do fechamento, de 1 a 5 (CSAT). Zerada se o chamado for reaberto.
    avaliacao = models.PositiveSmallIntegerField(null=True, blank=True)
    # Comentário opcional que acompanha a avaliação (também vai para a linha do tempo). Zerado ao reabrir.
    avaliacao_comentario = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-criado_em']

    def __str__(self):
        return f'{self.codigo} {self.titulo}'

    def save(self, *args, **kwargs):
        # Só na abertura: a prioridade da subcategoria pode mudar depois (catálogo), e o chamado
        # já aberto mantém a prioridade com que foi aberto — coerente com o prazo de SLA já calculado.
        if self._state.adding and self.subcategoria_id:
            self.tipo = self.subcategoria.tipo
            if self.tipo != TipoChamado.INCIDENTE:
                self.impacto = ''  # impacto só existe em incidentes
            self.prioridade = prioridade_do_chamado(self.subcategoria.prioridade, self.setor, self.impacto)
        if not self.codigo:
            self.codigo = proximo_codigo(self.tipo)
        if not self.prazo_sla:
            self.prazo_sla = timezone.now() + timedelta(hours=self.sla_horas_configurado())
        super().save(*args, **kwargs)

    def sla_horas_configurado(self):
        horas = SLAPrioridade.objects.filter(prioridade=self.prioridade).values_list('horas', flat=True).first()
        if horas is None:
            horas = self.SLA_HORAS.get(self.prioridade, 24)
        if self.solicitante_id and getattr(self.solicitante, 'vip', False):
            horas *= self.VIP_SLA_MULTIPLICADOR
        return horas

    # ---- Eventos do atendimento (também alimentam os indicadores) ----

    @property
    def descricao_impacto(self):
        return DESCRICAO_IMPACTO.get(self.impacto, '')

    @property
    def icone_impacto(self):
        return ICONE_IMPACTO.get(self.impacto, '')

    def descricao_abertura(self):
        """Texto do evento de abertura (view e simulação de demonstração): tipo, impacto, prioridade com
        o motivo de ter subido e prazo de SLA. Chamar depois de salvo (prazo já calculado)."""
        texto = f'Abriu o chamado ({self.get_tipo_display().lower()}'
        if self.impacto:
            texto += f', impacto: {self.get_impacto_display().lower()}'
        texto += f') — prioridade {self.get_prioridade_display()}'
        motivos = motivos_elevacao(self.setor, self.impacto)
        if self.subcategoria and self.prioridade != self.subcategoria.prioridade and motivos:
            texto += f' (elevada por {" e ".join(motivos)})'
        return texto + f', prazo de SLA {timezone.localtime(self.prazo_sla):%d/%m/%Y %H:%M}.'

    def registrar_evento(self, tipo, autor, descricao, publico=True):
        """Grava um evento no log do ciclo de vida (o chamado precisa já estar salvo)."""
        return EventoChamado.objects.create(
            chamado=self, tipo=tipo, autor=autor, descricao=descricao[:255], publico=publico
        )

    def atribuir(self, tecnico):
        """Atribui o chamado a um técnico (pegar ou reatribuir). Não salva."""
        self.atendente = tecnico
        if self.atribuido_em is None:
            self.atribuido_em = timezone.now()
        if self.status == self.Status.ABERTO:
            self.status = self.Status.EM_ANDAMENTO

    def registrar_primeira_resposta(self):
        """Marca a primeira comunicação pública da equipe com o solicitante. Não salva."""
        if self.primeira_resposta_em is None:
            self.primeira_resposta_em = timezone.now()

    # ---- Ciclo de encerramento: em andamento -> fechado (técnico) -> reaberto (solicitante) ----

    def fechar(self):
        """Técnico concluiu o atendimento e fecha o chamado. O SLA fica pausado: se o solicitante
        reabrir, o relógio volta de onde parou. Não salva."""
        self.retomar_sla()  # fecha uma pausa anterior (aguardando solicitante), se houver
        self._limpar_espera_fornecedor()
        self.fechado_no_prazo = bool(self.prazo_sla and timezone.now() <= self.prazo_sla)
        self.registrar_primeira_resposta()  # fechar sem nenhum registro antes também é responder
        self.pausar_sla()
        self.status = self.Status.FECHADO
        self.fechado_em = timezone.now()

    def reabrir(self):
        """Solicitante disse que não foi resolvido: volta para o técnico, com o SLA retomado. A
        avaliação anterior é descartada (vale a do próximo fechamento). Não salva."""
        self.retomar_sla()
        self.status = self.Status.EM_ANDAMENTO
        self.fechado_em = None
        self.fechado_no_prazo = None
        self.avaliacao = None
        self.avaliacao_comentario = ''
        self.reaberturas += 1
        self.resposta_solicitante_em = timezone.now()  # avisa o técnico responsável

    @classmethod
    def prazo_reabertura_display(cls):
        """'1 dia' / '3 dias' — prazo de reabertura por extenso para as mensagens."""
        return f'{cls.DIAS_REABERTURA} dia{"s" if cls.DIAS_REABERTURA != 1 else ""}'

    @property
    def prazo_reabertura(self):
        """Até quando o solicitante pode reabrir o chamado fechado."""
        if self.status == self.Status.FECHADO and self.fechado_em:
            return self.fechado_em + timedelta(days=self.DIAS_REABERTURA)
        return None

    @property
    def tempo_resolucao(self):
        """Abertura -> fechamento (tempo corrido, com as pausas), só em chamados fechados."""
        if self.status == self.Status.FECHADO and self.fechado_em:
            return self.fechado_em - self.criado_em
        return None

    @property
    def sla_excedido_por(self):
        """Quanto o fechamento passou do prazo de SLA (só quando foi fechado fora do prazo)."""
        if self.fechado_no_prazo is False and self.fechado_em and self.prazo_sla:
            return self.fechado_em - self.prazo_sla
        return None

    @property
    def avaliacao_classificacao(self):
        """'Muito satisfeito', 'Neutro'... — rótulo da nota dada, ou '' sem avaliação."""
        return self.CLASSIFICACAO_AVALIACAO[self.avaliacao][0] if self.avaliacao else ''

    @property
    def pode_reabrir(self):
        prazo = self.prazo_reabertura
        return bool(prazo and timezone.now() <= prazo)

    @classmethod
    def fechados_para_avaliar(cls, solicitante):
        """Chamados do solicitante fechados há pouco, ainda sem avaliação e dentro do prazo de
        reabertura: ele é avisado para avaliar o atendimento ou reabrir se o problema continua."""
        limite = timezone.now() - timedelta(days=cls.DIAS_REABERTURA)
        return cls.objects.filter(
            solicitante=solicitante, status=cls.Status.FECHADO, avaliacao__isnull=True, fechado_em__gte=limite,
        ).order_by('-fechado_em')

    @classmethod
    def respostas_nao_vistas(cls, tecnico):
        """Chamados abertos do técnico em que o solicitante respondeu e ele ainda não abriu."""
        return cls.objects.filter(atendente=tecnico, resposta_solicitante_em__isnull=False).exclude(
            status=cls.Status.FECHADO
        )

    @property
    def sla_pausado(self):
        return self.sla_pausado_em is not None

    def pausar_sla(self):
        """Congela o relógio do SLA (não salva — quem chama salva o chamado)."""
        if not self.sla_pausado:
            self.sla_pausado_em = timezone.now()

    def retomar_sla(self):
        """Volta a contar o SLA, estendendo o prazo pelo tempo que ficou pausado (não salva). Se o
        prazo já tinha vencido antes da pausa, o momento do vencimento fica guardado em sla_vencido_em."""
        if self.sla_pausado:
            if self.prazo_sla and self.sla_vencido_em is None and self.sla_pausado_em > self.prazo_sla:
                self.sla_vencido_em = self.prazo_sla
            pausa = timezone.now() - self.sla_pausado_em
            self.sla_tempo_pausado += pausa
            if self.prazo_sla:
                self.prazo_sla += pausa
            self.sla_pausado_em = None

    def motivo_nao_interagir(self):
        """Aviso para o técnico que tenta agir num chamado que não é dele."""
        if self.atendente_id:
            return f'Este chamado está com {self.atendente.get_full_name() or self.atendente.username}.'
        return 'Assuma o chamado primeiro.'

    @property
    def em_espera(self):
        """Aguardando o solicitante ou um fornecedor: a ação disponível passa a ser retomar."""
        return self.status in (self.Status.AGUARDANDO_SOLICITANTE, self.Status.AGUARDANDO_FORNECEDOR)

    @property
    def momento_sla_vencido(self):
        """Quando o prazo de SLA venceu (para o histórico), ou None se não venceu."""
        if self.sla_vencido_em:
            return self.sla_vencido_em
        if self.prazo_sla and (self.sla_estourado or self.fechado_no_prazo is False):
            return self.prazo_sla
        return None

    def aguardar_fornecedor(self, fornecedor, protocolo=''):
        """Espera por um fornecedor. O SLA continua contando (não pausa). Não salva."""
        self.status = self.Status.AGUARDANDO_FORNECEDOR
        self.fornecedor_espera = fornecedor
        self.protocolo_fornecedor = protocolo
        self.aguardando_fornecedor_em = timezone.now()

    def _prazo_venceu_na_espera_atual(self, ate=None):
        """O prazo de SLA venceu durante a espera por fornecedor em andamento (até `ate`)?"""
        inicio = self.aguardando_fornecedor_em
        ate = ate or timezone.now()
        return bool(inicio and self.prazo_sla and inicio <= self.prazo_sla <= ate)

    def _limpar_espera_fornecedor(self):
        """Encerra a espera por fornecedor (se houver): soma o tempo esperado e, se o prazo venceu
        durante ela, guarda o fornecedor responsável. Depois limpa os dados da espera."""
        if self.aguardando_fornecedor_em:
            agora = timezone.now()
            self.tempo_aguardando_fornecedor += agora - self.aguardando_fornecedor_em
            if not self.sla_vencido_fornecedor and self._prazo_venceu_na_espera_atual(agora):
                self.sla_vencido_fornecedor = self.fornecedor_espera
                self.sla_vencido_protocolo = self.protocolo_fornecedor
                # Fixa o momento do vencimento: uma pausa futura estende prazo_sla, não o vencimento.
                if self.sla_vencido_em is None:
                    self.sla_vencido_em = self.prazo_sla
        self.fornecedor_espera = ''
        self.protocolo_fornecedor = ''
        self.aguardando_fornecedor_em = None

    @property
    def sla_vencido_aguardando_fornecedor(self):
        """(fornecedor, protocolo) se o prazo de SLA venceu enquanto o chamado aguardava um
        fornecedor — já registrado ou acontecendo na espera atual —, senão None."""
        if self.sla_vencido_fornecedor:
            return self.sla_vencido_fornecedor, self.sla_vencido_protocolo
        if self.status == self.Status.AGUARDANDO_FORNECEDOR and self._prazo_venceu_na_espera_atual():
            return self.fornecedor_espera, self.protocolo_fornecedor
        return None

    @property
    def tempo_total_aguardando_fornecedor(self):
        """Tempo total esperando fornecedores, incluindo a espera em andamento."""
        total = self.tempo_aguardando_fornecedor
        if self.aguardando_fornecedor_em:
            total += timezone.now() - self.aguardando_fornecedor_em
        return total

    def retomar_atendimento(self):
        """Sai de qualquer espera e volta para "em andamento": retoma o SLA (se estava pausado pela
        espera do solicitante) e limpa os dados da espera por fornecedor. Não salva."""
        self.retomar_sla()
        self._limpar_espera_fornecedor()
        self.status = self.Status.EM_ANDAMENTO

    def _sla_referencia(self):
        # Enquanto pausado, o "agora" do SLA fica parado no início da pausa.
        return self.sla_pausado_em or timezone.now()

    @property
    def sla_estourado(self):
        if self.status == self.Status.FECHADO:
            return False
        return bool(self.prazo_sla and self._sla_referencia() > self.prazo_sla)

    @property
    def encerrado(self):
        """Chamado fechado fica somente leitura: nenhuma ação da equipe é aceita."""
        return self.status == self.Status.FECHADO

    @property
    def sla_concluido(self):
        return self.encerrado

    @property
    def sla_percentual(self):
        """Percentual do prazo de SLA já decorrido, de 0 a 100 (100 = estourado), descontando as pausas."""
        if not self.prazo_sla:
            return 0
        total = (self.prazo_sla - self.criado_em - self.sla_tempo_pausado).total_seconds()
        decorrido = (self._sla_referencia() - self.criado_em - self.sla_tempo_pausado).total_seconds()
        if total <= 0:
            return 100
        return max(0, min(100, round(decorrido / total * 100)))

    @property
    def tempo_sla_consumido(self):
        """Tempo de SLA já gasto: da abertura até agora (ou até a pausa/fechamento), sem as pausas."""
        fim = self.sla_pausado_em or self.fechado_em or timezone.now()
        return max(fim - self.criado_em - self.sla_tempo_pausado, timedelta(0))

    @property
    def sla_proporcao_fornecedor(self):
        return proporcao_fornecedor(self.tempo_sla_consumido, self.tempo_total_aguardando_fornecedor)

    @property
    def sla_cor(self):
        if self.sla_pausado:
            return 'pausado'
        percentual = self.sla_percentual
        if percentual >= 100:
            return 'critico'
        if percentual >= 70:
            return 'atencao'
        return 'ok'

    @property
    def sla_tempo_restante_display(self):
        if not self.prazo_sla:
            return '-'
        if self.sla_pausado:
            # Aguardando o solicitante: o relógio está parado, o tempo restante não é relevante — mas,
            # se o prazo estourou antes da pausa, isso continua valendo e precisa aparecer.
            return 'Pausado · estourado' if self.sla_estourado else 'Pausado'
        segundos = (self.prazo_sla - timezone.now()).total_seconds()
        horas = int(abs(segundos) // 3600)
        minutos = int((abs(segundos) % 3600) // 60)
        texto = f'{horas}h {minutos}min'
        return f'Atrasado há {texto}' if segundos < 0 else f'{texto} restantes'


class ProcedimentoEntry(models.Model):
    """Linha do time do procedimento de atendimento — cada uma pública (visível ao
    solicitante) ou interna (restrita à equipe técnica), na ordem em que foi registrada."""

    class Tipo(models.TextChoices):
        PUBLICO = 'publico', 'Procedimento'
        INTERNO = 'interno', 'Nota interna'
        # Registrada pelo próprio solicitante ao responder um chamado "aguardando solicitante".
        RESPOSTA = 'resposta', 'Resposta do solicitante'
        # Obrigatória ao encerrar o chamado: o que foi feito para resolver. Pública (o solicitante vê).
        ENCERRAMENTO = 'encerramento', 'Anotações de encerramento'

    chamado = models.ForeignKey(Chamado, on_delete=models.CASCADE, related_name='procedimentos')
    autor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    tipo = models.CharField(max_length=15, choices=Tipo.choices, default=Tipo.PUBLICO)
    texto = models.TextField()
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['criado_em']
        verbose_name = 'Entrada de procedimento'
        verbose_name_plural = 'Entradas de procedimento'

    def __str__(self):
        return f'{self.get_tipo_display()} de {self.autor} em #{self.chamado_id}'


class EventoChamado(models.Model):
    """Registro (auditoria) do ciclo de vida do chamado: cada mudança de estado — atribuição,
    pausa, resolução, reabertura, fechamento... — com quem fez e quando. Exibido na linha do tempo
    junto com os procedimentos. `autor` vazio = ação automática do sistema."""

    class Tipo(models.TextChoices):
        ABERTURA = 'abertura', 'Abertura'
        ATRIBUICAO = 'atribuicao', 'Atribuição'
        REATRIBUICAO = 'reatribuicao', 'Reatribuição'
        AGUARDANDO = 'aguardando', 'Aguardando solicitante'
        AGUARDANDO_FORNECEDOR = 'aguardando_fornec', 'Aguardando fornecedor'
        RETOMADO = 'retomado', 'Atendimento retomado'
        RESPONDIDO = 'respondido', 'Resposta do solicitante'
        # Só em chamados antigos: antes, o técnico "resolvia" e o fechamento vinha depois.
        RESOLVIDO = 'resolvido', 'Resolução'
        REABERTO = 'reaberto', 'Reabertura'
        FECHADO = 'fechado', 'Fechamento'
        AVALIADO = 'avaliado', 'Avaliação'
        MOVIMENTACAO = 'movimentacao', 'Movimentação de ativo'
        # Equipamento afetado informado (ou removido) no atendimento — item de configuração (ITIL).
        EQUIPAMENTO = 'equipamento', 'Equipamento informado'
        USUARIO_CRIADO = 'usuario_criado', 'Usuário criado'
        CONTA_ATIVADA = 'conta_ativada', 'Conta ativada'

    ICONES = {
        'abertura': 'bi-plus-circle', 'atribuicao': 'bi-person-check', 'reatribuicao': 'bi-arrow-left-right',
        'aguardando': 'bi-pause-circle', 'aguardando_fornec': 'bi-truck', 'retomado': 'bi-play-circle',
        'respondido': 'bi-reply',
        'resolvido': 'bi-check-circle', 'reaberto': 'bi-arrow-counterclockwise', 'fechado': 'bi-lock',
        'avaliado': 'bi-star', 'movimentacao': 'bi-pc-display', 'equipamento': 'bi-pc-display', 'usuario_criado': 'bi-person-plus',
        'conta_ativada': 'bi-person-check',
    }

    chamado = models.ForeignKey(Chamado, on_delete=models.CASCADE, related_name='eventos')
    tipo = models.CharField(max_length=20, choices=Tipo.choices)
    autor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    descricao = models.CharField(max_length=255)
    # Eventos internos (ex.: movimentação de ativo) aparecem só para a equipe.
    publico = models.BooleanField(default=True)
    criado_em = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['criado_em', 'pk']
        verbose_name = 'Evento do chamado'
        verbose_name_plural = 'Eventos do chamado'

    def __str__(self):
        return f'{self.get_tipo_display()} em #{self.chamado_id}'

    @property
    def icone(self):
        return self.ICONES.get(self.tipo, 'bi-dot')

    @property
    def autor_display(self):
        if self.autor is None:
            return 'Sistema'
        return self.autor.get_full_name() or self.autor.username


class SolicitacaoUsuario(models.Model):
    """Dados do funcionário num chamado de pedido de novo usuário (subcategoria de criação de usuário),
    informados pelo gestor ao abrir. A TI cria o usuário a partir daqui e o sistema gera um link de
    ativação de uso único (o funcionário cria a própria senha; ninguém vê senha). O gestor vê o link
    no chamado e o repassa. O link vale settings.PASSWORD_RESET_TIMEOUT e deixa de valer ao ser usado
    ou quando um novo é gerado."""

    chamado = models.OneToOneField(Chamado, on_delete=models.CASCADE, related_name='solicitacao_usuario')
    first_name = models.CharField('Nome', max_length=150)
    last_name = models.CharField('Sobrenome', max_length=150)
    email = models.EmailField('E-mail')
    telefone = models.CharField('Telefone', max_length=20, blank=True)
    setor = models.ForeignKey('usuarios.Setor', on_delete=models.SET_NULL, null=True, related_name='+')
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
        help_text='Usuário criado pela TI a partir desta solicitação.',
    )
    link_ativacao = models.CharField(max_length=255, blank=True)
    link_gerado_em = models.DateTimeField(null=True, blank=True)
    ativado_em = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Solicitação de usuário'
        verbose_name_plural = 'Solicitações de usuário'

    def __str__(self):
        return f'{self.nome_completo} ({self.chamado.codigo})'

    @property
    def nome_completo(self):
        return f'{self.first_name} {self.last_name}'.strip()

    @classmethod
    def links_prontos(cls, gestor):
        """Pedidos do gestor com o link de ativação pronto e ainda válido, à espera de ser repassado/usado."""
        limite = timezone.now() - timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT)
        return cls.objects.filter(
            chamado__solicitante=gestor, usuario__isnull=False, ativado_em__isnull=True, link_gerado_em__gte=limite,
        ).select_related('chamado').order_by('-link_gerado_em')

    @property
    def link_valido_ate(self):
        if not self.link_gerado_em:
            return None
        return self.link_gerado_em + timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT)

    @property
    def link_expirado(self):
        valido_ate = self.link_valido_ate
        return bool(valido_ate and timezone.now() > valido_ate)

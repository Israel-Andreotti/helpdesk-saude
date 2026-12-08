from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone


class Marca(models.Model):
    """Fabricante de equipamento (ex.: Dell, HP). Nome único sem diferenciar maiúsculas, para não
    surgirem variações do mesmo fabricante. Criada por administradores (no formulário do ativo ou no admin)."""

    nome = models.CharField(max_length=100)

    class Meta:
        ordering = ['nome']
        constraints = [models.UniqueConstraint(Lower('nome'), name='marca_nome_unico')]

    def __str__(self):
        return self.nome


class Modelo(models.Model):
    """Modelo de equipamento de uma marca (ex.: Dell → Latitude 5440). Único por marca."""

    marca = models.ForeignKey(Marca, on_delete=models.PROTECT, related_name='modelos')
    nome = models.CharField(max_length=100)

    class Meta:
        ordering = ['marca__nome', 'nome']
        constraints = [models.UniqueConstraint('marca', Lower('nome'), name='modelo_nome_unico_por_marca')]

    def __str__(self):
        return self.nome


class Ativo(models.Model):
    class Tipo(models.TextChoices):
        NOTEBOOK = 'notebook', 'Notebook'
        DESKTOP = 'desktop', 'Desktop'
        MONITOR = 'monitor', 'Monitor'
        CELULAR = 'celular', 'Celular'
        IMPRESSORA = 'impressora', 'Impressora'
        OUTRO = 'outro', 'Outro'

    class Status(models.TextChoices):
        EM_USO = 'em_uso', 'Em uso'
        DISPONIVEL = 'disponivel', 'Disponível'
        EM_MANUTENCAO = 'em_manutencao', 'Em manutenção'
        DANIFICADO = 'danificado', 'Danificado'

    # A marca vem do modelo (ativo.marca); assim marca e modelo nunca ficam inconsistentes.
    modelo = models.ForeignKey(Modelo, on_delete=models.PROTECT, related_name='ativos')
    tipo = models.CharField(max_length=20, choices=Tipo.choices, default=Tipo.OUTRO)
    # Gerado automaticamente no save() (sequencial, a partir de 100001).
    patrimonio = models.CharField('Nº de patrimônio', max_length=50, unique=True, blank=True, editable=False)
    numero_serie = models.CharField('Nº de série', max_length=60, blank=True, default='')
    hostname = models.CharField('Hostname', max_length=60, blank=True, default='')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DISPONIVEL)

    # Lotação atual: OU num setor, OU atribuído a um funcionário (nunca os dois).
    setor = models.ForeignKey(
        'usuarios.Setor',
        on_delete=models.SET_NULL,
        related_name='ativos_lotados',
        null=True,
        blank=True,
        verbose_name='Setor de lotação',
    )
    funcionario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='ativos_atribuidos',
        null=True,
        blank=True,
        verbose_name='Atribuído a',
    )

    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['modelo__marca__nome', 'modelo__nome']
        constraints = [
            models.UniqueConstraint(
                fields=['numero_serie'], condition=~models.Q(numero_serie=''), name='ativo_numero_serie_unico',
                violation_error_message='Já existe um ativo com este número de série.',
            ),
        ]

    @staticmethod
    def _gerar_patrimonio():
        # Considera só patrimônios no formato gerado (6 dígitos), ignorando os cadastrados manualmente antes.
        ultimo = (
            Ativo.objects.filter(patrimonio__regex=r'^[0-9]{6}$')
            .order_by('-patrimonio')
            .values_list('patrimonio', flat=True)
            .first()
        )
        # Nunca abaixo de 100001: patrimônios importados como "004512" não puxam a sequência para baixo.
        return str(max(int(ultimo) + 1 if ultimo else 0, 100001))

    def save(self, *args, **kwargs):
        if not self.patrimonio:
            self.patrimonio = self._gerar_patrimonio()
        super().save(*args, **kwargs)

    @property
    def marca(self):
        return self.modelo.marca

    def __str__(self):
        return f'{self.marca} {self.modelo} ({self.patrimonio})'

    @property
    def lotacao_display(self):
        if self.funcionario_id:
            return f'{self.funcionario.get_full_name() or self.funcionario.username} (funcionário)'
        if self.setor_id:
            return str(self.setor)
        return 'Sem lotação'

    @property
    def tem_movimentacao_pendente(self):
        return self.movimentacoes.filter(status=MovimentacaoAtivo.Status.PENDENTE).exists()

    @property
    def movimentacao_pendente(self):
        """A movimentação pendente do ativo (há no máximo uma), com o chamado dela; ou None."""
        return self.movimentacoes.filter(status=MovimentacaoAtivo.Status.PENDENTE).select_related('chamado').first()


class MovimentacaoAtivo(models.Model):
    """Registro (auditoria) de toda alteração de lotação de um ativo: setor/funcionário de
    origem e destino, data/hora e o técnico que executou.

    Duas origens possíveis:
    - Via chamado (ativos/servicos.py): fica "pendente" (nada muda no ativo) até o chamado ser fechado;
      só então é efetivada por efetivar(), que também captura a origem real naquele momento.
    - Edição manual do ativo: já nasce efetivada, sem chamado vinculado.

    Os registros nunca são apagados: o ativo usa PROTECT e o Django admin é somente leitura.
    """

    class Status(models.TextChoices):
        PENDENTE = 'pendente', 'Pendente'
        EFETIVADA = 'efetivada', 'Efetivada'
        CANCELADA = 'cancelada', 'Cancelada'

    class Tipo(models.TextChoices):
        TRANSFERENCIA = 'transferencia', 'Transferência'
        EMPRESTIMO = 'emprestimo', 'Empréstimo'
        MANUTENCAO = 'manutencao', 'Manutenção externa'
        RECOLHIMENTO = 'recolhimento', 'Recolhimento para a TI'
        SUBSTITUICAO = 'substituicao', 'Substituição'

    # Vazio em edições manuais e em movimentações antigas.
    tipo = models.CharField(max_length=20, choices=Tipo.choices, blank=True, default='')
    observacao = models.CharField('Motivo', max_length=500, blank=True, default='')
    # Situação do ativo ao efetivar; vazia = definida pelo destino.
    status_destino = models.CharField(max_length=20, choices=Ativo.Status.choices, blank=True, default='')
    # Troca 1 para 1: a entrega aponta para o recolhimento do equipamento que ela substitui.
    substitui = models.OneToOneField('self', on_delete=models.PROTECT, null=True, blank=True, related_name='substituida_por')

    # Empréstimo: data combinada para o equipamento voltar (muda se o prazo for prorrogado).
    devolver_ate = models.DateField('Devolver até', null=True, blank=True)

    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDENTE)
    efetivada_em = models.DateTimeField(null=True, blank=True)

    ativo = models.ForeignKey(Ativo, on_delete=models.PROTECT, related_name='movimentacoes')
    chamado = models.ForeignKey(
        'chamados.Chamado', on_delete=models.SET_NULL, null=True, blank=True, related_name='movimentacoes_ativo'
    )

    setor_origem = models.ForeignKey(
        'usuarios.Setor', on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    funcionario_origem = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    setor_destino = models.ForeignKey(
        'usuarios.Setor', on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )
    funcionario_destino = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+'
    )

    realizado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='movimentacoes_realizadas'
    )
    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-criado_em']
        verbose_name = 'Movimentação de ativo'
        verbose_name_plural = 'Movimentações de ativo'

    def __str__(self):
        return f'Movimentação de {self.ativo} em {self.criado_em:%d/%m/%Y %H:%M}'

    @classmethod
    def emprestimos(cls):
        """Equipamentos emprestados agora: o empréstimo termina na próxima movimentação efetivada do ativo."""
        depois = cls.objects.filter(
            ativo=models.OuterRef('ativo'), status=cls.Status.EFETIVADA, efetivada_em__gt=models.OuterRef('efetivada_em')
        )
        return cls.objects.filter(
            ~models.Exists(depois), status=cls.Status.EFETIVADA, devolver_ate__isnull=False
        ).order_by('devolver_ate', 'pk')

    @classmethod
    def emprestimos_atrasados(cls, tecnico):
        """Entregues por este técnico e com a devolução vencida (aviso para ele cobrar)."""
        return cls.emprestimos().filter(realizado_por=tecnico, devolver_ate__lt=timezone.localdate())

    @classmethod
    def emprestimos_a_devolver(cls, solicitante):
        """Pedidos por este solicitante, vencidos ou a vencer até amanhã (aviso para ele devolver)."""
        return cls.emprestimos().filter(
            chamado__solicitante=solicitante, devolver_ate__lte=timezone.localdate() + timedelta(days=1)
        )

    @property
    def dias_atraso(self):
        return max((timezone.localdate() - self.devolver_ate).days, 0) if self.devolver_ate else 0

    @property
    def origem_display(self):
        if self.funcionario_origem_id:
            return self.funcionario_origem.get_full_name() or self.funcionario_origem.username
        if self.setor_origem_id:
            return str(self.setor_origem)
        return 'Sem lotação'

    @property
    def destino_display(self):
        if self.funcionario_destino_id:
            return self.funcionario_destino.get_full_name() or self.funcionario_destino.username
        if self.setor_destino_id:
            return str(self.setor_destino)
        return 'Sem lotação'

    @property
    def tipo_rotulo(self):
        return self.get_tipo_display() or ('Movimentação' if self.chamado_id else 'Edição manual')

    @property
    def data_hora(self):
        """Momento em que a lotação de fato mudou (ou o registro, se ainda pendente)."""
        return self.efetivada_em or self.criado_em

    def efetivar(self):
        """Aplica a movimentação pendente ao ativo, registrando a lotação real de origem neste momento."""
        ativo = self.ativo = Ativo.objects.select_for_update().get(pk=self.ativo_id)
        self.setor_origem = ativo.setor
        self.funcionario_origem = ativo.funcionario
        ativo.setor = self.setor_destino
        ativo.funcionario = self.funcionario_destino
        # Sem situação definida: voltou pro estoque da TI fica disponível; qualquer outro destino está em uso.
        if self.status_destino:
            ativo.status = self.status_destino
        elif self.setor_destino_id and not self.funcionario_destino_id and self.setor_destino.nome == 'TI':
            ativo.status = Ativo.Status.DISPONIVEL
        else:
            ativo.status = Ativo.Status.EM_USO
        ativo.save()
        self.status = self.Status.EFETIVADA
        self.efetivada_em = timezone.now()
        self.save()

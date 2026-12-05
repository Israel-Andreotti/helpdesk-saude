"""Fluxo de atendimento ponta a ponta (integração): abertura pela tela, procedimentos, aguardar o
solicitante, resposta, retomada, notificações e o log de eventos do ciclo de vida."""

from django.test import TestCase
from django.urls import reverse

from chamados.models import Chamado, EventoChamado, ProcedimentoEntry
from tests.fabricas import cliente, criar_chamado, criar_setor, criar_solicitante, criar_subcategoria, criar_tecnico, mensagens


class AberturaTests(TestCase):
    def setUp(self):
        self.solicitante = criar_solicitante()
        self.subcategoria = criar_subcategoria(prioridade='media', tipo='requisicao')

    def abrir(self, **dados):
        campos = {
            'categoria': self.subcategoria.categoria_id, 'subcategoria': self.subcategoria.pk,
            'setor': self.solicitante.setor_id, 'descricao': 'Preciso de acesso à pasta X.',
        }
        campos.update(dados)
        return cliente(self.solicitante).post(reverse('chamados:create'), campos, follow=True)

    def test_abre_chamado_pela_tela(self):
        resposta = self.abrir()

        chamado = Chamado.objects.filter(solicitante=self.solicitante).get()
        self.assertEqual(chamado.titulo, self.subcategoria.nome)
        self.assertEqual(chamado.status, Chamado.Status.ABERTO)
        self.assertEqual(chamado.tipo, 'requisicao')
        self.assertTrue(chamado.codigo.startswith('REQ'))
        self.assertIn('Chamado aberto com sucesso.', mensagens(resposta))
        evento = chamado.eventos.get(tipo=EventoChamado.Tipo.ABERTURA)
        self.assertEqual(evento.autor, self.solicitante)
        self.assertIn('requisição', evento.descricao)

    def test_abertura_em_setor_critico_registra_prioridade_elevada(self):
        setor_critico = criar_setor(critico=True)
        self.abrir(setor=setor_critico.pk)

        chamado = Chamado.objects.filter(solicitante=self.solicitante).get()
        self.assertEqual(chamado.prioridade, 'alta')
        self.assertIn('setor crítico', chamado.eventos.get(tipo=EventoChamado.Tipo.ABERTURA).descricao)

    def test_campos_obrigatorios(self):
        resposta = self.abrir(subcategoria='', setor='')

        self.assertFalse(Chamado.objects.filter(solicitante=self.solicitante).exists())
        self.assertEqual(resposta.status_code, 200)
        self.assertTrue(resposta.context['form'].errors)


class AberturaDeIncidenteTests(TestCase):
    """Na abertura de um incidente o solicitante informa o impacto (quem é afetado)."""

    def setUp(self):
        self.solicitante = criar_solicitante()
        self.incidente = criar_subcategoria(prioridade='baixa', tipo='incidente')

    def abrir(self, subcategoria=None, **dados):
        subcategoria = subcategoria or self.incidente
        campos = {
            'categoria': subcategoria.categoria_id, 'subcategoria': subcategoria.pk,
            'setor': self.solicitante.setor_id, 'descricao': 'A impressora não imprime.',
        }
        campos.update(dados)
        return cliente(self.solicitante).post(reverse('chamados:create'), campos, follow=True)

    def chamado(self):
        return Chamado.objects.filter(solicitante=self.solicitante).get()

    def test_incidente_exige_impacto(self):
        resposta = self.abrir()

        self.assertFalse(Chamado.objects.filter(solicitante=self.solicitante).exists())
        self.assertIn('Informe quem é afetado pelo problema.', resposta.context['form'].errors['impacto'])

    def test_impacto_invalido_e_recusado(self):
        resposta = self.abrir(impacto='hospital_inteiro')

        self.assertFalse(Chamado.objects.filter(solicitante=self.solicitante).exists())
        self.assertIn('impacto', resposta.context['form'].errors)

    def test_impacto_em_varios_setores_eleva_a_prioridade_e_fica_no_log(self):
        self.abrir(impacto='varios_setores')

        chamado = self.chamado()
        self.assertEqual(chamado.impacto, 'varios_setores')
        self.assertEqual(chamado.prioridade, 'media')
        abertura = chamado.eventos.get(tipo=EventoChamado.Tipo.ABERTURA).descricao
        self.assertIn('impacto: vários setores', abertura)
        self.assertIn('elevada por impacto em vários setores', abertura)

    def test_impacto_e_setor_critico_somam(self):
        self.abrir(impacto='varios_setores', setor=criar_setor(critico=True).pk)

        chamado = self.chamado()
        self.assertEqual(chamado.prioridade, 'alta')
        self.assertIn('elevada por setor crítico e impacto em vários setores',
                      chamado.eventos.get(tipo=EventoChamado.Tipo.ABERTURA).descricao)

    def test_impacto_individual_mantem_a_prioridade(self):
        self.abrir(impacto='individual')

        chamado = self.chamado()
        self.assertEqual((chamado.impacto, chamado.prioridade), ('individual', 'baixa'))
        self.assertNotIn('elevada', chamado.eventos.get(tipo=EventoChamado.Tipo.ABERTURA).descricao)

    def test_requisicao_nao_pede_nem_guarda_impacto(self):
        requisicao = criar_subcategoria(prioridade='baixa', tipo='requisicao')
        self.abrir(subcategoria=requisicao, impacto='varios_setores')

        chamado = self.chamado()
        self.assertEqual((chamado.impacto, chamado.prioridade), ('', 'baixa'))

    def test_detalhe_mostra_o_impacto(self):
        self.abrir(impacto='setor')

        url = reverse('chamados:detail', args=[self.chamado().pk])
        # Para a equipe, do ponto de vista de quem atende; para o solicitante, como ele escolheu.
        self.assertContains(cliente(criar_tecnico()).get(url), 'Impacto: Setor')
        self.assertContains(cliente(self.solicitante).get(url), 'Impacto: Meu setor')


class AtendimentoTests(TestCase):
    def setUp(self):
        self.tecnico = criar_tecnico()
        self.chamado = criar_chamado()
        self.solicitante = self.chamado.solicitante
        cliente(self.tecnico).post(reverse('chamados:pegar', args=[self.chamado.pk]))

    def url(self, nome):
        return reverse(f'chamados:{nome}', args=[self.chamado.pk])

    def test_procedimento_publico_conta_como_primeira_resposta(self):
        cliente(self.tecnico).post(self.url('procedimento_add'), {'tipo': 'interno', 'texto': 'Nota da equipe'})
        self.chamado.refresh_from_db()
        self.assertIsNone(self.chamado.primeira_resposta_em)  # nota interna não é resposta ao usuário

        cliente(self.tecnico).post(self.url('procedimento_add'), {'tipo': 'publico', 'texto': 'Verificando'})
        self.chamado.refresh_from_db()
        self.assertIsNotNone(self.chamado.primeira_resposta_em)

    def test_equipe_nao_registra_resposta_em_nome_do_solicitante(self):
        resposta = cliente(self.tecnico).post(self.url('procedimento_add'), {'tipo': 'resposta', 'texto': 'x'}, follow=True)

        self.assertFalse(self.chamado.procedimentos.exists())
        self.assertIn('Não foi possível registrar o procedimento.', mensagens(resposta))

    def test_aguardar_solicitante_pausa_e_exige_mensagem(self):
        cliente(self.tecnico).post(self.url('aguardar_solicitante'), {'texto': ''})
        self.chamado.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.EM_ANDAMENTO)

        cliente(self.tecnico).post(self.url('aguardar_solicitante'), {'texto': 'Qual o número do patrimônio?'})
        self.chamado.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.AGUARDANDO_SOLICITANTE)
        self.assertTrue(self.chamado.sla_pausado)
        self.assertTrue(self.chamado.pediu_info)
        self.assertIsNotNone(self.chamado.primeira_resposta_em)
        self.assertTrue(self.chamado.eventos.filter(tipo=EventoChamado.Tipo.AGUARDANDO).exists())

    def test_resposta_do_solicitante_retoma_e_notifica_o_tecnico(self):
        cliente(self.tecnico).post(self.url('aguardar_solicitante'), {'texto': 'Qual o ramal?'})

        cliente(self.solicitante).post(self.url('responder'), {'texto': 'Ramal 2045'})

        self.chamado.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.EM_ANDAMENTO)
        self.assertFalse(self.chamado.sla_pausado)
        self.assertTrue(self.chamado.procedimentos.filter(tipo=ProcedimentoEntry.Tipo.RESPOSTA, texto='Ramal 2045').exists())
        notificacoes = cliente(self.tecnico).get(reverse('chamados:notificacoes')).json()
        self.assertEqual(notificacoes['total'], 1)
        self.assertEqual(notificacoes['itens'][0]['codigo'], self.chamado.codigo)

    def test_abrir_o_chamado_marca_a_resposta_como_vista(self):
        cliente(self.tecnico).post(self.url('aguardar_solicitante'), {'texto': 'Qual o ramal?'})
        cliente(self.solicitante).post(self.url('responder'), {'texto': 'Ramal 2045'})

        cliente(criar_tecnico()).get(self.url('detail'))  # outro técnico abrir não conta
        self.assertEqual(cliente(self.tecnico).get(reverse('chamados:notificacoes')).json()['total'], 1)

        cliente(self.tecnico).get(self.url('detail'))
        self.assertEqual(cliente(self.tecnico).get(reverse('chamados:notificacoes')).json()['total'], 0)

    def test_tecnico_retoma_sem_esperar_resposta(self):
        cliente(self.tecnico).post(self.url('aguardar_solicitante'), {'texto': 'Qual o ramal?'})
        cliente(self.tecnico).post(self.url('retomar'))

        self.chamado.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.EM_ANDAMENTO)
        self.assertTrue(self.chamado.eventos.filter(tipo=EventoChamado.Tipo.RETOMADO).exists())

    def test_responder_so_quando_aguardando(self):
        resposta = cliente(self.solicitante).post(self.url('responder'), {'texto': 'oi'}, follow=True)

        self.assertIn('Este chamado não está aguardando uma resposta sua.', mensagens(resposta))
        self.assertFalse(self.chamado.procedimentos.exists())


class EsperaEAtribuicaoTests(TestCase):
    """Colocar em espera (solicitante ou fornecedor), retomar e atribuir/reatribuir pela lateral."""

    def setUp(self):
        self.tecnico = criar_tecnico()
        self.chamado = criar_chamado()
        cliente(self.tecnico).post(reverse('chamados:pegar', args=[self.chamado.pk]))

    def url(self, nome, chamado=None):
        return reverse(f'chamados:{nome}', args=[(chamado or self.chamado).pk])

    def aguardar_fornecedor(self, **dados):
        dados = {'fornecedor': 'Operadora X', 'motivo': 'Link fora do ar', 'protocolo': 'OP-123', **dados}
        return cliente(self.tecnico).post(self.url('aguardar_fornecedor'), dados, follow=True)

    def test_aguardar_fornecedor_registra_e_nao_pausa_o_sla(self):
        prazo = self.chamado.prazo_sla
        self.aguardar_fornecedor()

        self.chamado.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.AGUARDANDO_FORNECEDOR)
        self.assertEqual((self.chamado.fornecedor_espera, self.chamado.protocolo_fornecedor), ('Operadora X', 'OP-123'))
        self.assertFalse(self.chamado.sla_pausado)
        self.assertEqual(self.chamado.prazo_sla, prazo)
        self.assertTrue(self.chamado.eventos.filter(tipo=EventoChamado.Tipo.AGUARDANDO_FORNECEDOR).exists())
        # Motivo e protocolo ficam numa nota interna; o solicitante não vê.
        nota = self.chamado.procedimentos.get(tipo=ProcedimentoEntry.Tipo.INTERNO)
        self.assertIn('OP-123', nota.texto)
        self.assertIn('Link fora do ar', nota.texto)
        pagina = cliente(self.chamado.solicitante).get(self.url('detail'))
        self.assertContains(pagina, 'Aguardando fornecedor')
        self.assertNotContains(pagina, 'OP-123')

    def test_fornecedor_e_motivo_sao_obrigatorios(self):
        for faltando in ('fornecedor', 'motivo'):
            with self.subTest(faltando=faltando):
                resposta = self.aguardar_fornecedor(**{faltando: '  '})
                self.assertIn('Informe o fornecedor e o motivo da espera.', mensagens(resposta))
        self.chamado.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.EM_ANDAMENTO)

    def test_retomar_a_espera_do_fornecedor(self):
        self.aguardar_fornecedor()
        detalhe = cliente(self.tecnico).get(self.url('detail'))
        self.assertContains(detalhe, 'Retomar atendimento')
        self.assertNotContains(detalhe, 'Colocar em espera')

        cliente(self.tecnico).post(self.url('retomar'))
        self.chamado.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.EM_ANDAMENTO)
        self.assertEqual(self.chamado.fornecedor_espera, '')
        self.assertIsNone(self.chamado.aguardando_fornecedor_em)
        retomado = self.chamado.eventos.get(tipo=EventoChamado.Tipo.RETOMADO)
        self.assertIn('Operadora X', retomado.descricao)
        self.assertContains(cliente(self.tecnico).get(self.url('detail')), 'Colocar em espera')

    def test_nao_troca_de_espera_sem_retomar(self):
        self.aguardar_fornecedor()
        cliente(self.tecnico).post(self.url('aguardar_solicitante'), {'texto': 'Qual o ramal?'})

        self.chamado.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.AGUARDANDO_FORNECEDOR)

    def test_fechar_durante_a_espera_do_fornecedor_limpa_os_dados(self):
        self.aguardar_fornecedor()
        cliente(self.tecnico).post(self.url('fechar'), {'notas': 'Operadora normalizou o link.'})

        self.chamado.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.FECHADO)
        self.assertEqual(self.chamado.fornecedor_espera, '')

    def test_vencimento_do_sla_continua_no_horario_em_que_venceu(self):
        from datetime import timedelta
        from unittest import mock

        from django.utils import timezone

        vencido = timezone.now() - timedelta(hours=2)
        Chamado.objects.filter(pk=self.chamado.pk).update(prazo_sla=vencido)
        cliente(self.tecnico).post(self.url('aguardar_solicitante'), {'texto': 'Qual o ramal?'})
        # Três horas parado: ao retomar, o prazo é estendido, mas o vencimento fica onde aconteceu.
        with mock.patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(hours=3)):
            cliente(self.tecnico).post(self.url('retomar'))
        self.chamado.refresh_from_db()

        self.assertEqual(self.chamado.sla_vencido_em, vencido)
        self.assertGreater(self.chamado.prazo_sla, vencido)
        linha = cliente(self.tecnico).get(self.url('detail')).context['linha_do_tempo']
        self.assertIn(('sla_vencido', {'criado_em': vencido, 'fornecedor': ''}), linha)

    def test_sla_que_vence_na_espera_do_fornecedor_fica_explicado(self):
        from datetime import timedelta
        from unittest import mock

        from django.utils import timezone

        prazo = timezone.now() + timedelta(hours=1)
        Chamado.objects.filter(pk=self.chamado.pk).update(prazo_sla=prazo)
        self.aguardar_fornecedor()
        # Três horas esperando: o prazo (que não pausa) vence no meio da espera.
        depois = timezone.now() + timedelta(hours=3)
        with mock.patch('django.utils.timezone.now', return_value=depois):
            equipe = cliente(self.tecnico).get(self.url('detail'))  # ainda esperando: já explica
            self.assertContains(equipe, 'Venceu enquanto aguardava o fornecedor <strong>Operadora X</strong> (protocolo OP-123)')
            cliente(self.tecnico).post(self.url('retomar'))
            self.chamado.refresh_from_db()

            self.assertEqual((self.chamado.sla_vencido_fornecedor, self.chamado.sla_vencido_protocolo), ('Operadora X', 'OP-123'))
            esperado = self.chamado.tempo_aguardando_fornecedor  # ~3h esperando
            self.assertTrue(timedelta(hours=2, minutes=59) <= esperado <= timedelta(hours=3, minutes=1), esperado)
            self.assertEqual(self.chamado.prazo_sla, prazo)  # o SLA não pausou
            self.assertEqual(self.chamado.sla_vencido_em, prazo)
            equipe = cliente(self.tecnico).get(self.url('detail'))
            self.assertContains(equipe, 'Prazo de SLA vencido durante a espera pelo fornecedor Operadora X')
            # 3h corridas, todas com o fornecedor (o chamado foi aberto agora).
            self.assertContains(equipe, '100% do SLA consumido')
            # O solicitante vê o fornecedor, mas não o protocolo externo.
            solicitante = cliente(self.chamado.solicitante).get(self.url('detail'))
            self.assertContains(solicitante, 'Venceu enquanto aguardava o fornecedor')
            self.assertNotContains(solicitante, 'OP-123')

    def test_proporcao_do_sla_aguardando_fornecedor(self):
        from datetime import timedelta

        from django.utils import timezone

        self.assertIsNone(self.chamado.sla_proporcao_fornecedor)
        agora = timezone.now()
        # 10h desde a abertura, 2h pausadas: 8h de SLA consumido, 6h delas com o fornecedor.
        dados = {'criado_em': agora - timedelta(hours=10), 'sla_tempo_pausado': timedelta(hours=2),
                 'sla_pausado_em': agora, 'tempo_aguardando_fornecedor': timedelta(hours=6)}
        Chamado.objects.filter(pk=self.chamado.pk).update(**dados)
        self.chamado.refresh_from_db()
        p = self.chamado.sla_proporcao_fornecedor
        self.assertEqual((p['consumido'], p['fornecedor'], p['percentual']), (timedelta(hours=8), timedelta(hours=6), 75))
        self.assertContains(cliente(self.chamado.solicitante).get(self.url('detail')), '75% do SLA consumido')

    def test_sla_ja_vencido_antes_da_espera_nao_e_atribuido_ao_fornecedor(self):
        from datetime import timedelta

        from django.utils import timezone

        Chamado.objects.filter(pk=self.chamado.pk).update(prazo_sla=timezone.now() - timedelta(hours=1))
        self.aguardar_fornecedor()
        cliente(self.tecnico).post(self.url('retomar'))
        self.chamado.refresh_from_db()

        self.assertEqual(self.chamado.sla_vencido_fornecedor, '')
        self.assertIsNone(self.chamado.sla_vencido_aguardando_fornecedor)
        self.assertNotContains(cliente(self.tecnico).get(self.url('detail')), 'Venceu enquanto aguardava')

    def test_atribuir_chamado_sem_responsavel_e_reatribuir(self):
        livre = criar_chamado()
        outro = criar_tecnico()
        detalhe = cliente(self.tecnico).get(self.url('detail', livre))
        self.assertContains(detalhe, 'Atribuir a um técnico')
        self.assertContains(detalhe, 'Sem técnico atribuído')

        cliente(self.tecnico).post(self.url('reatribuir', livre), {'atendente': outro.pk})
        livre.refresh_from_db()
        self.assertEqual(livre.atendente, outro)
        self.assertTrue(livre.eventos.filter(tipo=EventoChamado.Tipo.ATRIBUICAO, descricao__startswith='Atribuiu').exists())

        detalhe = cliente(self.tecnico).get(self.url('detail', livre))
        self.assertContains(detalhe, 'Reatribuir chamado')
        self.assertContains(detalhe, 'Responsável atual:')
        cliente(self.tecnico).post(self.url('reatribuir', livre), {'atendente': self.tecnico.pk})
        livre.refresh_from_db()
        self.assertEqual(livre.atendente, self.tecnico)
        self.assertTrue(livre.eventos.filter(tipo=EventoChamado.Tipo.REATRIBUICAO).exists())

    def test_reatribuir_para_o_mesmo_tecnico_nao_registra_nada(self):
        resposta = cliente(self.tecnico).post(self.url('reatribuir'), {'atendente': self.tecnico.pk}, follow=True)

        self.assertTrue(any('já é o responsável' in m for m in mensagens(resposta)))
        self.assertFalse(self.chamado.eventos.filter(tipo=EventoChamado.Tipo.REATRIBUICAO).exists())

    def test_solicitante_nao_coloca_em_espera_nem_atribui(self):
        solicitante = self.chamado.solicitante
        cliente(solicitante).post(self.url('aguardar_fornecedor'), {'fornecedor': 'X', 'motivo': 'Y'})
        cliente(solicitante).post(self.url('reatribuir'), {'atendente': criar_tecnico().pk})

        self.chamado.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.EM_ANDAMENTO)
        self.assertEqual(self.chamado.atendente, self.tecnico)


class LogDeEventosTests(TestCase):
    """O log do ciclo de vida registra cada mudança de estado, na ordem, com o autor."""

    def test_ciclo_completo_gera_eventos_na_ordem(self):
        tecnico = criar_tecnico()
        chamado = criar_chamado()
        solicitante = chamado.solicitante
        url = lambda nome: reverse(f'chamados:{nome}', args=[chamado.pk])  # noqa: E731

        cliente(tecnico).post(url('pegar'))
        cliente(tecnico).post(url('aguardar_solicitante'), {'texto': 'Qual o erro?'})
        cliente(solicitante).post(url('responder'), {'texto': 'Erro 809'})
        cliente(tecnico).post(url('fechar'), {'notas': 'Resolvido.'})
        cliente(solicitante).post(url('reabrir'), {'texto': 'Voltou'})
        cliente(tecnico).post(url('fechar'), {'notas': 'Resolvido.'})
        cliente(solicitante).post(url('avaliar'), {'avaliacao': '4'})

        T = EventoChamado.Tipo
        self.assertEqual(
            list(chamado.eventos.values_list('tipo', flat=True)),
            [T.ATRIBUICAO, T.AGUARDANDO, T.RESPONDIDO, T.FECHADO, T.REABERTO, T.FECHADO, T.AVALIADO],
        )
        self.assertEqual(chamado.eventos.get(tipo=T.ATRIBUICAO).autor, tecnico)
        self.assertEqual(chamado.eventos.get(tipo=T.REABERTO).autor, solicitante)

    def test_solicitante_nao_ve_eventos_nem_notas_internas(self):
        tecnico = criar_tecnico()
        chamado = criar_chamado()
        chamado.registrar_evento(EventoChamado.Tipo.MOVIMENTACAO, tecnico, 'Registrou movimentação secreta.', publico=False)
        ProcedimentoEntry.objects.create(chamado=chamado, autor=tecnico, tipo='interno', texto='Nota interna secreta')
        ProcedimentoEntry.objects.create(chamado=chamado, autor=tecnico, tipo='publico', texto='Procedimento visível')

        pagina_solicitante = cliente(chamado.solicitante).get(reverse('chamados:detail', args=[chamado.pk])).content.decode()
        pagina_equipe = cliente(tecnico).get(reverse('chamados:detail', args=[chamado.pk])).content.decode()

        self.assertIn('Procedimento visível', pagina_solicitante)
        self.assertNotIn('secreta', pagina_solicitante)
        self.assertIn('movimentação secreta', pagina_equipe)
        self.assertIn('Nota interna secreta', pagina_equipe)

    def test_evento_sem_autor_aparece_como_sistema(self):
        evento = criar_chamado().registrar_evento(EventoChamado.Tipo.FECHADO, None, 'Fechou automaticamente.')

        self.assertEqual(evento.autor_display, 'Sistema')


class AcoesForaDoEstadoCertoTests(TestCase):
    """Ações repetidas ou fora de hora não mudam nada e avisam o usuário."""

    def setUp(self):
        self.tecnico = criar_tecnico()
        self.chamado = criar_chamado()
        self.solicitante = self.chamado.solicitante
        cliente(self.tecnico).post(reverse('chamados:pegar', args=[self.chamado.pk]))

    def url(self, nome):
        return reverse(f'chamados:{nome}', args=[self.chamado.pk])

    def aguardar(self):
        return cliente(self.tecnico).post(self.url('aguardar_solicitante'), {'texto': 'Qual o ramal?'}, follow=True)

    def test_aguardar_duas_vezes(self):
        self.aguardar()
        resposta = self.aguardar()

        self.assertTrue(any('já está em espera (aguardando solicitante)' in m for m in mensagens(resposta)))
        self.assertEqual(self.chamado.procedimentos.count(), 1)

    def test_so_o_responsavel_interage(self):
        acoes = {
            'procedimento_add': {'tipo': 'publico', 'texto': 'x'}, 'aguardar_solicitante': {'texto': 'x'},
            'aguardar_fornecedor': {'fornecedor': 'x', 'motivo': 'x'}, 'retomar': {}, 'fechar': {'notas': 'x'},
            'informar_ativo': {'ativo': '1'}, 'movimentar_ativo': {}, 'substituir_ativo': {}, 'novo_link_ativacao': {},
        }
        intruso = criar_tecnico(first_name='Outro', last_name='Técnico')
        livre = criar_chamado()
        for chamado, aviso in (
            (livre, 'Assuma o chamado primeiro.'),
            (self.chamado, f'Este chamado está com {self.tecnico.get_full_name() or self.tecnico.username}.'),
        ):
            antes = Chamado.objects.filter(pk=chamado.pk).values('status', 'atendente', 'ativo').get()
            eventos = chamado.eventos.count()
            for acao, dados in acoes.items():
                with self.subTest(acao=acao, aviso=aviso):
                    resposta = cliente(intruso).post(reverse(f'chamados:{acao}', args=[chamado.pk]), dados, follow=True)
                    self.assertEqual(mensagens(resposta), [aviso])
            self.assertEqual(Chamado.objects.filter(pk=chamado.pk).values('status', 'atendente', 'ativo').get(), antes)
            self.assertEqual((chamado.eventos.count(), chamado.procedimentos.count()), (eventos, 0))
            pagina = cliente(intruso).get(reverse('chamados:detail', args=[chamado.pk]))
            for trecho in ('id="compositor"', 'Colocar em espera', 'id="encerrarModal"', 'id="vincularAtivo"'):
                self.assertNotContains(pagina, trecho)
            self.assertContains(pagina, 'id="reatribuirModal"')
            self.assertContains(pagina, 'Você não é o técnico deste chamado.')

        # Passando o chamado para si, o técnico já pode interagir.
        cliente(intruso).post(self.url('reatribuir'), {'atendente': intruso.pk})
        cliente(intruso).post(self.url('procedimento_add'), {'tipo': 'publico', 'texto': 'Assumi daqui.'})
        self.assertTrue(self.chamado.procedimentos.filter(autor=intruso).exists())

    def test_retomar_chamado_que_nao_esta_aguardando(self):
        resposta = cliente(self.tecnico).post(self.url('retomar'), follow=True)

        self.assertIn('Este chamado não está em espera.', mensagens(resposta))
        self.assertFalse(self.chamado.eventos.filter(tipo=EventoChamado.Tipo.RETOMADO).exists())

    def test_resposta_vazia_do_solicitante(self):
        self.aguardar()
        resposta = cliente(self.solicitante).post(self.url('responder'), {'texto': '   '}, follow=True)

        self.chamado.refresh_from_db()
        self.assertIn('Escreva sua resposta antes de enviar.', mensagens(resposta))
        self.assertEqual(self.chamado.status, Chamado.Status.AGUARDANDO_SOLICITANTE)

    def test_solicitante_ve_o_que_o_tecnico_pediu(self):
        self.aguardar()
        resposta = cliente(self.solicitante).get(self.url('detail'))

        self.assertEqual(resposta.context['pedido_tecnico'].texto, 'Qual o ramal?')

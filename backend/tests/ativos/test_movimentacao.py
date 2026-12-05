"""Equipamento do chamado: busca, vínculo, movimentação e troca — registradas como pendentes e efetivadas só
quando o chamado é encerrado."""

from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from ativos import servicos
from ativos.models import Ativo, MovimentacaoAtivo
from chamados.models import Chamado
from tests.ativos.test_ativos import criar_ativo, setor_ti
from tests.fabricas import cliente, criar_chamado, criar_setor, criar_solicitante, criar_tecnico, mensagens

Status, Mov = Ativo.Status, MovimentacaoAtivo


class EquipamentoBase(TestCase):
    def setUp(self):
        self.setor = criar_setor()
        self.solicitante = criar_solicitante(setor=self.setor)
        self.chamado = criar_chamado(solicitante=self.solicitante, setor=self.setor)
        self.tecnico = criar_tecnico()
        self.c = cliente(self.tecnico)
        self.c.post(reverse('chamados:pegar', args=[self.chamado.pk]))
        self.ativo = criar_ativo(setor=self.setor, status=Status.EM_USO)

    def url(self, nome, *args):
        return reverse(f'chamados:{nome}', args=[self.chamado.pk, *args])

    def vincular(self, ativo):
        return self.c.post(self.url('informar_ativo'), {'ativo': ativo.pk}, follow=True)

    def movimentar(self, ativo=None, **dados):
        self.vincular(ativo or self.ativo)
        dados = {'tipo': 'recolhimento', 'observacao': 'Não liga', **dados}
        return self.c.post(self.url('movimentar_ativo'), dados, follow=True)

    def substituir(self, novo, **dados):
        self.vincular(self.ativo)
        dados = {'novo': novo.pk, 'observacao': 'Tela quebrada', **dados}
        return self.c.post(self.url('substituir_ativo'), dados, follow=True)

    def encerrar(self):
        self.c.post(self.url('fechar'), {'notas': 'Resolvido.'})

    def situacao(self, ativo):
        ativo.refresh_from_db()
        return ativo.setor, ativo.funcionario, ativo.status


class VinculoTests(EquipamentoBase):
    def buscar(self, q='dell', **params):
        ativos = self.c.get(self.url('buscar_ativo'), {'q': q, **params}).json()['ativos']
        return [a['id'] for a in ativos]

    def test_busca_por_patrimonio_serie_hostname_e_modelo(self):
        alvo = criar_ativo(setor=self.setor, modelo='Vostro', numero_serie='SN-77X', hostname='REC-PC-09')
        for termo in (alvo.patrimonio, 'sn-77x', 'rec-pc', 'dell vostro'):
            with self.subTest(termo=termo):
                self.assertEqual(self.buscar(termo), [alvo.pk])

    def test_busca_so_do_setor_com_alguem_dele_e_do_estoque(self):
        Ativo.objects.exclude(pk=self.ativo.pk).delete()
        do_colega = criar_ativo(setor=None, funcionario=criar_solicitante(setor=self.setor))
        estoque = criar_ativo()
        criar_ativo(setor=criar_setor())  # outro setor
        criar_ativo(status=Status.DANIFICADO)  # na TI, mas não disponível

        self.assertEqual(set(self.buscar()), {self.ativo.pk, do_colega.pk, estoque.pk})
        self.assertEqual(self.buscar(estoque=1), [estoque.pk])

    def test_busca_limita_ordena_e_ignora_termo_curto(self):
        do_solicitante = criar_ativo(setor=None, funcionario=self.solicitante)
        servicos.cadastrar(self.ativo.modelo, 'notebook', 400)
        with self.assertNumQueries(9):  # uma só de ativos; o resto é sessão, login e chamado
            resultado = self.buscar()
        self.assertEqual((len(resultado), resultado[:2]), (10, [do_solicitante.pk, self.ativo.pk]))
        self.assertIn(self.ativo.pk, self.buscar(self.setor.nome))
        estoque = Ativo.objects.order_by('-patrimonio').first()
        self.assertEqual(self.buscar(estoque.patrimonio), [estoque.pk])
        self.assertEqual(self.buscar('d'), [])

    def test_vincular_mostra_o_card_e_desvincular(self):
        outro = criar_chamado()
        Chamado.objects.filter(pk=outro.pk).update(ativo=self.ativo)
        pagina = self.vincular(self.ativo)
        for trecho in (self.ativo.patrimonio, 'Aparece em 1 outro chamado', '#movimentarModal', '#substituirModal'):
            self.assertContains(pagina, trecho)
        self.assertTrue(self.chamado.eventos.filter(tipo='equipamento', publico=False).exists())

        self.c.post(self.url('informar_ativo'), {'remover': '1'})
        self.chamado.refresh_from_db()
        self.assertIsNone(self.chamado.ativo)

    def test_equipamento_de_outro_setor_e_recusado_na_propria_secao(self):
        resposta = self.vincular(criar_ativo(setor=criar_setor()))

        self.chamado.refresh_from_db()
        self.assertIsNone(self.chamado.ativo)
        self.assertIn('Escolha um equipamento da lista.', mensagens(resposta))
        self.assertNotContains(resposta, 'alert-danger')

    def test_solicitante_nao_ve_a_secao(self):
        self.vincular(self.ativo)
        self.assertNotContains(cliente(self.solicitante).get(self.url('detail')), self.ativo.patrimonio)


class MovimentarTests(EquipamentoBase):
    def test_so_vale_ao_encerrar_e_fica_no_historico_dos_dois(self):
        self.movimentar()
        self.assertEqual(self.situacao(self.ativo), (self.setor, None, Status.EM_USO))
        self.encerrar()
        self.assertEqual(self.situacao(self.ativo), (setor_ti(), None, Status.DISPONIVEL))

        mov = self.ativo.movimentacoes.get()
        self.assertEqual((mov.status, mov.tipo, mov.observacao, mov.realizado_por, mov.setor_origem),
                         (Mov.Status.EFETIVADA, Mov.Tipo.RECOLHIMENTO, 'Não liga', self.tecnico, self.setor))
        ficha = self.c.get(reverse('ativos:historico', args=[self.ativo.pk]))
        for trecho in (self.chamado.codigo, 'Não liga', 'Recolhimento para a TI'):
            self.assertContains(ficha, trecho)
        eventos = self.chamado.eventos.filter(tipo='movimentacao', publico=False)
        self.assertEqual(eventos.count(), 2)  # registrou e efetivou
        self.assertIn('Não liga', eventos.first().descricao)

    def test_destino_e_situacao_de_cada_tipo(self):
        destino = criar_setor()
        pessoa = criar_solicitante(setor=destino)
        casos = [
            ({'tipo': 'transferencia', 'setor': destino.pk}, (destino, None, Status.EM_USO)),
            ({'tipo': 'emprestimo', 'setor': destino.pk, 'funcionario': pessoa.pk, 'devolver_ate': timezone.localdate()},
             (None, pessoa, Status.EM_USO)),
            ({'tipo': 'manutencao'}, (setor_ti(), None, Status.EM_MANUTENCAO)),
            ({'tipo': 'recolhimento', 'status': 'danificado'}, (setor_ti(), None, Status.DANIFICADO)),
        ]
        ativos = []
        for dados, _ in casos:
            ativos.append(criar_ativo(setor=self.setor, status=Status.EM_USO))
            self.movimentar(ativos[-1], **dados)
        self.encerrar()
        for ativo, (dados, esperado) in zip(ativos, casos):
            with self.subTest(tipo=dados['tipo']):
                self.assertEqual(self.situacao(ativo), esperado)

    def test_entrega_do_estoque_ao_setor_do_chamado(self):
        novo = criar_ativo()
        pagina = self.vincular(novo)
        self.assertEqual(pagina.context['movimentar_form'].initial['setor'], self.setor.pk)  # destino sugerido
        self.movimentar(novo, tipo='transferencia', setor=self.setor.pk)
        self.encerrar()
        self.assertEqual(self.situacao(novo), (self.setor, None, Status.EM_USO))

    def test_dados_invalidos_nao_registram_nada(self):
        de_fora = criar_solicitante(setor=criar_setor())
        for dados, erro in (
            ({'observacao': ' '}, 'Informe o motivo.'),
            ({'tipo': 'transferencia'}, 'Escolha o setor de destino.'),
            ({'tipo': 'transferencia', 'setor': self.setor.pk}, f'{self.ativo} já está em {self.setor}.'),
            ({'tipo': 'emprestimo', 'setor': self.setor.pk, 'funcionario': de_fora.pk}, f'O responsável não é do setor {self.setor}.'),
        ):
            with self.subTest(erro=erro):
                self.assertIn(erro, mensagens(self.movimentar(**dados)))
        self.assertFalse(Mov.objects.filter(chamado=self.chamado).exists())

    def test_uma_pendente_por_ativo_e_cancelar(self):
        self.movimentar()
        erro = f'{self.ativo} já tem movimentação pendente no {self.chamado.codigo}.'
        self.assertIn(erro, mensagens(self.movimentar()))

        self.c.post(self.url('cancelar_movimentacao', self.ativo.movimentacoes.get().pk))
        self.encerrar()
        self.assertEqual(self.situacao(self.ativo), (self.setor, None, Status.EM_USO))
        self.assertEqual(self.ativo.movimentacoes.get().status, Mov.Status.CANCELADA)  # continua registrada

    def test_aberta_pelo_encerramento_volta_para_ele(self):
        self.vincular(self.ativo)
        resposta = self.c.post(self.url('movimentar_ativo'), {'tipo': 'manutencao', 'observacao': 'x', 'encerrar': '1'})
        self.assertRedirects(resposta, self.url('detail') + '?encerrar=1')

    def test_encerramento_lembra_ou_lista_o_que_vai_valer(self):
        pergunta = 'Houve entrega, troca ou devolução de equipamento?'
        self.assertContains(self.c.get(self.url('detail')), pergunta)
        self.assertNotContains(self.movimentar(), pergunta)


class SubstituirTests(EquipamentoBase):
    def test_troca_os_dois_ao_encerrar(self):
        pessoa = criar_solicitante(setor=self.setor)
        Ativo.objects.filter(pk=self.ativo.pk).update(setor=None, funcionario=pessoa)
        novo = criar_ativo()
        self.substituir(novo, status='danificado')
        self.assertEqual(self.situacao(novo), (setor_ti(), None, Status.DISPONIVEL))
        self.encerrar()
        self.assertEqual(self.situacao(novo), (None, pessoa, Status.EM_USO))
        self.assertEqual(self.situacao(self.ativo), (setor_ti(), None, Status.DANIFICADO))
        self.assertEqual(novo.movimentacoes.get().substitui, self.ativo.movimentacoes.get())

    def test_e_tudo_ou_nada(self):
        novo = criar_ativo()
        original = Mov.save

        def falhar_na_entrega(mov, *args, **kwargs):
            if mov.substitui_id:
                raise servicos.MovimentacaoInvalida('Falhou.')
            return original(mov, *args, **kwargs)

        with mock.patch.object(Mov, 'save', falhar_na_entrega):
            self.substituir(novo)
        self.assertFalse(Mov.objects.filter(chamado=self.chamado).exists())

    def test_novo_precisa_estar_no_estoque(self):
        ocupado = criar_ativo(setor=criar_setor(), status=Status.EM_USO)
        self.assertIn(f'{ocupado} não está disponível no estoque.', mensagens(self.substituir(ocupado)))

    def test_cancelar_um_lado_cancela_a_troca(self):
        novo = criar_ativo()
        self.substituir(novo)
        self.c.post(self.url('cancelar_movimentacao', novo.movimentacoes.get().pk))
        self.assertEqual(set(Mov.objects.filter(chamado=self.chamado).values_list('status', flat=True)), {Mov.Status.CANCELADA})


class CadastroEmLoteTests(TestCase):
    def cadastrar(self, **dados):
        modelo = criar_ativo().modelo
        return cliente(criar_tecnico()).post(
            reverse('ativos:cadastrar'), {'marca': modelo.marca_id, 'modelo': modelo.pk, 'tipo': 'notebook', **dados}, follow=True
        )

    def test_cem_de_uma_vez_com_patrimonios_em_sequencia(self):
        antes = set(Ativo.objects.values_list('pk', flat=True))
        series = [f'SN{i:03}' for i in range(100)]
        resposta = self.cadastrar(quantidade=100, numeros_serie='\r\n'.join(series) + '\n\n')

        novos = list(Ativo.objects.exclude(pk__in=antes).exclude(numero_serie='').order_by('patrimonio'))
        self.assertEqual([a.numero_serie for a in novos], series)
        patrimonios = [int(a.patrimonio) for a in novos]
        self.assertEqual(patrimonios, list(range(patrimonios[0], patrimonios[0] + 100)))
        self.assertEqual({(a.setor, a.status) for a in novos}, {(setor_ti(), Status.DISPONIVEL)})
        self.assertIn(f'100 ativos cadastrados: patrimônios {patrimonios[0]} a {patrimonios[-1]}.', mensagens(resposta))

    def test_series_repetidas_ou_em_numero_errado_nao_cadastram(self):
        criar_ativo(numero_serie='JA-EXISTE')
        for dados in (
            {'quantidade': 2, 'numeros_serie': 'A\nA'}, {'quantidade': 1, 'numeros_serie': 'JA-EXISTE'},
            {'quantidade': 3, 'numeros_serie': 'A\nB'}, {'quantidade': 501},
        ):
            with self.subTest(dados=dados):
                resposta = self.cadastrar(**dados)
                self.assertTrue(resposta.context['form'].errors)
                self.assertFalse(Ativo.objects.filter(numero_serie__in=['A', 'B']).exists())


class SetorUnicoTests(TestCase):
    def test_unifica_tecnologia_da_informacao_em_ti(self):
        from importlib import import_module

        from django.apps import apps

        from usuarios.models import Setor

        ti, duplicado = setor_ti(), Setor.objects.create(nome='Tecnologia da Informação')
        pessoa, chamado = criar_solicitante(setor=duplicado), criar_chamado(setor=duplicado)
        mov = Mov.objects.create(ativo=criar_ativo(), setor_origem=duplicado, setor_destino=ti, realizado_por=criar_tecnico())
        import_module('usuarios.migrations.0012_unificar_setor_ti').unificar(apps, None)

        self.assertFalse(Setor.objects.filter(pk=duplicado.pk).exists())
        for objeto, campo in ((pessoa, 'setor'), (chamado, 'setor'), (mov, 'setor_origem')):
            objeto.refresh_from_db()
            self.assertEqual(getattr(objeto, campo), ti)

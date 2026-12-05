"""Empréstimo: o solicitante pede com data de devolução, o chamado fecha na entrega e o controle segue no
equipamento (avisos, prorrogação e devolução)."""

from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from ativos import servicos
from ativos.models import Ativo, MovimentacaoAtivo
from chamados.models import Chamado, Subcategoria
from tests.ativos.test_ativos import criar_ativo, setor_ti
from tests.fabricas import cliente, criar_admin, criar_setor, criar_solicitante, criar_subcategoria, criar_tecnico, mensagens


class EmprestimoTests(TestCase):
    def setUp(self):
        self.hoje = timezone.localdate()
        self.ate = self.hoje + timedelta(days=10)
        self.setor = criar_setor()
        self.solicitante = criar_solicitante(setor=self.setor)
        self.tecnico = criar_tecnico()
        self.c = cliente(self.tecnico)
        self.subcategoria = Subcategoria.objects.get(nome='Empréstimo de equipamento')

    def pedir(self, data):
        return cliente(self.solicitante).post(reverse('chamados:create'), {
            'categoria': self.subcategoria.categoria_id, 'subcategoria': self.subcategoria.pk, 'setor': self.setor.pk,
            'descricao': 'Preciso de um notebook para um curso.', 'devolver_ate': data,
        })

    def emprestar(self):
        """Pedido atendido até o encerramento; devolve a movimentação do empréstimo."""
        self.pedir(self.ate)
        self.chamado = Chamado.objects.get(solicitante=self.solicitante)
        self.ativo = criar_ativo()
        self.c.post(reverse('chamados:pegar', args=[self.chamado.pk]))
        self.c.post(reverse('chamados:informar_ativo', args=[self.chamado.pk]), {'ativo': self.ativo.pk})
        sugerido = self.c.get(reverse('chamados:detail', args=[self.chamado.pk])).context['movimentar_form'].initial
        self.c.post(reverse('chamados:movimentar_ativo', args=[self.chamado.pk]), sugerido)
        self.c.post(reverse('chamados:fechar', args=[self.chamado.pk]), {'notas': 'Entregue.'})
        return MovimentacaoAtivo.emprestimos().get(ativo=self.ativo)

    def no_dia(self, dias):
        """O relógio a `dias` do prazo de devolução (negativo = antes)."""
        momento = timezone.now() + timedelta(days=10 + dias)
        return mock.patch('django.utils.timezone.now', return_value=momento)

    def test_data_obrigatoria_e_a_partir_de_hoje(self):
        for data, erro in (('', 'Informe a data de devolução.'), (self.hoje - timedelta(days=1), 'Escolha uma data a partir de hoje.')):
            self.assertEqual(self.pedir(data).context['form'].errors['devolver_ate'], [erro])
        self.assertFalse(Chamado.objects.filter(solicitante=self.solicitante).exists())

    def test_outros_servicos_ignoram_a_data(self):
        self.subcategoria = criar_subcategoria(tipo='requisicao')
        self.pedir('2001-01-01')
        self.assertIsNone(Chamado.objects.get(solicitante=self.solicitante).devolver_ate)

    def test_entrega_fecha_o_chamado_e_o_equipamento_fica_emprestado(self):
        emprestimo = self.emprestar()

        self.chamado.refresh_from_db()
        self.ativo.refresh_from_db()
        self.assertEqual(self.chamado.status, Chamado.Status.FECHADO)
        self.assertEqual((self.ativo.funcionario, emprestimo.devolver_ate), (self.solicitante, self.ate))
        self.assertContains(self.c.get(reverse('ativos:list') + '?buscar=1'), f'Emprestado até {self.ate:%d/%m}')
        self.assertContains(self.c.get(reverse('ativos:emprestimos')), self.ativo.patrimonio)

    def test_avisos_ao_solicitante_na_vespera_e_ao_tecnico_no_atraso(self):
        self.emprestar()
        outro = criar_tecnico()
        for dias, avisa_solicitante, avisa_tecnico in ((-2, False, False), (-1, True, False), (0, True, False), (1, True, True)):
            with self.subTest(dias=dias), self.no_dia(dias):
                meus = cliente(self.solicitante).get(reverse('chamados:list'))
                self.assertEqual(bool(meus.context['emprestimos_a_devolver']), avisa_solicitante)
                for quem, avisa in ((self.tecnico, avisa_tecnico), (outro, False)):
                    fila = cliente(quem).get(reverse('chamados:list'))
                    self.assertEqual('não foi devolvido no prazo' in fila.content.decode(), avisa)
        with self.no_dia(3):
            self.assertContains(self.c_nova().get(reverse('ativos:emprestimos')), 'Atrasado há 3 dias')

    def c_nova(self):
        return cliente(self.tecnico)  # sessão aberta no relógio atual

    def test_devolver_volta_para_a_ti_e_encerra_o_emprestimo(self):
        emprestimo = self.emprestar()
        url = reverse('ativos:emprestimo_devolver', args=[emprestimo.pk])
        self.c.post(url, {'status': 'danificado'})

        self.ativo.refresh_from_db()
        self.assertEqual((self.ativo.setor, self.ativo.funcionario, self.ativo.status), (setor_ti(), None, Ativo.Status.DANIFICADO))
        self.assertFalse(MovimentacaoAtivo.emprestimos().exists())
        self.assertTrue(self.chamado.eventos.filter(descricao__startswith='Registrou a devolução').exists())
        resposta = self.c.post(url, {'status': 'disponivel'}, follow=True)  # segundo clique
        self.assertIn(f'{self.ativo} já foi devolvido.', mensagens(resposta))
        self.assertEqual(self.ativo.movimentacoes.count(), 2)

    def test_prorrogar_exige_motivo_e_atualiza_o_chamado(self):
        emprestimo = self.emprestar()
        url, nova = reverse('ativos:emprestimo_prorrogar', args=[emprestimo.pk]), self.ate + timedelta(days=5)
        self.assertIn('Informe o motivo.', mensagens(self.c.post(url, {'devolver_ate': nova}, follow=True)))
        self.c.post(url, {'devolver_ate': nova, 'observacao': 'Curso adiado'})

        emprestimo.refresh_from_db()
        self.chamado.refresh_from_db()
        self.assertEqual((emprestimo.devolver_ate, self.chamado.devolver_ate), (nova, nova))
        self.assertTrue(self.chamado.eventos.filter(descricao__endswith='Motivo: Curso adiado').exists())

    def test_troca_do_emprestado_herda_o_prazo(self):
        emprestimo = self.emprestar()
        novo = criar_ativo()
        self.ativo.refresh_from_db()
        for mov in servicos.substituir(self.chamado, self.ativo, novo, self.tecnico, 'Não liga'):
            mov.efetivar()

        atual = MovimentacaoAtivo.emprestimos().get()
        self.assertEqual((atual.ativo, atual.devolver_ate), (novo, emprestimo.devolver_ate))

    def test_solicitante_nao_acessa(self):
        emprestimo = self.emprestar()
        c = cliente(self.solicitante)
        self.assertEqual(c.get(reverse('ativos:emprestimos')).status_code, 403)
        self.assertEqual(c.post(reverse('ativos:emprestimo_devolver', args=[emprestimo.pk])).status_code, 403)

    def test_admin_liga_o_emprestimo_no_catalogo(self):
        admin, sub = cliente(criar_admin()), criar_subcategoria(tipo='requisicao')
        url = reverse('chamados:subcategoria_emprestimo', args=[sub.pk])
        admin.post(url)
        sub.refresh_from_db()
        self.assertTrue(sub.emprestimo)
        admin.post(reverse('chamados:subcategoria_tipo', args=[sub.pk]), {'tipo': 'incidente'})  # incidente não empresta
        admin.post(url)
        sub.refresh_from_db()
        self.assertFalse(sub.emprestimo)
        self.assertEqual(self.c.post(url).status_code, 403)

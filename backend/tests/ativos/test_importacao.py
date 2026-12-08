"""Importação de ativos por planilha (.xlsx/.csv): leitura, validação tudo-ou-nada, prévia e confirmação."""

import io

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook

from ativos import importacao
from ativos.models import Ativo, Marca, Modelo
from tests.ativos.test_ativos import criar_ativo, setor_ti
from tests.fabricas import cliente, criar_admin, criar_setor, criar_solicitante, criar_tecnico, mensagens


def csv(texto, nome='base.csv', codificacao='utf-8-sig'):
    return SimpleUploadedFile(nome, texto.encode(codificacao), content_type='text/csv')


def xlsx(linhas, nome='base.xlsx'):
    livro = Workbook()
    for linha in linhas:
        livro.active.append(linha)
    saida = io.BytesIO()
    livro.save(saida)
    return SimpleUploadedFile(nome, saida.getvalue())


class LeituraTests(TestCase):
    def test_csv_com_ponto_e_virgula_cp1252_e_cabecalhos_variados(self):
        arquivo = csv('Fabricante;MODELO;Nº de Série;Situação;Coluna extra\n\nDell;Latitude;ABC1;Em uso;x\n', codificacao='cp1252')
        self.assertEqual(importacao.ler(arquivo), [
            (3, {'marca': 'Dell', 'modelo': 'Latitude', 'numero_serie': 'ABC1', 'status': 'Em uso'}),
        ])

    def test_xlsx_com_numeros_vira_texto(self):
        arquivo = xlsx([['Marca', 'Modelo', 'Patrimônio', 'Matrícula'], ['HP', 'ProDesk', 4512, 100001.0]])
        self.assertEqual(importacao.ler(arquivo), [
            (2, {'marca': 'HP', 'modelo': 'ProDesk', 'patrimonio': '4512', 'matricula': '100001'}),
        ])

    def test_recusa_arquivo_invalido(self):
        casos = [
            (SimpleUploadedFile('base.pdf', b'x'), 'Envie uma planilha .xlsx ou .csv.'),
            (csv('Marca;Tipo\nDell;Notebook\n'), 'Faltam as colunas: Modelo'),
            (csv('Marca;Modelo\n'), 'não tem nenhum ativo'),
            (SimpleUploadedFile('base.xlsx', b'nao e um zip'), 'Não foi possível abrir'),
        ]
        for arquivo, mensagem in casos:
            with self.subTest(arquivo=arquivo.name), self.assertRaisesMessage(importacao.PlanilhaInvalida, mensagem):
                importacao.ler(arquivo)

    def test_limite_de_linhas(self):
        texto = 'Marca;Modelo\n' + 'Dell;Latitude\n' * (importacao.LIMITE_LINHAS + 1)
        with self.assertRaisesMessage(importacao.PlanilhaInvalida, 'Divida em mais de um arquivo'):
            importacao.ler(csv(texto))


class ValidacaoTests(TestCase):
    def setUp(self):
        self.setor = criar_setor()
        self.funcionario = criar_solicitante()

    def validar(self, *linhas):
        return importacao.validar([(i, dados) for i, dados in enumerate(linhas, start=2)])

    def test_linha_valida_com_padroes(self):
        resultado = self.validar(
            {'marca': 'Dell', 'modelo': 'Latitude'},
            {'marca': 'Dell', 'modelo': 'Latitude', 'tipo': 'notebook', 'setor': self.setor.nome.upper()},
            {'marca': 'Dell', 'modelo': 'Latitude', 'matricula': self.funcionario.matricula, 'status': 'disponivel'},
        )
        self.assertEqual(resultado.erros, [])
        estoque, no_setor, com_funcionario = resultado.prontos
        self.assertEqual((estoque['setor'], estoque['status'], estoque['tipo']), (setor_ti().pk, 'disponivel', 'outro'))
        self.assertEqual((no_setor['setor'], no_setor['status'], no_setor['tipo']), (self.setor.pk, 'em_uso', 'notebook'))
        self.assertEqual((com_funcionario['funcionario'], com_funcionario['status']), (self.funcionario.pk, 'disponivel'))
        self.assertEqual(resultado.resumo, {'total': 3, 'estoque': 1, 'setores': 1, 'funcionarios': 1, 'patrimonios_gerados': 3})

    def test_erros_de_cada_linha(self):
        existente = criar_ativo(numero_serie='SERIE-JA')
        resultado = self.validar(
            {'modelo': 'Latitude'},
            {'marca': 'Dell', 'modelo': 'Latitude', 'tipo': 'Tablet', 'status': 'Perdido'},
            {'marca': 'Dell', 'modelo': 'Latitude', 'setor': 'Setor que não existe'},
            {'marca': 'Dell', 'modelo': 'Latitude', 'setor': self.setor.nome, 'matricula': self.funcionario.matricula},
            {'marca': 'Dell', 'modelo': 'Latitude', 'matricula': '999999'},
            {'marca': 'Dell', 'modelo': 'Latitude', 'patrimonio': existente.patrimonio, 'numero_serie': 'serie-ja'},
            {'marca': 'Dell', 'modelo': 'Latitude', 'patrimonio': 'P-1', 'numero_serie': 'S-1'},
            {'marca': 'Dell', 'modelo': 'Latitude', 'patrimonio': 'P-1', 'numero_serie': 's-1'},
            {'marca': 'Dell', 'modelo': 'Latitude', 'hostname': 'h' * 61},
        )
        self.assertEqual(resultado.erros, [
            (2, 'Marca não preenchida.'),
            (3, 'Tipo "Tablet" não existe (use Notebook, Desktop, Monitor, Celular, Impressora, Outro).'),
            (3, 'Situação "Perdido" não existe (use Em uso, Disponível, Em manutenção, Danificado).'),
            (4, 'Setor "Setor que não existe" não está cadastrado.'),
            (5, 'Informe setor ou matrícula, não os dois.'),
            (6, 'Matrícula 999999 não pertence a um usuário ativo.'),
            (7, f'Patrimônio {existente.patrimonio} já está cadastrado.'),
            (7, 'Nº de série serie-ja já está cadastrado.'),
            (9, 'Patrimônio P-1 repetido (linha 8).'),
            (9, 'Nº de série s-1 repetido (linha 8).'),
            (10, 'Hostname passa de 60 caracteres.'),
        ])

    def test_marcas_e_modelos_novos_sem_diferenciar_maiusculas(self):
        criar_ativo(marca='Dell', modelo='Latitude')
        resultado = self.validar(
            {'marca': 'DELL', 'modelo': 'latitude'},
            {'marca': 'dell', 'modelo': 'Optiplex'},
            {'marca': 'Lenovo', 'modelo': 'ThinkPad'},
            {'marca': 'LENOVO', 'modelo': 'thinkpad'},
        )
        self.assertEqual(resultado.marcas_novas, ['Lenovo'])
        self.assertEqual(resultado.modelos_novos, ['Dell Optiplex', 'Lenovo ThinkPad'])


class ImportarTests(TestCase):
    def test_grava_mantendo_e_gerando_patrimonios(self):
        anterior = criar_ativo(marca='Dell', modelo='Latitude')
        setor = criar_setor()
        resultado = importacao.validar([
            (2, {'marca': 'dell', 'modelo': 'LATITUDE', 'patrimonio': 'ANTIGO-7', 'setor': setor.nome, 'hostname': 'PC-1'}),
            (3, {'marca': 'Lenovo', 'modelo': 'ThinkPad', 'numero_serie': 'XYZ'}),
            (4, {'marca': 'lenovo', 'modelo': 'thinkpad'}),
        ])

        ativos = importacao.importar(resultado.prontos)

        self.assertEqual([a.patrimonio for a in ativos],
                         ['ANTIGO-7', str(int(anterior.patrimonio) + 1), str(int(anterior.patrimonio) + 2)])
        antigo = Ativo.objects.get(patrimonio='ANTIGO-7')
        self.assertEqual((antigo.modelo, antigo.setor, antigo.hostname, antigo.status), (anterior.modelo, setor, 'PC-1', 'em_uso'))
        self.assertEqual(Marca.objects.filter(nome__iexact='lenovo').count(), 1)
        self.assertEqual(Modelo.objects.filter(nome__iexact='thinkpad').count(), 1)
        self.assertFalse(Ativo.objects.get(numero_serie='XYZ').movimentacoes.exists())


class ImportarViewTests(TestCase):
    url = reverse('ativos:importar')

    def setUp(self):
        self.admin = cliente(criar_admin())

    def test_so_administrador(self):
        for usuario in (criar_tecnico(), criar_solicitante()):
            with self.subTest(perfil=usuario.perfil):
                self.assertEqual(cliente(usuario).get(self.url).status_code, 403)
                self.assertEqual(cliente(usuario).get(reverse('ativos:importar_modelo')).status_code, 403)

    def test_botao_na_lista_so_para_administrador(self):
        self.assertContains(self.admin.get(reverse('ativos:list')), self.url)
        self.assertNotContains(cliente(criar_tecnico()).get(reverse('ativos:list')), self.url)

    def test_previa_e_confirmacao(self):
        resposta = self.admin.post(self.url, {'arquivo': csv('Marca;Modelo;Tipo\nAcer;Aspire;Notebook\nAcer;Aspire;Notebook\n')})
        self.assertContains(resposta, '2 ativos prontos para importar')
        self.assertContains(resposta, 'Marcas novas:')
        self.assertFalse(Ativo.objects.filter(modelo__nome='Aspire').exists())

        resposta = self.admin.post(self.url, {'confirmar': '1'}, follow=True)

        self.assertEqual(Ativo.objects.filter(modelo__nome='Aspire', tipo='notebook').count(), 2)
        self.assertIn('2 ativos importados.', mensagens(resposta))
        self.assertNotIn(importacao_chave(), self.admin.session)

    def test_erros_nao_importam_nada(self):
        resposta = self.admin.post(self.url, {'arquivo': csv('Marca;Modelo\nAcer;Aspire\n;Sem marca\n')})
        self.assertContains(resposta, 'Nada foi importado.')
        self.assertContains(resposta, 'Marca não preenchida.')
        self.assertNotIn(importacao_chave(), self.admin.session)
        self.assertRedirects(self.admin.post(self.url, {'confirmar': '1'}), self.url)
        self.assertFalse(Ativo.objects.filter(modelo__nome='Aspire').exists())

    def test_confirmacao_valida_de_novo(self):
        self.admin.post(self.url, {'arquivo': csv('Marca;Modelo;Nº de série\nAcer;Aspire;DUP-1\n')})
        criar_ativo(numero_serie='DUP-1')

        resposta = self.admin.post(self.url, {'confirmar': '1'})

        self.assertContains(resposta, 'Nº de série DUP-1 já está cadastrado.')
        self.assertFalse(Ativo.objects.filter(modelo__nome='Aspire').exists())

    def test_arquivo_invalido_mostra_erro_no_campo(self):
        resposta = self.admin.post(self.url, {'arquivo': SimpleUploadedFile('base.txt', b'x')})
        self.assertContains(resposta, 'Envie uma planilha .xlsx ou .csv.')

    def test_planilha_modelo_e_importavel(self):
        resposta = self.admin.get(reverse('ativos:importar_modelo'))
        self.assertEqual(resposta['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('attachment', resposta['Content-Disposition'])
        criar_solicitante(matricula='100001') if not _existe_matricula('100001') else None
        criar_setor('Recepção') if not _existe_setor('Recepção') else None
        linhas = importacao.ler(SimpleUploadedFile('modelo.csv', resposta.content))
        self.assertEqual([c for c, _ in linhas], [2, 3])
        self.assertEqual(importacao.validar(linhas).erros, [])


def importacao_chave():
    from ativos.views import AtivoImportarView
    return AtivoImportarView.CHAVE_SESSAO


def _existe_matricula(matricula):
    from usuarios.models import Usuario
    return Usuario.objects.filter(matricula=matricula, is_active=True).exists()


def _existe_setor(nome):
    from usuarios.models import Setor
    return Setor.objects.filter(nome__iexact=nome).exists()

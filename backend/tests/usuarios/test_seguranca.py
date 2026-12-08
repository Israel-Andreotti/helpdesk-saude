"""Segurança das contas: escalonamento de privilégio (perfil só concedido por administrador), reset de
senha restrito, log de auditoria sem senhas, administrador inicial que não sobrescreve a senha a
cada inicialização e SECRET_KEY obrigatória e forte em produção. Inclui as tentativas não autorizadas."""

import os
import subprocess
import sys
from io import StringIO
from unittest import mock

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.utils import get_random_secret_key
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from config.seguranca import CHAVE_DESENVOLVIMENTO, obter_secret_key
from tests.fabricas import SENHA, cliente, criar_admin, criar_setor, criar_solicitante, criar_tecnico
from usuarios.ativacao import gerar_link_ativacao
from usuarios.forms import UsuarioCadastroForm
from usuarios.models import Usuario

PERFIS = Usuario.Perfil


def dados_cadastro(username, perfil):
    return {
        'nome_completo': 'Novo Usuário', 'email': f'{username}@exemplo.com',
        'telefone': '', 'perfil': perfil, 'setor': criar_setor().pk,
    }


def dados_edicao(usuario, **mudancas):
    dados = {
        'first_name': usuario.first_name, 'last_name': usuario.last_name, 'email': usuario.email or 'x@exemplo.com',
        'telefone': usuario.telefone, 'perfil': usuario.perfil, 'setor': usuario.setor_id or '',
    }
    dados.update(mudancas)
    return dados


class RegraDePermissaoTests(TestCase):
    """Usuario.perfis_atribuiveis / pode_gerenciar: a regra única usada pelas views e pelo formulário."""

    def test_perfis_que_cada_um_pode_conceder(self):
        self.assertEqual(set(criar_admin().perfis_atribuiveis()), set(PERFIS.values))
        self.assertEqual(criar_tecnico().perfis_atribuiveis(), [PERFIS.SOLICITANTE])
        self.assertEqual(criar_solicitante().perfis_atribuiveis(), [])

    def test_quem_pode_gerenciar_quem(self):
        admin, tecnico, solicitante = criar_admin(), criar_tecnico(), criar_solicitante()
        outro_admin, outro_tecnico = criar_admin(), criar_tecnico()
        super_admin = criar_admin(super_admin=True)

        for alvo in (solicitante, tecnico, outro_admin):
            self.assertTrue(admin.pode_gerenciar(alvo))
        self.assertTrue(tecnico.pode_gerenciar(solicitante))
        for alvo in (outro_tecnico, tecnico, admin):
            self.assertFalse(tecnico.pode_gerenciar(alvo))
        for alvo in (solicitante, tecnico, admin):
            self.assertFalse(solicitante.pode_gerenciar(alvo))
        for quem_tenta in (admin, tecnico, solicitante):
            self.assertFalse(quem_tenta.pode_gerenciar(super_admin))

    def test_formulario_sem_editor_so_aceita_solicitante(self):
        form = UsuarioCadastroForm(data=dados_cadastro('sem.editor', PERFIS.ADMINISTRADOR))

        self.assertEqual([v for v, _ in form.fields['perfil'].choices], [PERFIS.SOLICITANTE])
        self.assertFalse(form.is_valid())
        self.assertIn('perfil', form.errors)


class EscalonamentoDePrivilegioTests(TestCase):
    def setUp(self):
        self.tecnico = criar_tecnico()
        self.c = cliente(self.tecnico)

    def test_tecnico_nao_cadastra_administrador_nem_tecnico(self):
        for perfil in (PERFIS.ADMINISTRADOR, PERFIS.ATENDENTE):
            with self.subTest(perfil=perfil):
                username = f'escalada.{perfil}'
                resposta = self.c.post(reverse('usuarios:cadastrar'), dados_cadastro(username, perfil))

                self.assertEqual(resposta.status_code, 200)  # formulário de volta, com erro
                self.assertIn('perfil', resposta.context['form'].errors)
                self.assertFalse(Usuario.objects.filter(email=f'{username}@exemplo.com').exists())

    def test_tecnico_ve_so_o_perfil_solicitante_no_cadastro(self):
        form = self.c.get(reverse('usuarios:cadastrar')).context['form']

        self.assertEqual([v for v, _ in form.fields['perfil'].choices], [PERFIS.SOLICITANTE])

    def test_tecnico_continua_cadastrando_solicitante(self):
        with self.assertLogs('usuarios.auditoria', level='INFO') as logs:
            resposta = self.c.post(reverse('usuarios:cadastrar'), dados_cadastro('novo.solic', PERFIS.SOLICITANTE))

        usuario = Usuario.objects.get(email='novo.solic@exemplo.com')
        self.assertEqual(usuario.perfil, PERFIS.SOLICITANTE)
        self.assertIn('criado com perfil "solicitante"', logs.output[0])
        self.assertNotIn(resposta.context['senha_temporaria'], '\n'.join(logs.output))

    def test_administrador_cadastra_perfis_privilegiados(self):
        c = cliente(criar_admin())
        for perfil in (PERFIS.ADMINISTRADOR, PERFIS.ATENDENTE):
            with self.subTest(perfil=perfil):
                c.post(reverse('usuarios:cadastrar'), dados_cadastro(f'priv.{perfil}', perfil))
                self.assertEqual(Usuario.objects.get(email=f'priv.{perfil}@exemplo.com').perfil, perfil)

    def test_tecnico_nao_promove_solicitante(self):
        solicitante = criar_solicitante()
        for perfil in (PERFIS.ADMINISTRADOR, PERFIS.ATENDENTE):
            with self.subTest(perfil=perfil):
                resposta = self.c.post(reverse('usuarios:editar', args=[solicitante.pk]), dados_edicao(solicitante, perfil=perfil))

                self.assertIn('perfil', resposta.context['form'].errors)
                solicitante.refresh_from_db()
                self.assertEqual(solicitante.perfil, PERFIS.SOLICITANTE)

    def test_tecnico_nao_se_promove(self):
        with self.assertLogs('usuarios.auditoria', level='WARNING') as logs:
            resposta = self.c.post(
                reverse('usuarios:editar', args=[self.tecnico.pk]), dados_edicao(self.tecnico, perfil=PERFIS.ADMINISTRADOR),
            )

        self.assertEqual(resposta.status_code, 403)
        self.tecnico.refresh_from_db()
        self.assertEqual(self.tecnico.perfil, PERFIS.ATENDENTE)
        self.assertIn('Negado (edição)', logs.output[0])

    def test_tecnico_nao_altera_contas_privilegiadas(self):
        """Nem abrir a edição, nem salvar, nem desativar contas de técnico ou administrador."""
        for alvo in (criar_admin(), criar_tecnico()):
            with self.subTest(alvo=alvo.perfil), self.assertLogs('usuarios.auditoria', level='WARNING'):
                url = reverse('usuarios:editar', args=[alvo.pk])
                self.assertEqual(self.c.get(url).status_code, 403)
                resposta = self.c.post(url, dados_edicao(alvo, perfil=PERFIS.SOLICITANTE, first_name='Hackeado'))
                self.assertEqual(resposta.status_code, 403)
                self.assertEqual(self.c.post(reverse('usuarios:toggle_ativo', args=[alvo.pk])).status_code, 403)

                alvo.refresh_from_db()
                self.assertNotEqual(alvo.perfil, PERFIS.SOLICITANTE)
                self.assertNotEqual(alvo.first_name, 'Hackeado')
                self.assertTrue(alvo.is_active)

    def test_administrador_altera_perfil_e_fica_registrado(self):
        admin = criar_admin()
        solicitante = criar_solicitante()

        with self.assertLogs('usuarios.auditoria', level='INFO') as logs:
            cliente(admin).post(
                reverse('usuarios:editar', args=[solicitante.pk]), dados_edicao(solicitante, perfil=PERFIS.ATENDENTE),
            )

        solicitante.refresh_from_db()
        self.assertEqual(solicitante.perfil, PERFIS.ATENDENTE)
        self.assertIn('alterado de "solicitante" para "atendente"', logs.output[0])

    def test_administrador_gerencia_outro_administrador(self):
        outro = criar_admin()
        c = cliente(criar_admin())

        self.assertEqual(c.get(reverse('usuarios:editar', args=[outro.pk])).status_code, 200)

    def test_solicitante_e_anonimo_nao_acessam_a_gestao(self):
        alvo = criar_solicitante()
        urls_get = [reverse('usuarios:cadastrar'), reverse('usuarios:editar', args=[alvo.pk])]
        urls_post = urls_get + [
            reverse('usuarios:resetar_senha', args=[alvo.pk]), reverse('usuarios:toggle_ativo', args=[alvo.pk]),
        ]
        solicitante = cliente(criar_solicitante())
        for url in urls_get:
            self.assertEqual(solicitante.get(url).status_code, 403)
        for url in urls_post:
            self.assertEqual(solicitante.post(url, dados_cadastro('solic.escalada', PERFIS.ADMINISTRADOR)).status_code, 403)
            resposta = cliente().post(url)
            self.assertEqual(resposta.status_code, 302)
            self.assertTrue(resposta.url.startswith(reverse('usuarios:login')))
        self.assertFalse(Usuario.objects.filter(email='solic.escalada@exemplo.com').exists())
        alvo.refresh_from_db()
        self.assertTrue(alvo.check_password(SENHA))
        self.assertTrue(alvo.is_active)

    def test_lista_so_oferece_edicao_do_que_o_usuario_pode_gerenciar(self):
        admin, solicitante = criar_admin(), criar_solicitante()
        busca = {'buscar': '1'}

        lista = self.c.get(reverse('usuarios:list'), busca)
        self.assertIn(solicitante.pk, lista.context['gerenciaveis'])
        self.assertNotIn(admin.pk, lista.context['gerenciaveis'])
        self.assertNotIn(self.tecnico.pk, lista.context['gerenciaveis'])
        self.assertNotContains(lista, reverse('usuarios:editar', args=[admin.pk]))
        self.assertContains(lista, reverse('usuarios:editar', args=[solicitante.pk]))

        lista_admin = cliente(criar_admin()).get(reverse('usuarios:list'), busca)
        self.assertContains(lista_admin, reverse('usuarios:editar', args=[admin.pk]))


class ResetDeSenhaTests(TestCase):
    def setUp(self):
        self.tecnico = criar_tecnico()
        self.c = cliente(self.tecnico)

    def resetar(self, c, alvo):
        return c.post(reverse('usuarios:resetar_senha', args=[alvo.pk]))

    def test_tecnico_nao_reseta_senha_de_administrador_nem_de_tecnico(self):
        for alvo in (criar_admin(), criar_tecnico(), self.tecnico):
            with self.subTest(alvo=alvo.username):
                hash_antes = alvo.password
                with self.assertLogs('usuarios.auditoria', level='WARNING') as logs:
                    resposta = self.resetar(self.c, alvo)

                self.assertEqual(resposta.status_code, 403)
                self.assertNotIn('senha_temporaria', resposta.context or {})
                alvo.refresh_from_db()
                self.assertEqual(alvo.password, hash_antes)
                self.assertFalse(alvo.deve_trocar_senha)
                self.assertIn('Negado (reset de senha)', logs.output[0])

    def test_tecnico_reseta_solicitante_e_o_log_nao_tem_a_senha(self):
        solicitante = criar_solicitante()

        with self.assertLogs('usuarios.auditoria', level='INFO') as logs:
            resposta = self.resetar(self.c, solicitante)

        senha = resposta.context['senha_temporaria']
        solicitante.refresh_from_db()
        self.assertTrue(solicitante.check_password(senha))
        self.assertTrue(solicitante.deve_trocar_senha)
        texto = '\n'.join(logs.output)
        self.assertIn(f'Senha de "{solicitante.matricula}"', texto)
        self.assertIn(f'resetada por "{self.tecnico.matricula}"', texto)
        self.assertNotIn(senha, texto)
        self.assertNotIn(solicitante.password, texto)  # nem o hash

    def test_administrador_reseta_tecnico_e_administrador(self):
        c = cliente(criar_admin())
        for alvo in (criar_tecnico(), criar_admin()):
            with self.subTest(alvo=alvo.perfil):
                resposta = self.resetar(c, alvo)
                alvo.refresh_from_db()
                self.assertTrue(alvo.check_password(resposta.context['senha_temporaria']))

    def test_solicitante_nao_reseta_senha(self):
        alvo = criar_solicitante()

        self.assertEqual(self.resetar(cliente(criar_solicitante()), alvo).status_code, 403)
        alvo.refresh_from_db()
        self.assertTrue(alvo.check_password(SENHA))

    def test_superadministrador_continua_protegido_ate_de_administrador(self):
        super_admin = criar_admin(super_admin=True)
        hash_antes = super_admin.password

        with self.assertLogs('usuarios.auditoria', level='WARNING'):
            resposta = self.resetar(cliente(criar_admin()), super_admin)

        self.assertRedirects(resposta, reverse('usuarios:list'), fetch_redirect_response=False)
        super_admin.refresh_from_db()
        self.assertEqual(super_admin.password, hash_antes)

    def test_troca_da_propria_senha_fica_no_log_sem_a_senha(self):
        nova = 'Outra-senha-forte-2026'

        with self.assertLogs('usuarios.auditoria', level='INFO') as logs:
            self.c.post(reverse('usuarios:trocar_senha'), {
                'old_password': SENHA, 'new_password1': nova, 'new_password2': nova,
            })

        texto = '\n'.join(logs.output)
        self.assertIn('Senha trocada pelo próprio usuário', texto)
        self.assertNotIn(nova, texto)
        self.assertNotIn(SENHA, texto)

    def test_link_de_ativacao_fica_no_log_sem_o_token(self):
        usuario = criar_solicitante()

        with self.assertLogs('usuarios.auditoria', level='INFO') as logs:
            link = gerar_link_ativacao(usuario, por=self.tecnico)

        texto = '\n'.join(logs.output)
        self.assertIn('Link de ativação gerado', texto)
        self.assertNotIn(link.rstrip('/').rsplit('/', 1)[-1], texto)  # o token


@mock.patch.dict(os.environ, {
    'DJANGO_SUPERUSER_USERNAME': 'admin.inicial', 'DJANGO_SUPERUSER_PASSWORD': 'Senha-inicial-2026',
    'DJANGO_SUPERUSER_EMAIL': 'admin@exemplo.com',
})
class AdministradorInicialTests(TestCase):
    def rodar(self):
        saida = StringIO()
        call_command('garantir_admin_inicial', stdout=saida)
        return saida.getvalue()

    def test_cria_quando_nao_existe(self):
        with self.assertLogs('usuarios.auditoria', level='INFO') as logs:
            saida = self.rodar()

        usuario = Usuario.objects.get(username='admin.inicial')
        self.assertTrue(usuario.check_password('Senha-inicial-2026'))
        self.assertEqual(usuario.perfil, PERFIS.ADMINISTRADOR)
        self.assertTrue(usuario.is_superuser and usuario.is_staff and usuario.is_active)
        self.assertEqual(usuario.email, 'admin@exemplo.com')
        self.assertIn(f'entre com a matrícula {usuario.matricula}', saida)
        self.assertNotIn('Senha-inicial-2026', '\n'.join(logs.output))

    def test_nao_sobrescreve_senha_nem_dados_de_conta_existente(self):
        self.rodar()
        usuario = Usuario.objects.get(username='admin.inicial')
        usuario.set_password('Senha-trocada-depois-2026')
        usuario.deve_trocar_senha = True
        usuario.is_active = False
        usuario.save()

        saida = self.rodar()  # nova inicialização (novo deploy)

        usuario.refresh_from_db()
        self.assertTrue(usuario.check_password('Senha-trocada-depois-2026'))
        self.assertFalse(usuario.check_password('Senha-inicial-2026'))
        self.assertTrue(usuario.deve_trocar_senha)
        self.assertFalse(usuario.is_active)
        self.assertIn('já existe', saida)
        self.assertEqual(Usuario.objects.filter(username__iexact='admin.inicial').count(), 1)

    def test_conta_existente_com_outra_caixa_tambem_e_preservada(self):
        existente = criar_admin(username='Admin.Inicial')
        hash_antes = existente.password

        self.assertIn('já existe', self.rodar())
        existente.refresh_from_db()
        self.assertEqual(existente.password, hash_antes)
        self.assertFalse(Usuario.objects.filter(username='admin.inicial').exists())

    def test_sem_variaveis_nao_faz_nada(self):
        with mock.patch.dict(os.environ, {'DJANGO_SUPERUSER_PASSWORD': ''}):
            saida = self.rodar()

        self.assertFalse(Usuario.objects.filter(username='admin.inicial').exists())
        self.assertIn('nenhum administrador criado', saida)

    def test_start_sh_usa_o_comando_e_nao_redefine_senha(self):
        script = (settings.BASE_DIR / 'start.sh').read_text(encoding='utf-8')

        self.assertIn('python manage.py garantir_admin_inicial', script)
        self.assertNotIn('set_password', script)


class SecretKeyTests(SimpleTestCase):
    def test_desenvolvimento_aceita_chave_ou_usa_a_de_desenvolvimento(self):
        self.assertEqual(obter_secret_key('', debug=True), CHAVE_DESENVOLVIMENTO)
        self.assertEqual(obter_secret_key(None, debug=True), CHAVE_DESENVOLVIMENTO)
        self.assertEqual(obter_secret_key('change-me', debug=True), 'change-me')

    def test_producao_exige_chave(self):
        for vazia in ('', '   ', None):
            with self.assertRaisesMessage(ImproperlyConfigured, 'SECRET_KEY não definida'):
                obter_secret_key(vazia, debug=False)

    def test_producao_recusa_chaves_fracas_ou_conhecidas(self):
        fracas = [
            CHAVE_DESENVOLVIMENTO,
            'django-insecure-' + get_random_secret_key(),  # prefixo de chave de desenvolvimento
            'change-me',
            'chave-so-para-a-ci',
            get_random_secret_key()[:49],  # curta demais
            'a' * 60,  # pouca variedade
        ]
        for chave in fracas:
            with self.subTest(chave=chave), self.assertRaisesMessage(ImproperlyConfigured, 'SECRET_KEY insegura'):
                obter_secret_key(chave, debug=False)

    def test_producao_aceita_chave_forte(self):
        chave = get_random_secret_key()

        self.assertEqual(obter_secret_key(chave, debug=False), chave)
        self.assertEqual(obter_secret_key(f'  {chave}\n', debug=False), chave)

    def importar_settings(self, **ambiente):
        """Importa config.settings num processo novo com estas variáveis de ambiente (têm prioridade sobre o .env)."""
        env = {**os.environ, 'DEBUG': 'False', 'ALLOWED_HOSTS': 'localhost',
               'DATABASE_URL': 'postgresql://u:s@localhost:5432/banco', **ambiente}
        return subprocess.run(
            [sys.executable, '-c', 'import config.settings'],
            cwd=settings.BASE_DIR, env=env, capture_output=True, text=True, timeout=60,
        )

    def test_settings_em_producao_sem_chave_nao_sobe(self):
        resultado = self.importar_settings(SECRET_KEY='')

        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('ImproperlyConfigured', resultado.stderr)
        self.assertIn('SECRET_KEY', resultado.stderr)

    def test_settings_em_producao_com_chave_fraca_nao_sobe(self):
        resultado = self.importar_settings(SECRET_KEY='change-me')

        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('SECRET_KEY insegura', resultado.stderr)

    def test_settings_em_producao_com_chave_forte_sobe(self):
        resultado = self.importar_settings(SECRET_KEY=get_random_secret_key())

        self.assertEqual(resultado.returncode, 0, resultado.stderr)

    def test_settings_em_producao_sem_banco_nao_sobe(self):
        resultado = self.importar_settings(SECRET_KEY=get_random_secret_key(), DATABASE_URL='', DB_NAME='')

        self.assertNotEqual(resultado.returncode, 0)
        self.assertIn('Defina DATABASE_URL', resultado.stderr)


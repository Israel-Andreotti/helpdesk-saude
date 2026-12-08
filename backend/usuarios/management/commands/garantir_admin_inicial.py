"""Cria o administrador inicial a partir de DJANGO_SUPERUSER_USERNAME / _PASSWORD / _EMAIL — só se
ele ainda não existir. Roda a cada inicialização em produção (start.sh), por isso NUNCA altera uma
conta existente: senha, perfil e status trocados depois pelo próprio sistema são preservados.

Para recuperar o acesso a uma conta existente, use `python manage.py changepassword <matrícula>`
num shell da hospedagem (ou o Django admin com outro superusuário)."""

import os

from django.core.management.base import BaseCommand
from django.db import IntegrityError, transaction

from usuarios.auditoria import auditoria
from usuarios.models import Usuario


class Command(BaseCommand):
    help = 'Cria o administrador inicial (variáveis DJANGO_SUPERUSER_*) se ele não existir; nunca altera uma conta existente.'

    def handle(self, *args, **options):
        username = os.environ.get('DJANGO_SUPERUSER_USERNAME', '').strip()
        password = os.environ.get('DJANGO_SUPERUSER_PASSWORD', '')
        email = os.environ.get('DJANGO_SUPERUSER_EMAIL', '').strip()

        if not username or not password:
            self.stdout.write('DJANGO_SUPERUSER_USERNAME/DJANGO_SUPERUSER_PASSWORD não definidas: nenhum administrador criado.')
            return

        existente = Usuario.objects.filter(username__iexact=username).first()
        if existente:
            self.stdout.write(
                f'Administrador inicial "{username}" já existe (matrícula {existente.matricula}): conta e senha preservadas.'
            )
            return

        usuario = Usuario(
            username=username,
            email=email,
            is_staff=True,
            is_superuser=True,
            is_active=True,
            perfil=Usuario.Perfil.ADMINISTRADOR,
            deve_trocar_senha=False,
        )
        usuario.set_password(password)
        try:
            with transaction.atomic():
                usuario.save()
        except IntegrityError:
            # Outra instância criou a conta ao mesmo tempo: nada a fazer.
            self.stdout.write(f'Administrador inicial "{username}" já existe: conta e senha preservadas.')
            return
        auditoria.info('Administrador inicial "%s" (id %s) criado a partir das variáveis de ambiente.', username, usuario.pk)
        self.stdout.write(self.style.SUCCESS(f'Administrador inicial "{username}" criado: entre com a matrícula {usuario.matricula}.'))

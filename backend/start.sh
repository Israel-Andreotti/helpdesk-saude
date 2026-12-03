#!/usr/bin/env bash
# Inicialização em produção (Railway): prepara arquivos estáticos e banco, garante o admin e sobe o servidor.
# As dependências já foram instaladas pela hospedagem a partir do requirements.txt.
set -o errexit

python manage.py collectstatic --no-input
python manage.py migrate --no-input

# Cria o administrador inicial (variáveis DJANGO_SUPERUSER_*) só se ele ainda não existir.
# Uma conta existente nunca é alterada: a senha trocada depois pelo sistema é preservada.
python manage.py garantir_admin_inicial

exec gunicorn config.wsgi:application --bind "0.0.0.0:${PORT:-8000}" --workers 2

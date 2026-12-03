"""Validação da SECRET_KEY (separada do settings.py para poder ser testada).

Em produção (DEBUG=False) a chave tem de vir da variável de ambiente SECRET_KEY e ser forte; se
faltar ou for fraca, o Django nem sobe (ImproperlyConfigured) — melhor do que rodar assinando
sessões, tokens de ativação e CSRF com uma chave conhecida. A chave fixa abaixo só vale em
desenvolvimento (DEBUG=True) e está no repositório, portanto não é segredo.
"""

from django.core.exceptions import ImproperlyConfigured

CHAVE_DESENVOLVIMENTO = 'django-insecure-chave-so-para-desenvolvimento-local-nunca-usar-em-producao'

# Mesmos critérios do `check --deploy` do Django (security.W009).
TAMANHO_MINIMO = 50
CARACTERES_DISTINTOS_MINIMO = 5
PREFIXO_INSEGURO = 'django-insecure'
CHAVES_DE_EXEMPLO = {'change-me', 'changeme', 'secret', 'secret-key', 'chave-so-para-a-ci'}

COMO_GERAR = (
    'Gere uma com: python -c "from django.core.management.utils import get_random_secret_key; '
    'print(get_random_secret_key())" e defina a variável de ambiente SECRET_KEY.'
)


def obter_secret_key(chave, debug):
    """Devolve a SECRET_KEY a usar. Com `debug`, aceita qualquer valor e, sem nenhum, usa a chave de
    desenvolvimento. Sem `debug` (produção), exige uma chave forte vinda do ambiente."""
    chave = (chave or '').strip()
    if debug:
        return chave or CHAVE_DESENVOLVIMENTO
    if not chave:
        raise ImproperlyConfigured(f'SECRET_KEY não definida; obrigatória com DEBUG=False. {COMO_GERAR}')
    if (
        chave.startswith(PREFIXO_INSEGURO)
        or chave.lower() in CHAVES_DE_EXEMPLO
        or len(chave) < TAMANHO_MINIMO
        or len(set(chave)) < CARACTERES_DISTINTOS_MINIMO
    ):
        raise ImproperlyConfigured(
            f'SECRET_KEY insegura para produção (mínimo {TAMANHO_MINIMO} caracteres, '
            f'{CARACTERES_DISTINTOS_MINIMO} distintos, sem o prefixo "{PREFIXO_INSEGURO}"). {COMO_GERAR}'
        )
    return chave

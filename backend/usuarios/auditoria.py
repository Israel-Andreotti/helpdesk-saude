"""Log de auditoria das contas: criação, mudança de perfil, ativação/desativação e toda alteração de
credencial (reset, troca, link de ativação), além das tentativas negadas. Vai para o console (logs do
hospedagem) pelo logger `usuarios.auditoria` — configurado em settings.LOGGING.

Nunca registre senhas, senhas temporárias, hashes ou tokens/links de ativação aqui: só quem fez,
sobre qual conta e o quê."""

import logging

auditoria = logging.getLogger('usuarios.auditoria')


def quem(usuario):
    """Identificação de um usuário no log: matrícula e id (ou "sistema" quando não há autor)."""
    if usuario is None:
        return 'sistema'
    return f'"{usuario.matricula}" (id {usuario.pk})'

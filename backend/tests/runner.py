"""Runner dos testes: igual ao padrão do Django, mas sem imprimir o log de auditoria das contas
(`usuarios.auditoria`, nível INFO) no meio da saída. O logger continua ativo no mesmo nível, então
os testes que conferem a auditoria com `assertLogs('usuarios.auditoria')` funcionam normalmente."""

import logging

from django.test.runner import DiscoverRunner


class Runner(DiscoverRunner):
    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)
        logging.getLogger('usuarios.auditoria').handlers = [logging.NullHandler()]

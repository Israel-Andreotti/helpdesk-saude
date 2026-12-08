"""Código de exibição do chamado: INC000001 (incidentes) e REQ000001 (requisições), cada tipo com a
sua própria numeração em sequências do PostgreSQL. Os chamados existentes são numerados pela ordem
de abertura e as sequências continuam do último número usado. Em outros bancos (SQLite local) não há
sequências: o próximo número sai do maior código existente."""

from django.db import migrations, models

SEQUENCIAS = {'incidente': ('INC', 'chamados_codigo_inc_seq'), 'requisicao': ('REQ', 'chamados_codigo_req_seq')}


def criar_sequencias(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        for _, sequencia in SEQUENCIAS.values():
            schema_editor.execute(f'CREATE SEQUENCE IF NOT EXISTS {sequencia}')


def remover_sequencias(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        for _, sequencia in SEQUENCIAS.values():
            schema_editor.execute(f'DROP SEQUENCE IF EXISTS {sequencia}')


def numerar_existentes(apps, schema_editor):
    Chamado = apps.get_model('chamados', 'Chamado')
    postgres = schema_editor.connection.vendor == 'postgresql'
    with schema_editor.connection.cursor() as cursor:
        for tipo, (prefixo, sequencia) in SEQUENCIAS.items():
            ids = Chamado.objects.filter(tipo=tipo).order_by('criado_em', 'pk').values_list('pk', flat=True)
            for numero, pk in enumerate(ids, start=1):
                Chamado.objects.filter(pk=pk).update(codigo=f'{prefixo}{numero:06d}')
            total = len(ids)
            if postgres:
                # Próximo nextval() devolve total + 1 (ou 1, se não houver nenhum chamado desse tipo).
                cursor.execute('SELECT setval(%s, %s, %s)', [sequencia, max(total, 1), total > 0])


class Migration(migrations.Migration):

    dependencies = [
        ('chamados', '0020_tipo_incidente_requisicao'),
    ]

    operations = [
        migrations.AddField(
            model_name='chamado',
            name='codigo',
            field=models.CharField(editable=False, max_length=12, null=True),
        ),
        migrations.RunPython(criar_sequencias, remover_sequencias),
        migrations.RunPython(numerar_existentes, migrations.RunPython.noop),
    ]

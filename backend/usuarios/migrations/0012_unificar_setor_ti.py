from django.db import migrations


def unificar(apps, schema_editor):
    """"Tecnologia da Informação" e "TI" são o mesmo setor: tudo passa para "TI" (o nome que o estoque
    de ativos usa) e o outro é removido."""
    Setor = apps.get_model('usuarios', 'Setor')
    duplicado = Setor.objects.filter(nome__iexact='Tecnologia da Informação').first()
    if not duplicado:
        return
    ti = Setor.objects.filter(nome='TI').first()
    if not ti:
        duplicado.nome = 'TI'
        duplicado.save()
        return
    # include_hidden: pega também os vínculos sem nome reverso (histórico de movimentações, pedidos).
    for relacao in Setor._meta.get_fields(include_hidden=True):
        if relacao.one_to_many and relacao.auto_created:
            relacao.related_model.objects.filter(**{relacao.field.name: duplicado.pk}).update(**{relacao.field.name: ti.pk})
    if duplicado.critico and not ti.critico:
        ti.critico = True
        ti.save()
    duplicado.delete()


class Migration(migrations.Migration):

    dependencies = [
        ('usuarios', '0011_padronizar_nomes'),
        ('ativos', '0009_ativo_modelo_fk'),
        ('chamados', '0033_evento_equipamento'),
    ]

    operations = [migrations.RunPython(unificar, migrations.RunPython.noop)]

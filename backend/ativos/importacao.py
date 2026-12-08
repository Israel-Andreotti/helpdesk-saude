"""Importação de uma base de ativos a partir de uma planilha (.xlsx ou .csv).

Tudo ou nada: `validar()` confere todas as linhas e só quando nenhuma tem erro `importar()` grava, numa
transação. O arquivo não é guardado: as linhas lidas ficam na sessão entre a prévia e a confirmação, e
são validadas de novo ao confirmar (o banco pode ter mudado nesse meio-tempo).

Colunas (cabeçalho na primeira linha preenchida; maiúsculas, acentos e "nº" não importam; colunas
desconhecidas são ignoradas): Marca e Modelo obrigatórias; Tipo, Patrimônio, Nº de série, Hostname,
Situação, Setor e Matrícula (do funcionário) opcionais.
- Patrimônio vazio é gerado em sequência; preenchido, é mantido (a etiqueta já está no equipamento).
- Lotação: Setor OU Matrícula (nunca os dois); sem nenhum, o ativo entra no estoque da TI.
- Situação vazia: "Em uso" quando está com um funcionário ou num setor fora da TI; senão "Disponível".
- Marcas e modelos que não existem são criados (sem diferenciar maiúsculas, como no cadastro).
"""

import csv
import io
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime

from django.db import transaction
from django.db.models.functions import Lower

from usuarios.models import Setor, Usuario

from .models import Ativo, Marca, Modelo
from .servicos import setor_ti

LIMITE_LINHAS = 2000
TAMANHO_MAXIMO = 5 * 1024 * 1024  # 5 MB
EXTENSOES = ('.xlsx', '.csv')


@dataclass(frozen=True)
class Coluna:
    chave: str
    rotulo: str
    apelidos: tuple = ()
    obrigatoria: bool = False
    tamanho: int = 0
    exemplos: tuple = ('', '')


COLUNAS = (
    Coluna('marca', 'Marca', ('fabricante',), True, 100, ('Dell', 'HP')),
    Coluna('modelo', 'Modelo', (), True, 100, ('Latitude 5440', 'LaserJet M404')),
    Coluna('tipo', 'Tipo', ('tipo de equipamento', 'equipamento'), exemplos=('Notebook', 'Impressora')),
    Coluna('patrimonio', 'Patrimônio', ('numero de patrimonio', 'patrimonio'), tamanho=50, exemplos=('', '004512')),
    Coluna('numero_serie', 'Nº de série', ('serie', 'numero de serie', 'n serie', 'serial', 'service tag'), tamanho=60,
           exemplos=('ABC1234', 'PHB9876')),
    Coluna('hostname', 'Hostname', ('nome do computador', 'host'), tamanho=60, exemplos=('HSP-NB-0012', '')),
    Coluna('status', 'Situação', ('status', 'estado'), exemplos=('', 'Em uso')),
    Coluna('setor', 'Setor', ('setor de lotacao', 'lotacao', 'departamento'), exemplos=('', 'Recepção')),
    Coluna('matricula', 'Matrícula', ('matricula do funcionario', 'funcionario', 'responsavel'), exemplos=('100001', '')),
)
POR_CHAVE = {c.chave: c for c in COLUNAS}


class PlanilhaInvalida(Exception):
    """O arquivo não pôde ser lido como planilha de ativos; a mensagem vai para a tela."""


def normalizar(texto):
    """Para comparar nomes: sem acentos, minúsculas, sem pontuação e com espaços simples."""
    texto = unicodedata.normalize('NFKD', str(texto)).encode('ascii', 'ignore').decode().lower()
    return ' '.join(''.join(ch if ch.isalnum() else ' ' for ch in texto).split())


def _cabecalho(texto):
    """Nome de coluna normalizado e sem "nº" ("Nº de série" = "Numero de serie" = "serie")."""
    return ' '.join(p for p in normalizar(texto).split() if p not in ('n', 'no', 'num', 'numero', 'de', 'do', 'da'))


CABECALHOS = {}
for _coluna in COLUNAS:
    for _nome in (_coluna.chave, _coluna.rotulo, *_coluna.apelidos):
        CABECALHOS[_cabecalho(_nome.replace('_', ' '))] = _coluna.chave

TIPOS = {normalizar(nome): valor for valor, rotulo in Ativo.Tipo.choices for nome in (valor, rotulo)}
SITUACOES = {normalizar(nome): valor for valor, rotulo in Ativo.Status.choices for nome in (valor.replace('_', ' '), rotulo)}


# ---------------------------------------------------------------------------------------------- leitura

def _texto(valor):
    """Valor de uma célula como texto: números inteiros sem ".0" e datas no formato brasileiro."""
    if valor is None:
        return ''
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    if isinstance(valor, datetime):
        valor = valor.date()
    if isinstance(valor, date):
        return valor.strftime('%d/%m/%Y')
    return ' '.join(str(valor).split())


def _linhas_xlsx(arquivo):
    from openpyxl import load_workbook

    try:
        planilha = load_workbook(arquivo, read_only=True, data_only=True).worksheets[0]
    except Exception:
        raise PlanilhaInvalida('Não foi possível abrir a planilha. Salve-a de novo como .xlsx ou .csv.')
    return ([_texto(v) for v in linha] for linha in planilha.iter_rows(values_only=True))


def _linhas_csv(arquivo):
    bruto = arquivo.read()
    for codificacao in ('utf-8-sig', 'cp1252'):  # o Excel em português salva CSV em cp1252
        try:
            texto = bruto.decode(codificacao)
            break
        except UnicodeDecodeError:
            continue
    primeira = next((l for l in texto.splitlines() if l.strip()), '')
    separador = max(';,\t', key=primeira.count)
    return ([_texto(v) for v in linha] for linha in csv.reader(io.StringIO(texto), delimiter=separador))


def ler(arquivo):
    """Lê o arquivo enviado e devolve [(nº da linha na planilha, {chave: texto})], sem as linhas vazias."""
    nome = (arquivo.name or '').lower()
    if not nome.endswith(EXTENSOES):
        raise PlanilhaInvalida('Envie uma planilha .xlsx ou .csv.')
    if arquivo.size > TAMANHO_MAXIMO:
        raise PlanilhaInvalida('A planilha passa de 5 MB.')
    linhas = _linhas_xlsx(arquivo) if nome.endswith('.xlsx') else _linhas_csv(arquivo)

    chaves = None
    resultado = []
    for numero, valores in enumerate(linhas, start=1):
        if not any(valores):
            continue
        if chaves is None:  # primeira linha preenchida = cabeçalho
            chaves = [CABECALHOS.get(_cabecalho(v)) for v in valores]
            faltando = [c.rotulo for c in COLUNAS if c.obrigatoria and c.chave not in chaves]
            if faltando:
                raise PlanilhaInvalida(
                    f'Faltam as colunas: {", ".join(faltando)}. Use a planilha modelo como base.'
                )
            continue
        dados = {}
        for chave, valor in zip(chaves, valores):
            if chave and valor and not dados.get(chave):
                dados[chave] = valor
        resultado.append((numero, dados))
        if len(resultado) > LIMITE_LINHAS:
            raise PlanilhaInvalida(f'A planilha passa de {LIMITE_LINHAS} ativos. Divida em mais de um arquivo.')
    if chaves is None:
        raise PlanilhaInvalida('A planilha está vazia.')
    if not resultado:
        raise PlanilhaInvalida('A planilha não tem nenhum ativo abaixo do cabeçalho.')
    return resultado


# --------------------------------------------------------------------------------------------- validação

@dataclass
class Validacao:
    prontos: list = field(default_factory=list)
    erros: list = field(default_factory=list)  # [(nº da linha, mensagem)]
    marcas_novas: list = field(default_factory=list)
    modelos_novos: list = field(default_factory=list)

    @property
    def resumo(self):
        ti = setor_ti().pk
        return {
            'total': len(self.prontos),
            'estoque': sum(1 for a in self.prontos if a['setor'] == ti),
            'setores': sum(1 for a in self.prontos if a['setor'] and a['setor'] != ti),
            'funcionarios': sum(1 for a in self.prontos if a['funcionario']),
            'patrimonios_gerados': sum(1 for a in self.prontos if not a['patrimonio']),
        }


def validar(linhas):
    """Confere todas as linhas lidas por ler(). Os ativos prontos só são gravados se não houver erros."""
    setores = {normalizar(s.nome): s for s in Setor.objects.all()}
    ti = setor_ti()
    matriculas = {d.get('matricula') for _, d in linhas if d.get('matricula')}
    funcionarios = {u.matricula: u for u in Usuario.objects.filter(matricula__in=matriculas, is_active=True)}
    patrimonios_usados = set(Ativo.objects.filter(
        patrimonio__in=[d['patrimonio'] for _, d in linhas if d.get('patrimonio')]
    ).values_list('patrimonio', flat=True))
    series_usadas = set(Ativo.objects.annotate(serie=Lower('numero_serie')).filter(
        serie__in=[d['numero_serie'].lower() for _, d in linhas if d.get('numero_serie')]
    ).values_list('serie', flat=True))
    marcas = {m.nome.lower(): m for m in Marca.objects.all()}
    modelos = {(m.marca.nome.lower(), m.nome.lower()) for m in Modelo.objects.select_related('marca')}

    resultado = Validacao()
    vistos_patrimonio, vistos_serie = {}, {}
    novas_marcas, novos_modelos = {}, {}
    for numero, dados in linhas:
        erros = []
        for coluna in COLUNAS:
            valor = dados.get(coluna.chave, '')
            if coluna.obrigatoria and not valor:
                erros.append(f'{coluna.rotulo} não preenchida.')
            elif coluna.tamanho and len(valor) > coluna.tamanho:
                erros.append(f'{coluna.rotulo} passa de {coluna.tamanho} caracteres.')

        tipo = Ativo.Tipo.OUTRO
        if dados.get('tipo'):
            tipo = TIPOS.get(normalizar(dados['tipo']))
            if not tipo:
                erros.append(f'Tipo "{dados["tipo"]}" não existe (use {", ".join(Ativo.Tipo.labels)}).')

        situacao = ''
        if dados.get('status'):
            situacao = SITUACOES.get(normalizar(dados['status']))
            if not situacao:
                erros.append(f'Situação "{dados["status"]}" não existe (use {", ".join(Ativo.Status.labels)}).')

        setor = funcionario = None
        if dados.get('setor') and dados.get('matricula'):
            erros.append('Informe setor ou matrícula, não os dois.')
        elif dados.get('setor'):
            setor = setores.get(normalizar(dados['setor']))
            if not setor:
                erros.append(f'Setor "{dados["setor"]}" não está cadastrado.')
        elif dados.get('matricula'):
            funcionario = funcionarios.get(dados['matricula'])
            if not funcionario:
                erros.append(f'Matrícula {dados["matricula"]} não pertence a um usuário ativo.')
        else:
            setor = ti

        patrimonio = dados.get('patrimonio', '')
        if patrimonio in patrimonios_usados:
            erros.append(f'Patrimônio {patrimonio} já está cadastrado.')
        elif patrimonio in vistos_patrimonio:
            erros.append(f'Patrimônio {patrimonio} repetido (linha {vistos_patrimonio[patrimonio]}).')
        elif patrimonio:
            vistos_patrimonio[patrimonio] = numero

        serie = dados.get('numero_serie', '')
        if serie.lower() in series_usadas:
            erros.append(f'Nº de série {serie} já está cadastrado.')
        elif serie.lower() in vistos_serie:
            erros.append(f'Nº de série {serie} repetido (linha {vistos_serie[serie.lower()]}).')
        elif serie:
            vistos_serie[serie.lower()] = numero

        if erros:
            resultado.erros.extend((numero, erro) for erro in erros)
            continue

        marca, modelo = dados['marca'], dados['modelo']
        if marca.lower() not in marcas:
            novas_marcas.setdefault(marca.lower(), marca)
        if (marca.lower(), modelo.lower()) not in modelos:
            nome_marca = marcas[marca.lower()].nome if marca.lower() in marcas else novas_marcas[marca.lower()]
            novos_modelos.setdefault((marca.lower(), modelo.lower()), f'{nome_marca} {modelo}')
        if not situacao:
            em_uso = funcionario or (setor and setor.pk != ti.pk)
            situacao = Ativo.Status.EM_USO if em_uso else Ativo.Status.DISPONIVEL
        resultado.prontos.append({
            'linha': numero, 'marca': marca, 'modelo': modelo, 'tipo': tipo, 'patrimonio': patrimonio,
            'numero_serie': serie, 'hostname': dados.get('hostname', ''), 'status': situacao,
            'setor': setor.pk if setor else None, 'funcionario': funcionario.pk if funcionario else None,
            'lotacao': str(setor) if setor else f'{funcionario.get_full_name() or funcionario.username} ({funcionario.matricula})',
            'tipo_display': Ativo.Tipo(tipo).label, 'status_display': Ativo.Status(situacao).label,
        })
    resultado.marcas_novas = sorted(novas_marcas.values(), key=str.lower)
    resultado.modelos_novos = sorted(novos_modelos.values(), key=str.lower)
    return resultado


# -------------------------------------------------------------------------------------------- gravação

@transaction.atomic
def importar(prontos):
    """Grava os ativos validados. Primeiro os que trazem patrimônio; depois os sem, com patrimônios em
    sequência a partir do maior existente. O setor TI fica travado, como no cadastro em lote."""
    Setor.objects.select_for_update().get(pk=setor_ti().pk)  # só a trava
    marcas = {m.nome.lower(): m for m in Marca.objects.all()}
    modelos = {(m.marca_id, m.nome.lower()): m for m in Modelo.objects.all()}

    def modelo_de(dados):
        marca = marcas.get(dados['marca'].lower())
        if marca is None:
            marca = marcas[dados['marca'].lower()] = Marca.objects.create(nome=dados['marca'])
        chave = (marca.pk, dados['modelo'].lower())
        if chave not in modelos:
            modelos[chave] = Modelo.objects.create(marca=marca, nome=dados['modelo'])
        return modelos[chave]

    def ativo(dados, patrimonio):
        return Ativo(
            modelo=modelo_de(dados), tipo=dados['tipo'], patrimonio=patrimonio, numero_serie=dados['numero_serie'],
            hostname=dados['hostname'], status=dados['status'], setor_id=dados['setor'] or None,
            funcionario_id=dados['funcionario'],
        )

    com_patrimonio = [ativo(d, d['patrimonio']) for d in prontos if d['patrimonio']]
    Ativo.objects.bulk_create(com_patrimonio)
    sem = [d for d in prontos if not d['patrimonio']]
    primeiro = int(Ativo._gerar_patrimonio())
    gerados = Ativo.objects.bulk_create([ativo(d, str(primeiro + i)) for i, d in enumerate(sem)])
    return com_patrimonio + gerados


def planilha_modelo():
    """CSV com o cabeçalho e dois exemplos, separado por ";" e com BOM para o Excel abrir com acentos."""
    saida = io.StringIO()
    escritor = csv.writer(saida, delimiter=';', lineterminator='\r\n')
    escritor.writerow([c.rotulo for c in COLUNAS])
    for i in range(2):
        escritor.writerow([c.exemplos[i] for c in COLUNAS])
    return '﻿' + saida.getvalue()

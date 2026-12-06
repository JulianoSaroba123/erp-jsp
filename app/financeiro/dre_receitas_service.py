"""Consulta somente leitura do histórico de receitas por competência original.
Não é DRE completa, nem aplica política contábil de estorno.
"""
from datetime import date
from decimal import Decimal
from sqlalchemy import select, func
from flask import current_app
from flask_login import current_user
from app.extensoes import db
from app.ordem_servico.ordem_servico_model import ReconhecimentoReceitaOS

AVISO = ('Prévia gerencial parcial: posição atual das etapas pela competência original. '
         'Estornos são exibidos separadamente; não há política contábil de estorno definida. '
         'Não inclui outras receitas, custos, despesas ou tributos. '
         'Ausência de registros não comprova ausência de execução. Não representa lucro ou caixa.')
AVISO_LEGADO = ('Apuração legada não homologada: utiliza data de lançamento e tipos/categorias históricos. '
                'Não utilizar como DRE por competência nem somar à prévia.')


def apurar_receitas_etapas(inicio, fim):
    if type(inicio) is not date or type(fim) is not date or inicio > fim:
        raise ValueError('Período inválido.')
    zero = Decimal('0.00')
    meses = {}
    ano, mes = inicio.year, inicio.month
    while (ano, mes) <= (fim.year, fim.month):
        meses[(ano, mes)] = dict(periodo=f'{mes:02d}/{ano}', vigente=zero, estornada=zero,
                                quantidade_vigente=0, quantidade_estornada=0)
        ano, mes = (ano+1, 1) if mes == 12 else (ano, mes+1)
    etapa = ReconhecimentoReceitaOS
    stmt = (select(etapa.data_competencia, etapa.ativo, func.sum(etapa.valor), func.count(etapa.id))
            .where(etapa.data_competencia >= inicio, etapa.data_competencia <= fim)
            .group_by(etapa.data_competencia, etapa.ativo))
    with db.session.no_autoflush:
        registros = db.session.execute(stmt).all()
    for competencia, ativo, valor, quantidade in registros:
        if ativo not in (True, False):
            raise ValueError('Etapa com situação indeterminada; revisar histórico.')
        item = meses[(competencia.year, competencia.month)]
        campo = 'vigente' if ativo else 'estornada'
        item[campo] += Decimal(str(valor)).quantize(Decimal('0.01'))
        item['quantidade_'+campo] += quantidade
    linhas = list(meses.values())
    return dict(vigente=sum((r['vigente'] for r in linhas), zero),
                estornada=sum((r['estornada'] for r in linhas), zero),
                quantidade_vigente=sum(r['quantidade_vigente'] for r in linhas),
                quantidade_estornada=sum(r['quantidade_estornada'] for r in linhas),
                meses=linhas, aviso=AVISO, aviso_legado=AVISO_LEGADO)


def previa_se_habilitada(inicio, fim):
    if (current_app.config.get('SMART_FINANCE_DRE_PREVIEW') is True
            and current_user.is_authenticated and getattr(current_user, 'tipo_usuario', None) == 'admin'):
        return apurar_receitas_etapas(inicio, fim)
    return None


def adicionar_previa_excel(wb, previa):
    from openpyxl.styles import Font, Alignment
    ws = wb.create_sheet('Receitas por competencia')
    ws.append(['PRÉVIA GERENCIAL PARCIAL - RECEITAS DE OS'])
    ws.append([previa['aviso']])
    ws.merge_cells('A2:E2')
    ws['A2'].alignment = Alignment(wrap_text=True, vertical='center')
    ws.row_dimensions[2].height = 75
    ws.append(['Competência original', 'Vigentes (R$)', 'Estornadas (R$)', 'Etapas vigentes', 'Etapas estornadas'])
    for item in previa['meses']:
        ws.append([item['periodo'], item['vigente'], item['estornada'], item['quantidade_vigente'], item['quantidade_estornada']])
    ws.append(['Total', previa['vigente'], previa['estornada'], previa['quantidade_vigente'], previa['quantidade_estornada']])
    for row in range(4, ws.max_row+1):
        for col in ('B','C'):
            ws[f'{col}{row}'].number_format = 'R$ #,##0.00'
    for row in (1,3,ws.max_row):
        for cell in ws[row]:
            cell.font = Font(bold=True)
    for col in ('A','B','C','D','E'):
        ws.column_dimensions[col].width = 25
    ws.freeze_panes = 'B4'

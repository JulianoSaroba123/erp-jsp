"""E.16: competência original, estorno, ausência de dupla contagem e integração."""
from datetime import date
from decimal import Decimal
from io import BytesIO
import pytest
from openpyxl import load_workbook
from app.extensoes import db
from app.financeiro.dre_receitas_service import apurar_receitas_etapas
from app.ordem_servico.receita_etapas import registrar_etapa, estornar_etapa
from app.ordem_servico.ordem_servico_model import OrdemServico
from app.financeiro.financeiro_utils import gerar_lancamento_ordem_servico
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio
from scripts_manutencao.testes.test_smart_finance_receita_service import snapshot
from scripts_manutencao.testes.test_smart_finance_receita_ui import login


def preparar(ids):
    gerar_lancamento_ordem_servico(db.session.get(OrdemServico, ids['os']))
    for chave, dia, valor in [('a',date(2026,9,17),'18000'),('b',date(2026,10,2),'4000'),('c',date(2026,10,3),'3000')]:
        etapa = registrar_etapa(os_id=ids['os'],competencia=dia,descricao='Etapa '+chave,
                               valor=valor,usuario='teste',chave='dre-'+chave)
        if chave == 'b': estornar_etapa(os_id=ids['os'],etapa_id=etapa.id,usuario='teste',motivo='Revisão')
    db.session.commit()


def test_periodos_e_historico(caso_jumirim_ficticio):
    app,ids=caso_jumirim_ficticio
    with app.app_context():
        preparar(ids)
        antes=snapshot(ids)
        anual=apurar_receitas_etapas(date(2026,1,1),date(2026,12,31))
        setem=apurar_receitas_etapas(date(2026,9,1),date(2026,9,30))
        out=apurar_receitas_etapas(date(2026,10,1),date(2026,10,31))
        vazio=apurar_receitas_etapas(date(2026,8,1),date(2026,8,31))
        assert anual['vigente']==Decimal('21000.00') and anual['estornada']==Decimal('4000.00')
        assert anual['quantidade_vigente']==2 and anual['quantidade_estornada']==1
        assert len(anual['meses'])==12
        assert setem['vigente']==Decimal('18000.00') and setem['estornada']==0
        assert out['vigente']==Decimal('3000.00') and out['estornada']==Decimal('4000.00')
        assert vazio['vigente']==0 and vazio['quantidade_vigente']==0
        assert anual['vigente']==sum(r['vigente'] for r in anual['meses'])
        assert snapshot(ids)==antes
        with pytest.raises(ValueError): apurar_receitas_etapas(date(2026,10,1),date(2026,9,1))


@pytest.mark.parametrize('habilitar',[False,True])
def test_dashboard_excel(caso_jumirim_ficticio,habilitar):
    app,ids=caso_jumirim_ficticio
    app.config['SMART_FINANCE_DRE_PREVIEW']=habilitar
    with app.app_context():
        preparar(ids)
        antes=snapshot(ids)
    c=app.test_client(); login(c)
    r=c.get('/financeiro/dre?ano=2026&mes=10')
    assert r.status_code==200
    html=r.get_data(as_text=True)
    assert ('id="sf-previa-receitas"' in html)==habilitar
    r=c.get('/financeiro/dre/exportar-excel?ano=2026&mes=10')
    assert r.status_code==200
    wb=load_workbook(BytesIO(r.data),data_only=True)
    assert ('Receitas por competencia' in wb.sheetnames)==habilitar
    if habilitar:
        assert '3.000,00' in html and '4.000,00' in html and 'Apuração legada não homologada' in html
        ws=wb['Receitas por competencia']
        assert ws['A4'].value=='10/2026' and ws['B4'].value==3000 and ws['C4'].value==4000
        assert ws['B5'].value==3000 and ws['C5'].value==4000
        assert 'legada' in wb['DRE']['A3'].value.lower()
    with app.app_context(): assert snapshot(ids)==antes

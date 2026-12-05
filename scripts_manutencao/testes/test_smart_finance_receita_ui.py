"""E.15: acesso, confirmação, registro e estorno pela interface local."""
from decimal import Decimal
import pytest
from app.extensoes import db
from app.ordem_servico.ordem_servico_model import OrdemServico, ReconhecimentoReceitaOS
from app.ordem_servico.receita_routes import CSRF
from app.financeiro.financeiro_utils import gerar_lancamento_ordem_servico
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio
from scripts_manutencao.testes.test_smart_finance_receita_service import snapshot


def login(client, usuario='admin_pr46'):
    resposta = client.post('/auth/login', data={'identificador':usuario,'senha':'SenhaPr46Teste!'})
    assert resposta.status_code == 302 and '/auth/login' not in resposta.headers.get('Location','')


def dados(**kw):
    d = dict(csrf_receita='token-teste', confirmar='sim', competencia='2026-09-17',
             descricao='Etapa de homologação', valor='18000,00', chave_operacao='sf-ui-teste')
    d.update(kw)
    return d


def cliente(caso, habilitar=True, usuario='admin_pr46'):
    app, ids = caso
    app.config['SMART_FINANCE_RECEITA_UI'] = habilitar
    c = app.test_client()
    if usuario:
        login(c, usuario)
    with c.session_transaction() as s:
        s[CSRF] = 'token-teste'
    return app, ids, c, f"/ordem_servico/{ids['os']}/receita-etapas"


@pytest.mark.parametrize('habilitar,usuario,status',[(False,'admin_pr46',404),(True,'comum_pr46',403),(True,None,302)])
def test_acesso(caso_jumirim_ficticio,habilitar,usuario,status):
    app,ids,c,path=cliente(caso_jumirim_ficticio,habilitar,usuario)
    assert c.get(path).status_code==status
    assert c.post(path,data=dados()).status_code==status
    assert c.post(path+'/999/estornar',data=dados(motivo='teste')).status_code==status
    with app.app_context(): assert ReconhecimentoReceitaOS.query.count()==0


@pytest.mark.parametrize('kw',[{'csrf_receita':''},{'csrf_receita':'incorreto'},{'confirmar':''}])
def test_confirmacao(caso_jumirim_ficticio,kw):
    app,ids,c,path=cliente(caso_jumirim_ficticio)
    assert c.post(path,data=dados(**kw)).status_code==400
    with app.app_context(): assert ReconhecimentoReceitaOS.query.count()==0


def test_fluxo_integral(caso_jumirim_ficticio):
    app,ids,c,path=cliente(caso_jumirim_ficticio)
    with app.app_context():
        gerar_lancamento_ordem_servico(db.session.get(OrdemServico,ids['os']))
        db.session.commit()
        antes=snapshot(ids)
    r=c.get(path)
    assert r.status_code==200 and 'Nenhuma etapa registrada' in r.get_data(as_text=True)
    for _ in range(2): assert c.post(path,data=dados()).status_code==303
    with app.app_context():
        e=ReconhecimentoReceitaOS.query.one(); eid=e.id
        assert e.valor==Decimal('18000.00') and e.ativo
        assert snapshot(ids)==antes
    r=c.get(path)
    assert r.status_code==200 and 'Etapa de homologação' in r.get_data(as_text=True)
    assert c.post(path+'/999/estornar',data=dados(motivo='inválido')).status_code==303
    destino=path+f'/{eid}/estornar'
    assert c.post(destino,data=dados(motivo='Revisão',csrf_receita='')).status_code==400
    assert c.post(destino,data=dados(motivo='Revisão',confirmar='')).status_code==400
    assert c.post(destino,data=dados(motivo='Revisão documentada')).status_code==303
    with app.app_context():
        e=ReconhecimentoReceitaOS.query.one()
        assert not e.ativo and e.valor==Decimal('18000.00') and e.motivo_estorno=='Revisão documentada'
        assert snapshot(ids)==antes
    assert 'Revisão documentada' in c.get(path).get_data(as_text=True)


@pytest.mark.parametrize('kw',[{'valor':'30000,01'},{'competencia':'inválida'},{'descricao':''}])
def test_rejeicao_sem_gravacao(caso_jumirim_ficticio,kw):
    app,ids,c,path=cliente(caso_jumirim_ficticio)
    assert c.post(path,data=dados(**kw)).status_code==303
    with app.app_context(): assert ReconhecimentoReceitaOS.query.count()==0

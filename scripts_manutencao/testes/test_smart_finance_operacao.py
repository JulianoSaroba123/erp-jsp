"""Smart Finance V1: fluxo completo, rollback, rastreabilidade e repetição segura."""
import base64
import json
from io import BytesIO
from decimal import Decimal
from datetime import date
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import text
from app.extensoes import db
from app.financeiro.financeiro_model import (
    ContaBancaria as C, ExtratoBancario as E, LancamentoFinanceiro as L,
    ConciliacaoBancariaItem as I, ImportacaoLote, HistoricoFinanceiro,
)
from app.financeiro.smart_finance_previa_service import prever_importacao
from app.financeiro.extrato_importacao_service import ErroImportacaoExtrato
from app.financeiro.conciliacao_service import ConciliacaoInvalida
from app.financeiro import smart_finance_operacao_service as sf
from app.financeiro.financeiro_utils import gerar_lancamento_ordem_servico
from app.ordem_servico.ordem_servico_model import OrdemServico, OrdemServicoParcela
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio
from scripts_manutencao.testes.test_smart_finance_sugestoes import historico
from scripts_manutencao.testes.test_smart_finance_previa_ui import login, PATH

ARQUIVO = b'data,descricao,documento,valor,tipo\n05/12/2026,Pix enviado,Posto Skay,-21.00,debito\n'
IMPORTAR = PATH + '/importar'
REVISAR = PATH + '/revisar'

@pytest.fixture(autouse=True)
def _catalogo_sf_teste(caso_jumirim_ficticio):
    from app.financeiro.financeiro_model import CategoriaFinanceira as Cat
    app, _ = caso_jumirim_ficticio
    with app.app_context():
        c = Cat(nome='Combustível', tipo='despesa', ativo=True)
        db.session.add(c); db.session.flush()
        db.session.add(Cat(nome='Veículos', tipo='despesa', categoria_pai_id=c.id, ativo=True))
        db.session.commit()



def _novo_extrato(conta, valor='21.00'):
    e = E(conta_bancaria_id=conta, data_movimento=date(2026, 12, 5), descricao='Pix enviado',
          documento='Posto Skay', valor=Decimal(valor), tipo_movimento='debito', ativo=True, conciliado=False)
    db.session.add(e)
    db.session.commit()
    return e


def _params(e):
    return dict(assinatura=sf.assinatura_extrato(e), acao='criar', descricao='Combustível teste',
                categoria='Combustível', subcategoria='Veículos', conferido=True)


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_fluxo_http_importar_e_aprovar(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    app.config.update(SMART_FINANCE_PREVIA_UI=True, SMART_FINANCE_APROVACAO_UI=False)
    conta = ids['conta']
    with app.app_context():
        historico(conta, 'Posto Skay', 'Combustível')
        db.session.commit()
        n_l = L.query.count(); n_e = E.query.count(); n_i = I.query.count(); n_b = ImportacaoLote.query.count()
        saldo = db.session.get(C, conta).saldo_atual
    with app.app_context():
        client = app.test_client(); login(client, 'admin_pr46')
        assert client.post(IMPORTAR).status_code == 403
        app.config['SMART_FINANCE_APROVACAO_UI'] = True
        assert client.post(IMPORTAR).status_code == 400
        assert client.get(PATH + '?conta_id=' + str(conta)).status_code == 200
        with client.session_transaction() as sess:
            token = sess['_csrf_smart_finance_previa']
        base = dict(conta_id=str(conta), csrf_smart_finance=token)
        r = client.post(PATH, data={**base, 'arquivo': (BytesIO(ARQUIVO), 'teste.csv')})
        assert r.status_code == 200 and 'Confirmar importação' in r.get_data(as_text=True)
        assert E.query.count() == n_e and L.query.count() == n_l
        with client.session_transaction() as sess:
            prova = dict(sess['_sf_previa_confirmacao'])
        r = client.post(IMPORTAR, data={**base, 'confirmacao': 'sim', 'arquivo': (BytesIO(ARQUIVO+b'\n'), 'teste.csv')})
        assert r.status_code == 303 and E.query.count() == n_e and ImportacaoLote.query.count() == n_b
        r = client.post(IMPORTAR, data={**base, 'confirmacao': 'sim', 'arquivo': (BytesIO(ARQUIVO), 'teste.csv')})
        assert r.status_code == 303 and '/revisar' in r.headers['Location']
        assert E.query.count() == n_e+1 and L.query.count() == n_l and I.query.count() == n_i
        lote = ImportacaoLote.query.filter_by(arquivo_nome='teste.csv').one()
        meta = json.loads(lote.configuracao)
        assert base64.b64decode(meta['arquivo_base64']) == ARQUIVO and meta['sha256'] == prova['arquivo']
        e = E.query.filter_by(arquivo_origem='teste.csv', conta_bancaria_id=conta).one()
        eid = e.id
        assert f'lote #{lote.id}' in e.observacoes and e.conciliado is False
        with pytest.raises(ErroImportacaoExtrato):
            sf.importar_confirmado(ARQUIVO, 'teste.csv', conta, 'admin_pr46', hash_arquivo=prova['arquivo'], hash_previa=prova['previa'])
        assert E.query.count() == n_e+1 and ImportacaoLote.query.count() == n_b+1
        r = client.get(REVISAR + f'?conta_id={conta}&extrato_id={eid}')
        assert r.status_code == 200 and 'Combustível' in r.get_data(as_text=True)
        dados = dict(base, extrato_id=str(eid), acao='criar', descricao='Combustível veículo', categoria='Combustível', subcategoria='Veículos', conferido='sim')
        assert client.post(REVISAR, data={**dados, 'csrf_smart_finance': 'errado'}).status_code == 400
        r = client.post(REVISAR, data=dados)
        assert r.status_code == 303 and 'extrato_id=' not in r.headers['Location']
        db.session.expire_all()
        e = db.session.get(E, eid)
        assert e.conciliado and e.lancamento_id
        l = db.session.get(L, e.lancamento_id)
        assert l.status == 'pago' and l.valor == Decimal('21.00') and l.sem_movimentacao_bancaria
        assert l.data_pagamento == date(2026, 12, 5)
        assert I.query.filter_by(extrato_id=eid, lancamento_id=l.id, ativo=True).one().valor_conciliado == l.valor
        r = client.post(REVISAR, data=dados)
        assert r.status_code == 303 and 'extrato_id=' not in r.headers['Location']
        db.session.expire_all()
        assert L.query.count() == n_l+1 and I.query.count() == n_i+1
        assert db.session.get(C, conta).saldo_atual == saldo


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_vinculo_os_e_bloqueio_duplicidade(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        gerar_lancamento_ordem_servico(db.session.get(OrdemServico, ids['os']))
        tid = L.query.filter_by(ordem_servico_parcela_id=ids['parcelas'][0]).one().id
        e = db.session.get(E, ids['extrato']); assinatura = sf.assinatura_extrato(e)
        n = L.query.count(); saldo = db.session.get(C, ids['conta']).saldo_atual
        assert tid in [t.id for t in sf.candidatos_exatos(e)]
        with pytest.raises(ConciliacaoInvalida, match='título de valor compatível'):
            sf.aprovar_movimento(e.id, 'teste', assinatura=assinatura, acao='criar', descricao='duplicado', categoria='Receita', conferido=True)
        r = sf.aprovar_movimento(ids['extrato'], 'teste', assinatura=assinatura, acao='vincular', lancamento_id=tid, conferido=True)
        assert r['lancamento_id'] == tid and not r['ja_aprovado']
        l = db.session.get(L, tid); p = db.session.get(OrdemServicoParcela, ids['parcelas'][0])
        assert l.status == 'recebido' and l.sem_movimentacao_bancaria
        assert p.pago and p.data_pagamento == date(2026, 9, 17)
        assert db.session.get(OrdemServico, ids['os']).status_pagamento == 'parcial'
        assert db.session.get(E, ids['extrato']).conciliado and L.query.count() == n
        assert db.session.get(C, ids['conta']).saldo_atual == saldo
        assert sf.aprovar_movimento(ids['extrato'], 'teste', assinatura=assinatura, acao='vincular', lancamento_id=tid, conferido=True)['ja_aprovado']
        assert I.query.filter_by(extrato_id=ids['extrato'], ativo=True).count() == 1


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_rollback_e_titulo_manual(caso_jumirim_ficticio, monkeypatch):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        e = _novo_extrato(ids['conta']); eid = e.id; params = _params(e)
        n_l = L.query.count(); n_i = I.query.count(); n_h = HistoricoFinanceiro.query.count(); saldo = db.session.get(C, ids['conta']).saldo_atual
        motor = sf.executar_conciliacao_bancaria
        def falhar_depois(*args, **kwargs):
            motor(*args, **kwargs)
            raise RuntimeError('falha simulada depois de conciliar')
        with monkeypatch.context() as mp:
            mp.setattr(sf, 'executar_conciliacao_bancaria', falhar_depois)
            with pytest.raises(RuntimeError, match='falha simulada'):
                sf.aprovar_movimento(eid, 'teste', **params)
        assert L.query.count() == n_l and I.query.count() == n_i and HistoricoFinanceiro.query.count() == n_h
        assert not db.session.get(E, eid).conciliado and db.session.get(C, ids['conta']).saldo_atual == saldo
        l = L(descricao='Despesa pendente', valor=Decimal('21.00'), tipo='conta_pagar', status='pendente',
              data_lancamento=date(2026,12,5), conta_bancaria_id=ids['conta'], ativo=True)
        db.session.add(l); db.session.commit(); tid = l.id
        with pytest.raises(ConciliacaoInvalida):
            sf.aprovar_movimento(eid, 'teste', **params)
        r = sf.aprovar_movimento(eid, 'teste', assinatura=params['assinatura'], acao='vincular', lancamento_id=tid, conferido=True)
        assert r['lancamento_id'] == tid
        l = db.session.get(L, tid)
        assert l.status == 'pago' and l.data_pagamento == date(2026,12,5) and l.sem_movimentacao_bancaria
        assert L.query.count() == n_l+1 and I.query.count() == n_i+1 and db.session.get(C, ids['conta']).saldo_atual == saldo


@pytest.mark.parametrize('banco_pr46', ['postgres'], indirect=True)
def test_aprovacao_simultanea_mesmo_extrato(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        e = _novo_extrato(ids['conta']); eid = e.id; params = _params(e)
        antes = L.query.count(), I.query.count(), db.session.get(C, ids['conta']).saldo_atual
    barreira = Barrier(2)
    def worker():
        with app.app_context():
            db.session.execute(text("SET LOCAL lock_timeout = '10s'"))
            db.session.execute(text("SET LOCAL statement_timeout = '20s'"))
            pid = db.session.execute(text('SELECT pg_backend_pid()')).scalar_one()
            barreira.wait(timeout=15)
            return pid, sf.aprovar_movimento(eid, 'teste', **params)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(worker); b = pool.submit(worker)
        x, y = a.result(timeout=40), b.result(timeout=40)
    assert x[0] != y[0]
    assert sorted([x[1]['ja_aprovado'], y[1]['ja_aprovado']]) == [False, True]
    assert x[1]['lancamento_id'] == y[1]['lancamento_id']
    with app.app_context():
        assert (L.query.count(), I.query.count(), db.session.get(C, ids['conta']).saldo_atual) == (antes[0]+1, antes[1]+1, antes[2])

@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_especiais_exigem_fluxo_existente(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        conta = ids['conta']
        l = L(descricao='Despesa pendente teste', valor=Decimal('21.00'),
              tipo='conta_pagar', status='pendente', conta_bancaria_id=conta,
              data_lancamento=date(2026, 12, 5), ativo=True)
        db.session.add(l)
        db.session.commit()
        tid = l.id
        for desc, doc in [('Estorno de pagamento', 'Teste'),
                          ('Pix enviado', 'Reembolso de compra')]:
            e = _novo_extrato(conta)
            e.descricao, e.documento = desc, doc
            db.session.commit()
            eid = e.id
            assinatura = sf.assinatura_extrato(e)
            antes = (L.query.count(), I.query.count(), HistoricoFinanceiro.query.count(),
                     db.session.get(C, conta).saldo_atual)
            for dados in (dict(acao='criar', descricao='Despesa comum', categoria='Material'),
                          dict(acao='vincular', lancamento_id=tid)):
                with pytest.raises(ConciliacaoInvalida, match='Movimento especial'):
                    sf.aprovar_movimento(eid, 'teste', assinatura=assinatura, conferido=True, **dados)
                assert not db.session.get(E, eid).conciliado
                assert db.session.get(L, tid).status == 'pendente'
                assert (L.query.count(), I.query.count(), HistoricoFinanceiro.query.count(),
                        db.session.get(C, conta).saldo_atual) == antes
        # Mesmo extrato normal não deve servir para baixar um título especial.
        e = _novo_extrato(conta)
        l = db.session.get(L, tid)
        l.descricao = 'Devolução de compra'
        db.session.commit()
        eid = e.id
        with pytest.raises(ConciliacaoInvalida, match='Título incompatível'):
            sf.aprovar_movimento(eid, 'teste', assinatura=sf.assinatura_extrato(e),
                                acao='vincular', lancamento_id=tid, conferido=True)
        assert not db.session.get(E, eid).conciliado
        assert db.session.get(L, tid).status == 'pendente'
        assert I.query.count() == antes[1]
        assert HistoricoFinanceiro.query.count() == antes[2]


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_acabamento_catalogo_e_botao(caso_jumirim_ficticio):
    from app.financeiro.financeiro_model import CategoriaFinanceira as Cat
    app, ids = caso_jumirim_ficticio
    app.config.update(SMART_FINANCE_PREVIA_UI=True, SMART_FINANCE_APROVACAO_UI=True)
    with app.app_context():
        conta = ids['conta']
        e = _novo_extrato(conta); eid = e.id; params = _params(e)
        c = Cat(nome='Receita exclusiva', tipo='receita', ativo=True)
        db.session.add(c); db.session.commit()
        assert sf.categorias_aprovacao(e)['Combustível'] == ['Veículos']
        assert 'Receita exclusiva' not in sf.categorias_aprovacao(e)
        n = L.query.count()
        with pytest.raises(ConciliacaoInvalida, match='categoria e subcategoria'):
            sf.aprovar_movimento(eid, 'teste', **{**params, 'categoria':'Categoria inventada'})
        with pytest.raises(ConciliacaoInvalida, match='categoria e subcategoria'):
            sf.aprovar_movimento(eid, 'teste', **{**params, 'subcategoria':'Subcategoria inventada'})
        assert L.query.count() == n and not db.session.get(E,eid).conciliado
    with app.app_context():
        client = app.test_client(); login(client, 'admin_pr46')
        r = client.get('/financeiro/conciliacao-bancaria?conta_id='+str(conta))
        assert r.status_code == 200 and b'/smart-finance?conta_id=' in r.data
        r = client.get(REVISAR + f'?conta_id={conta}&extrato_id={eid}')
        html = r.get_data(as_text=True)
        assert r.status_code == 200 and 'id="sf-categoria"' in html and 'Combustível' in html
        assert 'Pix enviado - Posto Skay' in html
        app.config['SMART_FINANCE_PREVIA_UI'] = False
        r = client.get('/financeiro/conciliacao-bancaria?conta_id='+str(conta))
        assert r.status_code == 200 and b'/smart-finance?conta_id=' not in r.data


def test_config_producao_smart_finance_opt_in(monkeypatch):
    import runpy
    import dotenv
    from pathlib import Path
    monkeypatch.setattr(dotenv, 'load_dotenv', lambda *a, **k: False)
    monkeypatch.setenv('DATABASE_URL', 'sqlite:///:memory:')
    for chave in ('JSP_SF_PREVIA_UI', 'JSP_SF_APROVACAO_UI', 'JSP_SF_RECEITA_UI', 'JSP_SF_DRE_PREVIEW'):
        monkeypatch.delenv(chave, raising=False)
    caminho = Path(__file__).resolve().parents[2] / 'app' / 'config.py'
    def carregar():
        return runpy.run_path(str(caminho))['ProductionConfig']
    cfg = carregar()
    assert not cfg.DEBUG and not cfg.TESTING
    assert cfg.SMART_FINANCE_BANCARIO_PRODUCAO is True
    assert cfg.SMART_FINANCE_PREVIA_UI is False
    assert cfg.SMART_FINANCE_APROVACAO_UI is False
    monkeypatch.setenv('JSP_SF_APROVACAO_UI', ' TRUE ')
    monkeypatch.setenv('JSP_SF_PREVIA_UI', '1')
    assert carregar().SMART_FINANCE_PREVIA_UI is False
    monkeypatch.setenv('JSP_SF_PREVIA_UI', 'true')
    monkeypatch.setenv('JSP_SF_RECEITA_UI', 'true')
    monkeypatch.setenv('JSP_SF_DRE_PREVIEW', 'true')
    cfg = carregar()
    assert cfg.SMART_FINANCE_PREVIA_UI is True and cfg.SMART_FINANCE_APROVACAO_UI is True
    assert not getattr(cfg, 'SMART_FINANCE_RECEITA_UI', False)
    assert not getattr(cfg, 'SMART_FINANCE_DRE_PREVIEW', False)


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_gate_bancario_sem_debug(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    conta = ids['conta']
    path = PATH + '?conta_id=' + str(conta)
    revisar = REVISAR + '?conta_id=' + str(conta)
    # Simula o gate de produção mantendo o banco e a factory de teste isolados.
    app.config.update(TESTING=False, DEBUG=False, SMART_FINANCE_BANCARIO_PRODUCAO=True,
                      SMART_FINANCE_PREVIA_UI=False, SMART_FINANCE_APROVACAO_UI=True)
    with app.app_context():
        admin = app.test_client(); login(admin, 'admin_pr46')
        antes = (E.query.count(), L.query.count(), I.query.count(), ImportacaoLote.query.count())
        assert admin.get(path).status_code == 403
        assert admin.post(IMPORTAR).status_code == 403
        assert admin.get(revisar).status_code == 403
        assert admin.post(REVISAR).status_code == 403
        app.config.update(SMART_FINANCE_PREVIA_UI=True, SMART_FINANCE_APROVACAO_UI=False)
        assert admin.get(path).status_code == 200
        assert admin.get(revisar).status_code == 403
        assert admin.post(IMPORTAR).status_code == 403
        app.config['SMART_FINANCE_APROVACAO_UI'] = True
        assert admin.get(revisar).status_code == 200
        assert admin.post(IMPORTAR).status_code == 400
        assert admin.post(REVISAR).status_code == 404
        assert admin.post(REVISAR, data=dict(conta_id=conta)).status_code == 400
        app.config['SMART_FINANCE_BANCARIO_PRODUCAO'] = False
        assert admin.get(path).status_code == 403
        app.config['SMART_FINANCE_BANCARIO_PRODUCAO'] = True
        assert (E.query.count(), L.query.count(), I.query.count(), ImportacaoLote.query.count()) == antes
    with app.app_context():
        comum = app.test_client(); login(comum, 'comum_pr46')
        assert comum.get(path).status_code == 403
        assert comum.post(IMPORTAR).status_code == 403
        assert comum.get(revisar).status_code == 403
        assert comum.post(REVISAR).status_code == 403
    with app.app_context():
        anonimo = app.test_client()
        assert anonimo.get(path).status_code in (302, 401, 403)
        assert anonimo.post(IMPORTAR).status_code in (302, 401, 403)

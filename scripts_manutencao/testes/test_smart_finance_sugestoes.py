"""Classificação consultiva: histórico, conflitos e isolamento."""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
import pytest
from sqlalchemy import event
from app.extensoes import db
from app.financeiro.financeiro_model import ContaBancaria, ExtratoBancario as E, LancamentoFinanceiro as L, ConciliacaoBancariaItem as I
from app.financeiro.smart_finance_sugestoes_service import sugerir_classificacoes, _chave, _sugerir
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio


def mov(nome='Posto Skay', tipo='debito', estado='novo_candidato'):
    return dict(descricao='Pix enviado', identificacao=nome, documento=None,
                tipo_movimento=tipo, data_movimento=date(2026,12,5), status_previa=estado)


def test_sugestao_conservadora():
    m = mov()
    chave = _chave('debito','PIX ENVIADO','Pósto Skay')
    assert chave == _chave('debito','Pix enviado','Posto Skay')
    assert _chave('debito','Pix enviado','123') is None
    h = SimpleNamespace(extrato_id=9,data_movimento=date(2026,12,1),categoria='Combustível',subcategoria='Veículos')
    r = _sugerir(m,{chave:[h]})
    assert r['status'] == 'sugerida' and r['categoria'] == 'Combustível'
    assert r['descricao'] == 'Pix enviado - Posto Skay' and r['evidencias_ids'] == [9]
    assert _sugerir(mov('Posto Outro'),{chave:[h]})['status'] == 'sem_historico'
    assert _sugerir(mov(estado='revisao'),{chave:[h]})['status'] == 'nao_aplicavel'
    h2 = SimpleNamespace(extrato_id=10,data_movimento=date(2026,12,2),categoria='Manutenção',subcategoria=None)
    assert _sugerir(m,{chave:[h,h2]})['status'] == 'revisao'
    h2.data_movimento = date(2026,12,6)
    assert _sugerir(m,{chave:[h,h2]})['status'] == 'sugerida'


def historico(conta, nome, categoria, *, ativo=True, parcial=False):
    v = Decimal('20.00')
    dia = date(2026,12,1)
    l = L(descricao='Despesa fictícia', valor=v, tipo='despesa', status='pago',
          categoria=categoria, subcategoria='Teste', conta_bancaria_id=conta,
          data_lancamento=dia, data_pagamento=dia, sem_movimentacao_bancaria=True, ativo=True)
    e = E(conta_bancaria_id=conta, descricao='Pix enviado', documento=nome,
          data_movimento=dia, valor=v, tipo_movimento='debito', ativo=True, conciliado=True)
    db.session.add_all([l,e]); db.session.flush()
    db.session.add(I(extrato_id=e.id,lancamento_id=l.id,valor_conciliado=Decimal('10.00') if parcial else v,ativo=ativo))
    db.session.flush()
    return e.id


@pytest.mark.parametrize('banco_pr46',['sqlite','postgres'],indirect=True)
def test_historico_real_somente_leitura(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        conta = ids['conta']
        e1 = historico(conta,'Posto Skay','Combustível')
        historico(conta,'Posto Skay','Combustível')
        historico(conta,'Mercado Teste','Copa')
        historico(conta,'Mercado Teste','Material')
        historico(conta,'Loja Inativa','Copa',ativo=False)
        historico(conta,'Loja Parcial','Copa',parcial=True)
        outra = ContaBancaria(nome='Conta fictícia alternativa',tipo='conta_corrente',banco='Teste',saldo_inicial=0,saldo_atual=0,ativo=True,ativa=True)
        db.session.add(outra); db.session.flush()
        historico(outra.id,'Posto Skay','Categoria outra conta')
        db.session.commit()
        antes = (L.query.count(), E.query.count(), I.query.count(), db.session.get(ContaBancaria,conta).saldo_atual)
        engine = db.engine
        def somente_select(conn,cursor,statement,parameters,context,executemany):
            assert statement.lstrip().upper().startswith('SELECT'), statement
        event.listen(engine,'before_cursor_execute',somente_select)
        try:
            r = sugerir_classificacoes(conta,[mov(),mov('Mercado Teste'),mov('Loja Inativa'),mov('Loja Parcial'),mov(tipo='credito'),mov(estado='ja_conciliado')])
        finally:
            event.remove(engine,'before_cursor_execute',somente_select)
        assert [x['status'] for x in r] == ['sugerida','revisao','sem_historico','sem_historico','sem_historico','nao_aplicavel']
        assert r[0]['categoria'] == 'Combustível' and r[0]['ocorrencias'] == 2 and e1 in r[0]['evidencias_ids']
        assert r[1]['categoria'] is None
        assert (L.query.count(), E.query.count(), I.query.count(), db.session.get(ContaBancaria,conta).saldo_atual) == antes

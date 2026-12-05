"""Concorrência real: duas sessões PostgreSQL, espera observada por pg_blocking_pids."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Event
from time import monotonic, sleep

import pytest
from sqlalchemy import text
from app.extensoes import db
from app.financeiro.conciliacao_adapter import executar_conciliacao_bancaria
from app.financeiro.conciliacao_service import ConciliacaoInvalida, SolicitacaoAlocacao
from app.financeiro.financeiro_model import (
    ContaBancaria, ExtratoBancario, LancamentoFinanceiro, ConciliacaoBancariaItem,
)
from app.financeiro.financeiro_utils import gerar_lancamento_ordem_servico
from app.ordem_servico.ordem_servico_model import OrdemServico, OrdemServicoParcela
from app.ordem_servico.recebimento_parcelas import (
    registrar_recebimento_parcela, RecebimentoParcelaInvalido,
)
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio


@pytest.mark.parametrize('banco_pr46', ['postgres'], indirect=True)
@pytest.mark.parametrize('cenario', [
    'mesmo_extrato', 'mesmo_titulo', 'conciliacao_antes_recebimento',
    'recebimento_antes_conciliacao', 'duas_conciliacoes_validas',
])
def test_disputa_postgresql(caso_jumirim_ficticio, cenario):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        engine = db.engine
        assert engine.dialect.name == 'postgresql'
        assert (engine.url.host, engine.url.port, engine.url.database) == (
            '127.0.0.1', 55432, 'erp_jsp_pr46_test')
        assert app.config['TESTING'] is True
        gerar_lancamento_ordem_servico(db.session.get(OrdemServico, ids['os']))
        p1, p2, p3 = ids['parcelas']
        t1, t2, t3 = [LancamentoFinanceiro.query.filter_by(
            ordem_servico_parcela_id=p).one().id for p in (p1, p2, p3)]
        e1 = ids['extrato']
        original = db.session.get(ExtratoBancario, e1)
        dia = original.data_movimento
        v1, v2 = Decimal('15000.00'), Decimal('7500.00')
        assert original.valor == v1
        e2 = None
        if cenario in ('mesmo_titulo', 'duas_conciliacoes_validas'):
            novo = ExtratoBancario(conta_bancaria_id=ids['conta'],
                data_movimento=dia + timedelta(days=1), descricao='F06 segundo extrato ficticio',
                valor=v1 if cenario == 'mesmo_titulo' else v2,
                tipo_movimento='credito', conciliado=False, ativo=True)
            db.session.add(novo)
            db.session.flush()
            e2 = novo.id
        db.session.commit()
        saldo = db.session.get(ContaBancaria, ids['conta']).saldo_atual
        total_titulos = LancamentoFinanceiro.query.count()
        total_extratos = ExtratoBancario.query.count()
        assert ConciliacaoBancariaItem.query.count() == 0
        # Nenhuma transação principal deve ficar aberta durante a disputa.
        db.session.remove()

    def conciliar(e, t, v):
        executar_conciliacao_bancaria(e, [SolicitacaoAlocacao(lancamento_id=t, valor=v)],
            usuario='sf-f06-teste', commit_proprio=False)

    def receber():
        registrar_recebimento_parcela(os_id=ids['os'], parcela_id=p1,
            data_recebimento=dia, valor_recebido=v1, forma_pagamento='pix',
            conta_bancaria_id=ids['conta'], observacao='Disputa ficticia', usuario='sf-f06-teste')

    primeira = lambda: conciliar(e1, t1, v1)
    if cenario == 'mesmo_extrato':
        segunda = lambda: conciliar(e1, t2, v2)
        rejeicao = ConciliacaoInvalida
    elif cenario == 'mesmo_titulo':
        segunda = lambda: conciliar(e2, t1, v1)
        rejeicao = ConciliacaoInvalida
    elif cenario == 'conciliacao_antes_recebimento':
        segunda = receber
        rejeicao = RecebimentoParcelaInvalido
    elif cenario == 'recebimento_antes_conciliacao':
        primeira = receber
        segunda = lambda: conciliar(e1, t1, v1)
        rejeicao = None
    else:
        segunda = lambda: conciliar(e2, t2, v2)
        rejeicao = None

    pronta_a, pronta_b, liberar_a = Event(), Event(), Event()
    pids = {}

    def executar(nome, operacao, pronta, segurar=False):
        # Cada thread tem seu próprio app context, sessão ORM e conexão.
        with app.app_context():
            try:
                db.session.execute(text("SET LOCAL lock_timeout = '15s'"))
                db.session.execute(text("SET LOCAL statement_timeout = '20s'"))
                pids[nome] = db.session.execute(text('SELECT pg_backend_pid()')).scalar_one()
                if not segurar:
                    pronta.set()
                operacao()
                db.session.flush()
                if segurar:
                    pronta.set()
                    if not liberar_a.wait(18):
                        raise AssertionError('Tempo limite aguardando liberacao do primeiro lock')
                db.session.commit()
                return None
            except (ConciliacaoInvalida, RecebimentoParcelaInvalido) as exc:
                db.session.rollback()
                return type(exc), str(exc)
            finally:
                db.session.remove()

    # A primeira transação realiza a operação, mas ainda não confirma.
    # O observador usa uma terceira conexão e verifica o bloqueador real.
    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(executar, 'a', primeira, pronta_a, True)
        try:
            assert pronta_a.wait(12), 'Primeira transacao nao adquiriu os locks'
            fb = pool.submit(executar, 'b', segunda, pronta_b)
            assert pronta_b.wait(8), 'Segunda transacao nao iniciou'
            assert pids['a'] != pids['b']
            bloqueada = False
            with engine.connect() as observador:
                observador = observador.execution_options(isolation_level='AUTOCOMMIT')
                prazo = monotonic() + 5
                while monotonic() < prazo:
                    bloqueada = observador.execute(text(
                        'SELECT :a = ANY(pg_blocking_pids(:b))'),
                        {'a': pids['a'], 'b': pids['b']}).scalar_one()
                    if bloqueada or fb.done():
                        break
                    sleep(0.05)
            assert bloqueada, 'PostgreSQL nao confirmou espera real pela primeira transacao'
            assert not fb.done(), 'Segunda transacao terminou antes de liberar o lock'
        finally:
            liberar_a.set()
        assert fa.result(timeout=25) is None
        resultado_b = fb.result(timeout=25)
        if rejeicao is None:
            assert resultado_b is None
        else:
            assert resultado_b is not None and resultado_b[0] is rejeicao, resultado_b

    with app.app_context():
        # Releitura por sessão independente depois dos commits/rollbacks.
        assert LancamentoFinanceiro.query.count() == total_titulos
        assert ExtratoBancario.query.count() == total_extratos
        assert db.session.get(ContaBancaria, ids['conta']).saldo_atual == saldo
        esperado = {(e1, t1): v1}
        if cenario == 'duas_conciliacoes_validas':
            esperado[(e2, t2)] = v2
        itens = ConciliacaoBancariaItem.query.all()
        assert len(itens) == len(esperado)
        assert {(i.extrato_id, i.lancamento_id): i.valor_conciliado for i in itens if i.ativo} == esperado
        assert db.session.get(ExtratoBancario, e1).conciliado is True
        if e2 is not None:
            assert db.session.get(ExtratoBancario, e2).conciliado is (cenario == 'duas_conciliacoes_validas')
        quitados = {t1, t2} if cenario == 'duas_conciliacoes_validas' else {t1}
        for p, t in ((p1, t1), (p2, t2), (p3, t3)):
            titulo = db.session.get(LancamentoFinanceiro, t)
            parcela = db.session.get(OrdemServicoParcela, p)
            if t in quitados:
                assert titulo.status == 'recebido' and titulo.sem_movimentacao_bancaria is True
                assert parcela.pago is True
                assert titulo.data_pagamento == parcela.data_pagamento == (dia if t == t1 else dia + timedelta(days=1))
                assert titulo.conta_bancaria_id == ids['conta']
            else:
                assert titulo.status == 'pendente' and titulo.data_pagamento is None
                assert parcela.pago is False and parcela.data_pagamento is None
        assert db.session.get(OrdemServico, ids['os']).status_pagamento == 'parcial'

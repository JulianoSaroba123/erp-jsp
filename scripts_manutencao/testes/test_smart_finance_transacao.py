"""F.04: fronteira de transação em SQLite e PostgreSQL descartável."""
from datetime import date
from decimal import Decimal
import pytest
from sqlalchemy import event
from app.extensoes import db
from app.financeiro.conciliacao_adapter import executar_conciliacao_bancaria
from app.financeiro.conciliacao_service import ConciliacaoInvalida, SolicitacaoAlocacao
from app.financeiro.financeiro_model import LancamentoFinanceiro, ExtratoBancario, ConciliacaoBancariaItem
from app.financeiro.financeiro_utils import gerar_lancamento_ordem_servico
from app.ordem_servico.ordem_servico_model import OrdemServico, OrdemServicoParcela
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio
from scripts_manutencao.testes.test_smart_finance_receita_service import snapshot


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
@pytest.mark.parametrize('modo', ['commit_externo', 'rollback_externo', 'falha_segunda'])
def test_transacao_conciliacao(caso_jumirim_ficticio, modo):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        gerar_lancamento_ordem_servico(db.session.get(OrdemServico, ids['os']))
        p1, p2 = ids['parcelas'][:2]
        t1, t2 = [LancamentoFinanceiro.query.filter_by(ordem_servico_parcela_id=p).one().id
                  for p in (p1, p2)]
        segundo = ExtratoBancario(conta_bancaria_id=ids['conta'], data_movimento=date(2026,9,18),
            descricao='SF F04 segundo extrato ficticio', valor=Decimal('7500.00'),
            tipo_movimento='credito', conciliado=False, ativo=True)
        db.session.add(segundo)
        db.session.commit()
        e1, e2 = ids['extrato'], segundo.id
        antes = snapshot(ids)
        quantidade = ConciliacaoBancariaItem.query.count()
        sess = db.session()
        commits = []
        def registrar_commit(session):
            commits.append(True)
        event.listen(sess, 'after_commit', registrar_commit)
        def conciliar(e, t, v):
            return executar_conciliacao_bancaria(e,
                [SolicitacaoAlocacao(lancamento_id=t, valor=Decimal(v))],
                usuario='sf-f04-teste', commit_proprio=False)
        try:
            conciliar(e1,t1,'15000.00')
            assert not commits
            assert sess.in_transaction()
            assert db.session.get(OrdemServicoParcela,p1).pago
            if modo == 'falha_segunda':
                with pytest.raises(ConciliacaoInvalida):
                    conciliar(e2,t2,'7500.01')
                # O motor deve ter revertido também a primeira operação.
                assert not sess.in_transaction()
            else:
                conciliar(e2,t2,'7500.00')
                assert not commits
                assert db.session.get(OrdemServicoParcela,p2).pago
                if modo == 'commit_externo':
                    db.session.commit()
                    assert len(commits) == 1
                else:
                    db.session.rollback()
            db.session.expire_all()
            if modo == 'commit_externo':
                assert all(db.session.get(ExtratoBancario,e).conciliado for e in (e1,e2))
                assert all(db.session.get(LancamentoFinanceiro,t).status == 'recebido' for t in (t1,t2))
                assert db.session.get(OrdemServico,ids['os']).status_pagamento == 'parcial'
                assert ConciliacaoBancariaItem.query.count() == quantidade + 2
            else:
                assert not commits
                assert snapshot(ids) == antes
        finally:
            event.remove(sess,'after_commit',registrar_commit)
            db.session.rollback()

"""F.05: ordem dos SELECT FOR UPDATE no PostgreSQL descartável."""
import re
from decimal import Decimal
import pytest
from sqlalchemy import event
from app.extensoes import db
from app.financeiro.conciliacao_adapter import executar_conciliacao_bancaria
from app.financeiro.conciliacao_service import ConciliacaoInvalida, SolicitacaoAlocacao
from app.financeiro.bloqueios_os import bloquear_lancamentos_com_os
from app.financeiro.financeiro_model import LancamentoFinanceiro, ExtratoBancario
from app.financeiro.financeiro_utils import gerar_lancamento_ordem_servico
from app.ordem_servico.ordem_servico_model import OrdemServico
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio


@pytest.mark.parametrize('banco_pr46', ['postgres'], indirect=True)
@pytest.mark.parametrize('modo', ['conciliacao', 'edicao_pagamento'])
def test_ordem_bloqueios_os(caso_jumirim_ficticio, modo):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        gerar_lancamento_ordem_servico(db.session.get(OrdemServico, ids['os']))
        pid = ids['parcelas'][0]
        tid = LancamentoFinanceiro.query.filter_by(ordem_servico_parcela_id=pid).one().id
        engine = db.engine
        bloqueios = []
        def registrar(conn, cursor, statement, parameters, context, executemany):
            sql = statement.lower()
            if 'for update' in sql:
                m = re.search(r'\bfrom\s+([a-z_][a-z_0-9]*)', sql)
                if m:
                    bloqueios.append(m.group(1))
        event.listen(engine, 'before_cursor_execute', registrar)
        try:
            if modo == 'conciliacao':
                executar_conciliacao_bancaria(ids['extrato'], [
                    SolicitacaoAlocacao(lancamento_id=tid, valor=Decimal('15000.00'))],
                    usuario='sf-f05-teste', commit_proprio=False)
                esperado = ['extratos_bancarios', 'ordem_servico',
                            'ordem_servico_parcelas', 'lancamentos_financeiros',
                            'conciliacao_bancaria_itens']
            else:
                titulos = bloquear_lancamentos_com_os(db.session, [tid])
                assert [t.id for t in titulos] == [tid]
                esperado = ['ordem_servico', 'ordem_servico_parcelas', 'lancamentos_financeiros']
            assert bloqueios[:len(esperado)] == esperado, bloqueios
        finally:
            event.remove(engine, 'before_cursor_execute', registrar)
            db.session.rollback()
        assert not db.session.get(ExtratoBancario, ids['extrato']).conciliado


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_vinculo_os_incompleto_bloqueia_conciliacao(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        gerar_lancamento_ordem_servico(db.session.get(OrdemServico, ids['os']))
        t = LancamentoFinanceiro.query.filter_by(ordem_servico_parcela_id=ids['parcelas'][0]).one()
        tid = t.id
        t.ordem_servico_id = None
        db.session.commit()
        with pytest.raises(ConciliacaoInvalida, match='Vínculo de parcela/OS divergente'):
            executar_conciliacao_bancaria(ids['extrato'], [
                SolicitacaoAlocacao(lancamento_id=tid, valor=Decimal('15000.00'))])
        assert not db.session.get(ExtratoBancario, ids['extrato']).conciliado
        assert db.session.get(LancamentoFinanceiro, tid).status == 'pendente'

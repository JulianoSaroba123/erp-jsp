# -*- coding: utf-8 -*-
"""P0.1-C: regressao do recebimento de duas OS sem parcelas.

Dados inteiramente ficticios. Nenhum ID ou registro de producao e consultado.
"""
import os
from datetime import date
from decimal import Decimal

import pytest

# Antes de importar app, que pode executar inicializacao automatica.
if not (
    os.environ.get('DATABASE_URL', '').startswith('sqlite:///')
    and os.environ.get('FLASK_ENV') == 'testing'
    and os.environ.get('RENDER', '').lower() == 'false'
    and not os.environ.get('RENDER_SERVICE_ID')
    and not os.environ.get('PR46_POSTGRES_TEST_URL')
):
    pytest.skip('Exige ambiente SQLite isolado e perfil testing.', allow_module_level=True)

from app.app import create_app
from app.extensoes import db
from app.cliente.cliente_model import Cliente
from app.financeiro.financeiro_model import (
    ContaBancaria, ConciliacaoBancariaItem, ExtratoBancario, LancamentoFinanceiro,
)
from app.financeiro.conciliacao_adapter import executar_conciliacao_bancaria
from app.financeiro.conciliacao_service import SolicitacaoAlocacao
from app.ordem_servico.ordem_servico_model import OrdemServico, OrdemServicoItem

DATA = date(2026, 12, 3)
VALORES = (Decimal('198.00'), Decimal('1050.00'))
TOTAL = sum(VALORES, Decimal('0.00'))


@pytest.mark.parametrize('status_os_inicial', ['pendente', 'pago'])
def test_pix_unico_quita_duas_os_sem_parcelas(status_os_inicial):
    app = create_app('testing')
    assert app.config['TESTING'] is True
    assert app.config['SQLALCHEMY_DATABASE_URI'] == 'sqlite:///:memory:'
    with app.app_context():
        assert db.engine.url.get_backend_name() == 'sqlite'
        assert db.engine.url.database == ':memory:'
        try:
            db.create_all()
            cliente = Cliente(nome='CLIENTE SF FICTICIO', ativo=True)
            conta = ContaBancaria(
                nome='Banco SF FICTICIO', tipo='conta_corrente', banco='Cora',
                saldo_inicial=TOTAL, saldo_atual=TOTAL, ativa=True, ativo=True,
                principal=False,
            )
            db.session.add_all([cliente, conta])
            db.session.flush()
            conta_id = conta.id
            os_ids, titulo_ids = [], []
            for indice, valor in enumerate(VALORES, 1):
                ordem = OrdemServico(
                    numero=f'OS-SF-TESTE-{indice}', titulo='Servico ficticio',
                    cliente_id=cliente.id, tipo_os='comercial', status='concluida',
                    status_pagamento=status_os_inicial, condicao_pagamento='a_vista',
                    numero_parcelas=1, valor_entrada=Decimal('0.00'),
                    valor_servico=valor, valor_total=valor, data_abertura=DATA,
                    ativo=True,
                )
                db.session.add(ordem)
                db.session.flush()
                item = OrdemServicoItem(
                    ordem_servico_id=ordem.id, descricao='Servico ficticio',
                    tipo_servico='fechado', quantidade=Decimal('1.00'),
                    valor_unitario=valor, ativo=True,
                )
                item.calcular_total()
                db.session.add(item)
                db.session.flush()
                ordem.valor_servico = valor
                ordem.valor_total = valor
                titulo = LancamentoFinanceiro(
                    descricao=f'Recebivel SF ficticio {indice}', valor=valor,
                    tipo='conta_receber', status='pendente', categoria='Serviços',
                    subcategoria='Ordem de Serviço', origem='ORDEM_SERVICO',
                    cliente_id=cliente.id, ordem_servico_id=ordem.id,
                    ordem_servico_parcela_id=None, conta_bancaria_id=conta_id,
                    data_lancamento=DATA, data_vencimento=DATA, ativo=True,
                    sem_movimentacao_bancaria=False,
                )
                db.session.add(titulo)
                db.session.flush()
                os_ids.append(ordem.id)
                titulo_ids.append(titulo.id)
            extrato = ExtratoBancario(
                conta_bancaria_id=conta_id, data_movimento=DATA,
                descricao='PIX SF FICTICIO', tipo_movimento='credito', valor=TOTAL,
                saldo=TOTAL, conciliado=False, ativo=True,
            )
            db.session.add(extrato)
            db.session.commit()
            extrato_id = extrato.id
            db.session.expire_all()
            for os_id, titulo_id, valor in zip(os_ids, titulo_ids, VALORES):
                ordem = db.session.get(OrdemServico, os_id)
                titulo = db.session.get(LancamentoFinanceiro, titulo_id)
                assert ordem.valor_total == valor
                assert not ordem.parcelas
                assert titulo.ordem_servico_parcela_id is None
                assert titulo.status == 'pendente'
            saldo_antes = db.session.get(ContaBancaria, conta_id).saldo_atual
            qtd_titulos = LancamentoFinanceiro.query.count()
            qtd_extratos = ExtratoBancario.query.count()
            resultado = executar_conciliacao_bancaria(
                extrato_id,
                [SolicitacaoAlocacao(lancamento_id=tid, valor=valor)
                 for tid, valor in zip(titulo_ids, VALORES)],
                usuario='smart-finance-teste',
            )
            assert resultado.preparacao.status_final == 'CONCILIADO'
            db.session.expire_all()
            assert db.session.get(ExtratoBancario, extrato_id).conciliado is True
            alocacoes = ConciliacaoBancariaItem.query.filter_by(
                extrato_id=extrato_id, ativo=True,
            ).all()
            assert {a.lancamento_id: a.valor_conciliado for a in alocacoes} == dict(zip(titulo_ids, VALORES))
            assert db.session.get(ContaBancaria, conta_id).saldo_atual == saldo_antes
            assert LancamentoFinanceiro.query.count() == qtd_titulos
            assert ExtratoBancario.query.count() == qtd_extratos
            estados = [
                (db.session.get(LancamentoFinanceiro, tid).status,
                 db.session.get(LancamentoFinanceiro, tid).data_pagamento,
                 db.session.get(LancamentoFinanceiro, tid).sem_movimentacao_bancaria,
                 db.session.get(OrdemServico, oid).status_pagamento)
                for tid, oid in zip(titulo_ids, os_ids)
            ]
            assert estados == [('recebido', DATA, True, 'pago')] * 2, (
                f'Extrato conciliado, mas estados financeiros/comerciais: {estados!r}'
            )
            assert all(db.session.get(OrdemServico, oid).status == 'concluida' for oid in os_ids)
        finally:
            db.session.rollback()
            db.session.remove()
            db.engine.dispose()

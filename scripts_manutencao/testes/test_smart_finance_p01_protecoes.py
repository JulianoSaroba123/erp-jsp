# -*- coding: utf-8 -*-
"""P0.1-D.6: protecoes da baixa N:N de OS sem parcelas, dados ficticios."""
import os
from datetime import date
from decimal import Decimal

import pytest

if not (
    os.environ.get('DATABASE_URL', '').startswith('sqlite:///')
    and os.environ.get('FLASK_ENV') == 'testing'
    and os.environ.get('RENDER', '').lower() == 'false'
    and not os.environ.get('RENDER_SERVICE_ID')
    and not os.environ.get('PR46_POSTGRES_TEST_URL')
):
    pytest.skip('Exige SQLite isolado.', allow_module_level=True)

from app.app import create_app
from app.extensoes import db
from app.cliente.cliente_model import Cliente
from app.financeiro.financeiro_model import (
    ContaBancaria, ConciliacaoBancariaItem, ExtratoBancario, LancamentoFinanceiro,
)
from app.financeiro.conciliacao_adapter import executar_conciliacao_bancaria
from app.financeiro.conciliacao_service import ConciliacaoInvalida, SolicitacaoAlocacao
from app.ordem_servico.ordem_servico_model import (
    OrdemServico, OrdemServicoItem, OrdemServicoParcela,
)

D = Decimal
DATA = date(2026, 12, 3)
SALDO = D('1248.00')


@pytest.fixture
def banco():
    app = create_app('testing')
    assert app.config['TESTING'] is True
    assert app.config['SQLALCHEMY_DATABASE_URI'] == 'sqlite:///:memory:'
    with app.app_context():
        assert db.engine.url.get_backend_name() == 'sqlite'
        assert db.engine.url.database == ':memory:'
        try:
            db.create_all()
            cliente = Cliente(nome='CLIENTE PROTECOES SF FICTICIO', ativo=True)
            conta = ContaBancaria(
                nome='Banco SF protecoes', tipo='conta_corrente', banco='Cora',
                saldo_inicial=SALDO, saldo_atual=SALDO, ativa=True, ativo=True,
                principal=False,
            )
            db.session.add_all([cliente, conta])
            db.session.commit()
            yield cliente.id, conta.id
        finally:
            db.session.rollback()
            db.session.remove()
            db.engine.dispose()


def titulo_novo(banco, os_id, valor):
    cliente_id, conta_id = banco
    titulo = LancamentoFinanceiro(
        descricao='Recebivel SF protecao ficticio', valor=valor,
        tipo='conta_receber', status='pendente', categoria='Servicos',
        subcategoria='Ordem de Servico', origem='ORDEM_SERVICO',
        cliente_id=cliente_id, ordem_servico_id=os_id,
        ordem_servico_parcela_id=None, conta_bancaria_id=conta_id,
        data_lancamento=DATA, data_vencimento=DATA, ativo=True,
        sem_movimentacao_bancaria=False,
    )
    db.session.add(titulo)
    db.session.flush()
    return titulo


def criar_os(banco, numero, valor):
    cliente_id, _ = banco
    ordem = OrdemServico(
        numero=f'OS-SF-PROTECAO-{numero}', titulo='Servico ficticio',
        cliente_id=cliente_id, tipo_os='comercial', status='concluida',
        status_pagamento='pendente', condicao_pagamento='a_vista',
        numero_parcelas=1, valor_entrada=D('0.00'), valor_servico=valor,
        valor_total=valor, data_abertura=DATA, ativo=True,
    )
    db.session.add(ordem)
    db.session.flush()
    item = OrdemServicoItem(
        ordem_servico_id=ordem.id, descricao='Servico ficticio',
        tipo_servico='fechado', quantidade=D('1.00'), valor_unitario=valor,
        ativo=True,
    )
    item.calcular_total()
    db.session.add(item)
    db.session.flush()
    ordem.valor_servico = valor
    ordem.valor_total = valor
    titulo = titulo_novo(banco, ordem.id, valor)
    db.session.commit()
    assert ordem.valor_total == valor
    return ordem.id, titulo.id


def criar_extrato(banco, valor, data=DATA):
    _, conta_id = banco
    extrato = ExtratoBancario(
        conta_bancaria_id=conta_id, data_movimento=data,
        descricao='PIX PROTECAO FICTICIO', tipo_movimento='credito',
        valor=valor, saldo=SALDO, conciliado=False, ativo=True,
    )
    db.session.add(extrato)
    db.session.commit()
    return extrato.id


def conciliar(extrato_id, *pares):
    return executar_conciliacao_bancaria(
        extrato_id,
        [SolicitacaoAlocacao(lancamento_id=tid, valor=valor) for tid, valor in pares],
        usuario='sf-protecoes-teste',
    )


def estado(os_id, titulo_id):
    ordem = db.session.get(OrdemServico, os_id)
    titulo = db.session.get(LancamentoFinanceiro, titulo_id)
    return (titulo.status, titulo.data_pagamento,
            titulo.sem_movimentacao_bancaria, ordem.status_pagamento)


def snapshot(banco, extrato_id, pares):
    db.session.expire_all()
    extrato = db.session.get(ExtratoBancario, extrato_id)
    return (
        extrato.conciliado, extrato.data_conciliacao, extrato.lancamento_id,
        ConciliacaoBancariaItem.query.count(), LancamentoFinanceiro.query.count(),
        ExtratoBancario.query.count(),
        db.session.get(ContaBancaria, banco[1]).saldo_atual,
        tuple(estado(oid, tid) for oid, tid in pares),
    )


def test_parcial_e_complemento_em_dois_extratos(banco):
    oid, tid = criar_os(banco, 1, D('198.00'))
    e1 = criar_extrato(banco, D('100.00'), date(2026, 12, 2))
    e2 = criar_extrato(banco, D('98.00'))
    saldo = db.session.get(ContaBancaria, banco[1]).saldo_atual
    qtd = LancamentoFinanceiro.query.count()
    conciliar(e1, (tid, D('100.00')))
    db.session.expire_all()
    assert estado(oid, tid) == ('pendente', None, False, 'pendente')
    assert db.session.get(ExtratoBancario, e1).conciliado is True
    conciliar(e2, (tid, D('98.00')))
    db.session.expire_all()
    assert estado(oid, tid) == ('recebido', DATA, True, 'pago')
    assert db.session.get(ExtratoBancario, e2).conciliado is True
    alocacoes = ConciliacaoBancariaItem.query.filter_by(lancamento_id=tid, ativo=True).all()
    assert {a.extrato_id: a.valor_conciliado for a in alocacoes} == {e1: D('100.00'), e2: D('98.00')}
    assert LancamentoFinanceiro.query.count() == qtd
    assert db.session.get(ContaBancaria, banco[1]).saldo_atual == saldo


@pytest.mark.parametrize('cenario,mensagem', [
    ('cancelada', 'OS inexistente, inativa ou cancelada'),
    ('inativa', 'OS inexistente, inativa ou cancelada'),
    ('duplicado', 'recebiveis ambiguos'),
    ('valor_divergente', 'difere do total da OS'),
    ('parcela_historica', 'possui parcelas'),
])
def test_bloqueio_integral_sem_efeitos(banco, cenario, mensagem):
    oid, tid = criar_os(banco, 1, D('198.00'))
    ordem = db.session.get(OrdemServico, oid)
    titulo = db.session.get(LancamentoFinanceiro, tid)
    if cenario == 'cancelada':
        ordem.status = 'cancelada'
    elif cenario == 'inativa':
        ordem.ativo = False
    elif cenario == 'duplicado':
        titulo_novo(banco, oid, D('198.00'))
    elif cenario == 'valor_divergente':
        titulo.valor = D('180.00')
    elif cenario == 'parcela_historica':
        db.session.add(OrdemServicoParcela(
            ordem_servico_id=oid, numero_parcela=1, valor=D('198.00'),
            data_vencimento=DATA, pago=False, ativo=False,
        ))
    db.session.commit()
    valor = db.session.get(LancamentoFinanceiro, tid).valor
    eid = criar_extrato(banco, valor)
    antes = snapshot(banco, eid, [(oid, tid)])
    with pytest.raises(ConciliacaoInvalida, match=mensagem):
        conciliar(eid, (tid, valor))
    assert snapshot(banco, eid, [(oid, tid)]) == antes


def test_rollback_pix_dividido_segunda_os_invalida(banco):
    oid1, tid1 = criar_os(banco, 1, D('198.00'))
    oid2, tid2 = criar_os(banco, 2, D('1050.00'))
    # Primeiro titulo valido; segundo integral, mas inferior ao total da OS.
    db.session.get(LancamentoFinanceiro, tid2).valor = D('1000.00')
    db.session.commit()
    eid = criar_extrato(banco, D('1198.00'))
    pares = [(oid1, tid1), (oid2, tid2)]
    antes = snapshot(banco, eid, pares)
    with pytest.raises(ConciliacaoInvalida, match='difere do total da OS'):
        conciliar(eid, (tid1, D('198.00')), (tid2, D('1000.00')))
    assert snapshot(banco, eid, pares) == antes


def test_recebimento_anterior_preservado(banco):
    oid, tid = criar_os(banco, 1, D('198.00'))
    titulo = db.session.get(LancamentoFinanceiro, tid)
    data_original = date(2026, 12, 2)
    titulo.sem_movimentacao_bancaria = True
    titulo.status = 'recebido'
    titulo.data_pagamento = data_original
    titulo.usuario_editor = 'operador-original'
    db.session.commit()
    eid = criar_extrato(banco, D('198.00'))
    saldo = db.session.get(ContaBancaria, banco[1]).saldo_atual
    conciliar(eid, (tid, D('198.00')))
    db.session.expire_all()
    assert estado(oid, tid) == ('recebido', data_original, True, 'pago')
    assert db.session.get(LancamentoFinanceiro, tid).usuario_editor == 'operador-original'
    assert db.session.get(ContaBancaria, banco[1]).saldo_atual == saldo

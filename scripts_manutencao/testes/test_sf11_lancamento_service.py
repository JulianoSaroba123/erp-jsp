"""SF11-P03: regressão do serviço comum e fronteira transacional.

O PostgreSQL é opt-in apenas via fixture PR46, que exige banco local
descartável. Não executar esta suíte em produção.
"""
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.extensoes import db
from app.financeiro.financeiro_model import (
    ContaBancaria as C, CategoriaFinanceira as Cat, ExtratoBancario as E,
    LancamentoFinanceiro as L, ConciliacaoBancariaItem as I, HistoricoFinanceiro,
)
from app.financeiro.lancamento_financeiro_service import (
    criar_lancamento_financeiro, preparar_lancamento, resolver_composicao_lancamento,
)
from app.financeiro import smart_finance_operacao_service as sf
from scripts_manutencao.testes.test_pr46_os_recebimento import banco_pr46, caso_jumirim_ficticio
from scripts_manutencao.testes.test_smart_finance_previa_ui import login

DIA = date(2026, 12, 5)


def dados_manual(**extras):
    return dict(descricao='Teste', tipo='conta_pagar', status='pago',
                valor='R$ 1.025,50', valor_original='1.000,00',
                juros='20,50', multa='10,00', desconto='5,00',
                data_lancamento='2026-12-01', data_pagamento='2026-12-05',
                categoria='Nova classificação manual', **extras)


def extrato(tipo='debito', valor='21.00'):
    return SimpleNamespace(ativo=True, conciliado=False, lancamento_id=None,
                           tipo_movimento=tipo, valor=Decimal(valor),
                           conta_bancaria_id=1, data_movimento=DIA)


def test_composicao_e_datas_manual():
    d = preparar_lancamento(dados_manual(centro_custo_id='2', fornecedor_id='3'))
    assert d['valor'] == Decimal('1025.50')
    assert d['valor_original'] == Decimal('1000.00')
    assert d['juros'] == Decimal('20.50')
    assert d['multa'] == Decimal('10.00')
    assert d['desconto'] == Decimal('5.00')
    assert d['data_pagamento'] == DIA
    assert d['centro_custo_id'] == 2 and d['fornecedor_id'] == 3
    assert d['categoria'] == 'Nova classificação manual'
    assert 'sem_movimentacao_bancaria' not in d


@pytest.mark.parametrize('campo,valor', [
    ('juros', 'abc'), ('multa', '-1,00'), ('desconto', '9999,00'),
    ('valor_original', '0,00'), ('valor_original', '1,001'),
    ('valor_original', Decimal('NaN')), ('valor_original', Decimal('Infinity')),
    ('valor_original', '123.45'), ('valor_original', '10000000000,00'),
])
def test_valores_invalidos_nao_sao_convertidos_em_zero(campo, valor):
    d = dados_manual()
    d[campo] = valor
    with pytest.raises(ValueError):
        resolver_composicao_lancamento(d)


@pytest.mark.parametrize('tipo,status,esperado', [
    ('debito', 'pago', 'conta_pagar'), ('credito', 'recebido', 'conta_receber'),
])
def test_dados_bancarios_sao_derivados_do_extrato(tipo, status, esperado):
    e = extrato(tipo)
    d = preparar_lancamento(
        dict(descricao='Teste', categoria=' MATERIAL ', subcategoria='cabos',
             tipo='despesa', status='pendente', valor='999,99',
             data_lancamento='2000-01-01', data_pagamento='2000-01-01',
             conta_bancaria_id=999, recorrente=True, origem='MANUAL',
             sem_movimentacao_bancaria=False),
        extrato=e, usuario='teste', catalogo={'Material': ['Cabos']},
        observacao_auditoria='Auditoria',
    )
    assert (d['tipo'], d['status'], d['valor']) == (esperado, status, Decimal('21.00'))
    assert d['valor_original'] == d['valor']
    assert d['data_pagamento'] == d['data_lancamento'] == d['data_vencimento'] == DIA
    assert d['conta_bancaria_id'] == 1 and not d['recorrente']
    assert d['sem_movimentacao_bancaria'] and d['origem'] == 'IMPORTACAO'
    assert (d['categoria'], d['subcategoria']) == ('Material', 'Cabos')


def test_bloqueios_bancarios():
    base = dict(descricao='Teste', categoria='Material')
    ctx = dict(extrato=extrato(), usuario='teste', catalogo={'Material': ['Cabos']},
               observacao_auditoria='Auditoria')
    for dados in (dict(base, valor_original='20,00'),
                  dict(base, subcategoria='Inexistente'),
                  dict(base, ordem_servico_id=1)):
        with pytest.raises(ValueError):
            preparar_lancamento(dados, **ctx)
    ctx['extrato'].conciliado = True
    with pytest.raises(ValueError):
        preparar_lancamento(base, **ctx)


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_criacao_manual_e_rollback(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        antes = L.query.count()
        l = criar_lancamento_financeiro(db.session, dados_manual(conta_bancaria_id=str(ids['conta'])))
        assert l.id and l.valor == Decimal('1025.50')
        db.session.rollback()
        assert L.query.count() == antes
        client = app.test_client()
        login(client, 'admin_pr46')
        resposta = client.post('/financeiro/lancamentos/criar', data=dados_manual())
        assert resposta.status_code == 302 and '/lancamentos' in resposta.headers['Location']
        l = L.query.filter_by(descricao='Teste').one()
        assert l.valor == Decimal('1025.50') and l.tipo == 'conta_pagar'
        assert L.query.count() == antes + 1


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
@pytest.mark.parametrize('movimento,tipo,status', [
    ('debito', 'conta_pagar', 'pago'), ('credito', 'conta_receber', 'recebido'),
])
def test_smart_finance_rollback_integral_e_repeticao(caso_jumirim_ficticio, monkeypatch,
                                                       movimento, tipo, status):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        conta = ids['conta']
        db.session.add(Cat(nome='Categoria P03', tipo=tipo, ativo=True))
        e = E(conta_bancaria_id=conta, data_movimento=DIA,
              descricao='Pix teste P03', documento='Documento fictício',
              valor=Decimal('21.23'), tipo_movimento=movimento,
              ativo=True, conciliado=False)
        db.session.add(e)
        db.session.commit()
        eid = e.id
        dados = dict(assinatura=sf.assinatura_extrato(e), acao='criar',
                     descricao='Título P03', categoria='Categoria P03', conferido=True)
        saldo = db.session.get(C, conta).saldo_atual
        antes = (L.query.count(), I.query.count(), HistoricoFinanceiro.query.count())
        motor = sf.executar_conciliacao_bancaria

        def falha(*args, **kwargs):
            motor(*args, **kwargs)
            raise RuntimeError('Falha depois da conciliação')

        with monkeypatch.context() as mp:
            mp.setattr(sf, 'executar_conciliacao_bancaria', falha)
            with pytest.raises(RuntimeError, match='Falha depois'):
                sf.aprovar_movimento(eid, 'teste', **dados)
        assert (L.query.count(), I.query.count(), HistoricoFinanceiro.query.count()) == antes
        assert not db.session.get(E, eid).conciliado
        assert db.session.get(C, conta).saldo_atual == saldo
        r = sf.aprovar_movimento(eid, 'teste', **dados)
        l = db.session.get(L, r['lancamento_id'])
        assert (l.tipo, l.status) == (tipo, status)
        assert l.valor == l.valor_original == Decimal('21.23')
        assert l.data_vencimento == l.data_pagamento == DIA
        assert l.sem_movimentacao_bancaria
        assert db.session.get(E, eid).conciliado
        assert sf.aprovar_movimento(eid, 'teste', **dados)['ja_aprovado']
        assert L.query.count() == antes[0] + 1
        assert I.query.count() == antes[1] + 1
        assert HistoricoFinanceiro.query.count() == antes[2] + 1
        assert db.session.get(C, conta).saldo_atual == saldo


def test_texto_com_byte_nulo_e_rejeitado():
    dados = dados_manual()
    dados['descricao'] = 'Descrição\x00inválida'
    with pytest.raises(ValueError, match='Descrição'):
        preparar_lancamento(dados)


@pytest.mark.parametrize('banco_pr46', ['sqlite', 'postgres'], indirect=True)
def test_referencias_invalidas_nao_criam_titulo(caso_jumirim_ficticio):
    app, ids = caso_jumirim_ficticio
    with app.app_context():
        antes = L.query.count()
        for campo in ('cliente_id', 'fornecedor_id', 'centro_custo_id',
                      'conta_bancaria_id'):
            with pytest.raises(ValueError, match='inexistente ou inativo'):
                criar_lancamento_financeiro(
                    db.session, dados_manual(**{campo: '2147483647'})
                )
            assert not db.session.new
            assert L.query.count() == antes
        conta = db.session.get(C, ids['conta'])
        conta.ativa = False
        db.session.flush()
        with pytest.raises(ValueError, match='Conta bancária inexistente ou inativo'):
            criar_lancamento_financeiro(
                db.session, dados_manual(conta_bancaria_id=str(conta.id))
            )
        assert L.query.count() == antes
        db.session.rollback()
        assert db.session.get(C, ids['conta']).ativa
